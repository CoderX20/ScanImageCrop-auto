"""1000 independent files for Worker dispatch, encoding and memory regression. No inference timing."""

import ctypes
import json
import statistics
import subprocess
import tempfile
import time
from pathlib import Path

from PIL import Image, ImageDraw


def peak(pid):
    k = ctypes.WinDLL("kernel32")
    k.OpenProcess.restype = ctypes.c_void_p
    h = ctypes.c_void_p(k.OpenProcess(0x410, False, pid))
    if not h.value:
        return None
    try:
        counters = (ctypes.c_ulonglong * 10)()
        if ctypes.WinDLL("psapi").GetProcessMemoryInfo(h, counters, ctypes.sizeof(counters)):
            return round(counters[1] / 1024**2, 2)
    finally:
        k.CloseHandle(h)


def test():
    exe = Path(__file__).resolve().parents[1] / "dist/ScanImageCrop/ScanImageCrop.CLI.exe"
    with tempfile.TemporaryDirectory() as folder:
        app = Path(folder)
        src = app / "输入"
        dst = app / "输出"
        src.mkdir()
        count = 1000
        for i in range(count):
            im = Image.new("RGB", (256, 320), (223, 232, 237))
            d = ImageDraw.Draw(im)
            d.rectangle((32, 20, 215, 299), fill=(255, 218, 148))
            d.text((80, 120), str(i), fill=(0, 0, 0))
            im.save(src / f"{i}.png")
        with subprocess.Popen(
            [exe, "worker", "--app-root", folder],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            cwd=folder,
            encoding="utf-8",
            text=True,
        ) as p:
            ready = json.loads(p.stdout.readline())
            pid = ready["worker_id"]

            def request(action, **kw):
                print(json.dumps({"action": action, "v": 1, **kw}), file=p.stdin, flush=True)
                while True:
                    event = json.loads(p.stdout.readline())
                    if event["event"] == "result":
                        assert event["ok"], event
                        return event

            start = time.monotonic()
            latencies = []
            for i in range(count):
                r = request(
                    "manual_save",
                    operations=[{"crop": [32, 20, 216, 300]}],
                    input=str(src / f"{i}.png"),
                    output=str(dst / f"{i}.png"),
                )
                assert r["status"] == "manual_edited" and r["output_committed"], r
                latencies.append(r["elapsed_ms"])
            assert len(list(dst.glob("*.png"))) == count
            print(
                {
                    "n": count,
                    "wall_s": round(time.monotonic() - start, 2),
                    "p50_ms": statistics.median(latencies),
                    "p95_ms": sorted(latencies)[949],
                    "peak_worker_mib": peak(pid),
                }
            )
            print('{"v":1,"action":"shutdown"}', file=p.stdin, flush=True)
            assert p.wait(10) == 0


if __name__ == "__main__":
    test()
