"""Exercise the packaged NDJSON channel using only temporary application data."""

import hashlib
import json
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from PIL import Image
from scanimagecrop.diagnostic import sample

exe = Path(__file__).resolve().parents[1] / "dist/ScanImageCrop/ScanImageCrop.CLI.exe"


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main(gpu=False):
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        source = root / "输入 1"
        source.mkdir()
        original = source / "测试.png"
        dest = root / "输出 1" / original.name
        sample().save(original)
        before = sha(original)
        proc = subprocess.Popen(
            [exe, "worker"] if gpu else [exe, "worker", "--app-root", root],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
            encoding="utf8",
            cwd=root,
        )
        seq = 0

        def receive():
            nonlocal seq
            event = json.loads(proc.stdout.readline())
            assert event["v"] == 1 and event["seq"] == seq + 1, event
            seq += 1
            return event

        def send(action, **args):
            print(json.dumps(dict(v=1, action=action, **args)), file=proc.stdin, flush=True)

        def call(action, ok=True, **args):
            key = str(seq)
            send(action, request_id=key, **args)
            while True:
                event = receive()
                if event["event"] == "result":
                    assert event["request_id"] == key and event["ok"] == ok, event
                    return event

        try:
            assert receive()["manual_ready"]
            folders = {"input_dir": str(source), "output_dir": str(dest.parent)}
            pair = {"input": str(original), "output": str(dest)}
            assert len(call("query_tasks", **folders)["items"]) == 1
            if gpu:
                batch = call("begin_batch", **folders)
                assert batch["vlm_ready"] and batch["ocr_ready"]
                send("process", request_id="mid", task_id=root.name + "-mid", **pair)
                stages = []
                while True:
                    event = receive()
                    if event["event"] == "progress":
                        stages.append(event["stage"])
                        if event["stage"] == "adjacent":
                            time.sleep(0.1)
                            send("cancel", task_id=root.name + "-mid")
                    elif event["event"] == "result":
                        assert event["status"] == "cancelled" and not event["output_committed"], event
                        assert event["cleanup_status"] == "CLEANED" and not dest.exists()
                        break
                assert "adjacent" in stages and "ocr" not in stages and stages[-1] == "cleanup", stages
                done = call("process", task_id=root.name + "-done", **pair)
                assert (
                    done["output_committed"]
                    and done["stage2_action"] == "KEEP"
                    and not done["needs_review"]
                ), done
                assert done["cleanup_status"] == "CLEANED" and sha(original) == before
                call("end_batch")
                send("shutdown")
                while receive()["event"] != "shutdown_ack":
                    pass
                proc.stdin.close()
                assert proc.wait(timeout=10) == 0
                print("PASS real adjacent cancellation and next page", stages)
                return
            call("begin_batch", ok=False, **folders)
            call("unknown", ok=False)
            r = call(
                "manual_save",
                operations=[{"crop": [100, 140, 900, 1260]}, {"rotate": 90}],
                input_sha256=before,
                **pair,
            )
            assert r["status"] == "manual_edited", r
            with Image.open(dest) as im:
                assert im.size == (1120, 800)
            call("review", task_id=r["task_id"], verdict=["需人工判断"])
            assert len(call("details", task_id=r["task_id"])["experiment_review"]) == 1
            assert call("export", directory=tmp, ids=[r["task_id"]])["total"] == 1
            call("copy_original", **pair)
            assert sha(dest) == before
            r = call("process", task_id="test-1", **pair)
            assert r["status"] == "skipped", r
            send("cancel", task_id="cancel-me")
            send(
                "process", task_id="cancel-me", request_id="cancel", existing_output="overwrite", **pair
            )
            while True:
                result = receive()
                if result["event"] == "result":
                    assert result["status"] == "cancelled", result
                    break
            assert sha(original) == before
            send("shutdown")
            while receive()["event"] != "shutdown_ack":
                pass
            proc.stdin.close()
            assert proc.wait(timeout=8) == 0
            print(
                "PASS worker lifecycle, manual, review, export, missing models, skip, cancellation", seq
            )
        finally:
            if proc.poll() is None:
                proc.stdin.close()
                proc.wait(timeout=10)


if __name__ == "__main__":
    main("--gpu" in sys.argv)
