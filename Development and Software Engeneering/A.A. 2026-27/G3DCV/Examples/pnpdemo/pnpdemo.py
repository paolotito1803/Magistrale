"""
PnP demo: estimate the camera pose w.r.t. a planar marker and draw a cube on it.
--------------------------------------------------------------------------------
Geometric and 3D Computer Vision
Filippo Bergamasco + Claude Code by Anthropic
--------------------------------------------------------------------------------


The marker is a 6 cm black square outline with one corner cut off (each of the
two sides touching the cut is 4.5 cm long) and a black dot at its center.

Pipeline:
  1. Canny edge detection
  2. Contour extraction
  3. Polygon approximation (approxPolyDP): keep only polygons with 5 vertices
  4. Sort the 5 corners: the two vertices closest together form the cut edge
  5. Sanity check: is there a black dot at the center of the marker?
  6. Pose estimation, with one of two methods (see METHOD below):
       - "pnp":        cv2.solvePnP
       - "homography": cv2.findHomography + manual factorization of K^-1 H
  7. Build the camera matrix P = K [R | t] explicitly
  8. Project the 8 vertices of a 6 cm cube with P and draw its edges

Live mode hotkeys:
  P      use solvePnP
  H      use the homography factorization
  SPACE  print K, R, t and P of the current frame
  Q/ESC  quit

"""

import sys

import cv2
import numpy as np


# =============================================================================
# Global parameters (tune these)
# =============================================================================

# Pose estimation method: "pnp" or "homography" (switch live with P / H)
METHOD = "pnp"

# Camera to open and resolution to force
CAMERA_INDEX = 0
CAMERA_WIDTH = 1920
CAMERA_HEIGHT = 1080

# Edge detection
BLUR_KERNEL_SIZE = 5        # Gaussian blur before Canny (odd number)
CANNY_LOW = 50              # Canny hysteresis thresholds
CANNY_HIGH = 150

# Polygon approximation: epsilon = APPROX_EPSILON * contour perimeter
APPROX_EPSILON = 0.02

# Discard contours whose area (in pixels^2) is smaller than this
MIN_CONTOUR_AREA = 5000

# Black dot check: the gray level at the marker center must be below this
DOT_MAX_GRAY = 180

FOCAL_LENGTH = 1400

# Marker and cube size (cm)
MARKER_SIZE = 6.0
CUT_SIDE = 4.5              # length of the sides touching the cut corner
CUBE_SIZE = 6.0


# =============================================================================
# Marker model (world reference system, in cm)
# =============================================================================
#
# The origin is at the corner opposite to the cut one. The marker lies on
# the plane Z = 0, and Z points out of the paper (towards the camera), so the
# cube grows "upwards" from the marker.
#
#        Y
#        ^
#   (0,6)+-----------+ (4.5,6)
#        |            \
#        |             + (6,4.5)
#        |     o       |
#        |             |
#   (0,0)+-------------+ (6,0)  --> X
#
# The points are listed in the same cyclic order in which we will sort the
# image corners. The cut edge is the one between index 2 and index 3.
#
MARKER_POINTS_3D = np.array([
    [0.0,         0.0,         0.0],
    [0.0,         MARKER_SIZE, 0.0],
    [CUT_SIDE,    MARKER_SIZE, 0.0],
    [MARKER_SIZE, CUT_SIDE,    0.0],
    [MARKER_SIZE, 0.0,         0.0],
], dtype=np.float64)


# =============================================================================
# Camera intrinsics (rough guess: the camera is NOT calibrated)
# =============================================================================

def build_K(image_width, image_height):
    """Intrinsic matrix with focal length = image width (unless FOCAL_LENGTH
    is set) and principal point at the image center.
    No skew, square pixels, no lens distortion."""
    if FOCAL_LENGTH is None:
        f = float(image_width)
    else:
        f = float(FOCAL_LENGTH)
    cx = image_width / 2.0
    cy = image_height / 2.0
    K = np.array([
        [f,   0.0, cx],
        [0.0, f,   cy],
        [0.0, 0.0, 1.0],
    ])
    return K


# =============================================================================
# Marker detection
# =============================================================================

def find_pentagons(gray):
    """Return a list of 5-vertex convex polygons found in the image.
    Each polygon is a (5, 2) float array of pixel coordinates."""

    # 1. Smooth the image to remove noise, then detect edges
    blurred = cv2.GaussianBlur(gray, (BLUR_KERNEL_SIZE, BLUR_KERNEL_SIZE), 0)
    edges = cv2.Canny(blurred, CANNY_LOW, CANNY_HIGH)

    # Canny may leave the corners "opened", that's bad for findContours
    edges = cv2.morphologyEx( edges, cv2.MORPH_CLOSE, np.ones((3,3)))

    # 2. Extract closed contours from the edges
    contours, _ = cv2.findContours(edges, cv2.RETR_LIST, cv2.CHAIN_APPROX_NONE)

    pentagons = []
    for contour in contours:
        # Skip small blobs
        if cv2.contourArea(contour) < MIN_CONTOUR_AREA:
            continue

        # 3. Approximate the contour with a polygon
        perimeter = cv2.arcLength(contour, True)
        polygon = cv2.approxPolyDP(contour, APPROX_EPSILON * perimeter, True)

        # Keep only convex polygons with exactly 5 vertices
        if len(polygon) != 5:
            continue

        pentagons.append(polygon.reshape(5, 2).astype(np.float64))

    return pentagons


def sort_corners(corners):
    """Reorder the 5 image corners so that they match MARKER_POINTS_3D.

    After sorting:
      - the polygon is traversed with a fixed orientation (all turns
        positive in pixel coordinates, i.e. clockwise on screen since the
        image y axis points down);
      - the cut edge (the shortest one) goes from corner 2 to corner 3.

    Returns None if the polygon is not convex (it cannot be our marker).
    """

    # Make the orientation consistent. findContours does NOT guarantee it:
    # outer borders and hole borders are traced in opposite directions.
    # At each corner i, take the two edge vectors going to the next two
    # corners, seen as 3D vectors (x, y, 0). Their cross product points
    # along Z, and the sign of its third component tells which way the
    # polygon turns there. The marker is convex, so all turns must have
    # the same sign: that sign gives the orientation.
    num_positive = 0
    num_negative = 0
    for i in range(5):
        u = corners[(i + 1) % 5] - corners[i]
        v = corners[(i + 2) % 5] - corners[i]
        turn = np.cross([u[0], u[1], 0.0], [v[0], v[1], 0.0])
        if turn[2] > 0:
            num_positive += 1
        elif turn[2] < 0:
            num_negative += 1

    if num_positive == 5:
        pass                      # already in the right orientation
    elif num_negative == 5:
        corners = corners[::-1]   # reverse the traversal direction
    else:
        return None               # mixed (or zero) turns: not convex

    # Find the shortest edge: it goes from corner k to corner k+1
    shortest_length = None
    k = 0
    for i in range(5):
        length = np.linalg.norm(corners[(i + 1) % 5] - corners[i])
        if shortest_length is None or length < shortest_length:
            shortest_length = length
            k = i

    # Rotate the list so that the shortest edge becomes the edge 2 -> 3
    sorted_corners = []
    for i in range(5):
        sorted_corners.append(corners[(k - 2 + i) % 5])
    return np.array(sorted_corners)


def line_through(p, q):
    """Homogeneous line through two image points p and q (cross product)."""
    return np.cross([p[0], p[1], 1.0], [q[0], q[1], 1.0])


def intersect(l1, l2):
    """Intersection point of two homogeneous lines (cross product)."""
    x = np.cross(l1, l2)
    return x[:2] / x[2]


def marker_center_in_image(corners):
    """Image of the marker center (3, 3), using only lines and intersections.

    Perspective projection maps lines to lines (and intersections to
    intersections), so this construction is exact without knowing the pose:
      1. the missing corner (6,6) is where the extensions of edge 1->2
         (the line Y = 6) and edge 4->3 (the line X = 6) meet;
      2. the center is the intersection of the two diagonals of the square:
         (0,0)-(6,6) and (0,6)-(6,0).
    """
    missing_corner = intersect(line_through(corners[1], corners[2]),
                               line_through(corners[4], corners[3]))
    diagonal_1 = line_through(corners[0], missing_corner)
    diagonal_2 = line_through(corners[1], corners[4])
    return intersect(diagonal_1, diagonal_2)


def has_center_dot(gray, corners):
    """True if there is a dark dot at the marker center."""
    cx, cy = marker_center_in_image(corners)
    x, y = int(round(cx)), int(round(cy))
    h, w = gray.shape
    if x < 1 or y < 1 or x >= w - 1 or y >= h - 1:
        return False
    # Average a small 3x3 window to be a little more robust to noise
    patch = gray[y - 1:y + 2, x - 1:x + 2]
    return patch.mean() < DOT_MAX_GRAY


def detect_marker(gray):
    """Return the 5 sorted image corners of the marker, or None."""
    best = None
    best_area = 0.0
    for pentagon in find_pentagons(gray):
        corners = sort_corners(pentagon)
        if corners is None:
            continue # Not convex!
        if not has_center_dot(gray, corners):
            continue
        # The black outline has an outer and an inner border, so we usually
        # find two pentagons. The marker size refers to the OUTER border,
        # which is the one with the largest area.
        area = cv2.contourArea(corners.astype(np.float32))
        if area > best_area:
            best_area = area
            best = corners
    return best


# =============================================================================
# Pose estimation
# =============================================================================

def pose_from_pnp(corners, K):
    """Camera pose using OpenCV's solvePnP."""
    dist_coeffs = np.zeros(5)        # no lens distortion
    ok, rvec, tvec = cv2.solvePnP(MARKER_POINTS_3D, corners, K, dist_coeffs)
    if not ok:
        return None, None
    R, _ = cv2.Rodrigues(rvec)       # rotation vector -> rotation matrix
    t = tvec.reshape(3)
    return R, t


def pose_from_homography(corners, K):
    """Camera pose by factorizing the plane-to-image homography.

    For points on the plane Z = 0:
        x ~ K [r1 r2 r3 t] [X Y 0 1]^T = K [r1 r2 t] [X Y 1]^T
    so the homography from the marker plane to the image is
        H ~ K [r1 r2 t]   (up to an unknown scale factor)
    """

    # Homography from marker plane (X, Y) to image (u, v)
    plane_points = MARKER_POINTS_3D[:, :2]
    H, _ = cv2.findHomography(plane_points, corners)

    # Remove the intrinsics: A = K^-1 H = lambda * [r1 r2 t]
    A = np.linalg.inv(K) @ H
    a1 = A[:, 0]
    a2 = A[:, 1]
    a3 = A[:, 2]

    # r1 and r2 must be unit vectors: use their norms to recover the scale.
    # (With noise the two norms differ slightly, so we average them.)
    scale = 2.0 / (np.linalg.norm(a1) + np.linalg.norm(a2))

    # The sign of the scale is also unknown: the marker must be in front of
    # the camera, i.e. t_z > 0
    if a3[2] < 0:
        scale = -scale

    r1 = scale * a1
    r2 = scale * a2
    t = scale * a3
    r3 = np.cross(r1, r2)            # third axis orthogonal to the other two

    R = np.column_stack([r1, r2, r3])

    # Because of noise, R is only approximately a rotation matrix.
    # Project it onto the closest true rotation matrix using the SVD.
    U, _, Vt = np.linalg.svd(R)
    R = U @ Vt

    return R, t


# =============================================================================
# Projection and drawing
# =============================================================================

def build_camera_matrix(K, R, t):
    """P = K [R | t], a 3x4 matrix."""
    Rt = np.column_stack([R, t])
    return K @ Rt


def project_point(P, X):
    """Project a 3D point X = (X, Y, Z) to pixel coordinates (u, v)."""
    X_h = np.array([X[0], X[1], X[2], 1.0])    # homogeneous coordinates
    x_h = P @ X_h
    return x_h[:2] / x_h[2]


def cube_vertices():
    """The 8 vertices of a cube standing on the marker (Z points up)."""
    s = CUBE_SIZE
    return [
        # bottom face (on the marker, Z = 0)
        (0, 0, 0), (s, 0, 0), (s, s, 0), (0, s, 0),
        # top face (Z = s)
        (0, 0, s), (s, 0, s), (s, s, s), (0, s, s),
    ]


# Pairs of vertex indices that form the 12 edges of the cube
CUBE_EDGES = [
    (0, 1), (1, 2), (2, 3), (3, 0),   # bottom face
    (4, 5), (5, 6), (6, 7), (7, 4),   # top face
    (0, 4), (1, 5), (2, 6), (3, 7),   # vertical edges
]


def to_int_point(p):
    return (int(round(p[0])), int(round(p[1])))


def draw_cube(image, P):
    projected = [project_point(P, X) for X in cube_vertices()]
    for i, j in CUBE_EDGES:
        cv2.line(image, to_int_point(projected[i]), to_int_point(projected[j]),
                 (0, 255, 255), 3, cv2.LINE_AA)


def draw_axes(image, P):
    """Draw the world reference system: X red, Y green, Z blue."""
    origin = to_int_point(project_point(P, (0, 0, 0)))
    length = MARKER_SIZE / 2
    axes = [((length, 0, 0), (0, 0, 255)),
            ((0, length, 0), (0, 255, 0)),
            ((0, 0, length), (255, 0, 0))]
    for end, color in axes:
        cv2.line(image, origin, to_int_point(project_point(P, end)), color, 4,
                 cv2.LINE_AA)


def draw_corners(image, corners):
    """Draw the detected corners with their index."""
    for i, c in enumerate(corners):
        cv2.circle(image, to_int_point(c), 6, (255, 0, 255), -1)
        cv2.putText(image, str(i), to_int_point(c + 10),
                    cv2.FONT_HERSHEY_SIMPLEX, 1.0, (255, 0, 255), 2)


# =============================================================================
# Main
# =============================================================================

def draw_status(image, text, color):
    """Write a status line in the top-left corner of the image."""
    cv2.putText(image, text, (20, 50), cv2.FONT_HERSHEY_SIMPLEX, 1.2,
                (0, 0, 0), 6, cv2.LINE_AA)      # black outline for readability
    cv2.putText(image, text, (20, 50), cv2.FONT_HERSHEY_SIMPLEX, 1.2,
                color, 2, cv2.LINE_AA)


def process_frame(frame, verbose=True):
    """Detect the marker, estimate the pose and draw the cube on the frame.
    If verbose is True, print the matrices to the terminal."""
    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
    h, w = gray.shape
    K = build_K(w, h)

    output = frame.copy()

    corners = detect_marker(gray)
    if corners is None:
        if verbose:
            print("Marker not found")
        draw_status(output, METHOD + ": marker not found", (0, 0, 255))
        return output

    if METHOD == "pnp":
        R, t = pose_from_pnp(corners, K)
    elif METHOD == "homography":
        R, t = pose_from_homography(corners, K)
    else:
        raise ValueError("Unknown METHOD: " + METHOD)
    if R is None:
        if verbose:
            print("Pose estimation failed")
        draw_status(output, METHOD + ": pose estimation failed", (0, 0, 255))
        return output

    P = build_camera_matrix(K, R, t)

    # Reprojection error of the marker corners (in pixels)
    errors = [np.linalg.norm(project_point(P, X) - c)
              for X, c in zip(MARKER_POINTS_3D, corners)]

    if verbose:
        np.set_printoptions(precision=4, suppress=True)
        print("Method:", METHOD)
        print("K =\n", K)
        print("R =\n", R)
        print("t (cm) =", t)
        print("P =\n", P)
        print("Mean reprojection error (px): %.2f" % np.mean(errors))

    draw_status(output, "%s: reprojection error %.2f px, distance %.1f cm"
                % (METHOD, np.mean(errors), np.linalg.norm(t)), (0, 255, 0))
    draw_corners(output, corners)
    draw_cube(output, P)
    draw_axes(output, P)
    return output


def open_camera():
    """Open the camera and force the resolution to CAMERA_WIDTH x CAMERA_HEIGHT."""
    # On Windows, DirectShow exposes the camera resolutions more reliably
    if sys.platform.startswith("win"):
        cap = cv2.VideoCapture(CAMERA_INDEX, cv2.CAP_DSHOW)
    else:
        cap = cv2.VideoCapture(CAMERA_INDEX)
    if not cap.isOpened():
        raise RuntimeError("Could not open camera %d" % CAMERA_INDEX)

    # MJPG lets many USB cameras deliver Full HD at a usable frame rate
    cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"MJPG"))
    cap.set(cv2.CAP_PROP_FRAME_WIDTH, CAMERA_WIDTH)
    cap.set(cv2.CAP_PROP_FRAME_HEIGHT, CAMERA_HEIGHT)

    w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
    h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    print("Camera %d opened at %dx%d" % (CAMERA_INDEX, w, h))
    if (w, h) != (CAMERA_WIDTH, CAMERA_HEIGHT):
        print("Warning: requested %dx%d" % (CAMERA_WIDTH, CAMERA_HEIGHT))
    return cap


def run_camera():
    """Real-time demo on the camera stream."""
    global METHOD    # changed by the P / H hotkeys

    cap = open_camera()
    cv2.namedWindow("PnP demo", cv2.WINDOW_NORMAL)
    print("Hotkeys: P = solvePnP, H = homography, SPACE = print matrices, "
          "Q/ESC = quit")

    print_next_frame = False
    while True:
        ok, frame = cap.read()
        if not ok:
            print("Failed to read a frame")
            break

        # K is built from the actual frame size inside process_frame
        output = process_frame(frame, verbose=print_next_frame)
        print_next_frame = False
        cv2.imshow("PnP demo", output)

        key = cv2.waitKey(1) & 0xFF
        if key in (ord("p"), ord("P")):
            METHOD = "pnp"
        elif key in (ord("h"), ord("H")):
            METHOD = "homography"
        elif key == ord(" "):
            print_next_frame = True
        elif key in (ord("q"), ord("Q"), 27):     # 27 = ESC
            break

    cap.release()
    cv2.destroyAllWindows()


def main():
    run_camera()


if __name__ == "__main__":
    main()
