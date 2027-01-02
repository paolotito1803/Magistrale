import cv2
import numpy as np

VERTEX_LABELS = ["A", "E", "D", "C", "B"]


def create_marker_3d():
    """Calculates the 3D coordinates [mm] of the 24 radial markers (15° clockwise spacing).

    IMPORTANT: The vertex order is [A, E, D, C, B] to match:
      1. `correct_contours()`, which forces the oriented area to be < 0 in image coordinates
         (x to the right, y at the bottom) -> counterclockwise in the XY plane as viewed from +Z;
      2. sorting_vertexes(), which rotates the polygon so that the concave vertex A is at index 0.

    With this order and -15° per index, the reference system matches the one described in the text:
    Z extends off the sheet, and the camera is located at Z > 0 (verified with solvePnP).
    """
    vertices_0 = np.array(
        [
            [70.0, 0.0, 0.0],  # A (concave)
            [65.0, -5.0, 0.0],  # E
            [98.0, -5.0, 0.0],  # D
            [98.0, 5.0, 0.0],  # C
            [65.0, 5.0, 0.0],  # B
        ],
        dtype=np.float32,
    )

    dots_0 = np.array(
        [
            [75.0, 0.0, 0.0],  # D1 (bit 0, nearest at A)
            [79.5, 0.0, 0.0],  # D2 (bit 1)
            [84.0, 0.0, 0.0],  # D3 (bit 2)
            [88.5, 0.0, 0.0],  # D4 (bit 3)
            [93.0, 0.0, 0.0],  # D5 (bit 4, further out)
        ],
        dtype=np.float32,
    )

    markers = {}
    for i in range(24):
        # Increments of 15° clockwise around the outgoing Z-axis
        theta = np.deg2rad(-i * 15.0) # rotation angle following a clockwise orderd
        c, s = np.cos(theta), np.sin(theta)
        R = np.array(
            [
                [c, -s, 0.0],
                [s, c, 0.0],
                [0.0, 0.0, 1.0],
            ],
            dtype=np.float32,
        ) # elementary rotation matrix around Z
        markers[i] = {
            "vert": (vertices_0 @ R.T).astype(np.float32),
            "dots": (dots_0 @ R.T).astype(np.float32),
        } # calculate the position of each marker => multiplication between vertexes and R transposed and the same for dots

    return markers


def correct_contours(candidates, min_sin_angle=0.05):
    """Filter 5-vertex polygons by checking for a concave vertex.

    In image coordinates (x = right, y = bottom) and with an oriented area < 0,
    a concave vertex has a cross product (e1, e2) > 0.
    """
    valid = []
    rejected = []

    for c in candidates:
        area = cv2.contourArea(c, oriented=True)
        if area == 0:
            rejected.append(c.reshape(5, 2).astype(np.int32)) # c becomes a matrix 5 x 2
            continue

        pts = c.reshape(5, 2).astype(np.float32)
        if area > 0:
            pts = pts[::-1].copy() # invert vertex order

        concave_candidates = []
        degenerate = False

        for k in range(5):
            pt_prev = pts[(k - 1) % 5]
            pt_curr = pts[k]
            pt_next = pts[(k + 1) % 5]

            e1 = pt_curr - pt_prev # vector of inlier side
            e2 = pt_next - pt_curr # vector of outlier side

            cross = e1[0] * e2[1] - e1[1] * e2[0]
            denom = float(np.linalg.norm(e1) * np.linalg.norm(e2)) # product of side length
            if denom == 0.0: # side coincides
                degenerate = True
                break

            sin_angle = cross / denom # value of sin
            if abs(sin_angle) < min_sin_angle: # no angle founded
                degenerate = True
                break
            if sin_angle > 0.0: # founded a concave vertex
                concave_candidates.append(k)

        if not degenerate and len(concave_candidates) == 1:
            valid.append((pts, concave_candidates[0]))
        else:
            rejected.append(pts.astype(np.int32))

    return valid, rejected


def sorting_vertexes(valid_markers):
    """Rotate each polygon so that the concave vertex A moves to position 0 -> [A, E, D, C, B]."""
    sorted_markers = []
    for pts, idx in valid_markers:
        ordered = np.roll(pts, -idx, axis=0).astype(np.float32)
        sorted_markers.append(ordered)
    return sorted_markers


def refine_corners(gray, sorted_markers, win_size=(5, 5), zero_zone=(-1, -1)):
    """Refine the 5 vertices of each marker with sub-pixel precision."""
    refined_markers = []
    shifts = []
    criteria = (cv2.TERM_CRITERIA_EPS + cv2.TERM_CRITERIA_MAX_ITER, 30, 0.001)

    for pts in sorted_markers:
        points = np.ascontiguousarray(pts, dtype=np.float32).reshape(-1, 1, 2).copy()
        cv2.cornerSubPix(gray, points, win_size, zero_zone, criteria)
        refined = points.reshape(5, 2)
        shifts.append(np.linalg.norm(refined - pts, axis=1)) # diff between the original value and the refined one using the norm
        refined_markers.append(refined)

    return refined_markers, shifts


def decode_marker(gray, refined_markers, W=200, H=50, dot_ts=(0.303, 0.439, 0.576, 0.712, 0.848), patch_r=4, min_contrast=60):
    """Rectify the rectangle [E, D, C, B] and decode the 5-bit binary ID.

    Normalized positions dot_ts = (x_dot - 65) / (98 - 65) for x = [75, 79.5, 84, 88.5, 93] mm.
    Project convention: white dot (circle present, m > thresh) = 0;
    black dot (circle absent, m <= thresh) = 1.
    """
    dst = np.array(
        [
            [0, H - 1],  # E
            [W - 1, H - 1],  # D
            [W - 1, 0],  # C
            [0, 0],  # B
        ],
        dtype=np.float32,
    ) # rectangle vertexes

    cy = H // 2 # median line
    results = []
    debug_rows = []

    for pts in refined_markers:
        src = pts[1:5].astype(np.float32)  # [E, D, C, B]
        H_mat = cv2.getPerspectiveTransform(src, dst) # homography matrix of the 4 points
        strip = cv2.warpPerspective(gray, H_mat, (W, H)) # apply H_mat to the img

        # The 15th percentile of the inner area always falls within the black portion of the mark
        # (even in marker 0, which has all 5 white circles, occupying ~18% of the area)
        inner = strip[6: H - 6, int(0.20 * W): W - 6]
        v_bg = float(np.percentile(inner, 15))
        thresh = v_bg + min_contrast # threshold

        bits = []
        means = []
        row_vis = cv2.cvtColor(strip, cv2.COLOR_GRAY2BGR)

        for t in dot_ts:
            cx = int(round(t * (W - 1))) # column of strip -> center
            patch = strip[
                max(0, cy - patch_r): min(H, cy + patch_r + 1),
                max(0, cx - patch_r): min(W, cx + patch_r + 1),
            ]
            m = float(patch.mean()) # mean brightness for each pixel
            b = 0 if m > thresh else 1
            means.append(round(m))
            bits.append(b)

            # Green = 0 (white circle detected), Red = 1 (black/absent)
            color = (0, 255, 0) if b == 0 else (0, 0, 255)
            cv2.rectangle(row_vis, (cx - patch_r, cy - patch_r), (cx + patch_r, cy + patch_r), color, 1)

        # bit 0 = D1 (closest to the concave vertex A)
        marker_id = sum(b << k for k, b in enumerate(bits))
        results.append((marker_id, bits, means, v_bg))

        row_vis = cv2.copyMakeBorder(row_vis, 0, 0, 0, 270, cv2.BORDER_CONSTANT, value=(30, 30, 30)) # draw border
        cv2.putText(row_vis, f"ID={marker_id:2d} {bits} bg={v_bg:.0f}", (W + 8, 20), cv2.FONT_HERSHEY_SIMPLEX, 0.45, (255, 255, 255), 1)

        cv2.putText(row_vis, f"m={means}", (W + 8, 39), cv2.FONT_HERSHEY_SIMPLEX, 0.40, (200, 200, 200), 1)

        debug_rows.append(row_vis)

    mosaic = np.vstack(debug_rows) if debug_rows else None
    return results, mosaic


def filter_inconsistent_marks(cands, markers, ransac_thr=5.0, max_mark_err=8.0):
    """Discard the markers whose vertices are inconsistent with the others.

    A polygon on the object (or on the cup) may have 5 vertices, a concave vertex, and even
    be decoded with a valid ID that hasn’t been seen yet: it isn’t a duplicate and passes the
    previous checks, but it ruins the pose. All valid markers lie on the same plane, so
    their vertices must be described by a single homography (marker plane → image).
    The homography is estimated using RANSAC, and markers with an RMS error > max_mark_err [px] are discarded.

    cands: list of (pts 5x2, marker_id). Returns (accepted, rejected) where
    rejected = list of (pts, marker_id, “INC”).
    max_mark_err <= 0 disables the check; at least 3 markers are required for this to work.

    markers must be in the same plane => vertexes connected with the img with a unique homography
    """
    if max_mark_err is None or max_mark_err <= 0 or len(cands) < 3:
        return cands, []

    obj_xy = np.vstack([markers[mid]["vert"][:, :2] for _, mid in cands]).astype(np.float32)
    img = np.vstack([pts for pts, _ in cands]).astype(np.float32)

    # cv2.RANSAC, rather than classical least squares, is the key point: RANSAC repeatedly
    # extracts random groups of 4 point pairs, calculates a test homography, and counts how
    # many points in total fall within ransac_thr (5.0 px) of the predicted position
    H_plane, _ = cv2.findHomography(obj_xy, img, cv2.RANSAC, ransac_thr)
    if H_plane is None:
        return cands, []

    # if marker respect the global plane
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
        use_adaptive=True,  # default adaptive threshold (better at detecting edges than the global Otsu threshold)
        block_size=31,
        C=7,
        min_area=200,
        max_area=20000,
        eps_factor=0.025,
        win_size=(5, 5),
        min_contrast=60,
        patch_r=4,
        max_mark_err=8.0,  # Discard brands that are inconsistent with the others (0 = check disabled)
):
    """It performs the complete pipeline of detection, decoding, and validation on a single frame."""
    if use_adaptive:
        bs = int(block_size)
        if bs < 3:
            bs = 3
        if bs % 2 == 0:
            bs += 1
        mask = cv2.adaptiveThreshold(frame_gray, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY_INV, bs, C)
    else:
        _, mask = cv2.threshold(frame_gray, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)

    # RETR_CCOMP + “no parent” (hierarchy[0][i][3] == -1): the markers are “islands” inside the hole
    # In the large dark region, RETR_EXTERNAL would not return them. The holes (dots) are skipped.
    contours, hierarchy = cv2.findContours(mask, cv2.RETR_CCOMP, cv2.CHAIN_APPROX_SIMPLE)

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
    decoded, strip_mosaic = decode_marker(frame_gray, refined_markers, patch_r=patch_r, min_contrast=min_contrast)

    obj_pts = []
    img_pts = []
    seen_ids = set()
    rejected_decoded = []  # (pts, marker_id, reason)

    ids = [r[0] for r in decoded]
    duplicate_ids = {mid for mid in ids if ids.count(mid) > 1}

    valid_ids = []  # (pts, marker_id) with a valid, non-duplicate ID
    for pts, (marker_id, _, _, _) in zip(refined_markers, decoded):
        if not (0 <= marker_id <= 23):
            rejected_decoded.append((pts, marker_id, "OOR"))
            continue
        if marker_id in duplicate_ids:
            rejected_decoded.append((pts, marker_id, "DUP"))
            continue
        valid_ids.append((pts, marker_id))

    # Geometric consistency check (see filter_inconsistent_marks)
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
    """Draw on a copy of the accepted frame markers, vertices A-E-D-C-B, IDs, and rejects."""
    debug_img = frame_undist.copy()

    # Thin yellow: outlines that have passed the area filter
    cv2.drawContours(debug_img, det["approved_area"], -1, (0, 255, 255), 1)

    # Red: Candidates for 5 leadership positions, geometrically eliminated
    for rej in det["rejected_geo"]:
        cv2.polylines(debug_img, [rej], True, (0, 0, 255), 2)

    # Orange: Decoded but rejected due to an ID outside the range or a duplicate
    for pts, marker_id, reason in det["rejected_decoded"]:
        cv2.polylines(debug_img, [pts.astype(np.int32)], True, (0, 140, 255), 2)
        center = np.round(pts.mean(axis=0)).astype(np.int32)
        pos = (int(center[0]) - 24, int(center[1]) + 5)
        tag = f"{marker_id}({reason})"
        cv2.putText(debug_img, tag, pos, cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 0, 0), 3)
        cv2.putText(debug_img, tag, pos, cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 140, 255), 1)

    # Green: markers accepted and collected in obj_pts / img_pts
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
    """Top-view (XY plane) visual inspection of the spoke pattern, clockwise direction, and dots D1–D5."""
    print("Total markers:", len(markers))
    print("Shape vert/dots marker 0:", markers[0]["vert"].shape, markers[0]["dots"].shape)
    for i in [0, 1, 12, 23]:
        v = markers[i]["vert"]
        lengths = [np.linalg.norm(v[(k + 1) % 5] - v[k]) for k in range(5)]
        print(f"ID {i:02d} -> sides [A-E, E-D, D-C, C-B, B-A]:", np.round(lengths, 2))

    canvas = np.full((800, 800, 3), 255, dtype=np.uint8)
    center, scale = np.array([400, 400]), 3.3

    # X-axis (red) and Y-axis (green)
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
        raise RuntimeError(f"Unable to open the video: {args.video}")

    height = int(video.get(cv2.CAP_PROP_FRAME_HEIGHT))
    width = int(video.get(cv2.CAP_PROP_FRAME_WIDTH))
    tot_frame = int(video.get(cv2.CAP_PROP_FRAME_COUNT))

    if calib_w is not None and calib_h is not None and (width != calib_w or height != calib_h):
        print(
            f"[ATTENTION] Video Resolution ({width}x{height}) other than calibration "
            f"({calib_w}x{calib_h})!"
        )

    map1, map2 = cv2.initUndistortRectifyMap(K, dist, None, K, (width, height), cv2.CV_16SC2)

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
                    print("Frame reading was interrupted prematurely.")
                else:
                    print("End of video.")
                break
            num_frame += 1

            frame_undistorted = cv2.remap(frame, map1, map2, cv2.INTER_LINEAR)
            frame_gray = cv2.cvtColor(frame_undistorted, cv2.COLOR_BGR2GRAY)

            det = detect_markers_frame(frame_gray, markers, use_adaptive=args.adaptive, block_size=args.block_size,
                                       C=args.C, min_area=args.min_area, max_area=args.max_area,
                                       eps_factor=args.eps_factor, win_size=(args.win_size, args.win_size),
                                       min_contrast=args.min_contrast, max_mark_err=args.max_mark_err)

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
                print(f"Test limit reached: max_frames={args.max_frames}.")
                break
    finally:
        video.release()
        if show_debug:
            cv2.destroyAllWindows()

    if accepted_counts:
        arr = np.array(accepted_counts, dtype=np.float64)
        print("\n=== Marker Summary ===")
        print(f"Frames Analyzed: {num_frame}/{tot_frame}")
        print(f"Accepted markers/frame: media={arr.mean():.2f} | min={arr.min():.0f} | max={arr.max():.0f}")
        print(f"Frame with DUP: {frames_with_dup} | Frame with DOR: {frames_with_oor} | "
              f"Frames with INC (discarded inconsistent marks): {frames_with_inc}")