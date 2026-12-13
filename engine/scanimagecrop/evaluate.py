"""Report metrics from saved predictions. Quality is undefined until human review."""

import csv
from collections import Counter
from pathlib import Path

from .db import now


def report(rows, directory, name):
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    keys = [(r["input"], r.get("input_sha256")) for r in rows]
    if len(set(keys)) != len(keys):
        raise ValueError("同一批次包含重复的页面记录")
    counts = Counter()
    path = directory / (name + ".csv")
    with path.open("x", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(
            [
                "目录",
                "文件",
                "初裁框 B1",
                "二裁动作",
                "排除方向",
                "待复核",
                "复核原因",
                "初裁 ms",
                "二裁 ms",
                "批次",
                "任务",
                "状态",
                "原因",
                "写出已确认",
                "候选框 B",
                "渲染框 E",
                "有效块",
                "候选块",
                "方向票数 0/90/180/270",
                "方向占比",
                "顺时针校正",
                "偏角校正",
                "定位 ms",
                "OCR ms",
                "写出 ms",
                "总耗时 ms",
                "复核",
                "源 SHA256",
                "结果 SHA256",
            ]
        )
        for r in rows:
            source = Path(r["input"])
            status = r["status"]
            review = r.get("review") or []
            votes = r.get("counts")
            cells = [
                source.parent.name,
                source.name,
                r.get("B1"),
                r.get("stage2_action"),
                r.get("adjacent_side"),
                r.get("needs_review"),
                "、".join(r.get("review_reasons", [])),
                r.get("stage1_ms"),
                r.get("stage2_ms"),
                r.get("batch_id"),
                r.get("task_id"),
                status,
                r.get("reason_code"),
                r.get("output_committed"),
                r.get("box_px"),
                r.get("render_box"),
                r.get("valid_count"),
                r.get("eligible_count"),
                "/".join(str(votes.get(str(a), 0)) for a in (0, 90, 180, 270)) if votes else None,
                *[
                    r.get(k)
                    for k in (
                        "direction_ratio",
                        "rotation_clockwise",
                        "deskew_cw",
                        "vlm_ms",
                        "ocr_ms",
                        "encode_ms",
                        "elapsed_ms",
                    )
                ],
                "、".join(review),
                r.get("input_sha256"),
                r.get("output_sha256"),
            ]
            writer.writerow(
                [
                    "'" + v if isinstance(v, str) and v.startswith(("=", "+", "-", "@")) else v
                    for v in cells
                ]
            )
            counts[status] += 1
            auto = status in ("edited", "unchanged") and r.get("output_committed")
            if r.get("needs_review"):
                counts["needs_review"] += 1
            if auto and not r.get("needs_review"):
                counts["auto"] += 1
                if review == ["合格"]:
                    counts["pass"] += 1
                if "裁掉内容" in review:
                    counts["loss"] += 1
                if not review or "需人工判断" in review:
                    counts["unreviewed"] += 1
            if status == "rejected":
                code = r.get("reason_code") or ""
                counts[
                    "偏角拒绝"
                    if code.startswith("SKEW")
                    else "方向拒绝"
                    if r.get("ocr_executed")
                    else "定位拒绝"
                ] += 1

    def ratio(a, b):
        return f"{a}/{b} ({a / b:.2%})" if b else "N/A"

    complete = not counts["unreviewed"] and not any(
        counts[k] for k in ("pending", "cancelled", "interrupted", "skipped")
    )
    return {
        "csv": str(path),
        "exported_at": now(),
        "total": len(rows),
        "counts": dict(counts),
        "qualified": ratio(counts["pass"], len(rows)) if complete else "N/A",
        "content_loss": ratio(counts["loss"], counts["auto"]) if complete else "N/A",
    }
