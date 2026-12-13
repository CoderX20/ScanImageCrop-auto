import math
from statistics import median

import cv2
import numpy as np


def geometry(row, o):
    pts = np.float32(row["poly"])
    if not cv2.isContourConvex(pts) or cv2.contourArea(pts) < 4:
        return False
    edges = np.roll(pts, -1, axis=0) - pts
    u, v = (edges[0] - edges[2]) / 2, (edges[1] - edges[3]) / 2
    if np.linalg.norm(v) > np.linalg.norm(u):
        u, v = v, u
    w, h = map(float, map(np.linalg.norm, (u, v)))
    if h < 1 or w / h < o["min_aspect_ratio"]:
        return False
    base = 90 if abs(u[1]) > abs(u[0]) else 0
    if u[base // 90] < 0:
        u = -u
    delta = (math.degrees(math.atan2(u[1], u[0])) + 45) % 90 - 45
    if abs(delta) > o["max_axis_deviation_deg"]:
        return False
    normal = np.array([-u[1], u[0]])
    indices = np.argsort(pts @ normal)
    top, bottom = [pair[np.argsort(pts[pair] @ u)] for pair in (indices[:2], indices[2:])]
    quad = pts[[*top, *bottom[::-1]]]
    width, height = max(2, round(w)), max(2, round(h))
    matrix = cv2.getPerspectiveTransform(
        quad, np.float32([[0, 0], [width - 1, 0], [width - 1, height - 1], [0, height - 1]])
    )
    row.update(base=base, delta=delta, line_size=(width, height), inverse=np.linalg.inv(matrix).tolist())
    return True


def select(boxes, threshold):
    kept = []
    for item in sorted(boxes, key=lambda b: b["score"] or 0, reverse=True):
        if item["score"] is not None and item["score"] < threshold:
            continue
        a = np.float32(item["poly"])
        dup = False
        for prev in kept:
            b = np.float32(prev["poly"])
            intersection = cv2.intersectConvexConvex(a, b)[0]
            if intersection > 0.8 * (cv2.contourArea(a) + cv2.contourArea(b) - intersection):
                dup = True
                break
        if not dup:
            kept.append(dict(item))
    return kept


def vote(rows, o):
    counts = {k: 0 for k in range(0, 360, 90)}
    for r in rows:
        if "direction" in r:
            counts[r["direction"]] += 1
    n = sum(counts.values())
    main = max(counts, key=counts.get) if n else None
    ratio = counts[main] / n if n else None
    reason = None
    if n < o["min_valid_blocks"] or n / max(len(rows), 1) < o["min_valid_fraction"]:
        reason = "INSUFFICIENT_TEXT_EVIDENCE"
    elif ratio < o["direction_ratio"]:
        reason = "DIRECTION_RATIO_TOO_LOW"
    return {
        "counts": counts,
        "valid_count": n,
        "eligible_count": len(rows),
        "dominant_deg": main,
        "direction_ratio": ratio,
        "rotation_clockwise": None if reason else (-main) % 360,
        "reason_code": reason,
    }


def skew(values, g):
    m = median(values) if values else None
    keep = [d for d in values if abs(d - m) <= g["skew_tolerance_deg"]]
    stats = {"residuals": values, "median": m, "inliers": len(keep)}
    if len(keep) < g["min_skew_inliers"] or len(keep) * 2 <= len(values):
        return None, stats, "SKEW_UNCERTAIN"
    delta = median(keep)
    if abs(delta) > g["max_deskew_deg"]:
        return None, stats, "SKEW_TOO_LARGE"
    return -delta if abs(delta) >= g["min_deskew_deg"] else 0, stats, None


def estimate(model, page, cfg, inv, record, stage):
    o, g = cfg["ocr"], cfg["geometry"]
    rgb = np.asarray(page.convert("RGB"))
    stage("ocr_detect", size=page.size)
    raw = model.detect(rgb)
    record("detect", raw, None)
    rows = select(raw["boxes"], o["min_detection_score"])
    valid = []
    for row in rows:
        row["original_poly"] = cv2.perspectiveTransform(np.float32([row["poly"]]), inv)[0].tolist()
        if geometry(row, o):
            valid.append(row)
        else:
            row["invalid"] = "AMBIGUOUS_GEOMETRY"
    result = {"rotation_clockwise": None, "deskew_cw": 0, "reason_code": None}
    if g["enable_direction"]:
        for i in range(0, len(valid), 8):
            block = valid[i : i + 8]
            stage("ocr_classify", first=i, total=len(valid))
            lines = [
                cv2.warpPerspective(
                    rgb,
                    np.array(r["inverse"]),
                    r["line_size"],
                    flags=cv2.INTER_LINEAR | cv2.WARP_INVERSE_MAP,
                    borderMode=cv2.BORDER_REPLICATE,
                )
                for r in block
            ]
            preds = model.classify(lines)
            record("line_classification", preds, [r["poly"] for r in block])
            for r, p in zip(block, preds, strict=True):
                r.update(p)
                if p["score"] >= o["min_orientation_score"]:
                    r["direction"] = (r["base"] + p["label"]) % 360
                else:
                    r["invalid"] = "LOW_SCORE"
        result.update(vote(rows, o))
        stage("ocr_vote", **result)
        valid = [r for r in valid if r.get("direction") == result["dominant_deg"]]
    record("lines", {}, rows)
    if g["enable_deskew"] and not result["reason_code"]:
        d, stats, reason = skew([r["delta"] for r in valid], g)
        result.update(deskew_cw=d, skew=stats, reason_code=reason)
        stage("deskew", deskew_cw=d, inliers=stats["inliers"], reason=reason)
    return result
