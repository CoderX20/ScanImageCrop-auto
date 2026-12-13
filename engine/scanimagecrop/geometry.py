import math

import cv2
import numpy as np
from PIL import Image


def translate(x, y):
    return np.float64([[1, 0, x], [0, 1, y], [0, 0, 1]])


def rotation(size, cw):
    w, h = size
    m = np.eye(3)
    m[:2] = cv2.getRotationMatrix2D((w / 2, h / 2), -cw, 1)
    corners = np.array([[0, 0, 1], [0, h, 1], [w, 0, 1], [w, h, 1]]) @ m.T
    low = np.floor(np.round(corners[:, :2].min(0), 9))
    high = np.ceil(np.round(corners[:, :2].max(0), 9))
    return translate(*-low) @ m, tuple(map(int, high - low))


def turn(image, cw, rgb):
    if not cw:
        return image, np.eye(3)
    w, h = image.size
    if cw % 90 == 0:
        idx = int(cw % 360 / 90)
        if not idx:
            return image, np.eye(3)
        op = [None, Image.Transpose.ROTATE_270, Image.Transpose.ROTATE_180, Image.Transpose.ROTATE_90][
            idx
        ]
        matrix = [None, [[0, -1, h], [1, 0, 0]], [[-1, 0, w], [0, -1, h]], [[0, 1, 0], [-1, 0, w]]][idx]
        return image.transpose(op), np.float64(matrix + [[0, 0, 1]])
    m, size = rotation(image.size, cw)
    # Coordinates in the transform describe edges. OpenCV samples pixel centres.
    pixel = translate(-0.5, -0.5) @ m @ translate(0.5, 0.5)
    color = tuple(rgb) if image.mode == "RGB" else round(np.dot(rgb, [0.299, 0.587, 0.114]))
    arr = cv2.warpAffine(np.asarray(image), pixel[:2], size, flags=cv2.INTER_CUBIC, borderValue=color)
    return Image.fromarray(arr), m


def apply(image, ops, rgb, limit):
    matrix = np.eye(3)
    swaps = False
    for op in ops:
        if set(op) == {"crop"}:
            l, t, r, b = op["crop"]
            if any(type(v) != int for v in (l, t, r, b)) or not (
                0 <= l < r <= image.width and 0 <= t < b <= image.height
            ):
                raise ValueError("裁剪框越界")
            image = image.crop((l, t, r, b))
            matrix = translate(-l, -t) @ matrix
        elif set(op) == {"rotate"}:
            angle = op["rotate"]
            if type(angle) not in (int, float) or not math.isfinite(angle):
                raise ValueError("旋转角度无效")
            if angle % 90 and math.prod(rotation(image.size, angle)[1]) > limit:
                raise ValueError("PIXEL_LIMIT")
            image, m = turn(image, angle, rgb)
            matrix = m @ matrix
            swaps ^= angle % 180 == 90
        else:
            raise ValueError("无效编辑操作")
    return image, matrix, swaps
