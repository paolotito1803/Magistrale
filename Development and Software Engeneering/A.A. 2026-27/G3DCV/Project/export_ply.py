"""
export_ply.py -- exports the carving result (.npz) to PLY files that can be opened with MeshLab.

It produces three files (the base name is that of the .npz file):
  <base>_voxels.ply : ALL occupied voxels, as points at the centers of the voxels (colored on the surface,
                      gray inside). This is the “list of voxels in the internal volume” requested in the text.
  <base>_cubes.ply  : the surface as solid cubes: each exposed square face of a voxel is a
                      colored quadrilateral. In MeshLab, it appears as a solid “brick-like” surface.
  <base>_surface.ply: (only with --surface-points) the centers of surface voxels only.
  <base>_preview.png: (by default) a preview with 4 viewpoints, rendered with OpenCV.

The COLOR of each face is derived from the video frames: the voxel is projected using the frame’s pose,
the sample is retained only if the voxel is VISIBLE (z-buffer test: no closer voxel on the same
pixel), if the face is facing the camera, and if the pixel is not a background pixel; then the median of the samples is taken
(the median filters out incorrect samples from frames where the voxel is at the edge of the silhouette).

Usage:
    python export_ply.py --in results/carving/carving_obj01_pnp.npz
    python export_ply.py --in results/carving/carving_obj03_pnp.npz --color-step 5
    python export_ply.py --in results/carving/carving_obj01_pnp.npz --no-color      # without reading the video
"""
import argparse
import os
import re

import cv2
import numpy as np

from pose import load_calibration
from silhouette import compute_silhouette, params_for as silhouette_params_for

GRAY = np.array([128, 128, 128], np.float32)      # Color of internal voxels and unsampled faces (BGR)

# Interpreting the Carving Results
def infer_paths(npz_path):
    """By default, it extracts (video, poses, method) from ‘carving_obj01_pnp.npz’."""
    m = re.search(r"(obj\d+)_(pnp|h)", os.path.basename(npz_path))
    if not m:
        return None, None, "pnp"
    stem, method = m.group(1), m.group(2)
    return f"data/{stem}.mp4", f"results/poses_{stem}.npz", method


def load_carving(npz_path):
    with np.load(npz_path) as d:
        occupied = d["occupied"].astype(bool)
        lo = np.array([d["x_range"][0], d["y_range"][0], d["z_range"][0]], np.float32)
        step = float(d["step"])
    return occupied, lo, step


def voxel_centers(idx, lo, step):
    """Indices (K, 3) -> coordinates of the voxel centers [mm], in the marker system."""
    return lo + idx.astype(np.float32) * step

# Geometry: Surface Voxels and Exposed Faces
def surface_mask(occupied):
    """Solid voxels with at least one of their 6 neighbors being empty (6-connection)."""
    pad = np.pad(occupied, 1, mode="constant", constant_values=False)
    internal = (pad[:-2, 1:-1, 1:-1] & pad[2:, 1:-1, 1:-1] &
                pad[1:-1, :-2, 1:-1] & pad[1:-1, 2:, 1:-1] &
                pad[1:-1, 1:-1, :-2] & pad[1:-1, 1:-1, 2:])
    return occupied & ~internal


def build_cube_mesh(occupied, lo, step):
    """Quadrilateral mesh of the exposed faces (solid voxel with a void adjacent to it in that direction).

    For each face: 4 vertices (not shared, so each face can have its own color), ordered
    counterclockwise when viewed from the outside. Returns vertices (4F, 3), faces (F, 4), the voxel index of each face
    (F, 3), and the normal of each face (F, 3).
    """
    pad = np.pad(occupied, 1, mode="constant", constant_values=False)
    nx, ny, nz = occupied.shape
    verts, faces, f_vox, f_nrm = [], [], [], []
    base = 0
    for axis in range(3):
        for sign in (+1, -1):
            d = [0, 0, 0]
            d[axis] = sign
            neighbor = pad[1 + d[0]:nx + 1 + d[0], 1 + d[1]:ny + 1 + d[1], 1 + d[2]:nz + 1 + d[2]]
            ix, iy, iz = np.nonzero(occupied & ~neighbor)
            n = len(ix)
            if n == 0:
                continue
            idx = np.stack([ix, iy, iz], axis=1)
            centers = voxel_centers(idx, lo, step)
            normal = np.zeros(3, np.float32)
            normal[axis] = sign
            a1, a2 = (axis + 1) % 3, (axis + 2) % 3
            t1, t2 = (a1, a2) if sign > 0 else (a2, a1)       # t1 x t2 = normale (verso l'esterno)
            face_center = centers + 0.5 * step * normal
            corners = []
            for s1, s2 in ((-1, -1), (1, -1), (1, 1), (-1, 1)):
                c = face_center.copy()
                c[:, t1] += 0.5 * step * s1
                c[:, t2] += 0.5 * step * s2
                corners.append(c)
            verts.append(np.stack(corners, axis=1).reshape(-1, 3))
            faces.append(base + np.arange(4 * n).reshape(n, 4))
            f_vox.append(idx)
            f_nrm.append(np.tile(normal, (n, 1)))
            base += 4 * n
    return (np.concatenate(verts).astype(np.float32), np.concatenate(faces).astype(np.int32),
            np.concatenate(f_vox).astype(np.int32), np.concatenate(f_nrm).astype(np.float32))

# Frame Color
def load_pose_table(poses_path, method):
    p = np.load(poses_path, allow_pickle=True)
    Rk, tk = ("R_pnp", "t_pnp") if method == "pnp" else ("R_h", "t_h")
    return {int(f): (p[Rk][i], np.asarray(p[tk][i]).reshape(3))
            for i, f in enumerate(p["frame"]) if bool(p["valid"][i])}


def sample_colors(video_path, poses_path, calib_path, method, surf_xyz, face_vox_surf, face_normals, step, color_step=10, vis_tol_mm=2.0, front_cos=0.25):
    """Samples the color of each surface voxel and each face from the video frames.

    surf_xyz       : (K, 3) centers of the surface voxels;
    face_vox_surf  : (F,) for each face, the index (in surf_xyz) of its voxel;
    face_normals   : (F, 3) normals (axes) of the faces.
    Returns (voxel colors (K, 3), face colors (F, 3), statistics); colors are in BGR float format.
    """
    K, dist = load_calibration(calib_path)
    poses = load_pose_table(poses_path, method)
    cap = cv2.VideoCapture(video_path)
    if not cap.isOpened():
        raise RuntimeError(f"Unable to open the video: {video_path}")
    W, H = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH)), int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    map1, map2 = cv2.initUndistortRectifyMap(K, dist, None, K, (W, H), cv2.CV_16SC2)
    sil_params = silhouette_params_for(video_path)
    rx1, ry1, rx2, ry2 = sil_params["roi"]

    n_surf, n_faces = len(surf_xyz), len(face_normals)
    frames_wanted = sorted(f for f in poses if (f - 1) % color_step == 0)
    nf = len(frames_wanted)
    vox_fg = np.full((nf, n_surf, 3), np.nan, np.float32)       # valid samples (non-blank pixels)
    vox_any = np.full((nf, n_surf, 3), np.nan, np.float32)      # any visible sample
    face_fg = np.full((nf, n_faces, 3), np.nan, np.float32)
    face_any = np.full((nf, n_faces, 3), np.nan, np.float32)

    wanted = set(frames_wanted)
    row_of = {f: i for i, f in enumerate(frames_wanted)}
    num = 0
    while True:
        ok, frame = cap.read()
        if not ok:
            break
        num += 1
        if num not in wanted:
            continue
        i = row_of[num]
        R, t = poses[num]
        und = cv2.remap(frame, map1, map2, cv2.INTER_LINEAR)
        blur = cv2.blur(und, (5, 5)).astype(np.float32)          # averaged over an area similar to the voxel's footprint

        fg = np.zeros((H, W), bool)                               # pixels that are NOT part of the canvas (score > 1)
        sil = compute_silhouette(und, sil_params)
        fg[ry1:ry2, rx1:rx2] = sil["raw"] > 0

        P = (K @ np.hstack([R, t.reshape(3, 1)])).astype(np.float32)
        hh = surf_xyz @ P[:, :3].T + P[:, 3]
        w = hh[:, 2]
        u = np.rint(hh[:, 0] / w).astype(np.int32)
        v = np.rint(hh[:, 1] / w).astype(np.int32)
        inside = (w > 0) & (u >= 0) & (u < W) & (v >= 0) & (v < H)
        uc, vc = np.clip(u, 0, W - 1), np.clip(v, 0, H - 1)

        # z-buffer: minimum depth per pixel, expanded to the footprint of a voxel (~5 px)
        zbuf = np.full((H, W), 1e9, np.float32)
        np.minimum.at(zbuf, (vc[inside], uc[inside]), w[inside])
        ksz = max(3, int(round(K[0, 0] * step / np.median(w[inside]))) | 1)     # voxel footprint in pixels (~5), odd
        zbuf = cv2.erode(zbuf, np.ones((ksz, ksz), np.uint8))
        visible = inside & (w <= zbuf[vc, uc] + vis_tol_mm)

        col = blur[vc, uc]                                        # (K, 3) RGB
        is_fg = fg[vc, uc]
        use_any = visible
        use_fg = visible & is_fg
        vox_any[i, use_any] = col[use_any]
        vox_fg[i, use_fg] = col[use_fg]

        # faces: only if the voxel is visible and the face is facing the camera
        C = (-R.T @ t).astype(np.float32)
        to_cam = C - surf_xyz[face_vox_surf]
        cosang = np.einsum("ij,ij->i", face_normals, to_cam) / (np.linalg.norm(to_cam, axis=1) + 1e-6)
        front = cosang > front_cos
        f_any = visible[face_vox_surf] & front
        f_fg = f_any & is_fg[face_vox_surf]
        face_any[i, f_any] = col[face_vox_surf[f_any]]
        face_fg[i, f_fg] = col[face_vox_surf[f_fg]]
    cap.release()

    def median_with_fallback(primary, secondary, tertiary=None):
        """Median of the samples; where data are missing, use “secondary,” then “tertiary,” then gray."""
        c = np.nanmedian(primary, axis=0)
        n_primary = int((~np.isnan(c[:, 0])).sum())
        bad = np.isnan(c[:, 0])
        if bad.any():
            c[bad] = np.nanmedian(secondary[:, bad, :], axis=0)
        n_second = int((~np.isnan(c[:, 0])).sum()) - n_primary
        bad = np.isnan(c[:, 0])
        if bad.any() and tertiary is not None:
            c[bad] = tertiary[bad]
        n_third = int((~np.isnan(c[:, 0])).sum()) - n_primary - n_second
        still = np.isnan(c[:, 0])
        c[still] = GRAY
        return c, (n_primary, n_second, n_third, int(still.sum()))

    import warnings
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", category=RuntimeWarning)     # nanmedian of columns that are all NaN
        vox_col, v_counts = median_with_fallback(vox_fg, vox_any)
        # faces: 1) valid samples from the face, 2) any visible sample, 3) the color of its voxel
        face_col, f_counts = median_with_fallback(face_fg, face_any, tertiary=vox_col[face_vox_surf])
    stats = {"frames": nf, "faces": (n_faces,) + f_counts, "voxels": (n_surf,) + v_counts}
    return vox_col, face_col, stats


# PLY (ASCII) Script
def _bgr_to_rgb_u8(c):
    return np.clip(np.rint(c[:, ::-1]), 0, 255).astype(np.int32)


def write_ply_points(path, xyz, bgr):
    """Colored point cloud (x y z r g b), PLY ASCII."""
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    data = np.hstack([xyz.astype(np.float64), _bgr_to_rgb_u8(bgr)])
    with open(path, "w", encoding="ascii") as f:
        f.write("ply\nformat ascii 1.0\n")
        f.write(f"element vertex {len(xyz)}\n")
        f.write("property float x\nproperty float y\nproperty float z\n")
        f.write("property uchar red\nproperty uchar green\nproperty uchar blue\n")
        f.write("end_header\n")
        np.savetxt(f, data, fmt=["%.3f", "%.3f", "%.3f", "%d", "%d", "%d"])

def write_ply_mesh(path, verts, faces, face_bgr):
    """Quadrilateral mesh; each face has 4 vertices of its own, all of the same color as the face."""
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    vcol = _bgr_to_rgb_u8(np.repeat(face_bgr, 4, axis=0))
    data = np.hstack([verts.astype(np.float64), vcol])
    face_rows = np.hstack([np.full((len(faces), 1), 4, np.int32), faces])
    with open(path, "w", encoding="ascii") as f:
        f.write("ply\nformat ascii 1.0\n")
        f.write(f"element vertex {len(verts)}\n")
        f.write("property float x\nproperty float y\nproperty float z\n")
        f.write("property uchar red\nproperty uchar green\nproperty uchar blue\n")
        f.write(f"element face {len(faces)}\n")
        f.write("property list uchar int vertex_indices\n")
        f.write("end_header\n")
        np.savetxt(f, data, fmt=["%.3f", "%.3f", "%.3f", "%d", "%d", "%d"])
        np.savetxt(f, face_rows, fmt="%d")

# Preview (OpenCV only): rendering of colored faces from multiple viewpoints
def render_preview(verts, faces, face_bgr, face_normals, views, size=480):
    """A “painter” drawing (from farthest to nearest) with flat shading and orthographic projection."""
    center = verts.mean(axis=0)
    extent = float(np.ptp(verts, axis=0).max())
    scale = 0.82 * size / extent
    tiles = []
    for name, az, el in views:
        a, e = np.radians(az), np.radians(el)
        Rz = np.array([[np.cos(a), -np.sin(a), 0], [np.sin(a), np.cos(a), 0], [0, 0, 1]], np.float32)
        Rx = np.array([[1, 0, 0], [0, np.cos(e), -np.sin(e)], [0, np.sin(e), np.cos(e)]], np.float32)
        M = Rx @ Rz                                         # x: right, y: depth (far = +y), z: height
        q = (verts - center) @ M.T
        nrm = face_normals @ M.T
        light = np.array([-0.35, -0.8, 0.5], np.float32)
        light /= np.linalg.norm(light)
        shade = 0.45 + 0.55 * np.clip(nrm @ light, 0.0, 1.0)
        qf = q.reshape(-1, 4, 3)
        depth = qf[:, :, 1].mean(axis=1)
        order = np.argsort(-depth)
        img = np.full((size, size, 3), 255, np.uint8)
        pts2d = np.stack([size / 2 + scale * qf[:, :, 0], size / 2 - scale * qf[:, :, 2]], axis=2).astype(np.int32)
        for k in order:
            if nrm[k, 1] >= 0:                              # with its face turned away
                continue
            c = np.clip(face_bgr[k] * shade[k], 0, 255).astype(np.uint8).tolist()
            cv2.fillConvexPoly(img, pts2d[k], c)
        cv2.putText(img, name, (10, 24), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 0, 200), 2, cv2.LINE_AA)
        tiles.append(img)
    return np.vstack([np.hstack(tiles[:2]), np.hstack(tiles[2:4])])


def main():
    parser = argparse.ArgumentParser(description="Export the carving to PLY: internal voxels, colored cubes, preview")
    parser.add_argument("--in", dest="in_path", default="results/carving/carving_obj01_pnp.npz")
    parser.add_argument("--out-dir", default=None, help="output folder (default: the one containing the .npz file)")
    parser.add_argument("--video", default=None, help="video for colors (default: derived from the .npz filename)")
    parser.add_argument("--poses", default=None, help="pose file (default: derived from the name)")
    parser.add_argument("--calib", default="results/calibration.npz")
    parser.add_argument("--method", default=None, choices=["pnp", "h"], help="settings to use for color")
    parser.add_argument("--color-step", type=int, default=10, help="one frame every N to sample the colors")
    parser.add_argument("--no-color", action="store_true", help="a uniform gray color, without watching the video")
    parser.add_argument("--surface-points", action="store_true", help="It also writes only the surface voxels (points)")
    parser.add_argument("--no-preview", action="store_true", help="It does not write the PNG preview")
    args = parser.parse_args()

    video, poses, method = infer_paths(args.in_path)
    video = args.video or video
    poses = args.poses or poses
    method = args.method or method
    out_dir = args.out_dir or os.path.dirname(args.in_path) or "."
    base = os.path.join(out_dir, os.path.splitext(os.path.basename(args.in_path))[0])

    occupied, lo, step = load_carving(args.in_path)
    n_solid = int(occupied.sum())
    surf = surface_mask(occupied)
    sidx = np.stack(np.nonzero(surf), axis=1)
    surf_xyz = voxel_centers(sidx, lo, step)
    verts, faces, f_vox, f_nrm = build_cube_mesh(occupied, lo, step)

    # index (in surf_xyz) of the voxel on each face
    surf_id = np.full(occupied.shape, -1, np.int32)
    surf_id[surf] = np.arange(len(sidx), dtype=np.int32)
    face_vox_surf = surf_id[f_vox[:, 0], f_vox[:, 1], f_vox[:, 2]]

    print("=== PLY Export ===")
    print(f"  input: {args.in_path}")
    print(f"  vsolid oxels: {n_solid:,} | surface voxel: {len(sidx):,} ({100.0 * len(sidx) / max(n_solid, 1):.1f}%)")
    print(f"  exposed faces (quadrilaterals): {len(faces):,} | vertices: {len(verts):,}")

    if args.no_color or video is None:
        vox_col = np.tile(GRAY, (len(sidx), 1))
        face_col = np.tile(GRAY, (len(faces), 1))
        print("  color: solid gray (--no-color)")
    else:
        vox_col, face_col, st = sample_colors(video, poses, args.calib, method, surf_xyz, face_vox_surf, f_nrm,
                                              step, color_step=args.color_step)
        n, c_fg, c_any, c_vox, c_gray = st["faces"]
        print(f"  color from {st['frames']} frame ({video}, pose {method.upper()}), faces: {100.0 * c_fg / n:.1f}% "
              f"valid values, {100.0 * c_any / n:.1f}% with other visible samples, {100.0 * c_vox / n:.1f}% in the voxel's color, "
              f"{100.0 * c_gray / n:.1f}% gray")

    # 1) All occupied voxels (points): colored surface, gray interior
    all_idx = np.stack(np.nonzero(occupied), axis=1)
    all_xyz = voxel_centers(all_idx, lo, step)
    all_col = np.tile(GRAY, (len(all_idx), 1))
    surf_lookup = surf_id[all_idx[:, 0], all_idx[:, 1], all_idx[:, 2]]
    on_surf = surf_lookup >= 0
    all_col[on_surf] = vox_col[surf_lookup[on_surf]]
    p_vox = base + "_voxels.ply"
    write_ply_points(p_vox, all_xyz, all_col)
    print(f"  wrote {p_vox}  ({len(all_xyz):,} points: all internal voxels)")

    # 2) Solid colored cubes
    p_cub = base + "_cubes.ply"
    write_ply_mesh(p_cub, verts, faces, face_col)
    print(f"  wrote {p_cub}  ({len(faces):,} sqared faces)")

    if args.surface_points:
        p_surf = base + "_surface.ply"
        write_ply_points(p_surf, surf_xyz, vox_col)
        print(f"  wrote {p_surf}  ({len(surf_xyz):,} surfaces dots)")

    if not args.no_preview:
        views = [("front", 0, 0), ("side", 90, 0), ("back", 180, 0), ("oblique", 30, 25)]
        prev = render_preview(verts, faces, face_col, f_nrm, views)
        p_png = base + "_preview.png"
        cv2.imwrite(p_png, prev)
        print(f"  preview text {p_png}")


if __name__ == "__main__":
    main()