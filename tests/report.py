import json
import math
import sqlite3
import sys
from collections import Counter
from pathlib import Path

from PIL import Image
from scanimagecrop.db import js
from scanimagecrop.evaluate import report
from scanimagecrop.vlm.backend import digest

root = Path(__file__).resolve().parents[1]
for folder in sys.argv[1:]:
    run = Path(folder).resolve()
    db = sqlite3.connect((run.parent / "data/processing.db").as_uri() + "?mode=ro", uri=True)
    manifest = json.loads((run.parent / "manifest.json").read_text("utf8"))
    rows = [json.loads(line) for line in (run / "predictions.jsonl").read_text("utf8").splitlines()]
    assert len(rows) == len(manifest)
    for row in rows:
        src = Path(row["input"])
        dst = Path(row["output"])
        assert manifest[str(src)] == row["input_sha256"] == digest(src)
        if row["output_committed"]:
            assert digest(dst) == row["output_sha256"]
            if row["output_action"] == "copy_original":
                assert row["input_sha256"] == row["output_sha256"]
            with Image.open(dst) as im:
                im.load()
                if row.get("output_size"):
                    assert list(im.size) == row["output_size"]
        verdict = db.execute(
            "SELECT verdict_json FROM experiment_review WHERE task_id=? ORDER BY id DESC LIMIT 1",
            (row["task_id"],),
        ).fetchone()
        if verdict:
            row["review"] = json.loads(verdict[0])
    db.close()
    dest = run / "处理清单.csv"
    name = "处理清单" if not dest.exists() else "处理清单-" + __import__("uuid").uuid4().hex[:8]
    print(js(report(rows, run, name)))
    for book in sorted({Path(row["input"]).parent.name for row in rows}):
        group = [r for r in rows if Path(r["input"]).parent.name == book]
        metrics = {
            "book": book,
            "n": len(group),
            "states": Counter(r["status"] for r in group),
            "actions": Counter(r["stage2_action"] for r in group),
            "review": Counter(reason for r in group for reason in r["review_reasons"]),
            "cleanup": Counter(r["cleanup_status"] for r in group),
        }
        for key in ("stage1_ms", "stage2_ms", "ocr_ms", "elapsed_ms"):
            values = sorted(r[key] for r in group if key in r)
            metrics[key] = (
                [values[math.ceil(q * len(values)) - 1] for q in (0.5, 0.95)] if values else None
            )
        print(js(metrics))
