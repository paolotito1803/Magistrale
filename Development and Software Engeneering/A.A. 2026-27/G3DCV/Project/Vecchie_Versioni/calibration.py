import json

import numpy as np
import cv2


def calibration():

    video = cv2.VideoCapture('../data/calibration.mp4')

    # num_frame: counter of the number of frames read so far (used for periodic sampling)
    num_frame = 0
    # step: the interval between one analyzed frame and the next (approximately 40 samples in total for the video)
    step = int(video.get(cv2.CAP_PROP_FRAME_COUNT) // 40)

    height = int(video.get(cv2.CAP_PROP_FRAME_HEIGHT))
    width = int(video.get(cv2.CAP_PROP_FRAME_WIDTH))
    error, K, dist, rvecs, tvecs = 0, 0, 0, 0, 0
    criteria = (cv2.TERM_CRITERIA_EPS + cv2.TERM_CRITERIA_MAX_ITER, 30, 0.001)

    # output: list of 2D points (in pixels) detected in each valid frame; increases by 1 array for each valid view
    output = []
    # objpoints: list of the actual 3D grid points of the chessboard; must have the same output length
    objpoints = []

    rows, cols = 6, 9
    # grid_y: a (6, 9) matrix containing the row coordinates (0..5) for each interior angle
    # grid_x: a (6, 9) matrix with column coordinates (0..8) for each interior vertex
    grid_y, grid_x = np.mgrid[0:rows, 0:cols]

    # objp: a (54, 3) float32 array containing 3D coordinates (X, Y, Z) fixed on the chessboard plane (Z remains 0)
    objp = np.zeros((rows * cols, 3), dtype=np.float32)
    objp[:, 0] = grid_x.ravel()  # flattens the columns (0–8, repeated per row) into column X
    objp[:, 1] = grid_y.ravel()  # flattens the rows (0..5) in column Y

    if not video.isOpened():
        print("error open video")
    else:
        while True:
            ok, frame = video.read()
            if not ok:
                if num_frame < int(video.get(cv2.CAP_PROP_FRAME_COUNT)):
                    print("Failed to read a frame")
                    break
                else:
                    print("end video")
                    break
            num_frame += 1
            if num_frame % step == 0:
                # new_frame: 2D grayscale image (height, width) used to find intersections
                new_frame = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
                # inside: a Boolean value of True if all 54 (9, 6) interior angles were found in the frame
                # angle: a (54, 1, 2) float32 array containing the 2D coordinates in pixels of the intersections (None if inside is False)
                inside, angle = cv2.findChessboardCorners(new_frame, (9, 6))
                if inside:
                    cv2.cornerSubPix(new_frame, angle, (11, 11), (-1, -1), criteria)
                    output.append(angle)
                    objpoints.append(objp)

        video.release()

        # error: RMS reprojection error in pixels (measures how well the reprojected 3D points match the detected 2D points)
        # K: 3x3 intrinsic matrix of the camera (focal lengths fx, fy, and optical center cx, cy)
        # dist: vector of lens distortion coefficients (radial and tangential)
        # rvecs: list of rotation vectors (one per valid frame) of the checkerboard relative to the camera
        # tvecs: list of translation vectors (one per valid frame) of the checkerboard relative to the camera

        if len(output) >= 20:
            error, K, dist, rvecs, tvecs = cv2.calibrateCamera(
                objpoints, output, (width, height), None, None, flags=cv2.CALIB_ZERO_TANGENT_DIST
            )
            # saving data
            #python format
            data = np.savez('../results/calibration.npz', K = K, dist = dist)

            # json format
            json_data = {
                "K" : K.tolist(),
                "dist" : dist.tolist()
            }

            with open('../results/calibration.json', 'w', encoding ="utf-8") as f:
                json.dump(json_data, f)

        # Debug print: checks the number of views collected, intrinsic parameters, error, distortion, and resolution
        print("output = ", len(output))
        print("objpoints = ", len(objpoints))
        print("k = ",  K)
        print("error = ",error)
        print("dist =", dist)
        print((width, height))


calibration()