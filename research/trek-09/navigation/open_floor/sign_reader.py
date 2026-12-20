"""SDD-173 local sign reader. Empty views do not certify an empty location."""
from __future__ import annotations

VERSION = "1.0.0"


def classify(bgr):
    """Dominant colour on the border. Grey backgrounds have no group."""
    if len(bgr) != 3 or not all(0 <= x <= 255 for x in bgr):
        raise ValueError("bad_colour")
    low, mid, high = sorted(bgr)
    if high - mid < 35 or high < 70:
        return None
    return ("blue", "green", "red")[list(bgr).index(high)]


def combine(node, frames):
    """Only fuse samples from one stop, ordered by camera sequence."""
    found, last = None, -1
    if not isinstance(node, str) or not node or not 1 <= len(frames) <= 2:
        raise ValueError("capture")
    for sequence, location, reading in frames:
        if location != node or type(sequence) is not int or sequence <= last:
            raise ValueError("sample_binding")
        last = sequence
        if reading is not None:
            number, group = reading
            if type(number) is not int or not 0 <= number < 50 or group not in ("red", "blue", "green"):
                raise ValueError("sign")
            if found is not None and found != reading:
                raise ValueError("disagreement")
            found = reading
    if found is None:
        return []
    return [dict(node=node, id=f"e{found[0]}", group=found[1])]


class Reader:
    """One planar ArUco 4x4_50 code with a coloured outer rim, at most one per station."""

    def __init__(self):
        import cv2
        dictionary = cv2.aruco.getPredefinedDictionary(cv2.aruco.DICT_4X4_50)
        self.detector = cv2.aruco.ArucoDetector(dictionary)

    def read(self, bgr):
        import cv2
        import numpy as np
        if bgr.dtype != np.uint8 or bgr.shape != (144, 192, 3):
            raise ValueError("camera_format")
        corners, ids, _ = self.detector.detectMarkers(bgr)
        if ids is None:
            return None
        if len(ids) != 1:
            raise ValueError("multiple_signs")
        dst = np.float32([[30, 30], [89, 30], [89, 89], [30, 89]])
        pose = cv2.getPerspectiveTransform(corners[0].reshape(4, 2), dst)
        patch = cv2.warpPerspective(bgr, pose, (120, 120))
        strip = np.vstack((patch[5:14, 22:98], patch[106:115, 22:98]))
        group = classify(np.median(strip, axis=(0, 1)).tolist())
        return None if group is None else (int(ids[0, 0]), group)
