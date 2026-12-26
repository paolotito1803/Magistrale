import argparse
import json
from pathlib import Path

import cv2
import numpy as np


def make_chessboard_object_points(cols, rows, square_size=1.0):
    """Genera la griglia 3D (rows*cols, 3) sul piano Z=0 della scacchiera.

    Nota per l'orale: K, dist e l'errore di riproiezione in pixel sono
    invarianti rispetto a square_size; la scala influisce solo su tvecs.
    """
    grid_y, grid_x = np.mgrid[0:rows, 0:cols]
    objp = np.zeros((rows * cols, 3), dtype=np.float32)
    objp[:, 0] = grid_x.ravel() * float(square_size)
    objp[:, 1] = grid_y.ravel() * float(square_size)
    return objp


def compute_per_view_errors(objpoints, imgpoints, rvecs, tvecs, K, dist):
    """Calcola l'errore RMS di riproiezione [px] per ogni singola vista valida."""
    errors = []
    for objp, imgp, rvec, tvec in zip(objpoints, imgpoints, rvecs, tvecs):
        proj, _ = cv2.projectPoints(objp, rvec, tvec, K, dist)
        diff = imgp.reshape(-1, 2) - proj.reshape(-1, 2)
        rms = float(np.sqrt(np.mean(np.sum(diff ** 2, axis=1))))
        errors.append(rms)
    return np.array(errors, dtype=np.float64)


def save_calibration_check(frame, corners, pattern_size, K, dist, out_path):
    """Salva un confronto affiancato tra frame originale (con corner) e undistorted."""
    orig = frame.copy()
    cv2.drawChessboardCorners(orig, pattern_size, corners, True)

    # Usa K come newCameraMatrix per restare coerenti con marker.py e pose.py
    undist = cv2.undistort(frame, K, dist, None, K)

    cv2.putText(orig, "Originale + corner rilevati", (16, 36),
                cv2.FONT_HERSHEY_SIMPLEX, 0.9, (0, 0, 0), 4)
    cv2.putText(orig, "Originale + corner rilevati", (16, 36),
                cv2.FONT_HERSHEY_SIMPLEX, 0.9, (0, 255, 255), 2)
    cv2.putText(undist, "Undistorted (newCameraMatrix = K)", (16, 36),
                cv2.FONT_HERSHEY_SIMPLEX, 0.9, (0, 0, 0), 4)
    cv2.putText(undist, "Undistorted (newCameraMatrix = K)", (16, 36),
                cv2.FONT_HERSHEY_SIMPLEX, 0.9, (0, 255, 0), 2)

    combined = np.hstack((orig, undist))
    # Riduce leggermente se l'immagine affiancata e' molto larga
    if combined.shape[1] > 1920:
        scale = 1920.0 / combined.shape[1]
        combined = cv2.resize(combined, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(out_path), combined)


def collect_chessboard_views(
    video_path,
    pattern_size,
    objp,
    target_samples=45,
    min_views=20,
    max_views=60,
    show_debug=False,
):
    """Raccoglie in modo automatico viste della scacchiera distribuite nel video."""
    cap = cv2.VideoCapture(str(video_path))
    if not cap.isOpened():
        raise RuntimeError(f"Impossibile aprire il video di calibrazione: {video_path}")

    width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
    height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    tot_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    cap.release()

    criteria = (cv2.TERM_CRITERIA_EPS + cv2.TERM_CRITERIA_MAX_ITER, 30, 0.001)
    cb_flags = (
        cv2.CALIB_CB_ADAPTIVE_THRESH
        | cv2.CALIB_CB_NORMALIZE_IMAGE
        | cv2.CALIB_CB_FAST_CHECK
    )

    step1 = max(1, tot_frames // max(1, target_samples)) if tot_frames > 0 else 30
    steps = [step1]
    if step1 > 1:
        step2 = max(1, step1 // 3)
        if step2 < step1:
            steps.append(step2)
        if step2 > 1:
            steps.append(1)

    collected = []  # lista di tuple (frame_idx, corners)
    checked_indices = set()
    sample_frame = None
    sample_corners = None

    if show_debug:
        cv2.namedWindow("calibration_debug", cv2.WINDOW_NORMAL)

    for pass_idx, step in enumerate(steps, start=1):
        if len(collected) >= min_views and pass_idx > 1:
            break

        cap = cv2.VideoCapture(str(video_path))
        frame_idx = 0
        found_this_pass = 0

        while True:
            ok, frame = cap.read()
            if not ok:
                break
            frame_idx += 1

            if (frame_idx - 1) % step != 0 or frame_idx in checked_indices:
                continue
            checked_indices.add(frame_idx)

            gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
            found, corners = cv2.findChessboardCorners(gray, pattern_size, flags=cb_flags)
            if not found:
                continue

            # Raffinamento sub-pixel degli angoli interni della scacchiera
            corners_sub = cv2.cornerSubPix(gray, corners, (11, 11), (-1, -1), criteria)
            collected.append((frame_idx, corners_sub))
            found_this_pass += 1

            if sample_frame is None:
                sample_frame = frame.copy()
                sample_corners = corners_sub.copy()

            if show_debug:
                vis = frame.copy()
                cv2.drawChessboardCorners(vis, pattern_size, corners_sub, True)
                cv2.putText(
                    vis,
                    f"Pass {pass_idx} | Frame {frame_idx} | Viste={len(collected)}",
                    (16, 36),
                    cv2.FONT_HERSHEY_SIMPLEX,
                    0.8,
                    (0, 255, 0),
                    2,
                )
                cv2.imshow("calibration_debug", vis)
                key = cv2.waitKey(1) & 0xFF
                if key == ord("q"):
                    break

        cap.release()
        print(f"Pass {pass_idx} (step={step}): +{found_this_pass} viste valide (totale={len(collected)})")
        if len(collected) >= min_views:
            break

    if show_debug:
        cv2.destroyAllWindows()

    # Ordina cronologicamente e, se troppe viste, sottocampiona in modo uniforme
    collected.sort(key=lambda item: item[0])
    if len(collected) > max_views:
        keep_idx = np.linspace(0, len(collected) - 1, max_views, dtype=int)
        collected = [collected[i] for i in keep_idx]

    frame_indices = [item[0] for item in collected]
    imgpoints = [item[1] for item in collected]
    objpoints = [objp.copy() for _ in collected]

    return objpoints, imgpoints, frame_indices, (width, height), tot_frames, sample_frame, sample_corners


def calibrate(args):
    pattern_size = (args.cols, args.rows)
    objp = make_chessboard_object_points(args.cols, args.rows, args.square_size)

    objpoints, imgpoints, frame_indices, img_size, tot_frames, sample_frame, sample_corners = (
        collect_chessboard_views(
            video_path=args.video,
            pattern_size=pattern_size,
            objp=objp,
            target_samples=args.target_samples,
            min_views=args.min_views,
            max_views=args.max_views,
            show_debug=args.show_debug,
        )
    )

    width, height = img_size
    n_views = len(imgpoints)
    if n_views < args.min_views:
        raise RuntimeError(
            f"Trovate solo {n_views} viste valide (minimo richiesto: {args.min_views}). "
            f"Controlla percorso video o dimensioni scacchiera {pattern_size}."
        )

    # FIX: di default si fissano p1 = p2 = 0 (CALIB_ZERO_TANGENT_DIST). Il vettore resta di 5 elementi
    # [k1, k2, p1, p2, k3] ma si stimano solo i 3 termini radiali. Sui dati del progetto il modello
    # a 5 parametri liberi ha lo stesso errore di riproiezione ma e' meno stabile: due calibrazioni
    # indipendenti divergono molto di piu' (p1, p2 sono poco vincolati dalla scacchiera).
    # Per ottenere il modello completo: --no-zero-tangent
    calib_flags = cv2.CALIB_ZERO_TANGENT_DIST if args.zero_tangent else 0

    rms_error, K, dist, rvecs, tvecs = cv2.calibrateCamera(
        objpoints, imgpoints, (width, height), None, None, flags=calib_flags
    )

    per_view_errors = compute_per_view_errors(objpoints, imgpoints, rvecs, tvecs, K, dist)
    per_view_stats = {
        "mean": float(np.mean(per_view_errors)),
        "median": float(np.median(per_view_errors)),
        "min": float(np.min(per_view_errors)),
        "max": float(np.max(per_view_errors)),
        "std": float(np.std(per_view_errors)),
    }

    npz_path = Path(args.out_npz)
    json_path = Path(args.out_json)
    check_path = Path(args.out_check)
    npz_path.parent.mkdir(parents=True, exist_ok=True)
    json_path.parent.mkdir(parents=True, exist_ok=True)

    # Formato NumPy usato direttamente da marker.py e pose.py
    np.savez(
        npz_path,
        K=K,
        dist=dist,
        error=np.float64(rms_error),
        per_view_errors=per_view_errors,
        frame_indices=np.array(frame_indices, dtype=np.int32),
        width=np.int32(width),
        height=np.int32(height),
        num_views=np.int32(n_views),
        pattern_size=np.array(pattern_size, dtype=np.int32),
        zero_tangent_dist=bool(args.zero_tangent),
    )

    json_data = {
        "video": args.video,
        "image_size": [width, height],
        "frames_total_video": tot_frames,
        "pattern_size_cols_rows": [args.cols, args.rows],
        "square_size": args.square_size,
        "num_views": n_views,
        "frame_indices": frame_indices,
        "zero_tangent_dist": bool(args.zero_tangent),
        "flags": int(calib_flags),
        "K": K.tolist(),
        "dist": dist.tolist(),
        "reprojection_error_rms_px": float(rms_error),
        "per_view_error_stats_px": per_view_stats,
    }
    with open(json_path, "w", encoding="utf-8") as f:
        json.dump(json_data, f, indent=2)

    if sample_frame is not None and sample_corners is not None:
        save_calibration_check(sample_frame, sample_corners, pattern_size, K, dist, check_path)

    print("\n=== Riepilogo calibrazione ===")
    print(f"Video: {args.video} | Risoluzione: {width}x{height} | Frame totali: {tot_frames}")
    print(f"Scacchiera (angoli interni): {pattern_size} | Viste usate: {n_views}")
    print(f"Modello distorsione: {'3 radiali (p1=p2=0)' if args.zero_tangent else '5 parametri (k1,k2,p1,p2,k3)'}")
    print(f"K =\n{K}")
    print(f"dist = {dist.ravel()}")
    print(f"RMS globale [px]: {rms_error:.4f}")
    print(
        f"RMS per vista [px]: min={per_view_stats['min']:.4f} | "
        f"mediana={per_view_stats['median']:.4f} | max={per_view_stats['max']:.4f}"
    )
    print(f"Salvati: {npz_path}, {json_path}, {check_path}")