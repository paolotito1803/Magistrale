"""
estrae i voxel di superficie dal .npz del carving ed esporta in .ply.

Uso:
    python export_ply.py
    python export_ply.py --in results/carving/carving_obj01_pnp.npz
"""
import argparse
from pathlib import Path
import cv2
from typing import Iterable, Optional, Tuple

import numpy as np
from skimage.measure import marching_cubes

try:
    from scipy.ndimage import gaussian_filter
except ImportError:
    gaussian_filter = None


def load_carving_npz(npz_path):
    """Carica la griglia booleana occupied e l'origine/passo dal file .npz."""
    data = np.load(npz_path)
    required = {"occupied", "x_range", "y_range", "z_range", "step"}
    missing = required - set(data.files)
    if missing:
        raise KeyError(f"Chiavi mancanti in {npz_path}: {sorted(missing)}")

    occupied = data["occupied"].astype(np.float32)
    origin = (
        float(data["x_range"][0]),
        float(data["y_range"][0]),
        float(data["z_range"][0]),
    )
    step = float(np.asarray(data["step"]).item())
    return occupied, origin, step


def extract_mesh(occupied, origin, step, smooth_sigma):
    """Estrae mesh triangolare (vertici, facce, normali) dal volume voxel."""
    # Padding di 1 voxel vuoto per chiudere correttamente la superficie (es. base a z_min)
    vol = np.pad(occupied, pad_width=1, mode="constant", constant_values=0.0)

    if smooth_sigma > 0.0:
        if gaussian_filter is None:
            print("Avviso: scipy non installato, proseguo senza smoothing.")
        else:
            vol = gaussian_filter(vol, sigma=smooth_sigma)

    verts, faces, normals, _ = marching_cubes(
        vol,
        level=0.5,
        spacing=(step, step, step),
        gradient_direction="descent",  # normali rivolte verso l'esterno (da 1 a 0)
    )

    # Riporta alle coordinate mondo originali compensando il padding di 1 voxel
    x_min, y_min, z_min = origin
    verts[:, 0] += x_min - step
    verts[:, 1] += y_min - step
    verts[:, 2] += z_min - step

    # Normalizzazione difensiva delle normali
    n_len = np.linalg.norm(normals, axis=1, keepdims=True)
    normals = np.divide(normals, n_len, out=np.zeros_like(normals), where=n_len > 1e-8)

    return verts.astype(np.float32), faces.astype(np.int32), normals.astype(np.float32)


def sample_colors_from_views(verts, normals, images_rgb, Ks, rvecs, tvecs, masks= None, dists = None, depth_tol = 2.0, min_cos = 0.15, default_rgb= (180, 180, 180)):
    """
    Campiona il colore RGB reale dei vertici proiettandoli sulle viste calibrate.
    Richiede OpenCV (cv2) e immagini in ordine RGB (convertire da BGR con img[:, :, ::-1]).
    """

    n_verts = len(verts)
    accum = np.zeros((n_verts, 3), dtype=np.float64)
    weights = np.zeros(n_verts, dtype=np.float64)

    mask_list = list(masks) if masks is not None else [None] * len(list(images_rgb))
    images_list = list(images_rgb)
    Ks_list = list(Ks)
    rvecs_list = list(rvecs)
    tvecs_list = list(tvecs)
    dists_list = list(dists) if dists is not None else [None] * len(images_list)

    for img, K, rvec, tvec, mask, dist in zip(
        images_list, Ks_list, rvecs_list, tvecs_list, mask_list, dists_list
    ):
        h, w = img.shape[:2]
        K = np.asarray(K, dtype=np.float64)
        rvec = np.asarray(rvec, dtype=np.float64).reshape(3, 1)
        tvec = np.asarray(tvec, dtype=np.float64).reshape(3, 1)
        R, _ = cv2.Rodrigues(rvec)

        # Coordinate camera e centro camera nel mondo
        pts_cam = (R @ verts.T + tvec).T
        z_cam = pts_cam[:, 2]
        cam_center = (-R.T @ tvec).ravel()

        view_vec = cam_center - verts
        v_norm = np.linalg.norm(view_vec, axis=1, keepdims=True)
        view_dir = np.divide(view_vec, v_norm, out=np.zeros_like(view_vec), where=v_norm > 1e-8)
        cos_theta = np.sum(normals * view_dir, axis=1)

        proj, _ = cv2.projectPoints(verts.astype(np.float64), rvec, tvec, K, dist)
        uv = proj.reshape(-1, 2)
        ui = np.round(uv[:, 0]).astype(np.int32)
        vi = np.round(uv[:, 1]).astype(np.int32)

        in_bounds = (z_cam > 0.0) & (ui >= 0) & (ui < w) & (vi >= 0) & (vi < h)
        facing = cos_theta > min_cos
        valid = in_bounds & facing

        if mask is not None:
            m_ok = np.zeros(n_verts, dtype=bool)
            m_ok[valid] = mask[vi[valid], ui[valid]] > 0
            valid &= m_ok

        if not np.any(valid):
            continue

        # Z-buffer grezzo per evitare colori campionati sul lato nascosto
        zbuf = np.full((h, w), np.inf, dtype=np.float64)
        np.minimum.at(zbuf, (vi[valid], ui[valid]), z_cam[valid])
        visible = np.zeros(n_verts, dtype=bool)
        visible[valid] = z_cam[valid] <= zbuf[vi[valid], ui[valid]] + depth_tol

        idx = np.where(visible)[0]
        if idx.size == 0:
            continue

        w_view = cos_theta[idx]
        accum[idx] += img[vi[idx], ui[idx], :3].astype(np.float64) * w_view[:, None]
        weights[idx] += w_view

    colors = np.tile(np.array(default_rgb, dtype=np.float64), (n_verts, 1))
    seen = weights > 0.0
    colors[seen] = accum[seen] / weights[seen, None]
    return np.clip(np.round(colors), 0, 255).astype(np.uint8)


def write_ply(out_path, verts, faces = None, normals = None, colors = None):
    """Scrive un file PLY ASCII con coordinate, normali, colori RGB opzionali e facce."""
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    has_normals = normals is not None
    has_colors = colors is not None
    has_faces = faces is not None and len(faces) > 0

    with open(out_path, "w", encoding="utf-8") as f:
        f.write("ply\n")
        f.write("format ascii 1.0\n")
        f.write(f"element vertex {len(verts)}\n")
        f.write("property float x\nproperty float y\nproperty float z\n")
        if has_normals:
            f.write("property float nx\nproperty float ny\nproperty float nz\n")
        if has_colors:
            f.write("property uchar red\nproperty uchar green\nproperty uchar blue\n")
        if has_faces:
            f.write(f"element face {len(faces)}\n")
            f.write("property list uchar int vertex_indices\n")
        f.write("end_header\n")

        for i in range(len(verts)):
            parts = [f"{verts[i, 0]:.4f} {verts[i, 1]:.4f} {verts[i, 2]:.4f}"]
            if has_normals:
                parts.append(f"{normals[i, 0]:.4f} {normals[i, 1]:.4f} {normals[i, 2]:.4f}")
            if has_colors:
                r, g, b = colors[i]
                parts.append(f"{int(r)} {int(g)} {int(b)}")
            f.write(" ".join(parts) + "\n")

        if has_faces:
            for i0, i1, i2 in faces:
                f.write(f"3 {int(i0)} {int(i1)} {int(i2)}\n")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Esporta una mesh PLY chiusa con normali da un volume di voxel carving (.npz)."
    )
    parser.add_argument(
        "--input",
        type=Path,
        default=Path("results/carving/carving_obj01_pnp.npz"),
        help="File .npz generato dallo space carving.",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=Path("results/carving/carving_obj01_pnp_mesh.ply"),
        help="Percorso di salvataggio del file .ply.",
    )
    parser.add_argument(
        "--smooth",
        type=float,
        default=0.8,
        help="Sigma del filtro gaussiano pre-Marching Cubes (0 per disattivarlo).",
    )
    args = parser.parse_args()

    occupied, origin, step = load_carving_npz(args.input)
    verts, faces, normals = extract_mesh(occupied, origin, step, smooth_sigma=args.smooth)
    write_ply(args.output, verts, faces=faces, normals=normals)
    print(f"Salvata mesh in {args.output}: {len(verts)} vertici, {len(faces)} facce (con normali).")


if __name__ == "__main__":
    main()