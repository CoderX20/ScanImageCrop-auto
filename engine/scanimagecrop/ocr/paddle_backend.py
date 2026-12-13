"""Local PaddleOCR v5 DB detection and PP-LCNet line classification via Paddle Inference."""

import os

import cv2
import numpy as np
import pyclipper

from ..vlm.backend import digest


def normalize(array):
    return (
        (array.astype("float32") / 255 - np.float32([0.485, 0.456, 0.406]))
        / np.float32([0.229, 0.224, 0.225])
    ).transpose(2, 0, 1)


class Paddle:
    def __init__(self, root, cfg):
        o = cfg["ocr"]
        if o["backend"] != "paddle" or o["device"] != "cpu":
            raise ValueError("OCR 仅支持本地 Paddle CPU")
        if o["doc_ori_model_dir"] or o["rec_model_dir"]:
            raise ValueError("可选辅助模型未启用，请将路径设为 null")
        self.threshold = o["min_detection_score"]
        self.identity = {}
        cache = root / "cache/paddle"
        cache.mkdir(parents=True, exist_ok=True)
        for k in ("USERPROFILE", "HOME", "PADDLE_HOME"):
            os.environ[k] = str(cache)
        import paddle

        self.identity["paddle"] = paddle.__version__

        def load(key, name):
            folder = root / o[key + "_model_dir"]
            desc = (folder / "inference.yml").read_text("utf8")
            if "model_name: " + name not in desc:
                raise ValueError("模型类型错误 " + str(folder))
            files = [folder / ("inference." + x) for x in ("json", "pdiparams", "yml")]
            self.identity[key] = {p.name: digest(p) for p in files}
            conf = paddle.inference.Config(str(files[0]), str(files[1]))
            conf.disable_gpu()
            conf.disable_glog_info()
            conf.set_cpu_math_library_num_threads(4)
            conf.disable_mkldnn()
            return paddle.inference.create_predictor(conf)

        self.det = load("det", "PP-OCRv5_mobile_det")
        self.cls = (
            load("line_ori", "PP-LCNet_x1_0_textline_ori")
            if cfg["geometry"]["enable_direction"]
            else None
        )

    @staticmethod
    def predict(net, tensor):
        handle = net.get_input_handle(net.get_input_names()[0])
        handle.reshape(list(tensor.shape))
        handle.copy_from_cpu(np.ascontiguousarray(tensor))
        net.run()
        return net.get_output_handle(net.get_output_names()[0]).copy_to_cpu()

    def detect(self, rgb):
        h, w = rgb.shape[:2]
        scale = min(1, 1600 / max(w, h))
        sw, sh = [max(32, round(s * scale / 32) * 32) for s in (w, h)]
        inp = cv2.resize(rgb[:, :, ::-1], (sw, sh))
        scores = self.predict(self.det, normalize(inp)[None])[0, 0]
        if not np.isfinite(scores).all():
            raise ValueError("invalid detection tensor")
        contours, _ = cv2.findContours(
            (scores > 0.3).astype("uint8"), cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE
        )
        boxes = []
        for contour in contours[:1000]:
            rect = cv2.minAreaRect(contour)
            if min(rect[1]) < 3:
                continue
            x, y, bw, bh = cv2.boundingRect(contour)
            mask = cv2.fillPoly(np.zeros((bh, bw), np.uint8), [contour - [x, y]], 1)
            score = cv2.mean(scores[y : y + bh, x : x + bw], mask)[0]
            quad = cv2.boxPoints(rect)
            offset = pyclipper.PyclipperOffset()
            offset.AddPath(
                np.rint(quad).astype(int).tolist(), pyclipper.JT_ROUND, pyclipper.ET_CLOSEDPOLYGON
            )
            paths = offset.Execute(cv2.contourArea(quad) * 1.5 / cv2.arcLength(quad, True))
            if len(paths) != 1:
                continue
            poly = cv2.boxPoints(cv2.minAreaRect(np.float32(paths[0])))
            poly = np.clip(poly / [scores.shape[1], scores.shape[0]], 0, 1) * [w - 1, h - 1]
            boxes.append({"poly": poly.tolist(), "score": score})
        return {
            "boxes": boxes,
            "resize": [sw, sh],
            "input_size": [w, h],
            "padding": [0, 0],
            "map_shape": scores.shape,
            "pixel_threshold": 0.3,
            "box_threshold": self.threshold,
            "scale": [sw / w, sh / h],
        }

    def classify(self, lines):
        tensor = np.stack([normalize(cv2.resize(line, (160, 80))) for line in lines])
        preds = self.predict(self.cls, tensor)
        if (
            preds.shape != (len(lines), 2)
            or not np.isfinite(preds).all()
            or not np.allclose(preds.sum(axis=1), 1, atol=0.001)
        ):
            raise ValueError("invalid orientation tensor")
        return [
            {"label": int(np.argmax(p)) * 180, "score": float(p.max()), "scores": p.tolist()}
            for p in preds
        ]
