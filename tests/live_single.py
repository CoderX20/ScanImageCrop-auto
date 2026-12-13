"""Four-direction Paddle inference test on independent generated pages."""

from pathlib import Path

import numpy as np
from scanimagecrop.config import DEFAULT
from scanimagecrop.diagnostic import sample
from scanimagecrop.ocr.orientation import estimate
from scanimagecrop.ocr.paddle_backend import Paddle

if __name__ == "__main__":
    model = Paddle(Path(__file__).resolve().parents[1], DEFAULT)
    for angle in (0, 90, 180, 270):
        im = sample().rotate(angle, expand=True)
        result = estimate(model, im, DEFAULT, np.eye(3), lambda *a: None, lambda *a, **k: None)
        print(angle, result["counts"], result["rotation_clockwise"], result["deskew_cw"])
        assert not result["reason_code"] and result["rotation_clockwise"] == angle
