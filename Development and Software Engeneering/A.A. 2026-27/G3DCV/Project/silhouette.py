import cv2
import numpy as np
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from pose import *

DEFAULT_BG_RECT = (30, 30, 250, 1050)

COLORSPACES = {
    "lab": (cv2.COLOR_BGR2LAB, ("L", "a", "b")),
    "yuv": (cv2.COLOR_BGR2YUV, ("Y", "U", "V")),
}

def convert_colorspace(bgr_img, space = "lab"):
    """Convertion of a frame from RGB into Lab or YUV colorspace"""
    if space not in COLORSPACES:
        raise ValueError(f"Unknown color space: {space}, use {list(COLORSPACES)}")
    code, _ = COLORSPACES[space]
    return cv2.cvtColor(bgr_img, code)

def estimate_background_model(bgr_img, rect = DEFAULT_BG_RECT, space = "lab"):
    """
    Mean, standard deviation, and 3x3 covariance of the background
    by sampling the rectangle rect = (x1, y1, x2, y2) on the undistorted image
    """
    x1, y1, x2, y2 = rect
    h, w = bgr_img.shape[:2]
    if not(0 <= x1 < x2 <= w and 0 <= y1 < y2 <= h):
        raise ValueError(f"Rectangle {rect} out of img limits ({w}x{h})")

    cs_img = convert_colorspace(bgr_img, space)
    patch = cs_img[y1:y2, x1:x2]
    pixels = patch.reshape(-1, 3).astype(np.float64) # (N, 3)

    mean = pixels.mean(axis = 0)
    std = pixels.std(axis = 0)
    cov = np.cov(pixels, rowvar = False)
    cov_chroma = cov[1:, 1:] # (2, 2): (a, b) in Lab o (U, V) in YUV

    black_pct = float((pixels[:, 0] < 5.0).mean() * 100.0)

    return {
        "space": space,
        "channels": COLORSPACES[space][1],
        "rect": rect,
        "n_pixels": len(pixels),
        "mean": mean,
        "std": std,
        "min": pixels.min(axis=0),
        "max": pixels.max(axis=0),
        "black_pct": black_pct,
        "cov": cov,
        "cov_chroma": cov_chroma,
        "cond_3d": float(np.linalg.cond(cov)),
        "cond_chroma": float(np.linalg.cond(cov_chroma)),
    }

def inspect_video_frame(video_path, frame_num, K, dist, rect, space, vmax_vis, vmax_otsu, manual_th, lum_weight, reg_eps, out_dir):
    stem = os.path.splitext(os.path.basename(video_path))[0]
    os.makedirs(out_dir, exist_ok=True)

    frame = read_frame(video_path, frame_num)
    undistorted, _ = undistort_gray(frame, K, dist)

    stem = os.path.splitext(os.path.basename(video_path))[0]
    print(f"\n=== {stem} | frame {frame_num} | shape={undistorted.shape[1]}x{undistorted.shape[0]} | rect={rect} ===")

    model = estimate_background_model(undistorted, rect=rect, space=space)
    print_bg_model(model)
    cv2.imwrite(
        os.path.join(out_dir, f"01_bg_rect_{stem}_f{frame_num}.png"),
        draw_bg_rect(undistorted, rect, label=f"{stem} f{frame_num} bg_rect"),
    )

    modes = [
        ("chroma2d", "2D Chrominance Only",
         mahalanobis_distance_map(undistorted, model, use_luminance=False, reg_eps=reg_eps)),
        ("mahal3d", "Mahalanobis 3D (L+a+b)",
         mahalanobis_distance_map(undistorted, model, use_luminance=True, reg_eps=reg_eps)),
        ("comb_bright", f"Croma + L chiari (w={lum_weight})",
         combined_distance_map(undistorted, model, lum_weight=lum_weight, bright_only=True, reg_eps=reg_eps)),
    ]

    x1, y1, x2, y2 = rect
    for tag, desc, dmap in modes:
        bg_d = dmap[y1:y2, x1:x2]
        th_val, mask = threshold_distance_map(dmap, threshold=manual_th, vmax_otsu=vmax_otsu)
        fg_pct = float((mask > 0).mean() * 100.0)
        th_kind = "manual" if manual_th is not None else "Otsu"

        print(
            f"  [{tag:11s}] background p99.9={np.percentile(bg_d, 99.9):5.2f} (max={bg_d.max():5.2f}) | "
            f"frame p50={np.percentile(dmap, 50):5.2f}, p80={np.percentile(dmap, 80):5.2f}, p90={np.percentile(dmap, 90):5.2f} | "
            f"{th_kind}={th_val:5.2f} -> attivi={fg_pct:5.2f}%"
        )

        # Heatmap + histogram + overlay on the original frame
        cv2.imwrite(
            os.path.join(out_dir, f"04_dist_{tag}_{stem}_{space}_f{frame_num}.png"),
            colorize_distance_map(dmap, vmax=vmax_vis, title=f"{stem} {desc} (0..{vmax_vis:.0f} sigma)"),
        )
        save_distance_histogram(
            dmap, rect, th_val,
            os.path.join(out_dir, f"04_hist_{tag}_{stem}_{space}_f{frame_num}.png"),
            title=f"{stem} f{frame_num} — {desc} ({space.upper()})",
            vmax=vmax_otsu,
        )
        cv2.imwrite(
            os.path.join(out_dir, f"04_overlay_{tag}_{stem}_{space}_f{frame_num}.png"),
            make_mask_overlay(undistorted, mask, label=f"{stem} {tag} | th={th_val:.1f} | fg={fg_pct:.1f}%"),
        )



def mahalanobis_distance_map(bgr_img, model, use_luminance = False, reg_eps=0.0):
    """
    Calculate the 2D (H, W) Mahalanobis distance map from the background model.
    - use_luminance=False -> uses only the 2 color channels (a, b) or (U, V)
    - use_luminance=True  -> uses all 3 channels (L, a, b) or (Y, U, V)
    """
    cs_img = convert_colorspace(bgr_img, model["space"]).astype(np.float64)
    if use_luminance:
        data = cs_img
        mean = model["mean"]
        cov = model["cov"]
    else:
        data = cs_img[:, :, 1:3]
        mean = model["mean"][1:3]
        cov = model["cov_chroma"]

    h, w, c = data.shape
    diff = (data - mean).reshape(-1, c)
    inv_cov = np.linalg.inv(cov)  # (c, c)
    d2 = np.sum((diff @ inv_cov) * diff, axis=1)
    return np.sqrt(np.maximum(d2, 0.0)).reshape(h, w)

def colorize_distance_map(dist_map, vmax=20.0, title=None, colormap=cv2.COLORMAP_TURBO):
    """Converts the float map into a false-color image clipped to [0, vmax]."""
    norm = np.clip(dist_map / vmax, 0.0, 1.0)
    u8 = np.round(norm * 255.0).astype(np.uint8)
    colored = cv2.applyColorMap(u8, colormap)
    cv2.putText(
        colored, f"Mahalanobis (clip 0..{vmax:.0f} sigma)", (20, 40),
        cv2.FONT_HERSHEY_SIMPLEX, 1.0, (0, 0, 0), 4, cv2.LINE_AA
    )
    cv2.putText(
        colored, f"Mahalanobis (clip 0..{vmax:.0f} sigma)", (20, 40),
        cv2.FONT_HERSHEY_SIMPLEX, 1.0, (255, 255, 255), 2, cv2.LINE_AA
    )
    return colored

def combined_distance_map(bgr_img, model, lum_weight=0.5, bright_only=False, reg_eps=0.0):
    """Combines the chromatic Mahalanobis distance
    with the weighted contribution of luminance (L or Y):
        D = sqrt(D_chroma^2 + lum_weight * z_L^2)
    If `bright_only=True`, it counts only pixels brighter than the background (`z_L > 0`):
    this helps recover white/shiny surfaces by ignoring dark shadows on the canvas."""
    d_chroma = mahalanobis_distance_map(bgr_img, model, use_luminance = False, reg_eps = reg_eps)
    cs_img = convert_colorspace(bgr_img, model["space"]).astype(np.float64)

    lum = cs_img[:, :, 0]
    mu_l = model["mean"][0]
    sigma_l = max(float(model["std"][0]), 1.0)
    z_l = (lum - mu_l) / sigma_l
    if bright_only:
        z_l = np.maximum(z_l, 0.0)

    return np.sqrt(d_chroma ** 2 + lum_weight * (z_l ** 2))

def threshold_distance_map(dist_map, threshold=None, vmax_otsu=35.0):
    """
    Threshold the distance map:
    - if threshold is None -> use Otsu on the map clipped to [0, vmax_otsu]
    - otherwise -> directly apply dist_map > threshold
    Returns (threshold_used, uint8_0_255_mask).
    """
    if threshold is None:
        u8 = np.round(np.clip(dist_map, 0.0, vmax_otsu) / vmax_otsu * 255.0).astype(np.uint8)
        th_u8, mask = cv2.threshold(u8, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
        return float(th_u8) / 255.0 * vmax_otsu, mask

    mask = (dist_map > threshold).astype(np.uint8) * 255
    return float(threshold), mask

def make_mask_overlay(bgr_img, mask, label=None, alpha=0.40):
    """It superimposes the transparent green mask with a red outline onto the actual frame."""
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

# Debug
def print_bg_model(model):
    """Print the background model statistics in a legible format."""
    c0, c1, c2 = model["channels"]
    print(f"\n  [{model['space'].upper()}] pixel campionati = {model['n_pixels']} | "
          f"pixel scuri (ch0 < 5) = {model['black_pct']:.3f}%")
    print(f"    canali:   ({c0}, {c1}, {c2})")
    print(f"    media:    [{model['mean'][0]:6.2f}, {model['mean'][1]:6.2f}, {model['mean'][2]:6.2f}]")
    print(f"    std:      [{model['std'][0]:6.2f}, {model['std'][1]:6.2f}, {model['std'][2]:6.2f}]")
    print(f"    min:      [{model['min'][0]:6.1f}, {model['min'][1]:6.1f}, {model['min'][2]:6.1f}]")
    print(f"    max:      [{model['max'][0]:6.1f}, {model['max'][1]:6.1f}, {model['max'][2]:6.1f}]")
    print(f"    cond(cov 3x3) = {model['cond_3d']:.1f} | cond(cov 2x2 croma) = {model['cond_chroma']:.1f}")
    print("    covarianza 3x3:")
    for row in model["cov"]:
        print(f"      [{row[0]:7.3f}, {row[1]:7.3f}, {row[2]:7.3f}]")


def draw_bg_rect(bgr_img, rect, label=None):
    """Returns a copy of the frame with the sampling rectangle highlighted."""
    x1, y1, x2, y2 = rect
    vis = bgr_img.copy()
    cv2.rectangle(vis, (x1, y1), (x2, y2), (0, 255, 0), 3)
    if label:
        cv2.putText(
            vis, label, (x1, max(25, y1 - 8)),
            cv2.FONT_HERSHEY_SIMPLEX, 0.75, (0, 0, 0), 4, cv2.LINE_AA
        )
        cv2.putText(
            vis, label, (x1, max(25, y1 - 8)),
            cv2.FONT_HERSHEY_SIMPLEX, 0.75, (0, 255, 0), 2, cv2.LINE_AA
        )
    return vis

def save_distance_histogram(dist_map, rect, otsu_th, out_path, title, vmax=35.0):
    """Save the histogram (linear + log) of the distances, including the background and Otsu thresholds."""
    x1, y1, x2, y2 = rect
    bg_vals = dist_map[y1:y2, x1:x2].ravel()
    all_vals = dist_map.ravel()
    bg_p999 = float(np.percentile(bg_vals, 99.9))

    bins = np.linspace(0.0, vmax, 140)
    fig, axes = plt.subplots(2, 1, figsize=(10, 7), sharex=True)

    for ax, use_log in zip(axes, (False, True)):
        ax.hist(np.clip(all_vals, 0, vmax), bins=bins, color="steelblue", alpha=0.75, label="Intero frame")
        ax.hist(np.clip(bg_vals, 0, vmax), bins=bins, color="seagreen", alpha=0.65, label="Rettangolo sfondo")
        ax.axvline(bg_p999, color="darkgreen", linestyle="--", linewidth=1.8, label=f"Sfondo p99.9 = {bg_p999:.2f}")
        ax.axvline(otsu_th, color="crimson", linestyle="-", linewidth=1.8, label=f"Otsu = {otsu_th:.2f}")
        if use_log:
            ax.set_yscale("log")
            ax.set_ylabel("Conteggio pixel (log)")
        else:
            ax.set_ylabel("Conteggio pixel")
        ax.grid(True, alpha=0.3)
        ax.legend(loc="upper right")

    axes[0].set_title(title)
    axes[1].set_xlabel(f"Distanza di Mahalanobis [sigma] (valori > {vmax:.0f} accumulati nell'ultimo bin)")
    fig.tight_layout()
    fig.savefig(out_path, dpi=140)
    plt.close(fig)

def main():
    parser = argparse.ArgumentParser(description="Silhouette Passi 1-4: confronto croma 2D vs luminanza")
    parser.add_argument("--videos", nargs="+", default=["data/obj01.mp4", "data/obj03.mp4"])
    parser.add_argument("--calib", default="results/calibration.npz")
    parser.add_argument("--frame", type=int, default=200)
    parser.add_argument("--space", default="lab", choices=["lab", "yuv"])
    parser.add_argument("--rect", nargs=4, type=int, default=list(DEFAULT_BG_RECT), metavar=("X1", "Y1", "X2", "Y2"))
    parser.add_argument("--vmax-vis", type=float, default=20.0)
    parser.add_argument("--vmax-otsu", type=float, default=35.0)
    parser.add_argument("--th", type=float, default=None, help="soglia manuale in sigma (default: Otsu)")
    parser.add_argument("--lum-weight", type=float, default=0.5, help="peso della luminanza in comb_bright")
    parser.add_argument("--reg-eps", type=float, default=0.0, help="regolarizzazione diagonale covarianza (es. 1.0)")
    parser.add_argument("--out-dir", default="results/silhouette_debug")
    args = parser.parse_args()

    K, dist = load_calibration(args.calib)
    rect = tuple(args.rect)

    for video_path in args.videos:
        inspect_video_frame(
            video_path, args.frame, K, dist, rect,
            space=args.space, vmax_vis=args.vmax_vis, vmax_otsu=args.vmax_otsu,
            manual_th=args.th, lum_weight=args.lum_weight, reg_eps=args.reg_eps, out_dir=args.out_dir,
        )


if __name__ == "__main__":
    main()
