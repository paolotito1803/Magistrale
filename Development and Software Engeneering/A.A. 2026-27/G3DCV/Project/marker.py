import cv2
import numpy as np


def marker():

    with np.load('results/calibration.npy') as data:
        K = data['K']
        dist = data['dist']

    video = cv2.VideoCapture('data/obj01.mp4')

    if not video.isOpened():
        print("error open video")
    else:
        height = int(video.get(cv2.CAP_PROP_FRAME_HEIGHT))
        width = int(video.get(cv2.CAP_PROP_FRAME_WIDTH))
        map1, map2 = cv2.initUndistortRectifyMap(K, dist, None, K, (width, height), cv2.CV_16SC2)
        num_frame = 0
        tot_frame = int(video.get(cv2.CAP_PROP_FRAME_COUNT))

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

            cv2.namedWindow("undistorted", cv2.WINDOW_NORMAL)
            cv2.imshow("results/undistorted", frame_undistorted)
            cv2.waitKey(0)
            break

    video.release()
    cv2.destroyAllWindows()

marker()