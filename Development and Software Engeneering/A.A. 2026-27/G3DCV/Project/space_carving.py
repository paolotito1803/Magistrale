import time

import cv2
import numpy as np

from pose import *
from silhouette import compute_silhouette, make_mask_overlay, params_for as silhouette_params_for

"""
space_carving.py -- ricostruzione 3D (visual hull) per space carving nel sistema del marker.

Passo 1: costruzione della griglia regolare di voxel (centri in mm, float32).
Passo 2: proiezione dei voxel su un frame con P = K[R|t] e verifica visiva (gabbia 3D).
Passo 3: test dei voxel proiettati sulla maschera di silhouette (con politica configurabile
         sui voxel fuori dall'inquadratura: "carve" oppure "keep").
Passo 4: ciclo completo su tutti i frame validi del video (streaming, voxel attivi ridotti
         a ogni frame, supporto voti --max-misses, salvataggio .npz pronto per il Passo 5).

Uso:
    # Verifica singolo frame (Passi 1-3)
    python space_carving.py --frame 200

    # Carving completo su obj01 (Passo 4)
    python space_carving.py --all --frame-step 10      # prova rapida (~1/10 dei frame)
    python space_carving.py --all                      # tutti i frame validi

    # Esecuzione automatica su tutti i video (con results/poses_obj0X.npz)
    python space_carving.py --videos data/obj01.mp4 data/obj02.mp4 data/obj03.mp4 data/obj04.mp4 --all
"""

DEFAULT_PARAMS = {
    "x_range": (-62.0, 62.0),   # mm nel sistema del marker
    "y_range": (-78.0, 78.0),   # mm
    "z_range": (88.0, 172.0),   # mm (sopra il bicchiere: ~82-85 mm)
    "step": 1.0,                # mm (lato del voxel cubico)
    "outside_policy": "carve",  # "carve" (rimuovi) oppure "keep" (mantieni)
}

# Eventuali override specifici per singolo video (vuoti = griglia comune)
VIDEO_PARAMS = {
    "obj01": {},
    "obj02": {},
    "obj03": {},
    "obj04": {},
}


def params_for(video_path):
    """Restituisce i parametri di default aggiornati con eventuali override del video."""
    stem = os.path.splitext(os.path.basename(video_path))[0]
    params = dict(DEFAULT_PARAMS)
    params.update(VIDEO_PARAMS.get(stem, {}))
    return params

def resolve_poses_path(video_path, explicit_poses_path, multi_video=False):
    """Trova il file delle pose del video:
    1) cerca `results/poses_<stem>.npz` (convenzione automatica per piu' video);
    2) altrimenti usa `explicit_poses_path` (es. `results/poses.npz` per il singolo video).
    """
    stem = os.path.splitext(os.path.basename(video_path))[0]
    poses_dir = os.path.dirname(explicit_poses_path) or "results"
    per_video = os.path.join(poses_dir, f"poses_{stem}.npz")
    if os.path.exists(per_video):
        return per_video
    if not multi_video and os.path.exists(explicit_poses_path):
        return explicit_poses_path
    raise FileNotFoundError(
        f"File pose non trovato per '{stem}'. Cercato: '{per_video}'"
        + ("" if multi_video else f" e '{explicit_poses_path}'")
        + f". Generarlo con: python pose.py --video {video_path} --all --out {per_video}"
    )

def axis_coords(bounds, step):
    """Sequenza 1D di coordinate equidistanti [lo, hi] con passo `step` (float32)."""
    lo, hi = float(bounds[0]), float(bounds[1])
    if hi <= lo or step <= 0:
        raise ValueError("Parameter error: hi must be greater than lo and step must be positive")
    n = int(round((hi - lo) / step)) + 1 # find how many cubes I need to create
    return np.linspace(lo, hi, n, dtype=np.float32)

def make_voxel_grid(x_range, y_range, z_range, step):
    """Costruisce la griglia regolare 3D nel sistema del marker [mm].

        Restituisce:
          voxels     : array (M, 3) float32 con le coordinate (X, Y, Z) dei centri dei voxel
          grid_shape : tupla (nx, ny, nz) con il numero di voxel lungo ciascun asse
    """
    xs = axis_coords(x_range, step)
    ys = axis_coords(y_range, step)
    zs = axis_coords(z_range, step)

    # indexing="ij" mantiene l'ordine naturale degli assi: (nx, ny, nz) -> X, Y, Z
    X, Y, Z = np.meshgrid(xs, ys, zs, indexing="ij")
    voxels = np.stack((X, Y, Z), axis=-1).reshape(-1, 3)
    return voxels, (len(xs), len(ys), len(zs))

def print_grid_info(voxels, grid_shape, step, label = None):
    """Stampa i controlli di verifica della griglia (shape, dtype, estremi, memoria)."""
    mem_mb = voxels.nbytes / 1e6
    mem_mib = voxels.nbytes / (1024 ** 2)
    mins = voxels.min(axis=0)
    maxs = voxels.max(axis=0)

    header = f"=== Griglia voxel ({label}) ===" if label else "=== Griglia voxel ==="
    print(f"\n{header}")
    print(f"  passo:        {step} mm")
    print(f"  dimensioni:   {grid_shape[0]} x {grid_shape[1]} x {grid_shape[2]}")
    print(f"  shape:        {voxels.shape} | dtype: {voxels.dtype}")
    print(f"  memoria:      {mem_mb:.2f} MB ({mem_mib:.2f} MiB)")
    print(f"  min (X,Y,Z):  ({mins[0]:.1f}, {mins[1]:.1f}, {mins[2]:.1f}) mm")
    print(f"  max (X,Y,Z):  ({maxs[0]:.1f}, {maxs[1]:.1f}, {maxs[2]:.1f}) mm")
    print(f"  primo punto:  ({voxels[0, 0]:.1f}, {voxels[0, 1]:.1f}, {voxels[0, 2]:.1f})")
    print(f"  ultimo punto: ({voxels[-1, 0]:.1f}, {voxels[-1, 1]:.1f}, {voxels[-1, 2]:.1f})")

def load_poses(poses_path):
    """Carica il file .npz."""
    with np.load(poses_path) as data:
        return {k: data[k] for k in data.files}

def get_frame_pose(poses, frame_number, method = "pnp"):
    """Estrae (R, t, valid, rms) per il frame 1-based `frame_number`."""
    matches = np.where(poses["frame"] == frame_number)[0]
    if len(matches) == 0:
        raise ValueError(f"Frame {frame_number} non presente nel file delle pose.")
    idx = int(matches[0])
    if method == "pnp":
        R, t, err = poses["R_pnp"][idx], poses["t_pnp"][idx], float(poses["rms_pnp"][idx])
    elif method == "h":
        R, t, err = poses["R_h"][idx], poses["t_h"][idx], float(poses["rms_h"][idx])
    else:
        raise ValueError(f"Method {method} non presente nel file delle pose. Usa 'pnp' or 'h'")
    return R, t, bool(poses["valid"][idx]), err

def build_valid_projection_table(poses, K, method="pnp"):
    """Costruisce un dizionario {frame_number: P} per i soli frame validi."""
    if method == "pnp":
        R_all, t_all = poses["R_pnp"], poses["t_pnp"]
    elif method == "h":
        R_all, t_all = poses["R_h"], poses["t_h"]
    else:
        raise ValueError(f"Metodo di posa sconosciuto: {method} (usa 'pnp' o 'h')")

    table = {}
    for idx in range(len(poses["frame"])):
        if not poses["valid"][idx]:
            continue
        fnum = int(poses["frame"][idx])
        table[fnum] = projection_matrix(K, R_all[idx], t_all[idx])
    return table

def project_voxels(voxels, P):
    """Proietta i voxel (M, 3) float32 sull'immagine undistorta tramite P = K[R|t] (3x4).

        Restituisce:
          u        : (M,) int32, coordinate orizzontali arrotondate [px]
          v        : (M,) int32, coordinate verticali arrotondate [px]
          in_front : (M,) bool, True dove la profondita' x2 > 0 (davanti alla camera)
          x2       : (M,) float32, profondita' nel sistema camera [mm]
    """
    A = P[:, :3].astype(np.float32)  # K @ R  (3, 3)
    b = P[:, 3].astype(np.float32)  # K @ t  (3,)

    proj = voxels @ A.T + b  # (M, 3): colonne (x0, x1, x2)
    x2 = proj[:, 2]
    in_front = x2 > 1e-3

    inv_x2 = np.zeros_like(x2)
    inv_x2[in_front] = 1.0 / x2[in_front]

    u = np.rint(proj[:, 0] * inv_x2).astype(np.int32)
    v = np.rint(proj[:, 1] * inv_x2).astype(np.int32)
    return u, v, in_front, x2

def draw_grid_box(image, P, x_range, y_range, z_range, draw_marker_axes=True):
    """Disegna la gabbia 3D del volume dei voxel sopra il frame undistorto.
        - Verde  : faccia inferiore (Z = z_min, appena sopra il bicchiere)
        - Giallo : faccia superiore (Z = z_max)
        - Ciano  : spigoli verticali lungo Z
    """
    vis = image.copy()
    x0, x1 = x_range
    y0, y1 = y_range
    z0, z1 = z_range

    # draw the corners of the grid
    corners = np.array([
        [x0, y0, z0], [x1, y0, z0], [x1, y1, z0], [x0, y1, z0],  # base (0..3)
        [x0, y0, z1], [x1, y0, z1], [x1, y1, z1], [x0, y1, z1],  # cima (4..7)
    ], dtype=np.float32)
    u, v, in_front, _ = project_voxels(corners, P)
    pts = [(int(u[i]), int(v[i])) for i in range(8)]

    bottom_edges = [(0, 1), (1, 2), (2, 3), (3, 0)]
    top_edges = [(4, 5), (5, 6), (6, 7), (7, 4)]
    vert_edges = [(0, 4), (1, 5), (2, 6), (3, 7)]

    for edges, color in ((bottom_edges, (0, 255, 0)), (top_edges, (0, 255, 255)), (vert_edges, (255, 255, 0))):
        for i, j in edges:
            if in_front[i] and in_front[j]:
                cv2.line(vis, pts[i], pts[j], color, 2, cv2.LINE_AA)

    # Disegna anche gli assi del marker (Z = 0) per avere il riferimento completo
    draw_axes(vis, P)
    return vis

def test_voxels_on_mask(voxels, P, mask, outside_policy = "carve"):
    """Verifica quali voxel sopravvivono al test sulla silhouette `mask` (H, W) uint8 0/255.

        Nota: fuori dalla ROI `mask` e' gia' 0, quindi i voxel fuori ROI vengono scavati insieme allo sfondo.
        `outside_policy` controlla i voxel davanti alla camera che cadono fuori dai bordi dell'immagine:
          - "carve" : li rimuove
          - "keep"  : li mantiene (non ancora incompatibili con la silhouette)

        Restituisce:
          keep  : (M,) bool, True per i voxel da mantenere
          u, v  : (M,) int32, coordinate proiettate [px]
          in_img: (M,) bool, True per i voxel con x2 > 0 e dentro i bordi del frame
          stats : dizionario con il dettaglio di scarti e superstiti
    """
    if outside_policy not in ("carve", "keep"):
        raise ValueError(f"outside_policy non valida: {outside_policy} (usa 'carve' o 'keep')")
    h, w = mask.shape[:2]
    u, v, in_front, x2 = project_voxels(voxels, P)
    in_img = in_front & (u >= 0) & (v >= 0) & (u < w) & (v < h)

    # Ordine NumPy/OpenCV: prima riga (v), poi colonna (u)
    fg_in_img = mask[v[in_img], u[in_img]] > 0

    if outside_policy == "carve":
        keep = np.zeros(len(voxels), dtype=bool)
    else: # keep
        keep = in_front.copy()
    keep[in_img] = fg_in_img
    stats = {
        "n_total": int(len(voxels)),
        "n_behind": int((~in_front).sum()),
        "n_outside": int((in_front & ~in_img).sum()),
        "n_bg_or_out_roi": int((~fg_in_img).sum()),
        "n_kept": int(keep.sum()),
        "x2_min": float(x2[in_front].min()) if in_front.any() else float("nan"),
        "x2_max": float(x2[in_front].max()) if in_front.any() else float("nan"),
    }
    return keep, u, v, in_img, stats

def draw_carve_overlay(undistorted, mask, u, v, keep_in_img, P, params, label):
    """Overlay diagnostico:
        - verde puro  : silhouette NON coperta dalla griglia 3D (es. bicchiere con Z < Zmin)
        - viola/blu   : pixel della silhouette coperti dai voxel superstiti
        - gabbia 3D   : bordo del parallelepipedo (verde = Zmin)
    """
    vis = make_mask_overlay(undistorted, mask, label = None, alpha=0.40)
    h, w = mask.shape[:2]

    covered = np.zeros((h, w), dtype=bool)
    covered[v[keep_in_img], u[keep_in_img]] = True
    if covered.any():
        magenta = np.empty_like(vis[covered])
        magenta[:] = (255, 0, 200)  # BGR
        vis[covered] = cv2.addWeighted(vis[covered], 0.45, magenta, 0.55, 0)

    vis = draw_grid_box(vis, P, params["x_range"], params["y_range"], params["z_range"], draw_marker_axes=False)

    cv2.putText(vis, label, (20, 40), cv2.FONT_HERSHEY_SIMPLEX, 0.8, (0, 0, 0), 4, cv2.LINE_AA)
    cv2.putText(vis, label, (20, 40), cv2.FONT_HERSHEY_SIMPLEX, 0.8, (255, 255, 255), 2, cv2.LINE_AA)
    legend = "viola/blu = silhouette coperta dai voxel | verde puro = fuori dalla griglia"
    cv2.putText(vis, legend, (20, 74), cv2.FONT_HERSHEY_SIMPLEX, 0.65, (0, 0, 0), 3, cv2.LINE_AA)
    cv2.putText(vis, legend, (20, 74), cv2.FONT_HERSHEY_SIMPLEX, 0.65, (255, 255, 255), 1, cv2.LINE_AA)
    return vis

def inspect_single_frame(video_path, poses_path, calib_path, frame_number, method, params, out_dir):
    """Esegue e verifica Passo 1 + Passo 2 + Passo 3 su un singolo frame."""
    stem = os.path.splitext(os.path.basename(video_path))[0]
    params = params_for(video_path)

    # Passo 1: griglia
    voxels, grid_shape = make_voxel_grid(params["x_range"], params["y_range"], params["z_range"], params["step"])
    print_grid_info(voxels, grid_shape, params["step"], label=stem)

    # Caricamento calibrazione, posa, frame undistorto e silhouette
    K, dist = load_calibration(calib_path)
    poses = load_poses(poses_path)
    R, t, is_valid, err_rms = get_frame_pose(poses, frame_number, method=method)
    P = projection_matrix(K, R, t)

    frame = read_frame(video_path, frame_number)
    undistorted, _ = undistort_gray(frame, K, dist)
    h, w = undistorted.shape[:2]

    sil_params = silhouette_params_for(video_path)
    sil_res = compute_silhouette(undistorted, sil_params)
    mask = sil_res["mask"]

    # Passi 2 + 3: proiezione e test sulla maschera
    keep, u, v, in_img, st = test_voxels_on_mask(voxels, P, mask, outside_policy=params["outside_policy"])


    policy_note = "scavati" if params["outside_policy"] == "carve" else "mantenuti"
    print(f"\n=== Passi 2-3: Proiezione + test silhouette ({stem} | frame {frame_number} | {method.upper()}) ===")
    print(f"  posa valida:     {is_valid} | RMS: {err_rms:.2f} px | frame: {w}x{h} | ROI sil: {sil_params['roi']}")
    print(f"  area silhouette: {int((mask > 0).sum()):,} px | outside_policy: '{params['outside_policy']}' ({policy_note})")
    print(f"  dietro camera:   {st['n_behind']:,} | x2: [{st['x2_min']:.1f}, {st['x2_max']:.1f}] mm")
    print(f"  fuori dal frame: {st['n_outside']:,} ({policy_note})")
    print(f"  sfondo/fuoriROI: {st['n_bg_or_out_roi']:,} (scavati)")
    print(f"  voxel rimasti:   {st['n_kept']:,} / {st['n_total']:,} ({100.0 * st['n_kept'] / st['n_total']:.2f}%)")

    os.makedirs(out_dir, exist_ok=True)
    box_path = os.path.join(out_dir, f"02_grid_box_{stem}_{method}_f{frame_number}.png")
    cv2.imwrite(box_path, draw_grid_box(undistorted, P, params["x_range"], params["y_range"], params["z_range"]))

    carve_label = (f"{stem} f{frame_number} ({method.upper()}, {params['outside_policy']}) | "
                   f"Zmin={params['z_range'][0]:.0f} | rimasti={st['n_kept']:,}")
    carve_vis = draw_carve_overlay(undistorted, mask, u, v, keep & in_img, P, params, carve_label)
    carve_path = os.path.join(out_dir, f"03_carve_check_{stem}_{method}_f{frame_number}.png")
    cv2.imwrite(carve_path, carve_vis)
    print(f"  salvate verifiche in: {carve_path}")

def carve_video(video_path, poses_path, calib_path, params, method="pnp", frame_step=1):
    """Esegue lo space carving in streaming su tutti i frame validi del video."""
    stem = os.path.splitext(os.path.basename(video_path))[0]
    voxels, grid_shape = make_voxel_grid(params["x_range"], params["y_range"], params["z_range"], params["step"])
    print_grid_info(voxels, grid_shape, params["step"], label=stem)

    K, dist = load_calibration(calib_path)
    poses = load_poses(poses_path)
    proj_table = build_valid_projection_table(poses, K, method=method)
    sil_params = silhouette_params_for(video_path)

    cap = cv2.VideoCapture(video_path)
    if not cap.isOpened():
        raise RuntimeError(f"Impossibile aprire il video: {video_path}")
    width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
    height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    tot_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    map1, map2 = cv2.initUndistortRectifyMap(K, dist, None, K, (width, height), cv2.CV_16SC2)

    n_initial = len(voxels)
    active_idx = np.arange(n_initial, dtype=np.int32)
    active_voxels = voxels
    frames_used = 0
    num = 0

    print(f"\n=== Passo 4: Carving completo ({stem} | {method.upper()} | frame_step={frame_step}) ===")

    while True:
        ok, frame = cap.read()
        if not ok:
            break
        num += 1

        # Campionamento opzionale (es. frame_step=5 usa frame 1, 6, 11, ...)
        if (num - 1) % frame_step != 0:
            continue

        P = proj_table.get(num)
        if P is None:
            continue

        # Undistort + silhouette al volo
        undistorted = cv2.remap(frame, map1, map2, cv2.INTER_LINEAR)
        mask = compute_silhouette(undistorted, sil_params)["mask"]

        # Proiezione e test dei soli voxel ancora vivi
        keep, _, _, _, _ = test_voxels_on_mask(active_voxels, P, mask, outside_policy=params["outside_policy"])

        active_voxels = active_voxels[keep]
        active_idx = active_idx[keep]
        frames_used += 1

        if frames_used == 1 or frames_used % 100 == 0:
            print(f"  frame {num:4d}/{tot_frames} (usati {frames_used:4d}) -> voxel vivi: {len(active_idx):,}")

        if len(active_idx) == 0:
            print(f"  ATTENZIONE: tutti i voxel eliminati al frame {num}!")
            break

    cap.release()

    # Ricostruisce la griglia booleana 3D (nx, ny, nz) utile al Passo 5 (superficie / PLY)
    occupied = np.zeros(n_initial, dtype=bool)
    occupied[active_idx] = True
    occupied = occupied.reshape(grid_shape)

    return {
        "stem": stem,
        "method": method,
        "voxels": active_voxels,
        "occupied": occupied,
        "grid_shape": np.array(grid_shape, dtype=np.int32),
        "x_range": np.array(params["x_range"], dtype=np.float32),
        "y_range": np.array(params["y_range"], dtype=np.float32),
        "z_range": np.array(params["z_range"], dtype=np.float32),
        "step": float(params["step"]),
        "n_initial": n_initial,
        "frames_used": frames_used,
    }

def summarize_and_save_carving(res, out_dir):
    """Stampa il riepilogo del Passo 4 (volume, bounding box, controllo bordi) e salva .npz."""
    vox = res["voxels"]
    n_final = len(vox)
    n_init = res["n_initial"]
    step = res["step"]
    vol_cm3 = n_final * (step ** 3) / 1000.0

    print(f"\n=== Riepilogo carving ({res['stem']} | {res['method'].upper()}) ===")
    print(f"  frame usati:        {res['frames_used']}")
    print(f"  voxel finali:       {n_final:,} / {n_init:,} ({100.0 * n_final / n_init:.2f}%)")
    print(f"  volume visual hull: {vol_cm3:.1f} cm^3  (passo {step} mm)")

    if n_final > 0:
        mins = vox.min(axis=0)
        maxs = vox.max(axis=0)
        dims = maxs - mins
        print(f"  bounding box [mm]:  X [{mins[0]:.1f}, {maxs[0]:.1f}] ({dims[0]:.1f}) | "
              f"Y [{mins[1]:.1f}, {maxs[1]:.1f}] ({dims[1]:.1f}) | "
              f"Z [{mins[2]:.1f}, {maxs[2]:.1f}] ({dims[2]:.1f})")

        eps = 0.5 * step
        clipped = []
        if mins[0] <= res["x_range"][0] + eps: clipped.append("Xmin")
        if maxs[0] >= res["x_range"][1] - eps: clipped.append("Xmax")
        if mins[1] <= res["y_range"][0] + eps: clipped.append("Ymin")
        if maxs[1] >= res["y_range"][1] - eps: clipped.append("Ymax")
        if maxs[2] >= res["z_range"][1] - eps: clipped.append("Zmax")
        if clipped:
            print(f"  ATTENZIONE: la ricostruzione tocca i bordi della griglia: {', '.join(clipped)}")
        else:
            print("  controllo bordi:    OK (nessun taglio su Xmin/Xmax/Ymin/Ymax/Zmax)")

    os.makedirs(out_dir, exist_ok=True)
    out_path = os.path.join(out_dir, f"carving_{res['stem']}_{res['method']}.npz")
    np.savez_compressed(
        out_path,
        voxels=res["voxels"],
        occupied=res["occupied"],
        grid_shape=res["grid_shape"],
        x_range=res["x_range"],
        y_range=res["y_range"],
        z_range=res["z_range"],
        step=np.float32(res["step"]),
    )
    print(f"  risultato salvato in: {out_path}")
    return out_path


def main():
    parser = argparse.ArgumentParser(description="Space carving - Passi 1-4")
    parser.add_argument("--videos", "--video", nargs="+", default=["data/obj01.mp4"], dest="videos")
    parser.add_argument("--poses", default="results/poses.npz")
    parser.add_argument("--calib", default="results/calibration.npz")
    parser.add_argument("--all", action="store_true", help="esegue il carving completo su tutto il video")
    parser.add_argument("--frame", type=int, default=200, help="frame da ispezionare senza --all (1 = il primo)")
    parser.add_argument("--method", default="pnp", choices=["pnp", "h"], help="pose PnP o omografia H")
    parser.add_argument("--step", type=float, default=None, help="override passo voxel [mm]")
    parser.add_argument("--z-min", type=float, default=None, help="override Zmin [mm]")
    parser.add_argument("--outside", default=None, choices=["carve", "keep"], help="politica voxel fuori immagine")
    parser.add_argument("--frame-step", type=int, default=1, help="usa 1 frame ogni N (default: 1 = tutti)")
    parser.add_argument("--out-dir", default="results/carving")
    args = parser.parse_args()

    multi_video = len(args.videos) > 1
    for video_path in args.videos:
        params = params_for(video_path)
        if args.step is not None:
            params["step"] = args.step
        if args.z_min is not None:
            params["z_range"] = (args.z_min, params["z_range"][1])
        if args.outside is not None:
            params["outside_policy"] = args.outside

        poses_path = resolve_poses_path(video_path, args.poses, multi_video=multi_video)

        if args.all:
            res = carve_video(
                video_path, poses_path, args.calib, params,
                method=args.method, frame_step=args.frame_step,
            )
            summarize_and_save_carving(res, args.out_dir)
        else:
            inspect_single_frame(
                video_path, poses_path, args.calib,
                frame_number=args.frame, method=args.method,
                params=params, out_dir="results/carving_debug",
            )


if __name__ == "__main__":
    main()