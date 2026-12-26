import cv2
import numpy as np


def create_marker_3d():
    #real initial position

    # vertices of the marker
    vertices_0 = np.array([
        [0.0, 0.0, 0.0], # A
        [0.0, 0.0, 0.0], # B
        [0.0, 0.0, 0.0], # C
        [0.0, 0.0, 0.0], # D
        [0.0, 0.0, 0.0]  # E
    ], dtype=np.float32)

    # dots of the marker
    dots_0 = np.array([
        [0.0, 0.0, 0.0], # D1
        [0.0, 0.0, 0.0], # D2
        [0.0, 0.0, 0.0], # D3
        [0.0, 0.0, 0.0], # D4
        [0.0, 0.0, 0.0]  # D5
    ], dtype=np.float32)

    markers = {}

    for i in range(24):
        theta = np.deg2rad(-i * 15.0)
        # find the new position of vertices and dots
        cosine = np.cos(theta)
        sin = np.sin(theta)
        R = np.array([
            [cosine, -sin, 0.0],
            [sin, cosine, 0.0],
            [0.0, 0.0, 1.0]
        ], dtype=np.float32)

        markers[i] = {
            "vert" : vertices_0 @ R.T,
            "dots" : dots_0 @ R.T
        }
    return markers

def correct_contours(candidates):
    rejected = [] # rejected polygons
    valid = []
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
            denom = np.linalg.norm(e1) * np.linalg.norm(e2)
            if denom == 0:
                degenerate = True
                break
            # Normalization
            sin_angle = cross / denom
            if abs(sin_angle) < 0.05:
                degenerate = True
                break
            if sin_angle > 0:
                concave_candidates.append(k)

        if degenerate == False and len(concave_candidates) == 1:
            valid.append((pts, concave_candidates[0]))
        else:
            rejected.append(pts.astype(np.int32))
    return valid, rejected


def sorting_vertexes(valid_markers):
    sorted_markers = []
    for pts, idx in valid_markers:
        ordered = np.roll(pts, -idx, axis = 0)
        sorted_markers.append(ordered)

    return sorted_markers


def refine_corners(gray, sorted_markers, win_size=(3, 3), zero_zone=(-1, -1)):
    shifts = []
    refined_markers = []
    criteria = (cv2.TERM_CRITERIA_EPS + cv2.TERM_CRITERIA_MAX_ITER, 30, 0.001)
    for pts in sorted_markers:
        points = np.ascontiguousarray(pts, dtype=np.float32).reshape(-1, 1, 2).copy()
        cv2.cornerSubPix(gray, points, win_size, zero_zone, criteria)
        refined = points.reshape(5, 2)

        shift = np.linalg.norm(refined - pts, axis=1)
        shifts.append(shift)
        refined_markers.append(refined)

    return refined_markers, shifts

def decode_marker(gray, reined_markers, W=200, H=50, dot_ts=(0.29, 0.44, 0.58, 0.72, 0.87), patch_r=4, min_contrast=60):
    dst = np.array([
        [0, H - 1],
        [W - 1, H - 1],
        [W- 1, 0],
        [0, 0]
    ], dtype=np.float32)

    cy = H // 2
    results = []
    debug_rows = []

    for pts in reined_markers:
        src = pts[1:5].astype(np.float32)
        H_mat = cv2.getPerspectiveTransform(src, dst)
        strip = cv2.warpPerspective(gray, H_mat, (W, H))

        inner = strip[6:H - 6, int(0.20 * W):W - 6]
        v_bg = float(np.percentile(inner, 15))
        thresh = v_bg + min_contrast

        bits = []
        means = []
        row_vis = cv2.cvtColor(strip, cv2.COLOR_GRAY2BGR)

        for t in dot_ts:
            cx = int(round(t * (W - 1)))
            patch = strip[max(0, cy - patch_r):min(H, cy + patch_r + 1),
            max(0, cx - patch_r):min(W, cx + patch_r + 1)]
            m = float(patch.mean())
            b = 1 if m > thresh else 0
            means.append(round(m))
            bits.append(b)

            color = (0, 255, 0) if b == 1 else (0, 0, 255)
            cv2.rectangle(row_vis, (cx - patch_r, cy - patch_r),
                          (cx + patch_r, cy + patch_r), color, 1)

        marker_id = sum(b << k for k, b in enumerate(bits))  # bit 0 = vicino ad A
        results.append((marker_id, bits, means, v_bg))


        row_vis = cv2.copyMakeBorder(row_vis, 0, 0, 0, 260, cv2.BORDER_CONSTANT, value=(30, 30, 30))
        txt = f"ID={marker_id:2d} {bits} bg={v_bg:.0f}"
        cv2.putText(row_vis, txt, (W + 8, 20), cv2.FONT_HERSHEY_SIMPLEX, 0.45, (255, 255, 255), 1)
        cv2.putText(row_vis, f"m={means}", (W + 8, 39), cv2.FONT_HERSHEY_SIMPLEX, 0.40, (200, 200, 200), 1)
        debug_rows.append(row_vis)

    mosaic = np.vstack(debug_rows) if debug_rows else None
    return results, mosaic

def marker():

    with np.load('../results/calibration.npz') as data:
        K = data['K']
        dist = data['dist']

    video = cv2.VideoCapture('../data/obj01.mp4')

    if not video.isOpened():
        print("error open video")
    else:
        height = int(video.get(cv2.CAP_PROP_FRAME_HEIGHT))
        width = int(video.get(cv2.CAP_PROP_FRAME_WIDTH))
        map1, map2 = cv2.initUndistortRectifyMap(K, dist, None, K, (width, height), cv2.CV_16SC2)
        num_frame = 0
        tot_frame = int(video.get(cv2.CAP_PROP_FRAME_COUNT))
        # dist_zero is the new distortion, everything equal to 0 means no distortion
        dist_zeros = np.zeros(5)

        use_adaptive = False  # False = Otsu, True = adaptiveThreshold
        block_size = 31  # might be odd (es. 21, 31, 51)
        C = 7  # constant subtracted from the local average
        min_area = 200  # To be calibrated by printing the actual areas
        max_area = 20000  # Discard the outer disc, the box, and the backing.
        eps_factor = 0.025  # under 0.05 to not loose the symbol into A

        # creation of the markers
        markers = create_marker_3d()

        #debug_markers_3d(markers)
        cv2.namedWindow("mask", cv2.WINDOW_NORMAL)
        cv2.namedWindow("candidates", cv2.WINDOW_NORMAL)

        while True:
            ok, frame = video.read()
            if not ok:
                if num_frame < tot_frame:
                    print("failed to read the frame")
                else:
                    print("end video")
                break
            num_frame += 1

            frame_undistorted = cv2.remap(frame, map1, map2, cv2.INTER_LINEAR)

            frame_undistorted_gray = cv2.cvtColor(frame_undistorted, cv2.COLOR_BGR2GRAY)
            if use_adaptive:
                mask = cv2.adaptiveThreshold(
                    frame_undistorted_gray,
                    255,
                    cv2.ADAPTIVE_THRESH_GAUSSIAN_C,
                    cv2.THRESH_BINARY_INV,
                    block_size,
                    C,
                )
            else:
                _, mask = cv2.threshold(
                    frame_undistorted_gray, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU
                )

            # find external contours
            contours, hierarchy = cv2.findContours(
                mask, cv2.RETR_CCOMP, cv2.CHAIN_APPROX_SIMPLE
            )

            # area filter + polygonal approximation of 5 vertexes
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

            valid_markers, rejected_markers = correct_contours(candidates)
            sorted_markers = sorting_vertexes(valid_markers)
            refined_markers, shifts = refine_corners(frame_undistorted_gray, sorted_markers, win_size = (3, 3))
            decoded, strip_mosaic = decode_marker(frame_undistorted_gray, refined_markers)

            if shifts:
                all_shifts = np.concatenate(shifts)
                shift_info = (
                    f"avg_shift={all_shifts.mean():.2f}px | "
                    f"max_shift={all_shifts.max():.2f}px"
                )
            else:
                shift_info = "no markers"


            # Debug
            ids = [r[0] for r in decoded]
            duplicates = sorted({i for i in ids if ids.count(i) > 1})
            dup_info = f" | DUP={duplicates}" if duplicates else ""
            out_of_range = sorted({i for i in ids if i >= 24})
            oor_info = f" | OOR={out_of_range}" if out_of_range else ""
            print(
                f"Frame {num_frame} | valid={len(valid_markers)} | "
                f"rejected={len(rejected_markers)} | {shift_info} | "
                f"ids={sorted(ids)}{dup_info}{oor_info}"
            )

            debug_img = frame_undistorted.copy()
            cv2.drawContours(debug_img, approved_area, -1, (0, 255, 255), 1)  # giallo: area ok

            for rej in rejected_markers:
                cv2.polylines(debug_img, [rej], True, (0, 0, 255), 2)  # rosso: scartato

            labels = ["A", "B", "C", "D", "E"]
            for pts, (marker_id, _, _, _) in zip(refined_markers, decoded):
                cv2.polylines(debug_img, [pts.astype(np.int32)], True, (0, 255, 0), 2)
                for k, label in enumerate(labels):
                    p = tuple(np.round(pts[k]).astype(np.int32))
                    # A magenta, B ciano, C-D-E bianchi
                    color = (255, 0, 255) if k == 0 else (255, 255, 0) if k == 1 else (255, 255, 255)
                    cv2.circle(debug_img, p, 3, color, -1)
                    cv2.putText(debug_img, label, (p[0] + 4, p[1] - 4),
                                cv2.FONT_HERSHEY_SIMPLEX, 0.35, color, 1)

                # Disegna l'ID letto al centro del marker (bordo nero + testo giallo)
                center = np.round(pts.mean(axis=0)).astype(np.int32)
                pos = (int(center[0]) - 10, int(center[1]) + 5)
                cv2.putText(debug_img, str(marker_id), pos,
                            cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 0, 0), 3)
                cv2.putText(debug_img, str(marker_id), pos,
                            cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 255, 255), 1)

            # imshow e waitKey sui frame chiave (q per uscire)
            if num_frame in (1, 6, 51, 334):
                cv2.imshow("mask", mask)
                cv2.imshow("candidates", debug_img)
                if strip_mosaic is not None:
                    cv2.imshow("decoded_strips", strip_mosaic)
                key = cv2.waitKey(0) & 0xFF
                if key == ord("q"):
                    break


    video.release()
    cv2.destroyAllWindows()

# def debug_markers_3d(markers):
#     print("Total markers:", len(markers))  #24
#     print("Shape vert/dots marker 0:", markers[0]["vert"].shape, markers[0]["dots"].shape)  #  (5, 3)
#
#     # Lengths: A-B, B-C, C-D, D-E, E-A
#     for i in [0, 1, 12, 23]:
#         v = markers[i]["vert"]
#         lengths = [np.linalg.norm(v[(k + 1) % 5] - v[k]) for k in range(5)]
#         print(f"ID {i:02d} -> side:", np.round(lengths, 2))
#
#     # Draw (X-Y) in a whiteboard checking raggiera e verso
#     canvas = np.full((800, 800, 3), 255, dtype=np.uint8)
#     center, scale = np.array([400, 400]), 3.0
#
#     for i, m in markers.items():
#         pts = np.round(center + m["vert"][:, :2] * scale * np.array([1, -1])).astype(np.int32)
#         color = (0, 0, 255) if i == 0 else (255, 0, 0) if i == 1 else (0, 0, 0)
#         cv2.polylines(canvas, [pts], True, color, 1)
#         cv2.putText(canvas, str(i), tuple(pts[2]), cv2.FONT_HERSHEY_SIMPLEX, 0.4, color, 1)
#
#     cv2.imshow("markers_3d_top_view", canvas)
#     cv2.waitKey(0)
marker()