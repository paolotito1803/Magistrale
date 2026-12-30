"""
main.py -- End-to-end 3D reconstruction pipeline (Visual Hull via Space Carving).

This script orchestrates all project modules in a single automated workflow for
one or more turntable videos:

    1. Camera Calibration  (`calibration.py`)
       Estimates the intrinsic camera matrix K and lens distortion coefficients
       once from the chessboard video (`data/calibration.mp4`).

    2. Fiducial Detection & Camera Pose Estimation  (`marker.py`, `pose.py`)
       Detects the 24 planar radial markers on every undistorted frame, computes
       the camera pose using both PnP (IPPE) and planar homography factorization,
       and filters out outlier frames via reprojection error and trajectory checks.

    3. Silhouette Extraction & Space Carving  (`silhouette.py`, `space_carving.py`)
       Builds a regular 3D voxel grid above the turntable, segments the object
       from the blue background cloth on the fly for each valid frame, and carves
       away every voxel that projects outside the silhouette.

    4. Colored PLY Mesh Export & Preview  (`export_ply.py`)
       Extracts the exposed surface of the carved volume as a solid quad mesh and
       a full-volume point cloud, samples real RGB colors from the video frames
       using visibility (z-buffer) + median filtering, and renders a 4-view PNG.

Output folder layout (created automatically):
    results/
      calibration.npz / .json / _check.png   <- shared across all videos
      video_1/                               <- all outputs for data/obj01.mp4
        poses_obj01.npz
        carving_obj01_pnp.npz
        carving_obj01_pnp_voxels.ply
        carving_obj01_pnp_cubes.ply
        carving_obj01_pnp_preview.png
      video_2/                               <- all outputs for data/obj02.mp4
      ...
"""

import argparse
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


def run_calibration_step(args):
    """Step 1: Calibrate the camera once from the chessboard video.

    Produces:
      - `<calib_out>` (.npz): intrinsic matrix K, distortion vector `dist`, and stats.
      - `<calib_out>.json`  : human-readable calibration summary.
      - `calibration_check.png`: side-by-side original vs. undistorted verification image.
    """
    calib_npz = Path(args.calib_out)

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
        out_npz=args.calib_out,
        out_json=str(calib_npz.with_suffix(".json")),
        out_check=str(calib_npz.parent / "calibration_check.png"),
        cols=9,               # inner chessboard corners per row (10 squares -> 9)
        rows=6,               # inner chessboard corners per column (7 squares -> 6)
        square_size=1.0,      # arbitrary scale (intrinsics K and dist are scale-invariant)
        target_samples=45,    # target views collected during the first pass
        min_views=20,         # minimum valid chessboard frames required
        max_views=60,         # cap on views passed to cv2.calibrateCamera
        zero_tangent=True,    # fix tangential distortion p1 = p2 = 0 for higher stability
        show_debug=args.show_debug,
    )
    calibrate(calib_args)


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

    # 1. Load voxel occupancy volume from the carving Step
    occupied, lo, step = export_ply.load_carving(carving_npz)
    n_solid = int(occupied.sum())
    if n_solid == 0:
        print(f"  WARNING: No occupied voxels found in {carving_npz}; skipping PLY export.")
        return []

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
    if args.no_color:
        vox_col = np.tile(export_ply.GRAY, (len(sidx), 1))
        face_col = np.tile(export_ply.GRAY, (len(faces), 1))
        print("  Color mode:           uniform gray (--no-color)")
    else:
        vox_col, face_col, st = export_ply.sample_colors(video_path, poses_path, calib_path, method, surf_xyz, face_vox_surf, f_nrm, step, color_step=args.color_step)
        n, c_fg, c_any, c_vox, c_gray = st["faces"]
        print(
            f"  Color sampled from {st['frames']} frames ({video_path}, {method.upper()}): "
            f"{100.0 * c_fg / n:.1f}% foreground-valid, {100.0 * c_any / n:.1f}% visible-any, "
            f"{100.0 * c_vox / n:.1f}% voxel-fallback, {100.0 * c_gray / n:.1f}% gray"
        )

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

    return written_files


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
    if args.debug_marker:
        print(f"\n[DEBUG MARKER] Launching interactive marker viewer on {video_path} ...")
        marker_args = argparse.Namespace(video=video_path, calib=args.calib_out, max_frames=args.max_frames, step=False, no_debug=False, debug_3d=False, adaptive=True, block_size=31, C=7, min_area=200.0, max_area=20000.0, eps_factor=0.025, win_size=5, min_contrast=60.0, max_mark_err=8.0)
        marker_mod.marker(marker_args)

    # Step 2: Camera Pose Estimation (`pose.py`)
    # Detects markers on every undistorted frame, estimates poses via PnP (IPPE)
    # and planar homography factorization, validates trajectory consistency, and
    # saves `poses_<stem>.npz` inside this video's output folder.
    poses_path = os.path.join(video_out_dir, f"poses_{stem}.npz")
    if args.skip_existing and Path(poses_path).exists():
        print(f"\n[2/4 POSE ESTIMATION] Reusing existing poses file: {poses_path}")
    else:
        print(f"\n[2/4 POSE ESTIMATION] Estimating camera poses for {video_path} ...")
        pose_args = argparse.Namespace(video=video_path, max_frames=args.max_frames, show=args.show_debug, min_marks=pose.MIN_MARKS, max_rms=pose.MAX_RMS, traj_tol=pose.TRAJ_TOL, step_tol=pose.STEP_TOL, out=poses_path)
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

    carving_npz = os.path.join(video_out_dir, f"carving_{stem}_{args.method}.npz")
    if args.skip_existing and Path(carving_npz).exists():
        print(f"\n[3/4 SPACE CARVING] Reusing existing carving file: {carving_npz}")
    else:
        print(
            f"\n[3/4 SPACE CARVING] Carving voxel grid ({args.method.upper()}) "
            f"for {video_path} ..."
        )
        c_params = space_carving.params_for(video_path)
        if args.step is not None:
            c_params["step"] = args.step
        if args.z_min is not None:
            c_params["z_range"] = (args.z_min, c_params["z_range"][1])
        if args.outside is not None:
            c_params["outside_policy"] = args.outside

        res = space_carving.carve_video(video_path, poses_path, args.calib_out, c_params, method=args.method, frame_step=args.frame_step)
        carving_npz = space_carving.summarize_and_save_carving(res, video_out_dir)


    # Step 4: Colored PLY Export & 4-View Preview (`export_ply.py`)
    # Generates `_voxels.ply`, `_cubes.ply`, optional `_surface.ply`, and
    # `_preview.png` inside this video's folder.
    print(f"\n[4/4 EXPORT PLY] Exporting colored 3D models for {stem} ...")
    written_files = run_export_step(
        carving_npz, video_path, poses_path, args.calib_out, args.method, args
    )

    print(f"\nFinished {stem} in {time.time() - t0:.1f} s (outputs saved in {video_out_dir}).")
    return written_files


def parse_args():
    """Define and parse all command-line arguments controlling the full pipeline."""
    parser = argparse.ArgumentParser(
        description=(
            "Full 3D reconstruction pipeline: calibration -> pose estimation -> "
            "space carving -> colored PLY export (saved in per-video folders)."
        )
    )

    # Input / output paths
    parser.add_argument("--videos", "--video", nargs="+", default=DEFAULT_VIDEOS, dest="videos", help="One or more object videos to process (default: obj01..obj04).")
    parser.add_argument("--calib-video", default=CALIB_VIDEO, help="Chessboard video used for intrinsic camera calibration.")
    parser.add_argument("--calib-out", default="results/calibration.npz", help="Output path for the shared camera calibration (.npz).")
    parser.add_argument("--results-dir", default="results", help="Root directory where per-video subfolders (video_1, video_2, ...) are created.")
    parser.add_argument("--skip-existing", action="store_true", help="Reuse existing calibration, poses, and carving .npz files if already present.")

    # Pose & Space Carving options
    parser.add_argument("--method", default="pnp", choices=["pnp", "h"], help="Camera pose method used for carving and color sampling ('pnp' or 'h').")
    parser.add_argument("--frame-step", type=int, default=1, help="Space carving frame subsampling: use 1 frame every N (default: 1 = all valid frames).")
    parser.add_argument("--step", type=float, default=None, help="Override voxel grid resolution [mm] (default from space_carving.py).")
    parser.add_argument("--z-min", type=float, default=None, help="Override lower Z bound of the voxel grid [mm] (to crop out the support cup).")
    parser.add_argument("--outside", default=None, choices=["carve", "keep"], help="Policy for voxels projecting outside the image frame ('carve' or 'keep').")

    # Color sampling & PLY export options
    parser.add_argument("--color-step", type=int, default=10, help="Color sampling frame subsampling: sample 1 valid frame every N (default: 10).")
    parser.add_argument("--no-color", action="store_true", help="Export uniform gray models without sampling RGB colors from the video.")
    parser.add_argument("--surface-points", action="store_true", help="Also export a point cloud containing only the outer surface voxels (_surface.ply).")
    parser.add_argument("--no-preview", action="store_true", help="Skip generating the 4-view orthographic preview PNG.")
    parser.add_argument("--max-frames", type=int, default=None, help="Limit the number of frames processed during pose/silhouette Steps (for quick tests).")
    parser.add_argument("--show-debug", action="store_true", help="Display live OpenCV debug windows during calibration and pose estimation.")
    parser.add_argument("--debug-marker", action="store_true", help="Also run the interactive marker detection debugger from marker.py.")
    parser.add_argument("--silhouette-stats", action="store_true", help="Compute and print full-video silhouette statistics before carving.")
    parser.add_argument("--save-silhouette-video", action="store_true", help="Save an MP4 video showing the silhouette mask overlaid on each frame.")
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
    print("Generated PLY & preview files:")
    for output_path in all_outputs:
        print(f"  - {output_path}")
    print("=" * 72)


if __name__ == "__main__":
    main()