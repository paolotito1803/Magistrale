import argparse
import os

import cv2
import numpy as np

from marker import create_marker_3d, detect_markers_frame

AXIS_LENGTH = 60.0
MIN_MARKS = 4
MAX_RMS = 4.0
TRAJ_TOL = 6.0
STEP_TOL = 2.0


def load_calibration(path):
    """Used to read K from the calibration"""
    with np.load(path) as data:
        K = data["K"].astype(np.float64)
        dist = data["dist"].astype(np.float64)
    return K, dist


def read_frame(video_path, frame_number):
    cap = cv2.VideoCapture(video_path)
    if not cap.isOpened():
        raise RuntimeError(f"Impossible to open the video from {video_path}")

    frame = None
    # FIX: frame_number is an int, so we need range(...) (before: "for i in frame_number" -> TypeError)
    for _ in range(frame_number):
        ok, frame = cap.read()
        if not ok:
            cap.release()
            raise RuntimeError(f"Video has fewer than {frame_number} frames")
    cap.release()
    return frame


def undistort_gray(frame, K, dist):
    height, width = frame.shape[:2]
    # function used to remap to convert the img into a pinhole camera using K as new intrinsic matrix
    map1, map2 = cv2.initUndistortRectifyMap(K, dist, None, K, (width, height), cv2.CV_16SC2)
    undistorted = cv2.remap(frame, map1, map2, cv2.INTER_LINEAR)
    gray = cv2.cvtColor(undistorted, cv2.COLOR_BGR2GRAY)
    return undistorted, gray


# FIX: pose_pnp must receive the points (obj_pts, img_pts, K) like its callers use it. Before it took
# (K, gray) and ran the marker detection again inside: the detection is already done by the caller
# (analyze_frame / report_single_frame), so every frame would be processed twice. One function, one job.
def pose_pnp(obj_pts, img_pts, K):
    """
    Camera positioning relative to the marker using solvePnP (IPPE method, for coplanar points).

        obj_pts: (N, 3) 3D points of the marker [mm], img_pts: (N, 2) pixel points (undistorted image).
        Distortion = zeros: the image has already been undistorted with `remap`; applying it again
        would correct it twice.

        Returns (R, tvec, rvec) where X_cam = R * X_marker + t, or None if PnP fails.
    """
    dist_coeff = np.zeros(5)
    # FIX: the keyword is "flags", not "flag"
    ok, rvec, tvec = cv2.solvePnP(obj_pts, img_pts, K, dist_coeff, flags=cv2.SOLVEPNP_IPPE)
    if not ok:
        return None
    R, _ = cv2.Rodrigues(rvec)
    # FIX: return rvec too: the callers unpack three values (R, tvec, rvec)
    return R, tvec, rvec


def project_points(obj_pts, R, tvec, K):
    """
    Projects 3D marker points onto the image (pinhole camera, no distortion).

    1. From the marker system to the camera system:  X_cam = R * X + t
    2. From the camera to the (homogeneous) pixels:              x = K * X_cam
    3. Perspective division: u = x[0] / x[2],  v = x[1] / x[2]

    obj_pts (N, 3) -> returns (N, 2). Equivalent to cv2.projectPoints with zero distortion
    """
    X_cam = obj_pts.astype(np.float64) @ R.T + np.asarray(tvec, dtype=np.float64).reshape(1, 3)
    x = X_cam @ K.T
    return x[:, :2] / x[:, 2:3]


def reprojection_errors(obj_pts, img_pts, R, tvec, K):
    """Distance in pixels between the measured point and the reprojected point, for each point."""
    projected = project_points(obj_pts, R, tvec, K)   # (N, 2)
    diff = projected - img_pts.astype(np.float64)     # (N, 2): (du, dv) for each dot
    # FIX: axis=1 -> one distance per point, shape (N,). Without it np.linalg.norm returns ONE number
    # (the norm of the whole matrix), N times too big once squared: every frame would look "bad".
    return np.linalg.norm(diff, axis=1)


def camera_center(R, tvec):
    """Position of the camera's optical center in the marker system.
    In the camera system, the center is the origin: 0 = R * C + t  ->  C = -R^T * t."""
    return (-R.T @ np.asarray(tvec, dtype=np.float64).reshape(3, 1)).ravel()


def rms(errors):
    """Square Root of the Mean Square Error"""
    return float(np.sqrt(np.mean(errors ** 2)))


def projection_matrix(K, R, tvec):
    """3x4 projection matrix:  P = K [R | t]."""
    return K @ np.hstack([R, np.asarray(tvec, dtype=np.float64).reshape(3, 1)])


def project_point(P, X):
    """Project a 3D point X with P: x = P [X; 1], then divide by the third component."""
    x = P @ np.append(np.asarray(X, dtype=np.float64), 1.0)
    return x[:2] / x[2]


def to_int_point(p):
    """cv2.line need integer coordinates"""
    return int(round(p[0])), int(round(p[1]))


def draw_axes(image, P, length=AXIS_LENGTH):
    origin = to_int_point(project_point(P, (0, 0, 0)))

    axes = [
        ("X", (length, 0, 0), (0, 0, 255)),
        ("Y", (0, length, 0), (0, 255, 0)),
        ("Z", (0, 0, length), (255, 0, 0)),
    ]

    for label, end, color in axes:
        tip = to_int_point(project_point(P, end))
        cv2.line(image, origin, tip, color, 4, cv2.LINE_AA)
        cv2.putText(image, label, (tip[0] + 6, tip[1] - 6), cv2.FONT_HERSHEY_SIMPLEX, 0.9, color, 2, cv2.LINE_AA)


def pose_homography(obj_pts, img_pts, K):
    """
    Camera placement by factoring the marker-plane-to-image homography.

    For points on the plane Z = 0:
        x ~ K [r1 r2 r3 t] [X Y 0 1]^T = K [r1 r2 t] [X Y 1]^T
    Therefore, the homography from the marker plane to the image is
        H ~ K [r1 r2 t]   (up to an unknown scale factor)

    Returns (R, t) where t is of shape (3, 1), or None if the homography cannot be estimated.
    """
    # Homography from marker plane (X, Y) to image (u, v)
    plane_points = obj_pts[:, :2]
    H, _ = cv2.findHomography(plane_points, img_pts)

    if H is None:
        return None

    A = np.linalg.inv(K) @ H
    a1 = A[:, 0]
    a2 = A[:, 1]
    a3 = A[:, 2]

    # r1 and r2 must be unit vectors: use their norms to recover the scale.
    # (With noise the two norms differ slightly, so we average them.)
    # FIX: parentheses! "2.0 / a + b" is (2.0 / a) + b; we want 2.0 / (a + b)
    scale = 2.0 / (np.linalg.norm(a1) + np.linalg.norm(a2))

    # The sign of the scale is also unknown: the marker must be in front of
    # the camera, i.e. t_z > 0
    # FIX: the third component has index 2 (a3[3] -> IndexError) and the sign must be flipped
    # (before: "scale = scale" did nothing)
    if a3[2] < 0:
        scale = -scale

    r1 = scale * a1
    r2 = scale * a2
    t = scale * a3
    r3 = np.cross(r1, r2)

    R = np.column_stack([r1, r2, r3])
    # Because of noise, R is only approximately a rotation matrix.
    # Project it onto the closest true rotation matrix using the SVD.
    # FIX: the correction factor is det(U @ Vt), not det(Vt): it guarantees det(R) = +1
    U, _, Vt = np.linalg.svd(R)
    R = U @ np.diag([1.0, 1.0, np.linalg.det(U @ Vt)]) @ Vt

    return R, t.reshape(3, 1)


def rotation_difference_deg(R1, R2):
    """ Angle (in degrees) of the rotation that moves R1 to R2."""
    cos_angle = (np.trace(R1.T @ R2) - 1.0) / 2.0
    return float(np.degrees(np.arccos(np.clip(cos_angle, -1.0, 1.0))))


def analyze_frame(gray, markers, K, frame_number):
    """Detects landmarks in a frame (grayscale, undistorted) and estimates the pose using PnP and H.

    It always returns a dictionary with the same keys: if the pose cannot be calculated, the
    numeric values are NaN, so they can later be stacked into an array."""

    nan3, nan33 = np.full(3, np.nan), np.full((3, 3), np.nan)
    out = {
        "frame": frame_number, "n_marks": 0, "pose_ok": False,
        "R_pnp": nan33, "t_pnp": nan3, "rms_pnp": np.nan,
        "R_h": nan33.copy(), "t_h": nan3.copy(), "rms_h": np.nan,
        "C": nan3.copy(), "rot_diff": np.nan,
    }

    det = detect_markers_frame(gray, markers)
    # FIX: the result must be stored in out["n_marks"] (before it went to det["n_markers"], which nobody
    # reads, so n_marks stayed 0 and validate_poses discarded every frame as "few_marks")
    out["n_marks"] = len(det["seen_ids"])
    obj_pts, img_pts = det["obj_pts"], det["img_pts"]

    if len(img_pts) < 4:
        return out

    res_pnp = pose_pnp(obj_pts, img_pts, K)
    res_h = pose_homography(obj_pts, img_pts, K)
    if res_pnp is None or res_h is None:
        return out

    R, tvec, _ = res_pnp
    R_h, t_h = res_h
    out.update(
        pose_ok=True,
        R_pnp=R, t_pnp=tvec.ravel(), rms_pnp=rms(reprojection_errors(obj_pts, img_pts, R, tvec, K)),
        R_h=R_h, t_h=t_h.ravel(), rms_h=rms(reprojection_errors(obj_pts, img_pts, R_h, t_h, K)),
        C=camera_center(R, tvec), rot_diff=rotation_difference_deg(R, R_h),
    )

    return out


def process_video(video_path, K, dist, markers, max_frames=None, show=False, progress_every=100):
    """Process the video ONLY once and analyze each frame.

    The video is opened once, and the undistort maps are calculated once: re-reading the video
    from the beginning for each frame (as `read_frame` would do) would take a time proportional
    to the square of the number of frames."""

    # FIX: the VideoCapture was opened twice (duplicated line)
    cap = cv2.VideoCapture(video_path)
    if not cap.isOpened():
        raise RuntimeError(f"Impossibile aprire il video: {video_path}")
    width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
    height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    tot_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    map1, map2 = cv2.initUndistortRectifyMap(K, dist, None, K, (width, height), cv2.CV_16SC2)

    results = []
    num_frame = 0

    while True:
        ok, frame = cap.read()
        if not ok:
            break
        num_frame += 1

        undistorted = cv2.remap(frame, map1, map2, cv2.INTER_LINEAR)
        gray = cv2.cvtColor(undistorted, cv2.COLOR_BGR2GRAY)
        res = analyze_frame(gray, markers, K, num_frame)
        # FIX: append, not extend. extend(dict) adds the KEYS of the dictionary (strings) to the list,
        # while we want one dictionary per frame.
        results.append(res)

        if show:
            vis = undistorted.copy()
            if res["pose_ok"]:
                draw_axes(vis, projection_matrix(K, res["R_pnp"], res["t_pnp"]))
            text = f"Frame {num_frame}/{tot_frames} | marche={res['n_marks']} | RMS PnP={res['rms_pnp']:.2f} H={res['rms_h']:.2f}"
            cv2.putText(vis, text, (12, 30), cv2.FONT_HERSHEY_SIMPLEX, 0.8, (0, 0, 0), 4)
            cv2.putText(vis, text, (12, 30), cv2.FONT_HERSHEY_SIMPLEX, 0.8, (255, 255, 255), 2)
            cv2.imshow("pose", vis)
            if cv2.waitKey(1) & 0xFF == ord("q"):
                break

        if progress_every and num_frame % progress_every == 0:
            print(f"  frame {num_frame}/{tot_frames}")
        if max_frames is not None and num_frame >= max_frames:
            break

    cap.release()
    if show:
        cv2.destroyAllWindows()
    return results


def stack_results(results):
    """From a list of dictionaries to a NumPy array (one element per frame, NaN where the pose is missing)"""
    return {k: np.array([r[k] for r in results]) for k in results[0].keys()}


def validate_poses(a, min_marks=MIN_MARKS, max_rms=MAX_RMS, traj_tol=TRAJ_TOL, step_tol=STEP_TOL):
    """Determines which frames to use for carving. Returns (valid, reason).

    Checks, in this order (the first one that triggers provides the reason for rejection):
      1. few_marks / no_pose : too few marks or failed PnP/H;
      2. rms                 : PnP reprojection error too high;
      3. trajectory          : in the marker system, the camera traces a circle around the Z-axis,
                               so the radius and height of the camera center must remain nearly constant;
      4. step                : the angle of the camera center increases steadily; a frame that deviates
                               from the interpolation between neighboring frames is an anomalous jump.
    """
    n = len(a["frame"])
    reason = np.array(["ok"] * n, dtype=object)

    reason[(a["n_marks"] < min_marks)] = "few_marks"
    reason[~a["pose_ok"].astype(bool) & (reason == "ok")] = "no_pose"
    with np.errstate(invalid="ignore"):
        reason[(a["rms_pnp"] > max_rms) & (reason == "ok")] = "rms"

    C = a["C"]
    radius, height = np.hypot(C[:, 0], C[:, 1]), C[:, 2]
    ok = reason == "ok"
    if ok.sum() >= 3:
        r_med, z_med = np.median(radius[ok]), np.median(height[ok])
        with np.errstate(invalid="ignore"):
            far = (np.abs(radius - r_med) > traj_tol) | (np.abs(height - z_med) > traj_tol)
        reason[far & (reason == "ok")] = "trajectory"

    # Angular jump: Each frame is compared to the linear interpolation between the valid
    # previous and next frames. ONE frame at a time (the worst one) is discarded and recalculated:
    # otherwise, a single jump would also discard the two neighboring frames, which use it as a reference.
    idx = np.where(reason == "ok")[0]
    fr_all = a["frame"].astype(float)
    while len(idx) >= 3:
        theta = np.degrees(np.unwrap(np.arctan2(C[idx, 1], C[idx, 0])))
        fr = fr_all[idx]
        w = (fr[1:-1] - fr[:-2]) / (fr[2:] - fr[:-2])
        expected = theta[:-2] + w * (theta[2:] - theta[:-2])
        residual = np.abs(theta[1:-1] - expected)          # first and last frame cannot be tested
        j = int(np.argmax(residual))
        if residual[j] <= step_tol:
            break
        reason[idx[j + 1]] = "step"
        idx = np.delete(idx, j + 1)

    return reason == "ok", reason

# ATTENZIONE DA VERIFICARE SE TENERE

def summarize(a, valid, reason):
    """Statistiche del passo 5 (confronto PnP/H) e del passo 6 (scarti, traiettoria)."""
    n = len(a["frame"])
    print(f"\n=== Riepilogo su {n} frame ===")
    counts = {r: int((reason == r).sum()) for r in ["ok", "few_marks", "no_pose", "rms", "trajectory", "step"]}
    print(f"frame validi: {counts['ok']}/{n} | scartati: " +
          ", ".join(f"{r}={c}" for r, c in counts.items() if r != "ok" and c))
    print(f"marche accettate per frame: media {a['n_marks'].mean():.1f}, min {a['n_marks'].min()}, max {a['n_marks'].max()}")

    v = valid
    rp, rh = a["rms_pnp"][v], a["rms_h"][v]
    print("\nErrore di riproiezione [px] sui frame validi:")
    print(f"  PnP (IPPE):          media {rp.mean():.2f} | mediana {np.median(rp):.2f} | p95 {np.percentile(rp, 95):.2f} | max {rp.max():.2f}")
    print(f"  Fattorizzazione H:   media {rh.mean():.2f} | mediana {np.median(rh):.2f} | p95 {np.percentile(rh, 95):.2f} | max {rh.max():.2f}")
    print(f"  H meglio di PnP in {int((rh < rp).sum())} frame su {v.sum()}")
    d = a["rot_diff"][v]
    print(f"Differenza di rotazione tra i due metodi [gradi]: mediana {np.median(d):.2f} | p95 {np.percentile(d, 95):.2f} | max {d.max():.2f}")

    C = a["C"][v]
    radius = np.hypot(C[:, 0], C[:, 1])
    theta = np.degrees(np.unwrap(np.arctan2(C[:, 1], C[:, 0])))
    fr = a["frame"][v].astype(float)
    rate = np.polyfit(fr, theta, 1)[0]
    print(f"\nCentro camera nel sistema del marker: raggio {radius.min():.1f}..{radius.max():.1f} mm | "
          f"Z {C[:, 2].min():.1f}..{C[:, 2].max():.1f} mm")
    print(f"Rotazione: {rate:+.3f} gradi/frame -> {abs(rate) * (fr[-1] - fr[0]) / 360:.2f} giri nel video")


def report_single_frame(args, K, dist, markers):
    """Passi 1-4 su un solo frame, con tutte le stampe di controllo."""
    frame = read_frame(args.video, args.frame)
    undistorted, gray = undistort_gray(frame, K, dist)

    det = detect_markers_frame(gray, markers)
    obj_pts, img_pts = det["obj_pts"], det["img_pts"]
    print(f"Frame {args.frame}: marche accettate = {len(det['seen_ids'])} "
          f"| ids = {sorted(det['seen_ids'])}")
    print(f"obj_pts {obj_pts.shape} {obj_pts.dtype} | img_pts {img_pts.shape} {img_pts.dtype}")

    if len(obj_pts) < 4:
        print("Troppi pochi punti per il PnP (servono almeno 4).")
        return

    # ---- Passo 1: PnP ----
    result = pose_pnp(obj_pts, img_pts, K)
    if result is None:
        print("solvePnP non ha trovato una soluzione.")
        return
    R, tvec, rvec = result

    np.set_printoptions(suppress=True, precision=4)
    print("\n--- Passo 1: PnP ---")
    print("rvec (vettore di rotazione, 3x1):", rvec.ravel())
    print("tvec (traslazione, mm):          ", tvec.ravel())
    print("R =\n", R)
    print(f"det(R) = {np.linalg.det(R):.6f}   (deve essere +1)")
    print(f"||R^T R - I|| = {np.linalg.norm(R.T @ R - np.eye(3)):.2e}   (deve essere ~0)")
    print(f"t_z = {tvec[2, 0]:.1f} mm   (deve essere > 0: il marker sta davanti alla camera)")

    # ---- Passo 2: errore di riproiezione e posizione della camera ----
    errors = reprojection_errors(obj_pts, img_pts, R, tvec, K)
    print("\n--- Passo 2 ---")
    print(f"RMS errore di riproiezione = {rms(errors):.3f} px | "
          f"media = {errors.mean():.3f} | massimo = {errors.max():.2f} px")

    # Errore per marca: 5 punti consecutivi per ogni marca, nello stesso ordine di accepted_markers
    per_mark = np.sqrt((errors.reshape(-1, 5) ** 2).mean(axis=1))
    ids = [marker_id for _, marker_id in det["accepted_markers"]]
    worst = int(np.argmax(per_mark))
    print(f"marca peggiore: id {ids[worst]} con RMS {per_mark[worst]:.2f} px "
          f"(media delle marche {per_mark.mean():.2f} px)")

    C = camera_center(R, tvec)
    print(f"centro camera nel sistema del marker C = ({C[0]:.1f}, {C[1]:.1f}, {C[2]:.1f}) mm")
    print(f"  Z = {C[2]:.1f} mm (deve essere > 0) | raggio dall'asse Z = {np.hypot(C[0], C[1]):.1f} mm "
          f"| |t| = {np.linalg.norm(tvec):.1f} mm")

    # ---- Passo 3: assi del sistema di riferimento ----
    # Si disegna sul frame UNDISTORTO (a colori): la posa e' riferita a quell'immagine.
    P = projection_matrix(K, R, tvec)
    diff_P = np.abs(project_points(obj_pts, R, tvec, K)
                    - np.array([project_point(P, X) for X in obj_pts])).max()
    print("\n--- Passo 3 ---")
    print(f"differenza tra proiezione con (R, t, K) e con P = K[R|t] = {diff_P:.2e} px")

    axes_img = undistorted.copy()
    draw_axes(axes_img, P)
    out_dir = os.path.dirname(args.out_axes)
    if out_dir:
        os.makedirs(out_dir, exist_ok=True)
    cv2.imwrite(args.out_axes, axes_img)
    print(f"immagine salvata in {args.out_axes}")
    if args.show:
        cv2.namedWindow("pose_axes", cv2.WINDOW_NORMAL)
        cv2.imshow("pose_axes", axes_img)
        cv2.waitKey(0)
        cv2.destroyAllWindows()

    # ---- Passo 4: posa dalla fattorizzazione di H ----
    print("\n--- Passo 4: fattorizzazione di H ---")
    result_h = pose_homography(obj_pts, img_pts, K)
    if result_h is None:
        print("findHomography non ha trovato una soluzione.")
        return
    R_h, t_h = result_h
    errors_h = reprojection_errors(obj_pts, img_pts, R_h, t_h, K)
    C_h = camera_center(R_h, t_h)
    print(f"t = {t_h.ravel()}   (PnP: {tvec.ravel()})")
    print(f"det(R) = {np.linalg.det(R_h):.6f} | ||R^T R - I|| = {np.linalg.norm(R_h.T @ R_h - np.eye(3)):.2e}")
    print(f"RMS errore di riproiezione = {rms(errors_h):.3f} px   (PnP: {rms(errors):.3f} px)")
    print(f"centro camera C = ({C_h[0]:.1f}, {C_h[1]:.1f}, {C_h[2]:.1f}) mm")
    print(f"differenza di rotazione tra H e PnP = {rotation_difference_deg(R, R_h):.2f} gradi")


def run_all(args, K, dist, markers):
    """Passi 5-6: tutti i frame del video, confronto PnP/H, scarto dei frame cattivi, salvataggio."""
    print(f"Analisi di {args.video} ...")
    results = process_video(args.video, K, dist, markers, max_frames=args.max_frames, show=args.show)
    a = stack_results(results)
    valid, reason = validate_poses(a, args.min_marks, args.max_rms, args.traj_tol, args.step_tol)
    summarize(a, valid, reason)

    bad = [(int(f), r) for f, r, v in zip(a["frame"], reason, valid) if not v]
    if bad:
        print("\nfotogrammi scartati (primi 15):", bad[:15])

    out_dir = os.path.dirname(args.out)
    if out_dir:
        os.makedirs(out_dir, exist_ok=True)
    np.savez(args.out, valid=valid, reason=reason.astype(str), **a)
    print(f"\nPose salvate in {args.out} (array 'valid' = frame da usare nel carving)")


def main():
    parser = argparse.ArgumentParser(description="Posa della camera dal marker: PnP e fattorizzazione di H")
    parser.add_argument("--video", default="data/obj01.mp4")
    parser.add_argument("--calib", default="results/calibration.npz")
    parser.add_argument("--all", action="store_true",
                        help="analizza tutto il video (passi 5-6) invece di un solo frame")
    # un solo frame (passi 1-4)
    parser.add_argument("--frame", type=int, default=200, help="numero del frame (1 = il primo)")
    parser.add_argument("--out-axes", default="results/pose_axes.png", help="immagine con gli assi disegnati")
    # tutto il video (passi 5-6)
    parser.add_argument("--max-frames", type=int, default=None, help="limite di frame (default: tutti)")
    parser.add_argument("--out", default="results/poses.npz", help="file con le pose di tutti i frame")
    parser.add_argument("--min-marks", type=int, default=MIN_MARKS, help="marche accettate minime per frame")
    parser.add_argument("--max-rms", type=float, default=MAX_RMS, help="RMS massimo di PnP [px]")
    parser.add_argument("--traj-tol", type=float, default=TRAJ_TOL,
                        help="tolleranza su raggio e altezza del centro camera [mm]")
    parser.add_argument("--step-tol", type=float, default=STEP_TOL, help="tolleranza sul salto angolare [gradi]")
    parser.add_argument("--show", action="store_true", help="mostra le finestre di debug")
    args = parser.parse_args()

    K, dist = load_calibration(args.calib)
    markers = create_marker_3d()

    if args.all:
        run_all(args, K, dist, markers)
    else:
        report_single_frame(args, K, dist, markers)


if __name__ == "__main__":
    main()