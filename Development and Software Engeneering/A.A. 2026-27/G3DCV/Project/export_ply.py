"""
estrae i voxel di superficie dal .npz del carving ed esporta in .ply.

Uso:
    python export_ply.py
    python export_ply.py --in results/carving/carving_obj01_pnp.npz
"""
import argparse
import os

import numpy as np
from space_carving import *

def extract_surface_points(occupied, x_range, y_range, z_range):
    """Restituisce le coordinate (K, 3) float32 dei soli voxel di superficie (6-connessione)."""
    nx, ny, nz = occupied.shape
    pad = np.pad(occupied, 1, mode='constant', constant_values=False)
    internal = (
        pad[:-2, 1:-1, 1:-1] & pad[2:, 1:-1, 1:-1] &
        pad[1:-1, :-2, 1:-1] & pad[1:-1, 2:, 1:-1] &
        pad[1:-1, 1:-1, :-2] & pad[1:-1, 1:-1, 2:]
    )
    surface = occupied & ~internal

    xs = np.linspace(float(x_range[0]), float(x_range[1]), nx, dtype=np.float32)
    ys = np.linspace(float(y_range[0]), float(y_range[1]), ny, dtype=np.float32)
    zs = np.linspace(float(z_range[0]), float(z_range[1]), nz, dtype=np.float32)
    ix, iy, iz = np.where(surface)

    return np.column_stack((xs[ix], ys[iy], zs[iz]))

def save_ply_points(points, out_path):
    """Salva una nuvola di punti (N, 3) in formato PLY ASCII."""
    os.makedirs(os.path.dirname(out_path) or ".", exist_ok=True)
    with open(out_path, "w", encoding="ascii") as f:
        f.write("ply\n")
        f.write("format ascii 1.0\n")
        f.write(f"element vertex {len(points)}\n")
        f.write("property float x\n")
        f.write("property float y\n")
        f.write("property float z\n")
        f.write("end_header\n")
        for x, y, z in points:
            f.write(f"{x:.3f} {y:.3f} {z:.3f}\n")

def main():
    parser = argparse.ArgumentParser(description="Passo 5: superficie dei voxel -> PLY")
    parser.add_argument("--in", dest="in_path", default="results/carving/carving_obj01_pnp.npz")
    parser.add_argument("--out", dest="out_path", default=None, help="file .ply di uscita")
    args = parser.parse_args()

    out_path = args.out_path or os.path.splitext(args.in_path)[0] + "_surface.ply"

    with np.load(args.in_path) as data:
        occupied = data["occupied"]
        x_range = data["x_range"]
        y_range = data["y_range"]
        z_range = data["z_range"]

    n_solid = int(occupied.sum())
    pts = extract_surface_points(occupied, x_range, y_range, z_range)
    save_ply_points(pts, out_path)

    print(f"=== Passo 5: Esportazione superficie ===")
    print(f"  input:            {args.in_path}")
    print(f"  voxel pieni:      {n_solid:,}")
    print(f"  voxel superficie: {len(pts):,} ({100.0 * len(pts) / max(n_solid, 1):.1f}%)")
    print(f"  salvato PLY in:   {out_path}")

if __name__ == '__main__':
    main()