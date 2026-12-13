"""Run the two supplied books into a fresh tree. Never reuse manual results."""

import argparse
import math
import subprocess
import threading
import time
import uuid
from collections import Counter
from pathlib import Path

from PIL import Image
from scanimagecrop.config import DEFAULT
from scanimagecrop.db import database, js, now, process_identity
from scanimagecrop.pipeline import Models, Task
from scanimagecrop.vlm.backend import digest
from scanimagecrop.vlm.prompts import hashes


def benchmark(root, run, files):
    cfg = DEFAULT
    folder = run / "v21"
    folder.mkdir()
    db = database(run)
    models = Models(root, cfg)
    start = time.monotonic()
    stop = threading.Event()
    samples = []

    def monitor():
        while not stop.wait(2):
            try:
                used = subprocess.check_output(
                    ["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"],
                    creationflags=subprocess.CREATE_NO_WINDOW,
                    timeout=5,
                )
                samples.append(int(used.splitlines()[0]))
            except (OSError, ValueError, subprocess.SubprocessError):
                return

    threading.Thread(target=monitor, daemon=True).start()
    try:
        models.load()
        cold = time.monotonic() - start
        rows = []
        with (folder / "predictions.jsonl").open("x", encoding="utf8") as f:
            for book in dict.fromkeys(p.parent.name for p in files):
                batch = uuid.uuid4().hex
                snapshot = {
                    "config": cfg,
                    "version": "2.1",
                    "owner": process_identity(),
                    "prompt_hashes": hashes(cfg["vlm"]),
                    "identity": models.identity,
                    "manifest": digest(run / "manifest.json"),
                }
                with db:
                    db.execute(
                        "INSERT INTO batch_task VALUES(?,?,?,?,?,?,?)",
                        (
                            batch,
                            str(root / "fixtures" / book),
                            str(folder / book),
                            js(snapshot),
                            now(),
                            None,
                            "running",
                        ),
                    )
                for src, sha in files.items():
                    if src.parent.name != book:
                        continue
                    dst = folder / book / src.name
                    assert digest(src) == sha
                    r = Task(db, models, {"input": src, "output": dst, "batch_id": batch}).run()
                    print(js(r), file=f, flush=True)
                    assert r["cleanup_status"] == "CLEANED"
                    assert digest(src) == sha
                    if r["output_committed"]:
                        assert digest(dst) == r["output_sha256"]
                        if r["output_action"] == "copy_original":
                            assert digest(dst) == sha
                        with Image.open(dst) as im:
                            im.verify()
                    rows.append(r)
                    if len(rows) % 10 == 0 or r["status"] == "error" or len(rows) == 1:
                        print(book, len(rows), Counter(p["status"] for p in rows), flush=True)
                    if len(rows) <= 3 and r["status"] == "error":
                        raise RuntimeError(r.get("reason_detail"))
                with db:
                    db.execute(
                        "UPDATE batch_task SET ended_at=?,status='completed' WHERE id=?", (now(), batch)
                    )
        summary = {
            "cold_s": cold,
            "wall_s": time.monotonic() - start,
            "peak_gpu_used_mib": max(samples, default=None),
            "statuses": Counter(p["status"] for p in rows),
            "reasons": Counter(p["reason_code"] or "OK" for p in rows),
            "rotation": Counter(str(p["rotation_clockwise"]) for p in rows),
            "committed": sum(p["output_committed"] for p in rows),
        }
        summary["stage2"] = Counter(r["stage2_action"] for r in rows)
        summary["needs_review"] = sum(r["needs_review"] for r in rows)
        for key in ("stage1_ms", "stage2_ms", "vlm_ms", "ocr_ms", "encode_ms", "elapsed_ms"):
            values = sorted(p[key] for p in rows if key in p)
            summary[key] = dict(
                n=len(values),
                **{
                    f"p{q}": values[math.ceil(len(values) * q / 100) - 1] if values else None
                    for q in (50, 95)
                },
            )
        (folder / "summary.json").write_text(js(summary), "utf8")
        print(summary, flush=True)
    finally:
        stop.set()
        models.close()
        db.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("run", type=Path)
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    run = args.run.absolute()
    run.mkdir(parents=True)
    files = {
        p: digest(p)
        for b in ("南江报告", "南木达报告")
        for p in sorted((root / "fixtures" / b).glob("*.jpg"))
    }
    (run / "manifest.json").write_text(js({str(p): s for p, s in files.items()}), "utf8")
    benchmark(root, run, files)
