"""
mask (silhouette) of the object in each frame, for space carving.

Idea: The background is an almost uniform blue cloth. For each pixel, we measure HOW MUCH it differs from the cloth,
in units of “standard deviation of the cloth”:
  - d_c : Mahalanobis distance of the chrominance (a, b) from the average color of the cloth;
  - z_L: how much BRIGHTER the pixel is than the cloth (luminance), in sigma. This is used for white: a white
          wrapper or the toucan’s white head have a chrominance close to that of gray, but a
          luminance much higher than that of the cloth.
A pixel is considered an object if d_c exceeds the chrominance tolerance OR z_L exceeds the luminance tolerance.
The tolerances are NOT chosen manually: they are derived from the background image itself (the 99.99th percentile of the distance between
background pixels and the model, multiplied by a safety factor).

The mask is calculated on the UNDISTORTED image, the same one into which the matrix P = K[R|t] projects the voxels.
With space carving, errors have different costs: a pixel mistaken for a background object permanently removes
true voxels, while a background pixel mistaken for an object leaves only a few extra voxels. This is why there is a margin.

Usage:
    python silhouette.py --video data/obj01.mp4 --frame 200            # debug images of a single frame
    python silhouette.py --video data/obj01.mp4 --all                  # statistics on the entire video
    python silhouette.py --videos data/obj01.mp4 data/obj03.mp4 --all  # multiple videos
"""
import argparse
import os
import time

import cv2
import numpy as np

from pose import load_calibration, read_frame, undistort_gray


DEFAULT_BG_RECT = (30, 30, 250, 1050)   # (x1, y1, x2, y2): canvas only (cuts out the black border from the undistorted image)
DEFAULT_ROI = (250, 30, 1000, 1050)     # Region where the object can be located: the voxel cube (Z >= 85 mm) extends to a maximum of x ~ 1000

COLORSPACES = {
    "lab": (cv2.COLOR_BGR2LAB, ("L", "a", "b")),
    "yuv": (cv2.COLOR_BGR2YUV, ("Y", "U", "V")),
}

DEFAULT_PARAMS = {
    "space": "lab",
    "bg_rect": DEFAULT_BG_RECT,
    "roi": DEFAULT_ROI,
    "bg_step": 2,            # One pixel is sampled every bg_step (faster, same statistics)
    "chroma_factor": 1.5,    # chrominance tolerance = chroma_factor * p99.99 of the screen distance
    "lum_factor": 2.5,       # luminance tolerance  = lum_factor    * p99.99 of the fabric's z_L
    "min_tol_chroma": 6.0,   # Floors: never below these thresholds [sigma]
    "min_tol_lum": 3.0,
    "open_size": 5,          # Opening: Removes isolated spots
    "close_size": 21,        # Sealant: fills small holes and cracks
    "min_area": 2000,        # Any connected components smaller than this [px] are discarded
    "margin": 3,             # Final expansion [px]: safety margin against the most severe error
}

# Different parameters for videos (empty: the same for all videos for now). Example: {“obj03”: {“margin”: 4}}
VIDEO_PARAMS = {"obj01": {}, "obj02": {}, "obj03": {}, "obj04": {}}


def params_for(video_path):
    """Default settings with any video-specific modifications (obj01..obj04)."""
    stem = os.path.splitext(os.path.basename(video_path))[0]
    params = dict(DEFAULT_PARAMS)
    params.update(VIDEO_PARAMS.get(stem, {}))
    return params


# Background Template
def convert_colorspace(bgr_img, space="lab"):
    """Converts a RGB frame to Lab or YUV (8-bit)."""
    if space not in COLORSPACES:
        raise ValueError(f"Unknown Color Space: {space}, usa {list(COLORSPACES)}")
    return cv2.cvtColor(bgr_img, COLORSPACES[space][0])


def _chroma_distance(chroma, mean_ab, inv_cov_ab):
    """Mahalanobis distance (a, b) from the mean color: sqrt(diff^T C^-1 diff), for each pixel."""
    # Use Mahalanobis instead of Euclidean distance because background chroma (a, b)
    # is usually anisotropic and correlated (different spread per channel and skewed
    # by lighting/sensor noise). Weighting by C^-1 turns the circular threshold into
    # an ellipse aligned with the background distribution: normal variance directions
    # are down-weighted, while true foreground deviations along tighter axes stand out.
    # It also normalizes the distance into standard-deviation units across scenes.
    diff = chroma - mean_ab
    d2 = (diff[..., 0] ** 2 * inv_cov_ab[0, 0]
          + 2.0 * diff[..., 0] * diff[..., 1] * inv_cov_ab[0, 1]
          + diff[..., 1] ** 2 * inv_cov_ab[1, 1])
    return np.sqrt(np.maximum(d2, 0.0))


def estimate_background_model(bgr_img, params):
    """Mean, covariance, and tolerances of the image, based on the background rectangle.

    A “pruning” pass is performed (pixels beyond 5 sigma are removed and the calculation is redone) to avoid being
    skewed by any stray pixels that have fallen within the rectangle.
    It returns a dictionary containing the mean, covariance, and the two tolerances (chrominance and luminance).
    """
    x1, y1, x2, y2 = params["bg_rect"]
    h, w = bgr_img.shape[:2]
    if not (0 <= x1 < x2 <= w and 0 <= y1 < y2 <= h):
        raise ValueError(f"Rectangle {params['bg_rect']} outside the image ({w}x{h})")

    step = params["bg_step"]
    patch = convert_colorspace(bgr_img[y1:y2:step, x1:x2:step], params["space"])
    pixels = patch.reshape(-1, 3).astype(np.float64)

    for _ in range(2):  # 1st pass: estimate; 2nd pass: estimate excluding outlier pixels
        mean = pixels.mean(axis=0)
        cov = np.cov(pixels, rowvar=False)
        inv_ab = np.linalg.inv(cov[1:, 1:])
        d_c = _chroma_distance(pixels[:, 1:], mean[1:], inv_ab)
        if _ == 0:
            pixels = pixels[d_c < 5.0 * np.sqrt(2.0)]   # For a 2D Gaussian distribution, 5*sqrt(2) sigma is very wide

    std = pixels.std(axis=0)
    d_c = _chroma_distance(pixels[:, 1:], mean[1:], inv_ab)
    z_l = np.maximum((pixels[:, 0] - mean[0]) / max(std[0], 1.0), 0.0)   # only the lightest ones

    p_c = float(np.percentile(d_c, 99.99))
    p_l = float(np.percentile(z_l, 99.99))
    return {
        "space": params["space"],
        "mean": mean, "std": std, "cov": cov,
        "inv_cov_ab": inv_ab.astype(np.float32),
        "n_pixels": len(pixels),
        "bg_p9999_chroma": p_c, "bg_p9999_lum": p_l,
        "tol_chroma": max(params["chroma_factor"] * p_c, params["min_tol_chroma"]),
        "tol_lum": max(params["lum_factor"] * p_l, params["min_tol_lum"]),
    }


# Score Map: How many times does the pixel exceed the background tolerance?
def foreground_score(bgr_img, model, roi):
    """Score for each pixel in the ROI: max(d_c / tol_c, z_L / tol_L). A value greater than 1 means “not a sheet.”

    Returns (score, d_c, z_L) calculated ONLY within the ROI (an array with the shape of the ROI).
    """
    x1, y1, x2, y2 = roi
    crop = convert_colorspace(bgr_img[y1:y2, x1:x2], model["space"]).astype(np.float32)
    mean = model["mean"].astype(np.float32)
    d_c = _chroma_distance(crop[:, :, 1:], mean[1:], model["inv_cov_ab"])
    z_l = np.maximum((crop[:, :, 0] - mean[0]) / max(float(model["std"][0]), 1.0), 0.0)
    score = np.maximum(d_c / model["tol_chroma"], z_l / model["tol_lum"])
    return score, d_c, z_l


# Cleaning the Mask
def clean_mask(binary, params):
    """From a rough mask (0/255) to a clean silhouette.

    1. opening       : removes isolated specks (background noise)
    2. closing       : closes small holes and cracks inside the object
    3. components     : keeps only those with an area >= min_area (the object and the cup, not the specks)
    4. fill           : fills internal holes (eyes, black lines, dark areas)
    5. margin        : expands by `margin` px for safety
    """
    ko = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (params["open_size"],) * 2)
    kc = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (params["close_size"],) * 2)
    m = cv2.morphologyEx(binary, cv2.MORPH_OPEN, ko)
    m = cv2.morphologyEx(m, cv2.MORPH_CLOSE, kc)

    n_labels, labels, stats, _ = cv2.connectedComponentsWithStats(m, connectivity=8)
    keep = np.zeros_like(m)
    for i in range(1, n_labels):
        if stats[i, cv2.CC_STAT_AREA] >= params["min_area"]:
            keep[labels == i] = 255

    contours, _ = cv2.findContours(keep, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    filled = np.zeros_like(keep)
    cv2.drawContours(filled, contours, -1, 255, thickness=-1)

    if params["margin"] > 0:
        km = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * params["margin"] + 1,) * 2)
        filled = cv2.dilate(filled, km)
    return filled


def compute_silhouette(bgr_img, params, model=None):
    """Silhouette of an undistorted frame (RGB). Returns a dictionary:

      mask  : (H, W) uint8 0/255, entire frame (outside the ROI it is 0)
      raw   : raw mask (thresholded score) inside the ROI
      score : score inside the ROI, d_c, z_L : intermediate maps (for debugging)
      model : background model used (if not provided, it is estimated from this frame)
    """
    if model is None:
        model = estimate_background_model(bgr_img, params)
    x1, y1, x2, y2 = params["roi"]
    score, d_c, z_l = foreground_score(bgr_img, model, params["roi"])
    raw = (score > 1.0).astype(np.uint8) * 255
    cleaned = clean_mask(raw, params)

    mask = np.zeros(bgr_img.shape[:2], np.uint8)
    mask[y1:y2, x1:x2] = cleaned
    return {"mask": mask, "raw": raw, "score": score, "d_c": d_c, "z_l": z_l, "model": model}



# Debug: images and prints
def print_bg_model(model):
    """Print the statistics for the background model."""
    chans = COLORSPACES[model["space"]][1]
    print(f"  [{model['space'].upper()}] pixels sampled = {model['n_pixels']}")
    print(f"    media {dict(zip(chans, np.round(model['mean'], 2)))} | std {dict(zip(chans, np.round(model['std'], 2)))}")
    print(f"    p99.99 label: chrominance {model['bg_p9999_chroma']:.2f} sigma, luminance (light) {model['bg_p9999_lum']:.2f} sigma")
    print(f"    Tolerances used: chrominance {model['tol_chroma']:.2f} sigma | luminance {model['tol_lum']:.2f} sigma")


def draw_bg_rect(bgr_img, params, label=None):
    """Copy of the frame showing the sampling rectangle (green) and the ROI (light blue)."""
    vis = bgr_img.copy()
    x1, y1, x2, y2 = params["bg_rect"]
    cv2.rectangle(vis, (x1, y1), (x2, y2), (0, 255, 0), 3)
    rx1, ry1, rx2, ry2 = params["roi"]
    cv2.rectangle(vis, (rx1, ry1), (rx2, ry2), (255, 200, 0), 3)
    if label:
        cv2.putText(vis, label, (x1, 25), cv2.FONT_HERSHEY_SIMPLEX, 0.8, (0, 0, 0), 4, cv2.LINE_AA)
        cv2.putText(vis, label, (x1, 25), cv2.FONT_HERSHEY_SIMPLEX, 0.8, (255, 255, 255), 2, cv2.LINE_AA)
    return vis


def make_mask_overlay(bgr_img, mask, label=None, alpha=0.40):
    """A transparent green mask with a red border along the top of the frame."""
    vis = bgr_img.copy()
    fg = mask > 0
    green = np.zeros_like(vis)
    green[:, :, 1] = 255
    vis[fg] = cv2.addWeighted(vis[fg], 1.0 - alpha, green[fg], alpha, 0)
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    cv2.drawContours(vis, contours, -1, (0, 0, 255), 2)
    if label:
        cv2.putText(vis, label, (20, 40), cv2.FONT_HERSHEY_SIMPLEX, 0.95, (0, 0, 0), 4, cv2.LINE_AA)
        cv2.putText(vis, label, (20, 40), cv2.FONT_HERSHEY_SIMPLEX, 0.95, (255, 255, 255), 2, cv2.LINE_AA)
    return vis


def colorize_score(score, vmax=3.0):
    """False-color score: 0 = same as the background, 1 = threshold (border between blue and green), vmax = high object density."""
    u8 = np.round(np.clip(score / vmax, 0.0, 1.0) * 255.0).astype(np.uint8)
    colored = cv2.applyColorMap(u8, cv2.COLORMAP_TURBO)
    x = int(round(255.0 / vmax))   # linea di contorno a score = 1
    cv2.putText(colored, f"score (threshold = 1, clip a {vmax:.0f})", (20, 40),
                cv2.FONT_HERSHEY_SIMPLEX, 0.9, (255, 255, 255), 2, cv2.LINE_AA)
    return colored


def save_score_histogram(score_roi, score_bg, out_path, vmax=3.0, bins=90):
    """Histogram (log scale) of the score: image (green) vs. ROI (blue). OpenCV/NumPy only, no matplotlib."""
    h_roi, edges = np.histogram(np.clip(score_roi, 0, vmax), bins=bins, range=(0, vmax))
    h_bg, _ = np.histogram(np.clip(score_bg, 0, vmax), bins=bins, range=(0, vmax))
    W, H, m = 1000, 420, 40
    canvas = np.full((H, W, 3), 255, np.uint8)
    top = np.log10(max(h_roi.max(), h_bg.max(), 10))
    bw = (W - 2 * m) / bins
    for i in range(bins):
        for counts, col in ((h_roi, (200, 120, 40)), (h_bg, (60, 160, 60))):
            hh = int((H - 2 * m) * np.log10(counts[i] + 1.0) / top)
            if hh > 0:
                x0 = int(m + i * bw)
                cv2.rectangle(canvas, (x0, H - m - hh), (int(x0 + bw) - 1, H - m), col, -1 if col == (200, 120, 40) else 1)
    x_thr = int(m + (W - 2 * m) / vmax)   # score = 1
    cv2.line(canvas, (x_thr, m // 2), (x_thr, H - m), (0, 0, 255), 2)
    cv2.putText(canvas, "soglia (score = 1)", (x_thr + 6, m), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 0, 255), 1, cv2.LINE_AA)
    cv2.putText(canvas, "blu = ROI | verde = telo (rettangolo di sfondo) | conteggi in scala log", (m, H - 10),
                cv2.FONT_HERSHEY_SIMPLEX, 0.55, (0, 0, 0), 1, cv2.LINE_AA)
    cv2.imwrite(out_path, canvas)


def inspect_frame(video_path, frame_number, K, dist, params, out_dir):
    """Debug images for a single frame."""
    stem = os.path.splitext(os.path.basename(video_path))[0]
    os.makedirs(out_dir, exist_ok=True)
    frame = read_frame(video_path, frame_number)
    undistorted, _ = undistort_gray(frame, K, dist)

    print(f"\n=== {stem} | frame {frame_number} ===")
    res = compute_silhouette(undistorted, params)
    print_bg_model(res["model"])
    mask = res["mask"]
    x1, y1, x2, y2 = params["roi"]
    area = int((mask > 0).sum())
    print(f"  silhouette: area {area} px | raw {int((res['raw'] > 0).sum())} px Before cleaning")

    cv2.imwrite(os.path.join(out_dir, f"{stem}_f{frame_number}_01_rects.png"), draw_bg_rect(undistorted, params, f"{stem} f{frame_number}: green = background, light blue = ROI"))
    score_full = np.zeros(mask.shape, np.float32)
    score_full[y1:y2, x1:x2] = res["score"]
    cv2.imwrite(os.path.join(out_dir, f"{stem}_f{frame_number}_02_score.png"), colorize_score(score_full))
    cv2.imwrite(os.path.join(out_dir, f"{stem}_f{frame_number}_03_mask.png"), make_mask_overlay(undistorted, mask, f"{stem} f{frame_number} | area={area}"))
    bx1, by1, bx2, by2 = params["bg_rect"]
    score_bg = foreground_score(undistorted, res["model"], (bx1, by1, bx2, by2))[0]
    save_score_histogram(res["score"], score_bg, os.path.join(out_dir, f"{stem}_f{frame_number}_04_hist.png"))



# The entire video
def process_video(video_path, K, dist, params, max_frames=None, save_video=None, progress_every=100):
    """It calculates the silhouette of each frame and collects statistics on them (the masks are not saved:
    842 1920x1080 masks would take up about 1.7 GB; the carving process will retrieve them frame by frame)."""
    cap = cv2.VideoCapture(video_path)
    if not cap.isOpened():
        raise RuntimeError(f"Unable to open the video: {video_path}")
    width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
    height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    tot = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    map1, map2 = cv2.initUndistortRectifyMap(K, dist, None, K, (width, height), cv2.CV_16SC2)

    writer = None
    if save_video:
        os.makedirs(os.path.dirname(save_video) or ".", exist_ok=True)
        writer = cv2.VideoWriter(save_video, cv2.VideoWriter_fourcc(*"mp4v"), 25.0, (width // 2, height // 2))

    rows = []
    prev = None
    x1, y1, x2, y2 = params["roi"]
    num = 0
    t0 = time.time()
    while True:
        ok, frame = cap.read()
        if not ok:
            break
        num += 1
        und = cv2.remap(frame, map1, map2, cv2.INTER_LINEAR)
        res = compute_silhouette(und, params)
        mask = res["mask"]
        roi_mask = mask[y1:y2, x1:x2] > 0          # Outside the ROI, the mask is always 0: you only work on the cutout
        area = int(np.count_nonzero(roi_mask))

        iou = np.nan
        if prev is not None:
            union = int(np.count_nonzero(roi_mask | prev))
            iou = np.count_nonzero(roi_mask & prev) / union if union else np.nan
        prev = roi_mask

        n_comp = cv2.connectedComponents(roi_mask.astype(np.uint8), connectivity=8)[0] - 1
        touches = bool(roi_mask[0].any() or roi_mask[-1].any() or roi_mask[:, 0].any())  # sopra, sotto, sinistra
        rows.append((num, area, iou, n_comp, touches, res["model"]["tol_chroma"], res["model"]["tol_lum"]))

        if writer is not None:
            vis = make_mask_overlay(und, mask, f"f{num} area={area}")
            writer.write(cv2.resize(vis, (width // 2, height // 2)))
        if progress_every and num % progress_every == 0:
            print(f"  frame {num}/{tot}")
        if max_frames is not None and num >= max_frames:
            break

    cap.release()
    if writer is not None:
        writer.release()
    elapsed = time.time() - t0
    dtype = [("frame", int), ("area", int), ("iou", float), ("n_comp", int), ("touches", bool),
             ("tol_c", float), ("tol_l", float)]
    return np.array(rows, dtype=dtype), elapsed


def summarize(stats, elapsed, name):
    """Summary: Area over time, similarity between consecutive frames (IoU), and suspicious frames."""
    n = len(stats)
    area = stats["area"].astype(float)
    med = np.median(area)
    print(f"\n=== {name}: {n} frame in {elapsed:.1f} s ({1000 * elapsed / n:.0f} ms/frame) ===")
    print(f"silhouette area [px]: median {med:.0f} | min {area.min():.0f} | max {area.max():.0f}")
    iou = stats["iou"][1:]
    print(f"IoU between consecutive frames: average {np.nanmean(iou):.3f} | minimum {np.nanmin(iou):.3f} "
          f"(It must remain high: the object rotates by ~1 degree per frame)")
    print(f"Tolerances used: chrominance {stats['tol_c'].mean():.1f} +- {stats['tol_c'].std():.1f} sigma | "
          f"luminance {stats['tol_l'].mean():.1f} +- {stats['tol_l'].std():.1f} sigma")

    # Suspicious frames: empty mask, sudden change compared to the previous frame (low IoU), mask that
    # touches the edge of the ROI. Area is NOT a criterion: the silhouette can legitimately vary greatly
    # (a flat package viewed from the side has a small area).
    sus = []
    for i in range(n):
        reasons = []
        if stats["area"][i] == 0:
            reasons.append("vuota")
        if i > 0 and stats["iou"][i] < 0.9:
            reasons.append(f"IoU={stats['iou'][i]:.2f}")
        if stats["touches"][i]:
            reasons.append("touch the edge of the ROI")
        if reasons:
            sus.append((int(stats["frame"][i]), ",".join(reasons)))
    print(f"suspicious frame: {len(sus)}/{n}" + (f" | first 12: {sus[:12]}" if sus else ""))
    return sus


def main():
    parser = argparse.ArgumentParser(description="Object silhouette: cloth as background, chrominance or luminance")
    parser.add_argument("--videos", "--video", nargs="+", default=["data/obj01.mp4"], dest="videos")
    parser.add_argument("--calib", default="results/calibration.npz")
    parser.add_argument("--frame", type=int, default=200, help="frame to be inspected (1 = the first one)")
    parser.add_argument("--all", action="store_true", help="analyzes all video frames")
    parser.add_argument("--max-frames", type=int, default=None)
    parser.add_argument("--save-video", action="store_true", help="Save a video with the masks superimposed")
    parser.add_argument("--space", default=None, choices=["lab", "yuv"])
    parser.add_argument("--chroma-factor", type=float, default=None)
    parser.add_argument("--lum-factor", type=float, default=None)
    parser.add_argument("--margin", type=int, default=None)
    parser.add_argument("--out-dir", default="results/silhouette_debug")
    args = parser.parse_args()

    K, dist = load_calibration(args.calib)
    for video_path in args.videos:
        params = params_for(video_path)
        for key, value in (("space", args.space), ("chroma_factor", args.chroma_factor),
                           ("lum_factor", args.lum_factor), ("margin", args.margin)):
            if value is not None:
                params[key] = value
        stem = os.path.splitext(os.path.basename(video_path))[0]
        if args.all:
            out_video = os.path.join(args.out_dir, f"{stem}_silhouette.mp4") if args.save_video else None
            stats, elapsed = process_video(video_path, K, dist, params, args.max_frames, out_video)
            summarize(stats, elapsed, stem)
        else:
            inspect_frame(video_path, args.frame, K, dist, params, args.out_dir)


if __name__ == "__main__":
    main()
