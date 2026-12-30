import argparse
import json
import os
import re
import time
from pathlib import Path

import cv2
import numpy as np

from calibration import calibrate
import export_ply
import marker as marker_mod
import pose
import silhouette
import space_carving


# QUICK CONFIGURATION
# Edit these paths if you run `main.py` directly from your IDE without CLI args.

CALIB_VIDEO = "data/calibration.mp4"
DEFAULT_VIDEOS = [
    "data/obj01.mp4",
    "data/obj02.mp4",
    "data/obj03.mp4",
    "data/obj04.mp4",
]


def get_video_output_dir(results_dir, video_path):
    """Return a dedicated output folder for a given video.

    Naming rule:
      - Files matching `obj01`, `obj02`, ... are mapped to `video_1`, `video_2`, ...
        (derived from the object number, NOT the loop order, so running a single
        video like `obj03.mp4` still writes to `results/video_3/`).
      - Any other video filename falls back to its own stem (`results/<stem>/`).
    """
    stem = Path(video_path).stem
    match = re.fullmatch(r"obj0*(\d+)", stem, flags=re.IGNORECASE)
    folder_name = f"video_{match.group(1)}" if match else stem
    return os.path.join(results_dir, folder_name)


def read_frame_and_count(video_path, frame_number):
    """Read a specific 1-based frame from a video and return `(frame, total_frames)`."""
    cap = cv2.VideoCapture(str(video_path))
    if not cap.isOpened():
        raise RuntimeError(f"Unable to open video: {video_path}")

    tot_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    frame = None
    for _ in range(frame_number):
        ok, frame = cap.read()
        if not ok:
            cap.release()
            raise RuntimeError(f"Video '{video_path}' has fewer than {frame_number} frames.")
    cap.release()
    return frame, tot_frames


def choose_check_frame(poses, requested_frame):
    """Select a valid 1-based frame number for visual verification checks."""
    frames = poses["frame"].astype(int)
    valid = poses["valid"].astype(bool)

    matches = np.where((frames == requested_frame) & valid)[0]
    if len(matches) > 0:
        return int(requested_frame)

    valid_frames = frames[valid]
    if len(valid_frames) > 0:
        return int(valid_frames[len(valid_frames) // 2])
    return int(frames[len(frames) // 2])


def run_calibration_step(args):
    """Step 1: Calibrate the camera once from the chessboard video.

    Produces:
      - `<calib_out>` (.npz): intrinsic matrix K, distortion vector `dist`, and stats.
      - `<calib_json>` (.json): human-readable calibration summary.
      - `<calib_check>` (.png): side-by-side original vs. undistorted verification image.
    """
    calib_npz = Path(args.calib_out)
    calib_json = Path(args.calib_json) if args.calib_json else calib_npz.with_suffix(".json")
    calib_check = Path(args.calib_check) if args.calib_check else calib_npz.parent / "calibration_check.png"

    # Reuse existing calibration when --skip-existing is enabled
    if args.skip_existing and calib_npz.exists():
        print(f"\n[1/4 CALIBRATION] Reusing existing calibration file: {calib_npz}")
        return

    # If the chessboard video is missing, fall back to an existing .npz if available
    if not Path(args.calib_video).exists():
        if calib_npz.exists():
            print(
                f"\n[1/4 CALIBRATION] Calibration video '{args.calib_video}' not found; "
                f"reusing existing file: {calib_npz}"
            )
            return
        raise FileNotFoundError(f"Calibration video not found: {args.calib_video}")

    print(f"\n[1/4 CALIBRATION] Running camera calibration on {args.calib_video} ...")

    # Build the argument object expected by `calibration.calibrate()`
    calib_args = argparse.Namespace(
        video=args.calib_video,
        out_npz=str(calib_npz),
        out_json=str(calib_json),
        out_check=str(calib_check),
        cols=args.cols,
        rows=args.rows,
        square_size=args.square_size,
        target_samples=args.target_samples,
        min_views=args.min_views,
        max_views=args.max_views,
        zero_tangent=args.zero_tangent,
        show_debug=args.show_debug,
    )
    calibrate(calib_args)


def save_stage_checks(video_path, poses_path, K, dist, markers, carving_params, args, checks_dir):
    """Save visual verification PNGs for every pipeline step on one reference frame.

    Produces inside `<video_folder>/checks/` (analogous to `calibration_check.png`):
      - `01_marker_mask_*.png`        : adaptive/Otsu binary threshold mask.
      - `01_marker_detection_*.png`   : detected markers, corners A-E-D-C-B, IDs, and rejects.
      - `01_marker_strips_*.png`      : rectified 5-bit binary strip mosaic.
      - `02_pose_axes_*.png`          : undistorted frame with projected 3D marker axes.
      - `03_silhouette_01_rects_*.png`: background sampling rect and object ROI.
      - `03_silhouette_02_score_*.png`: foreground score heatmap.
      - `03_silhouette_03_mask_*.png` : cleaned silhouette mask overlay.
      - `03_silhouette_04_hist_*.png` : log-scale background vs. ROI score histogram.
      - `04_carving_grid_box_*.png`   : 3D voxel bounding box projected onto the frame.
      - `04_carving_check_*.png`      : silhouette coverage vs. projected voxel grid.
    """
    os.makedirs(checks_dir, exist_ok=True)
    stem = Path(video_path).stem

    with np.load(poses_path, allow_pickle=True) as data:
        poses = {k: data[k] for k in data.files}

    check_frame = choose_check_frame(poses, args.check_frame)
    frame, tot_frames = read_frame_and_count(video_path, check_frame)
    undistorted, gray = pose.undistort_gray(frame, K, dist)
    saved = []

    # 1. Marker detection & binary decoding verification
    det = marker_mod.detect_markers_frame(
        gray,
        markers,
        use_adaptive=args.adaptive,
        block_size=args.block_size,
        C=args.C,
        min_area=args.min_area,
        max_area=args.max_area,
        eps_factor=args.eps_factor,
        win_size=(args.win_size, args.win_size),
        min_contrast=args.min_contrast,
        max_mark_err=args.max_mark_err,
    )
    p_mask = os.path.join(checks_dir, f"01_marker_mask_{stem}_f{check_frame}.png")
    p_det = os.path.join(checks_dir, f"01_marker_detection_{stem}_f{check_frame}.png")
    cv2.imwrite(p_mask, det["mask"])
    cv2.imwrite(p_det, marker_mod.draw_debug_frame(undistorted, det, check_frame, tot_frames))
    saved.extend([p_mask, p_det])

    if det["strip_mosaic"] is not None:
        p_strips = os.path.join(checks_dir, f"01_marker_strips_{stem}_f{check_frame}.png")
        cv2.imwrite(p_strips, det["strip_mosaic"])
        saved.append(p_strips)

    # 2. Camera pose verification (projected 3D coordinate axes)
    R, t, is_valid, err_rms = space_carving.get_frame_pose(poses, check_frame, method=args.method)
    P = None
    if is_valid and np.all(np.isfinite(R)) and np.all(np.isfinite(t)):
        P = pose.projection_matrix(K, R, t)
        axes_vis = undistorted.copy()
        pose.draw_axes(axes_vis, P)
        hud = f"{stem} f{check_frame} ({args.method.upper()}) | RMS={err_rms:.2f} px"
        cv2.putText(axes_vis, hud, (16, 36), cv2.FONT_HERSHEY_SIMPLEX, 0.85, (0, 0, 0), 4, cv2.LINE_AA)
        cv2.putText(axes_vis, hud, (16, 36), cv2.FONT_HERSHEY_SIMPLEX, 0.85, (255, 255, 255), 2, cv2.LINE_AA)
        p_axes = os.path.join(checks_dir, f"02_pose_axes_{stem}_{args.method}_f{check_frame}.png")
        cv2.imwrite(p_axes, axes_vis)
        saved.append(p_axes)

    # 3. Silhouette segmentation verification
    sil_params = silhouette.params_for(video_path)
    sil_res = silhouette.compute_silhouette(undistorted, sil_params)
    mask = sil_res["mask"]
    x1, y1, x2, y2 = sil_params["roi"]
    bx1, by1, bx2, by2 = sil_params["bg_rect"]
    area = int((mask > 0).sum())

    p_rects = os.path.join(checks_dir, f"03_silhouette_01_rects_{stem}_f{check_frame}.png")
    p_score = os.path.join(checks_dir, f"03_silhouette_02_score_{stem}_f{check_frame}.png")
    p_sil_mask = os.path.join(checks_dir, f"03_silhouette_03_mask_{stem}_f{check_frame}.png")
    p_hist = os.path.join(checks_dir, f"03_silhouette_04_hist_{stem}_f{check_frame}.png")

    cv2.imwrite(
        p_rects,
        silhouette.draw_bg_rect(
            undistorted, sil_params, f"{stem} f{check_frame}: green = background, light blue = ROI"
        ),
    )
    score_full = np.zeros(mask.shape, np.float32)
    score_full[y1:y2, x1:x2] = sil_res["score"]
    cv2.imwrite(p_score, silhouette.colorize_score(score_full))
    cv2.imwrite(p_sil_mask, silhouette.make_mask_overlay(undistorted, mask, f"{stem} f{check_frame} | area={area}"))
    score_bg = silhouette.foreground_score(undistorted, sil_res["model"], (bx1, by1, bx2, by2))[0]
    silhouette.save_score_histogram(sil_res["score"], score_bg, p_hist)
    saved.extend([p_rects, p_score, p_sil_mask, p_hist])

    # 4. Space carving bounding-box & projection verification
    if P is not None:
        voxels, _ = space_carving.make_voxel_grid(
            carving_params["x_range"],
            carving_params["y_range"],
            carving_params["z_range"],
            carving_params["step"],
        )
        keep, u, v, in_img, st = space_carving.test_voxels_on_mask(
            voxels, P, mask, outside_policy=carving_params["outside_policy"]
        )
        p_box = os.path.join(checks_dir, f"04_carving_grid_box_{stem}_{args.method}_f{check_frame}.png")
        p_chk = os.path.join(checks_dir, f"04_carving_check_{stem}_{args.method}_f{check_frame}.png")

        cv2.imwrite(
            p_box,
            space_carving.draw_grid_box(
                undistorted,
                P,
                carving_params["x_range"],
                carving_params["y_range"],
                carving_params["z_range"],
            ),
        )
        label = (
            f"{stem} f{check_frame} ({args.method.upper()}, {carving_params['outside_policy']}) | "
            f"Zmin={carving_params['z_range'][0]:.0f} | kept={st['n_kept']:,}"
        )
        cv2.imwrite(
            p_chk,
            space_carving.draw_carve_overlay(undistorted, mask, u, v, keep & in_img, P, carving_params, label),
        )
        saved.extend([p_box, p_chk])

    print(f"  Saved {len(saved)} stage check images in {checks_dir} (reference frame {check_frame}).")
    return check_frame, saved


def save_video_summary_json(summary_path, video_path, poses_path, carving_npz, method, export_stats, check_frame, check_files, elapsed_s):
    """Write a structured JSON report per video (analogous to `calibration.json`)."""
    with np.load(poses_path, allow_pickle=True) as p:
        frames = p["frame"]
        valid = p["valid"].astype(bool)
        reason = p["reason"].astype(str)
        n_total = int(len(frames))
        n_valid = int(valid.sum())

        rejection_counts = {
            r: int((reason == r).sum())
            for r in ["few_marks", "no_pose", "rms", "trajectory", "step"]
        }

        pose_summary = {
            "poses_file": poses_path,
            "frames_total": n_total,
            "frames_valid": n_valid,
            "rejected_counts": rejection_counts,
            "markers_per_frame": {
                "mean": round(float(p["n_marks"].mean()), 2),
                "min": int(p["n_marks"].min()),
                "max": int(p["n_marks"].max()),
            },
        }
        if n_valid > 0:
            rp = p["rms_pnp"][valid]
            rh = p["rms_h"][valid]
            rd = p["rot_diff"][valid]
            C = p["C"][valid]
            radius = np.hypot(C[:, 0], C[:, 1])
            theta = np.degrees(np.unwrap(np.arctan2(C[:, 1], C[:, 0])))
            fr = frames[valid].astype(float)
            rot_rate = float(np.polyfit(fr, theta, 1)[0]) if len(fr) >= 2 else 0.0
            turns = abs(rot_rate) * float(fr[-1] - fr[0]) / 360.0 if len(fr) >= 2 else 0.0

            pose_summary.update(
                {
                    "rms_pnp_px": {
                        "mean": round(float(rp.mean()), 4),
                        "median": round(float(np.median(rp)), 4),
                        "p95": round(float(np.percentile(rp, 95)), 4),
                        "max": round(float(rp.max()), 4),
                    },
                    "rms_homography_px": {
                        "mean": round(float(rh.mean()), 4),
                        "median": round(float(np.median(rh)), 4),
                        "p95": round(float(np.percentile(rh, 95)), 4),
                        "max": round(float(rh.max()), 4),
                    },
                    "rotation_diff_deg": {
                        "median": round(float(np.median(rd)), 4),
                        "p95": round(float(np.percentile(rd, 95)), 4),
                        "max": round(float(rd.max()), 4),
                    },
                    "camera_trajectory_mm": {
                        "radius_min": round(float(radius.min()), 2),
                        "radius_max": round(float(radius.max()), 2),
                        "z_min": round(float(C[:, 2].min()), 2),
                        "z_max": round(float(C[:, 2].max()), 2),
                        "deg_per_frame": round(rot_rate, 4),
                        "total_turns": round(turns, 3),
                    },
                }
            )

    with np.load(carving_npz) as c:
        occupied = c["occupied"].astype(bool)
        grid_shape = [int(x) for x in occupied.shape]
        step = float(np.asarray(c["step"]).item())
        lo = np.array([c["x_range"][0], c["y_range"][0], c["z_range"][0]], dtype=np.float32)
        n_initial = int(np.prod(grid_shape))
        n_final = int(occupied.sum())
        vol_cm3 = n_final * (step ** 3) / 1000.0

        carving_summary = {
            "carving_file": carving_npz,
            "method": method,
            "grid_shape": grid_shape,
            "step_mm": step,
            "x_range_mm": [float(c["x_range"][0]), float(c["x_range"][1])],
            "y_range_mm": [float(c["y_range"][0]), float(c["y_range"][1])],
            "z_range_mm": [float(c["z_range"][0]), float(c["z_range"][1])],
            "voxels_initial": n_initial,
            "voxels_final": n_final,
            "survival_pct": round(100.0 * n_final / max(n_initial, 1), 3),
            "volume_cm3": round(vol_cm3, 2),
        }
        if n_final > 0:
            vox = c["voxels"] if "voxels" in c.files else export_ply.voxel_centers(
                np.stack(np.nonzero(occupied), axis=1), lo, step
            )
            mins = vox.min(axis=0)
            maxs = vox.max(axis=0)
            carving_summary["bounding_box_mm"] = {
                "x": [round(float(mins[0]), 2), round(float(maxs[0]), 2)],
                "y": [round(float(mins[1]), 2), round(float(maxs[1]), 2)],
                "z": [round(float(mins[2]), 2), round(float(maxs[2]), 2)],
            }

    report = {
        "video": str(video_path),
        "elapsed_seconds": round(float(elapsed_s), 2),
        "pose_estimation": pose_summary,
        "space_carving": carving_summary,
        "export": export_stats,
        "verification_checks": {
            "reference_frame": check_frame,
            "files": check_files,
        },
    }

    with open(summary_path, "w", encoding="utf-8") as f:
        json.dump(report, f, indent=2)
    print(f"  Saved JSON summary:       {summary_path}")


def run_export_step(carving_npz, video_path, poses_path, calib_path, method, args):
    """Step 4: Convert the carved voxel grid (.npz) into colored PLY files and a preview PNG.

    Steps performed via `export_ply`:
      1. Load the 3D boolean occupancy grid (`occupied`), grid origin (`lo`), and voxel size (`step`).
      2. Identify 6-connected surface voxels (`surface_mask`) and build the exposed-face quad mesh
         (`build_cube_mesh`), where each exposed voxel face has 4 unshared vertices and an outward normal.
      3. Build a 3D lookup table (`surf_id`) mapping grid indices `(ix, iy, iz)` directly to their
         compact index in `surf_xyz`, avoiding slow Python loops.
      4. Sample real colors from evenly spaced valid video frames (`sample_colors`) using a z-buffer
         for visibility, a front-facing normal test, background rejection, and median aggregation.
      5. Write:
         - `<base>_voxels.ply` : all occupied voxels as points (colored surface, gray interior).
         - `<base>_cubes.ply`  : solid quad mesh of exposed voxel faces (for MeshLab visualization).
         - `<base>_surface.ply`: optional surface-only point cloud (`--surface-points`).
         - `<base>_preview.png`: optional 4-view orthographic render (`--no-preview` to skip).
    """
    out_dir = os.path.dirname(carving_npz) or "."
    base = os.path.join(out_dir, os.path.splitext(os.path.basename(carving_npz))[0])

    # 1. Load voxel occupancy volume from the carving step
    occupied, lo, step = export_ply.load_carving(carving_npz)
    n_solid = int(occupied.sum())
    if n_solid == 0:
        print(f"  WARNING: No occupied voxels found in {carving_npz}; skipping PLY export.")
        return [], {"occupied_voxels": 0}

    # 2. Extract surface voxel centers and the quad mesh of all exposed cube faces
    surf = export_ply.surface_mask(occupied)
    sidx = np.stack(np.nonzero(surf), axis=1)
    surf_xyz = export_ply.voxel_centers(sidx, lo, step)
    verts, faces, f_vox, f_nrm = export_ply.build_cube_mesh(occupied, lo, step)

    # 3. Map each exposed face to its parent surface voxel index in `surf_xyz`
    surf_id = np.full(occupied.shape, -1, np.int32)
    surf_id[surf] = np.arange(len(sidx), dtype=np.int32)
    face_vox_surf = surf_id[f_vox[:, 0], f_vox[:, 1], f_vox[:, 2]]

    print(f"  Input carving file:   {carving_npz}")
    print(
        f"  Occupied voxels:      {n_solid:,} | Surface voxels: {len(sidx):,} "
        f"({100.0 * len(sidx) / n_solid:.1f}%)"
    )
    print(f"  Exposed quad faces:   {len(faces):,} | Mesh vertices: {len(verts):,}")

    # 4. Compute per-voxel and per-face colors (either uniform gray or sampled from the video)
    color_info = {"mode": "gray"}
    if args.no_color:
        vox_col = np.tile(export_ply.GRAY, (len(sidx), 1))
        face_col = np.tile(export_ply.GRAY, (len(faces), 1))
        print("  Color mode:           uniform gray (--no-color)")
    else:
        vox_col, face_col, st = export_ply.sample_colors(
            video_path, poses_path, calib_path, method, surf_xyz, face_vox_surf, f_nrm, step, color_step=args.color_step
        )
        n, c_fg, c_any, c_vox, c_gray = st["faces"]
        print(
            f"  Color sampled from {st['frames']} frames ({video_path}, {method.upper()}): "
            f"{100.0 * c_fg / n:.1f}% foreground-valid, {100.0 * c_any / n:.1f}% visible-any, "
            f"{100.0 * c_vox / n:.1f}% voxel-fallback, {100.0 * c_gray / n:.1f}% gray"
        )
        color_info = {
            "mode": "video_rgb_median",
            "color_step": int(args.color_step),
            "frames_sampled": int(st["frames"]),
            "faces_foreground_valid_pct": round(100.0 * c_fg / n, 2),
            "faces_visible_any_pct": round(100.0 * c_any / n, 2),
            "faces_voxel_fallback_pct": round(100.0 * c_vox / n, 2),
            "faces_gray_pct": round(100.0 * c_gray / n, 2),
        }

    written_files = []

    # 5a. Export full-volume voxel point cloud (colored on the outer shell, gray inside)
    all_idx = np.stack(np.nonzero(occupied), axis=1)
    all_xyz = export_ply.voxel_centers(all_idx, lo, step)
    all_col = np.tile(export_ply.GRAY, (len(all_idx), 1))
    surf_lookup = surf_id[all_idx[:, 0], all_idx[:, 1], all_idx[:, 2]]
    on_surf = surf_lookup >= 0
    all_col[on_surf] = vox_col[surf_lookup[on_surf]]

    p_vox = base + "_voxels.ply"
    export_ply.write_ply_points(p_vox, all_xyz, all_col)
    print(f"  Saved full voxel cloud:   {p_vox} ({len(all_xyz):,} points)")
    written_files.append(p_vox)

    # 5b. Export solid colored cube-surface mesh (quadrilateral faces)
    p_cub = base + "_cubes.ply"
    export_ply.write_ply_mesh(p_cub, verts, faces, face_col)
    print(f"  Saved solid cube mesh:    {p_cub} ({len(faces):,} quad faces)")
    written_files.append(p_cub)

    # 5c. Optionally export only the outer shell points
    if args.surface_points:
        p_surf = base + "_surface.ply"
        export_ply.write_ply_points(p_surf, surf_xyz, vox_col)
        print(f"  Saved surface cloud:      {p_surf} ({len(surf_xyz):,} points)")
        written_files.append(p_surf)

    # 5d. Render a quick 2x2 orthographic preview image using OpenCV
    if not args.no_preview:
        views = [("front", 0, 0), ("side", 90, 0), ("back", 180, 0), ("oblique", 30, 25)]
        prev = export_ply.render_preview(verts, faces, face_col, f_nrm, views)
        p_png = base + "_preview.png"
        cv2.imwrite(p_png, prev)
        print(f"  Saved 4-view preview PNG: {p_png}")
        written_files.append(p_png)

    export_stats = {
        "occupied_voxels": n_solid,
        "surface_voxels": int(len(sidx)),
        "exposed_quad_faces": int(len(faces)),
        "mesh_vertices": int(len(verts)),
        "color": color_info,
        "files": written_files,
    }
    return written_files, export_stats


def run_video_pipeline(video_path, args, K, dist, markers):
    """Run Steps 2, 3, and 4 on a single video and store all its outputs in its own folder."""
    stem = Path(video_path).stem
    video_out_dir = get_video_output_dir(args.results_dir, video_path)
    os.makedirs(video_out_dir, exist_ok=True)

    t0 = time.time()
    print("\n" + "=" * 72)
    print(f"PROCESSING VIDEO: {video_path}  ->  output folder: {video_out_dir}")
    print("=" * 72)

    # Optional interactive inspection of marker detection & binary decoding (`marker.py`).
    # Not needed during normal runs because `pose.py` runs `detect_markers_frame()` internally.
    if args.debug_marker or args.debug_3d:
        print(f"\n[DEBUG MARKER] Launching interactive marker viewer on {video_path} ...")
        marker_args = argparse.Namespace(video=video_path, calib=args.calib_out, max_frames=args.max_frames,
                                         step=args.step_debug, no_debug=args.no_debug, debug_3d=args.debug_3d,
                                         adaptive=args.adaptive, block_size=args.block_size, C=args.C,
                                         min_area=args.min_area, max_area=args.max_area, eps_factor=args.eps_factor,
                                         win_size=args.win_size, min_contrast=args.min_contrast,
                                         max_mark_err=args.max_mark_err)
        marker_mod.marker(marker_args)
        if args.debug_3d:
            return []

    # Step 2: Camera Pose Estimation (`pose.py`)
    # Detects markers on every undistorted frame, estimates poses via PnP (IPPE)
    # and planar homography factorization, validates trajectory consistency, and
    # saves `poses_<stem>.npz` inside this video's output folder.
    poses_path = os.path.join(video_out_dir, f"poses_{stem}.npz")
    if args.skip_existing and Path(poses_path).exists():
        print(f"\n[2/4 POSE ESTIMATION] Reusing existing poses file: {poses_path}")
    else:
        print(f"\n[2/4 POSE ESTIMATION] Estimating camera poses for {video_path} ...")
        pose_args = argparse.Namespace(video=video_path, max_frames=args.max_frames, show=args.show_debug,
                                       min_marks=pose.MIN_MARKS, max_rms=pose.MAX_RMS, traj_tol=pose.TRAJ_TOL,
                                       step_tol=pose.STEP_TOL, out=poses_path)
        pose.run_all(pose_args, K, dist, markers)

    # Optional standalone silhouette diagnostics / debug overlay video (`silhouette.py`).
    # During normal runs, silhouettes are computed on the fly inside `space_carving.py`.
    if args.silhouette_stats or args.save_silhouette_video:
        print(f"\n[SILHOUETTE DIAGNOSTICS] Analyzing silhouettes for {video_path} ...")
        sil_params = silhouette.params_for(video_path)
        out_vid = (
            os.path.join(video_out_dir, f"{stem}_silhouette.mp4")
            if args.save_silhouette_video
            else None
        )
        stats, elapsed = silhouette.process_video(
            video_path, K, dist, sil_params, max_frames=args.max_frames, save_video=out_vid
        )
        silhouette.summarize(stats, elapsed, stem)

    # Step 3: Volumetric Space Carving (`space_carving.py`)
    # Loads per-video grid parameters (applying any CLI overrides), projects the
    # active voxels into each valid frame's silhouette mask, carves inconsistent
    # voxels, and saves `carving_<stem>_<method>.npz` inside this video's folder.
    c_params = space_carving.params_for(video_path)
    if args.step is not None:
        c_params["step"] = args.step
    if args.z_min is not None:
        c_params["z_range"] = (args.z_min, c_params["z_range"][1])
    if args.outside is not None:
        c_params["outside_policy"] = args.outside

    carving_npz = os.path.join(video_out_dir, f"carving_{stem}_{args.method}.npz")
    if args.skip_existing and Path(carving_npz).exists():
        print(f"\n[3/4 SPACE CARVING] Reusing existing carving file: {carving_npz}")
    else:
        print(
            f"\n[3/4 SPACE CARVING] Carving voxel grid ({args.method.upper()}) "
            f"for {video_path} ..."
        )
        res = space_carving.carve_video(
            video_path, poses_path, args.calib_out, c_params, method=args.method, frame_step=args.frame_step
        )
        carving_npz = space_carving.summarize_and_save_carving(res, video_out_dir)

    # Step 4: Colored PLY Export, Visual Stage Checks & JSON Summary
    # Generates `_voxels.ply`, `_cubes.ply`, optional `_surface.ply`, `_preview.png`,
    # `checks/*.png`, and `summary_<stem>.json` inside this video's folder.
    print(f"\n[4/4 EXPORT PLY & CHECKS] Exporting colored 3D models and checks for {stem} ...")
    written_files, export_stats = run_export_step(
        carving_npz, video_path, poses_path, args.calib_out, args.method, args
    )

    check_frame = None
    check_files = []
    if not args.no_checks:
        checks_dir = os.path.join(video_out_dir, "checks")
        check_frame, check_files = save_stage_checks(
            video_path, poses_path, K, dist, markers, c_params, args, checks_dir
        )

    elapsed_s = time.time() - t0
    summary_path = os.path.join(video_out_dir, f"summary_{stem}.json")
    save_video_summary_json(summary_path, video_path, poses_path, carving_npz, args.method, export_stats, check_frame, check_files, elapsed_s)
    written_files.append(summary_path)

    print(f"\nFinished {stem} in {elapsed_s:.1f} s (outputs saved in {video_out_dir}).")
    return written_files


def parse_args():
    """Define and parse all command-line arguments controlling the full pipeline."""
    parser = argparse.ArgumentParser(
        description=(
            "Full 3D reconstruction pipeline: calibration -> pose estimation -> "
            "space carving -> colored PLY export + per-step visual/JSON checks."
        )
    )

    # Input / output paths
    parser.add_argument("--videos", "--video", nargs="+", default=DEFAULT_VIDEOS, dest="videos", help="One or more object videos to process (default: obj01..obj04).")
    parser.add_argument("--results-dir", default="results", help="Root directory where per-video subfolders (video_1, video_2, ...) are created.")
    parser.add_argument("--skip-existing", action="store_true", help="Reuse existing calibration, poses, and carving .npz files if already present.")
    parser.add_argument("--max-frames", type=int, default=None, help="Limit the number of frames processed during pose/marker/silhouette steps (for quick tests).")
    parser.add_argument("--show-debug", action="store_true", help="Display live OpenCV debug windows during calibration and pose estimation.")

    # Step 1: Calibration options
    parser.add_argument("--calib-video", default=CALIB_VIDEO, help="Chessboard video used for intrinsic camera calibration.")
    parser.add_argument("--calib-out", "--out-npz", default="results/calibration.npz", dest="calib_out", help="Output path for the shared camera calibration (.npz).")
    parser.add_argument("--calib-json", "--out-json", default=None, dest="calib_json", help="Calibration JSON report (default: alongside --calib-out).")
    parser.add_argument("--calib-check", "--out-check", default=None, dest="calib_check", help="Calibration undistort verification PNG (default: alongside --calib-out).")
    parser.add_argument("--cols", type=int, default=9, help="Inner chessboard corners per row (10 squares -> 9).")
    parser.add_argument("--rows", type=int, default=6, help="Inner chessboard corners per column (7 squares -> 6).")
    parser.add_argument("--square-size", type=float, default=1.0, help="Chessboard square side (arbitrary scale for intrinsics).")
    parser.add_argument("--target-samples", type=int, default=45, help="Target calibration samples in the first pass.")
    parser.add_argument("--min-views", type=int, default=20, help="Minimum valid chessboard views required.")
    parser.add_argument("--max-views", type=int, default=60, help="Maximum chessboard views passed to calibrateCamera.")
    parser.add_argument("--zero-tangent", action=argparse.BooleanOptionalAction, default=True, help="Fix p1=p2=0 (CALIB_ZERO_TANGENT_DIST); --no-zero-tangent for full model.")

    # Step 2: Marker detection & debug options
    parser.add_argument("--debug-marker", action="store_true", help="Also run the interactive marker detection debugger from marker.py.")
    parser.add_argument("--debug-3d", action="store_true", help="Show top-down 3D layout of the 24 markers and exit.")
    parser.add_argument("--step-debug", action="store_true", help="Manual frame-by-frame stepping inside marker debug viewer.")
    parser.add_argument("--no-debug", action="store_true", help="Disable OpenCV windows when running --debug-marker.")
    parser.add_argument("--adaptive", action=argparse.BooleanOptionalAction, default=True, help="Use adaptiveThreshold (default); --no-adaptive for global Otsu.")
    parser.add_argument("--block-size", type=int, default=31, help="blockSize for adaptiveThreshold (odd).")
    parser.add_argument("--C", type=int, default=7, help="Constant C for adaptiveThreshold.")
    parser.add_argument("--min-area", type=float, default=200.0, help="Minimum marker contour area [px^2].")
    parser.add_argument("--max-area", type=float, default=20000.0, help="Maximum marker contour area [px^2].")
    parser.add_argument("--eps-factor", type=float, default=0.025, help="approxPolyDP epsilon factor (< 0.05).")
    parser.add_argument("--win-size", type=int, default=5, help="Half window size for cornerSubPix.")
    parser.add_argument("--min-contrast", type=float, default=60.0, help="Minimum white-dot vs. background contrast.")
    parser.add_argument("--max-mark-err", type=float, default=8.0, help="Max RMS error [px] of a marker vs. common homography (0 = disabled).")

    # Step 3: Pose, Silhouette & Space Carving options
    parser.add_argument("--method", default="pnp", choices=["pnp", "h"], help="Camera pose method used for carving and color sampling ('pnp' or 'h').")
    parser.add_argument("--frame-step", type=int, default=1, help="Space carving frame subsampling: use 1 frame every N (default: 1 = all valid frames).")
    parser.add_argument("--step", type=float, default=None, help="Override voxel grid resolution [mm] (default from space_carving.py).")
    parser.add_argument("--z-min", type=float, default=None, help="Override lower Z bound of the voxel grid [mm] (to crop out the support cup).")
    parser.add_argument("--outside", default=None, choices=["carve", "keep"], help="Policy for voxels projecting outside the image frame ('carve' or 'keep').")
    parser.add_argument("--silhouette-stats", action="store_true", help="Compute and print full-video silhouette statistics before carving.")
    parser.add_argument("--save-silhouette-video", action="store_true", help="Save an MP4 video showing the silhouette mask overlaid on each frame.")

    # Step 4: Color sampling, PLY export & check options
    parser.add_argument("--color-step", type=int, default=10, help="Color sampling frame subsampling: sample 1 valid frame every N (default: 10).")
    parser.add_argument("--no-color", action="store_true", help="Export uniform gray models without sampling RGB colors from the video.")
    parser.add_argument("--surface-points", action="store_true", help="Also export a point cloud containing only the outer surface voxels (_surface.ply).")
    parser.add_argument("--no-preview", action="store_true", help="Skip generating the 4-view orthographic preview PNG.")
    parser.add_argument("--check-frame", type=int, default=200, help="Reference frame used to save per-step verification PNGs in checks/.")
    parser.add_argument("--no-checks", action="store_true", help="Skip saving per-step verification PNGs in checks/.")
    return parser.parse_args()


def main():
    """Entry point: calibrate once, load shared geometry, then process every requested video."""
    args = parse_args()
    t_start = time.time()

    # Step 1: Run (or reuse) camera calibration once for all videos
    run_calibration_step(args)

    # Load shared calibration matrices (K, dist) and the 3D coordinates of the 24 radial markers
    K, dist = pose.load_calibration(args.calib_out)
    markers = marker_mod.create_marker_3d()

    # Steps 2-4: Process each video sequentially into its own subfolder
    all_outputs = []
    for video_path in args.videos:
        if not Path(video_path).exists():
            print(f"\n[SKIP] Video file not found: {video_path}")
            continue
        all_outputs.extend(run_video_pipeline(video_path, args, K, dist, markers))

    # Final summary of all generated deliverables
    print("\n" + "=" * 72)
    print(f"PIPELINE COMPLETED in {time.time() - t_start:.1f} s")
    print("Generated PLY, preview & summary files:")
    for output_path in all_outputs:
        print(f"  - {output_path}")
    print("=" * 72)


if __name__ == "__main__":
    main()