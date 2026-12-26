import argparse
from pathlib import Path

import cv2
import numpy as np

VERTEX_LABELS = ["A", "E", "D", "C", "B"]


def create_marker_3d():
    """Costruisce le coordinate 3D [mm] dei 24 marker radiali (passo 15° orario).

    IMPORTANTE: l'ordine dei vertici e' [A, E, D, C, B] per combaciare con:
      1. correct_contours() che forza area orientata < 0 in coordinate immagine
         (x a destra, y in basso) -> verso antiorario nel piano XY visto da +Z;
      2. sorting_vertexes() che ruota il poligono portando il vertice concavo A in indice 0.

    Con questo ordine e con -15° per indice il sistema di riferimento e' quello del testo:
    Z esce dal foglio e la camera si trova a Z > 0 (verificato con solvePnP).
    """
    vertices_0 = np.array(
        [
            [70.0, 0.0, 0.0],  # A (concavo)
            [65.0, -5.0, 0.0],  # E
            [98.0, -5.0, 0.0],  # D
            [98.0, 5.0, 0.0],  # C
            [65.0, 5.0, 0.0],  # B
        ],
        dtype=np.float32,
    )

    dots_0 = np.array(
        [
            [75.0, 0.0, 0.0],  # D1 (bit 0, piu' vicino ad A)
            [79.5, 0.0, 0.0],  # D2 (bit 1)
            [84.0, 0.0, 0.0],  # D3 (bit 2)
            [88.5, 0.0, 0.0],  # D4 (bit 3)
            [93.0, 0.0, 0.0],  # D5 (bit 4, piu' esterno)
        ],
        dtype=np.float32,
    )

    markers = {}
    for i in range(24):
        # Incrementi di 15° in senso orario attorno all'asse Z uscente
        theta = np.deg2rad(-i * 15.0)
        c, s = np.cos(theta), np.sin(theta)
        R = np.array(
            [
                [c, -s, 0.0],
                [s, c, 0.0],
                [0.0, 0.0, 1.0],
            ],
            dtype=np.float32,
        )
        markers[i] = {
            "vert": (vertices_0 @ R.T).astype(np.float32),
            "dots": (dots_0 @ R.T).astype(np.float32),
        }

    return markers


def correct_contours(candidates, min_sin_angle=0.05):
    """Filtra poligoni a 5 vertici verificando verso e singolo vertice concavo.

    In coordinate immagine (x destra, y basso) e con area orientata < 0,
    un angolo concavo ha prodotto vettoriale cross(e1, e2) > 0.
    """
    valid = []
    rejected = []

    for c in candidates:
        area = cv2.contourArea(c, oriented=True)
        if area == 0:
            rejected.append(c.reshape(5, 2).astype(np.int32))
            continue

        pts = c.reshape(5, 2).astype(np.float32)
        if area > 0:
            pts = pts[::-1].copy()

        concave_candidates = []
        degenerate = False

        for k in range(5):
            pt_prev = pts[(k - 1) % 5]
            pt_curr = pts[k]
            pt_next = pts[(k + 1) % 5]

            e1 = pt_curr - pt_prev
            e2 = pt_next - pt_curr

            cross = e1[0] * e2[1] - e1[1] * e2[0]
            denom = float(np.linalg.norm(e1) * np.linalg.norm(e2))
            if denom == 0.0:
                degenerate = True
                break

            sin_angle = cross / denom
            if abs(sin_angle) < min_sin_angle:
                degenerate = True
                break
            if sin_angle > 0.0:
                concave_candidates.append(k)

        if not degenerate and len(concave_candidates) == 1:
            valid.append((pts, concave_candidates[0]))
        else:
            rejected.append(pts.astype(np.int32))

    return valid, rejected


def sorting_vertexes(valid_markers):
    """Ruota ogni poligono portando il vertice concavo A in posizione 0 -> [A, E, D, C, B]."""
    sorted_markers = []
    for pts, idx in valid_markers:
        ordered = np.roll(pts, -idx, axis=0).astype(np.float32)
        sorted_markers.append(ordered)
    return sorted_markers


# FIX: finestra di default (5, 5) invece di (3, 3): con (3, 3) i vertici restavano poco precisi
def refine_corners(gray, sorted_markers, win_size=(5, 5), zero_zone=(-1, -1)):
    """Raffina i 5 vertici di ciascun marker a precisione sub-pixel."""
    refined_markers = []
    shifts = []
    criteria = (cv2.TERM_CRITERIA_EPS + cv2.TERM_CRITERIA_MAX_ITER, 30, 0.001)

    for pts in sorted_markers:
        points = np.ascontiguousarray(pts, dtype=np.float32).reshape(-1, 1, 2).copy()
        cv2.cornerSubPix(gray, points, win_size, zero_zone, criteria)
        refined = points.reshape(5, 2)
        shifts.append(np.linalg.norm(refined - pts, axis=1))
        refined_markers.append(refined)

    return refined_markers, shifts


def decode_marker(
        gray,
        refined_markers,
        W=200,
        H=50,
        dot_ts=(0.303, 0.439, 0.576, 0.712, 0.848),
        patch_r=4,
        min_contrast=60,
):
    """Rettifica il rettangolo [E, D, C, B] e decodifica l'ID binario a 5 bit.

    Posizioni normalizzate dot_ts = (x_dot - 65) / (98 - 65) per x = [75, 79.5, 84, 88.5, 93] mm.
    Convenzione progetto: puntino bianco (cerchio presente, m > thresh) = 0;
    puntino nero (cerchio assente, m <= thresh) = 1.
    """
    dst = np.array(
        [
            [0, H - 1],  # E
            [W - 1, H - 1],  # D
            [W - 1, 0],  # C
            [0, 0],  # B
        ],
        dtype=np.float32,
    )

    cy = H // 2
    results = []
    debug_rows = []

    for pts in refined_markers:
        src = pts[1:5].astype(np.float32)  # [E, D, C, B]
        H_mat = cv2.getPerspectiveTransform(src, dst)
        strip = cv2.warpPerspective(gray, H_mat, (W, H))

        # Il 15° percentile della zona interna cade sempre sul nero della marca
        # (anche nel marker 0 che ha tutti e 5 i cerchi bianchi, che occupano ~18% dell'area)
        inner = strip[6: H - 6, int(0.20 * W): W - 6]
        v_bg = float(np.percentile(inner, 15))
        thresh = v_bg + min_contrast

        bits = []
        means = []
        row_vis = cv2.cvtColor(strip, cv2.COLOR_GRAY2BGR)

        for t in dot_ts:
            cx = int(round(t * (W - 1)))
            patch = strip[
                max(0, cy - patch_r): min(H, cy + patch_r + 1),
                max(0, cx - patch_r): min(W, cx + patch_r + 1),
            ]
            m = float(patch.mean())
            b = 0 if m > thresh else 1
            means.append(round(m))
            bits.append(b)

            # Verde = 0 (cerchio bianco rilevato), Rosso = 1 (nero/assente)
            color = (0, 255, 0) if b == 0 else (0, 0, 255)
            cv2.rectangle(
                row_vis,
                (cx - patch_r, cy - patch_r),
                (cx + patch_r, cy + patch_r),
                color,
                1,
            )

        # bit 0 = D1 (piu' vicino al vertice concavo A)
        marker_id = sum(b << k for k, b in enumerate(bits))
        results.append((marker_id, bits, means, v_bg))

        row_vis = cv2.copyMakeBorder(
            row_vis, 0, 0, 0, 270, cv2.BORDER_CONSTANT, value=(30, 30, 30)
        )
        cv2.putText(
            row_vis,
            f"ID={marker_id:2d} {bits} bg={v_bg:.0f}",
            (W + 8, 20),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.45,
            (255, 255, 255),
            1,
        )
        cv2.putText(
            row_vis,
            f"m={means}",
            (W + 8, 39),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.40,
            (200, 200, 200),
            1,
        )
        debug_rows.append(row_vis)

    mosaic = np.vstack(debug_rows) if debug_rows else None
    return results, mosaic


def filter_inconsistent_marks(cands, markers, ransac_thr=5.0, max_mark_err=8.0):
    """Scarta le marche i cui vertici non sono coerenti con le altre.

    Un poligono sull'oggetto (o sulla tazza) puo' avere 5 vertici, un vertice concavo e persino
    decodificarsi con un ID valido e non ancora visto: non e' un duplicato e passa i controlli
    precedenti, ma rovina la posa. Tutte le marche vere stanno sullo stesso piano, quindi i
    loro vertici devono essere spiegati da UNA sola omografia (piano del marker -> immagine).
    Si stima l'omografia con RANSAC e si scartano le marche con errore RMS > max_mark_err [px].

    cands: lista di (pts 5x2, marker_id). Restituisce (accettate, scartate) con
    scartate = lista di (pts, marker_id, "INC").
    max_mark_err <= 0 disattiva il controllo; servono almeno 3 marche per poterlo fare.
    """
    if max_mark_err is None or max_mark_err <= 0 or len(cands) < 3:
        return cands, []

    obj_xy = np.vstack([markers[mid]["vert"][:, :2] for _, mid in cands]).astype(np.float32)
    img = np.vstack([pts for pts, _ in cands]).astype(np.float32)

    H_plane, _ = cv2.findHomography(obj_xy, img, cv2.RANSAC, ransac_thr)
    if H_plane is None:
        return cands, []

    proj = cv2.perspectiveTransform(obj_xy.reshape(-1, 1, 2), H_plane).reshape(-1, 2)
    err = np.linalg.norm(proj - img, axis=1).reshape(-1, 5)
    mark_err = np.sqrt((err ** 2).mean(axis=1))

    accepted, rejected = [], []
    for (pts, mid), e in zip(cands, mark_err):
        if e <= max_mark_err:
            accepted.append((pts, mid))
        else:
            rejected.append((pts, mid, "INC"))
    return accepted, rejected


def detect_markers_frame(
        frame_gray,
        markers,
        use_adaptive=True,  # FIX: soglia adattiva di default (localizza meglio i bordi di Otsu globale)
        block_size=31,
        C=7,
        min_area=200,
        max_area=20000,
        eps_factor=0.025,
        win_size=(5, 5),  # FIX: era (3, 3)
        min_contrast=60,
        patch_r=4,
        max_mark_err=8.0,  # FIX: scarta marche incoerenti con le altre (0 = controllo disattivato)
):
    """Esegue la pipeline completa di rilevamento, decodifica e validazione su 1 frame."""
    if use_adaptive:
        bs = int(block_size)
        if bs < 3:
            bs = 3
        if bs % 2 == 0:
            bs += 1
        mask = cv2.adaptiveThreshold(
            frame_gray,
            255,
            cv2.ADAPTIVE_THRESH_GAUSSIAN_C,
            cv2.THRESH_BINARY_INV,
            bs,
            C,
        )
    else:
        _, mask = cv2.threshold(
            frame_gray, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU
        )

    # RETR_CCOMP + "nessun genitore" (hierarchy[0][i][3] == -1): i marker sono "isole" dentro il buco
    # della grande regione scura, RETR_EXTERNAL non li restituirebbe. I fori (i puntini) si saltano.
    contours, hierarchy = cv2.findContours(
        mask, cv2.RETR_CCOMP, cv2.CHAIN_APPROX_SIMPLE
    )

    approved_area = []
    candidates = []
    if hierarchy is not None:
        for i, c in enumerate(contours):
            if hierarchy[0][i][3] != -1:
                continue
            area = cv2.contourArea(c)
            if min_area <= area <= max_area:
                approved_area.append(c)
                peri = cv2.arcLength(c, True)
                approx = cv2.approxPolyDP(c, eps_factor * peri, True)
                if len(approx) == 5:
                    candidates.append(approx)

    valid_markers, rejected_geo = correct_contours(candidates)
    sorted_markers = sorting_vertexes(valid_markers)
    refined_markers, shifts = refine_corners(frame_gray, sorted_markers, win_size=win_size)
    decoded, strip_mosaic = decode_marker(
        frame_gray,
        refined_markers,
        patch_r=patch_r,
        min_contrast=min_contrast,
    )

    # --- Punto 8: reset e validazione range [0..23] + esclusione di tutti i duplicati ---
    obj_pts = []
    img_pts = []
    seen_ids = set()
    rejected_decoded = []  # (pts, marker_id, reason)

    ids = [r[0] for r in decoded]
    duplicate_ids = {mid for mid in ids if ids.count(mid) > 1}

    valid_ids = []  # (pts, marker_id) con ID valido e non duplicato
    for pts, (marker_id, _, _, _) in zip(refined_markers, decoded):
        if not (0 <= marker_id <= 23):
            rejected_decoded.append((pts, marker_id, "OOR"))
            continue
        if marker_id in duplicate_ids:
            rejected_decoded.append((pts, marker_id, "DUP"))
            continue
        valid_ids.append((pts, marker_id))

    # FIX: controllo di coerenza geometrica (vedi filter_inconsistent_marks)
    accepted_markers, rejected_inc = filter_inconsistent_marks(
        valid_ids, markers, max_mark_err=max_mark_err
    )
    rejected_decoded.extend(rejected_inc)

    for pts, marker_id in accepted_markers:
        seen_ids.add(marker_id)
        obj_pts.extend(markers[marker_id]["vert"])
        img_pts.extend(pts.astype(np.float32))

    obj_pts_arr = np.asarray(obj_pts, dtype=np.float32).reshape(-1, 3)
    img_pts_arr = np.asarray(img_pts, dtype=np.float32).reshape(-1, 2)

    return {
        "obj_pts": obj_pts_arr,
        "img_pts": img_pts_arr,
        "seen_ids": seen_ids,
        "accepted_markers": accepted_markers,
        "rejected_geo": rejected_geo,
        "rejected_decoded": rejected_decoded,
        "approved_area": approved_area,
        "mask": mask,
        "strip_mosaic": strip_mosaic,
        "shifts": shifts,
    }


def draw_debug_frame(frame_undist, det, frame_idx, tot_frames):
    """Disegna su una copia del frame marker accettati, vertici A-E-D-C-B, ID e scarti."""
    debug_img = frame_undist.copy()

    # Giallo sottile: contorni che hanno passato il filtro area
    cv2.drawContours(debug_img, det["approved_area"], -1, (0, 255, 255), 1)

    # Rosso: candidati a 5 vertici scartati geometricamente
    for rej in det["rejected_geo"]:
        cv2.polylines(debug_img, [rej], True, (0, 0, 255), 2)

    # Arancione: decodificati ma scartati per ID fuori range o duplicato
    for pts, marker_id, reason in det["rejected_decoded"]:
        cv2.polylines(debug_img, [pts.astype(np.int32)], True, (0, 140, 255), 2)
        center = np.round(pts.mean(axis=0)).astype(np.int32)
        pos = (int(center[0]) - 24, int(center[1]) + 5)
        tag = f"{marker_id}({reason})"
        cv2.putText(debug_img, tag, pos, cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 0, 0), 3)
        cv2.putText(debug_img, tag, pos, cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 140, 255), 1)

    # Verde: marker accettati e raccolti in obj_pts / img_pts
    for pts, marker_id in det["accepted_markers"]:
        cv2.polylines(debug_img, [pts.astype(np.int32)], True, (0, 255, 0), 2)
        for k, label in enumerate(VERTEX_LABELS):
            p = tuple(np.round(pts[k]).astype(np.int32))
            # A magenta, E ciano, D/C/B bianchi
            color = (255, 0, 255) if k == 0 else (255, 255, 0) if k == 1 else (255, 255, 255)
            cv2.circle(debug_img, p, 3, color, -1)
            cv2.putText(
                debug_img, label, (p[0] + 4, p[1] - 4),
                cv2.FONT_HERSHEY_SIMPLEX, 0.35, color, 1,
            )

        center = np.round(pts.mean(axis=0)).astype(np.int32)
        pos = (int(center[0]) - 10, int(center[1]) + 5)
        cv2.putText(debug_img, str(marker_id), pos, cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 0, 0), 3)
        cv2.putText(debug_img, str(marker_id), pos, cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 255, 255), 1)

    hud = (
        f"Frame {frame_idx}/{tot_frames} | ok={len(det['seen_ids'])} "
        f"({len(det['obj_pts'])} pts) | rej_geo={len(det['rejected_geo'])} | "
        f"rej_id={len(det['rejected_decoded'])}"
    )
    cv2.putText(debug_img, hud, (12, 28), cv2.FONT_HERSHEY_SIMPLEX, 0.65, (0, 0, 0), 4)
    cv2.putText(debug_img, hud, (12, 28), cv2.FONT_HERSHEY_SIMPLEX, 0.65, (255, 255, 255), 1)
    return debug_img


def debug_markers_3d(markers):
    """Controllo visivo top-view (piano XY) di raggiera, verso orario e puntini D1..D5."""
    print("Totale marker:", len(markers))
    print("Shape vert/dots marker 0:", markers[0]["vert"].shape, markers[0]["dots"].shape)
    for i in [0, 1, 12, 23]:
        v = markers[i]["vert"]
        lengths = [np.linalg.norm(v[(k + 1) % 5] - v[k]) for k in range(5)]
        print(f"ID {i:02d} -> lati [A-E, E-D, D-C, C-B, B-A]:", np.round(lengths, 2))

    canvas = np.full((800, 800, 3), 255, dtype=np.uint8)
    center, scale = np.array([400, 400]), 3.3

    # Assi X (rosso) e Y (verde)
    cv2.arrowedLine(canvas, (400, 400), (580, 400), (0, 0, 255), 2, tipLength=0.05)
    cv2.arrowedLine(canvas, (400, 400), (400, 220), (0, 180, 0), 2, tipLength=0.05)
    cv2.putText(canvas, "X", (586, 405), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 0, 255), 2)
    cv2.putText(canvas, "Y", (392, 212), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 180, 0), 2)

    for i, m in markers.items():
        pts = np.round(center + m["vert"][:, :2] * scale * np.array([1, -1])).astype(np.int32)
        color = (0, 0, 255) if i == 0 else (255, 0, 0) if i == 1 else (0, 0, 0)
        cv2.polylines(canvas, [pts], True, color, 1)
        cv2.circle(canvas, tuple(pts[0]), 3, (255, 0, 255), -1)  # A in magenta
        for d in m["dots"]:
            dp = tuple(np.round(center + d[:2] * scale * np.array([1, -1])).astype(np.int32))
            cv2.circle(canvas, dp, 2, (120, 120, 120), -1)
        label_pos = tuple(np.round(pts[2:4].mean(axis=0)).astype(np.int32))
        cv2.putText(canvas, str(i), label_pos, cv2.FONT_HERSHEY_SIMPLEX, 0.4, color, 1)

    cv2.imshow("markers_3d_top_view", canvas)
    cv2.waitKey(0)
    cv2.destroyAllWindows()


def marker(args):
    markers = create_marker_3d()
    if args.debug_3d:
        debug_markers_3d(markers)
        return

    with np.load(args.calib) as data:
        K = data["K"].astype(np.float64)
        dist = data["dist"].astype(np.float64)
        calib_w = int(data["width"]) if "width" in data else None
        calib_h = int(data["height"]) if "height" in data else None

    video = cv2.VideoCapture(args.video)
    if not video.isOpened():
        raise RuntimeError(f"Impossibile aprire il video: {args.video}")

    height = int(video.get(cv2.CAP_PROP_FRAME_HEIGHT))
    width = int(video.get(cv2.CAP_PROP_FRAME_WIDTH))
    tot_frame = int(video.get(cv2.CAP_PROP_FRAME_COUNT))

    if calib_w is not None and calib_h is not None and (width != calib_w or height != calib_h):
        print(
            f"[ATTENZIONE] Risoluzione video ({width}x{height}) diversa dalla calibrazione "
            f"({calib_w}x{calib_h})!"
        )

    map1, map2 = cv2.initUndistortRectifyMap(
        K, dist, None, K, (width, height), cv2.CV_16SC2
    )

    show_debug = not args.no_debug
    step_mode = args.step

    if show_debug:
        cv2.namedWindow("mask", cv2.WINDOW_NORMAL)
        cv2.namedWindow("candidates", cv2.WINDOW_NORMAL)
        cv2.namedWindow("decoded_strips", cv2.WINDOW_NORMAL)

    num_frame = 0
    accepted_counts = []
    frames_with_dup = 0
    frames_with_oor = 0
    frames_with_inc = 0

    try:
        while True:
            ok, frame = video.read()
            if not ok:
                if num_frame < tot_frame:
                    print("Lettura frame interrotta prematuramente.")
                else:
                    print("Fine video.")
                break
            num_frame += 1

            frame_undistorted = cv2.remap(frame, map1, map2, cv2.INTER_LINEAR)
            frame_gray = cv2.cvtColor(frame_undistorted, cv2.COLOR_BGR2GRAY)

            det = detect_markers_frame(
                frame_gray,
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

            accepted_counts.append(len(det["seen_ids"]))
            dups = sorted({mid for _, mid, reason in det["rejected_decoded"] if reason == "DUP"})
            oors = sorted({mid for _, mid, reason in det["rejected_decoded"] if reason == "OOR"})
            incs = sorted({mid for _, mid, reason in det["rejected_decoded"] if reason == "INC"})
            if incs:
                frames_with_inc += 1
            if dups:
                frames_with_dup += 1
            if oors:
                frames_with_oor += 1

            if det["shifts"]:
                all_shifts = np.concatenate(det["shifts"])
                shift_info = f"avg_shift={all_shifts.mean():.2f}px | max_shift={all_shifts.max():.2f}px"
            else:
                shift_info = "no markers"

            dup_info = f" | DUP={dups}" if dups else ""
            oor_info = f" | OOR={oors}" if oors else ""
            inc_info = f" | INC={incs}" if incs else ""
            print(
                f"Frame {num_frame}/{tot_frame} | accepted={len(det['seen_ids'])} "
                f"({len(det['obj_pts'])} pts) | rej_geo={len(det['rejected_geo'])} | "
                f"rej_id={len(det['rejected_decoded'])} | {shift_info} | "
                f"ids={sorted(det['seen_ids'])}{dup_info}{oor_info}{inc_info}"
            )

            if show_debug:
                debug_img = draw_debug_frame(frame_undistorted, det, num_frame, tot_frame)
                cv2.imshow("mask", det["mask"])
                cv2.imshow("candidates", debug_img)

                if det["strip_mosaic"] is not None:
                    cv2.imshow("decoded_strips", det["strip_mosaic"])
                else:
                    empty_mosaic = np.zeros((50, 470, 3), dtype=np.uint8)
                    cv2.putText(
                        empty_mosaic, "no valid markers", (12, 30),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.55, (180, 180, 180), 1,
                    )
                    cv2.imshow("decoded_strips", empty_mosaic)

                key = cv2.waitKey(0 if step_mode else 1) & 0xFF
                if key == ord("q"):
                    print("Uscita manuale ('q').")
                    break
                if key == ord(" "):
                    step_mode = not step_mode

            if args.max_frames is not None and num_frame >= args.max_frames:
                print(f"Raggiunto limite di test: max_frames={args.max_frames}.")
                break
    finally:
        video.release()
        if show_debug:
            cv2.destroyAllWindows()

    if accepted_counts:
        arr = np.array(accepted_counts, dtype=np.float64)
        print("\n=== Riepilogo marker ===")
        print(f"Frame analizzati: {num_frame}/{tot_frame}")
        print(f"Marker accettati/frame: media={arr.mean():.2f} | min={arr.min():.0f} | max={arr.max():.0f}")
        print(f"Frame con DUP: {frames_with_dup} | Frame con OOR: {frames_with_oor} | "
              f"Frame con INC (marche incoerenti scartate): {frames_with_inc}")