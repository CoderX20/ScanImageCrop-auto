import argparse
import json
import logging
import os
import sys
import threading
import time
from contextlib import closing
from pathlib import Path


def parser():
    p = argparse.ArgumentParser(description="ScanImageCrop 2.1", allow_abbrev=False)
    p.add_argument("command", choices=["doctor", "process", "worker"])
    p.add_argument("--app-root", type=Path, default=Path(__file__).resolve().parents[2])
    p.add_argument("--config", type=Path)
    p.add_argument("--no-stage2", action="store_true", help="仅执行整体定位，跳过相邻残页判断")
    p.add_argument("--part", choices=["vlm", "ocr", "all"], default="all")
    p.add_argument("--protocol", choices=["ndjson"], default="ndjson")
    p.add_argument("--parent-pid", type=int)
    p.add_argument("--existing-output", choices=["skip", "overwrite"])
    p.add_argument("--set", action="append", default=[], metavar="KEY=JSON")
    for flag in (
        "input",
        "output",
        "model-dir",
        "det-model-dir",
        "line-ori-model-dir",
        "doc-ori-model-dir",
        "device",
        "vlm-device",
    ):
        p.add_argument("--" + flag)
    p.add_argument("--direction-threshold", type=float)
    p.add_argument(
        "--stage2-padding-percent", type=int, choices=range(6), help="二裁改变边的外扩百分比，默认 1"
    )
    for flag in ("no-deskew", "no-direction", "events"):
        p.add_argument("--" + flag, action="store_true")
    return p


def main():
    if "--help" in sys.argv or "-h" in sys.argv:
        parser().print_help()
        return 0
    protocol = os.fdopen(os.dup(sys.stdout.fileno()), "w", encoding="utf8", newline="\n")
    os.dup2(sys.stderr.fileno(), sys.stdout.fileno())
    sys.stdin.reconfigure(encoding="utf8")
    lock = threading.Lock()
    seq = 0
    start = time.monotonic()
    args = None
    try:
        from .config import settings
        from .db import database, js, now
        from .diagnostic import diagnose
        from .pipeline import Models, Task, elapsed
        from .worker import Worker

        try:
            for arg in sys.argv[1:]:
                if arg.split("=")[0] in (
                    "--mode",
                    "--background-rgb",
                    "--background-tolerance",
                    "--crop-padding",
                    "--hybrid-padding-px",
                    "--overlays",
                ):
                    raise ValueError(
                        arg + " 已废弃，请使用 --no-stage2 或 --stage2-padding-percent 0..5"
                    )
            args = parser().parse_args()
        except SystemExit as exc:
            raise ValueError("参数错误，请参阅 --help") from exc
        root = args.app_root.resolve(strict=True)
        (root / "logs").mkdir(exist_ok=True)
        logging.basicConfig(
            handlers=[
                logging.FileHandler(root / time.strftime("logs/%Y%m%d.log"), encoding="utf8", delay=True)
            ]
        )

        def emit(kind, data):
            nonlocal seq
            if args.events or args.command == "worker":
                with lock:
                    seq += 1
                    print(
                        js(
                            dict(
                                {
                                    "v": 1,
                                    "event": kind,
                                    "seq": seq,
                                    "time": now(),
                                    "elapsed_ms": elapsed(start),
                                },
                                **data,
                            )
                        ),
                        file=protocol,
                        flush=True,
                    )

        args.notices = []
        cfg = settings(args)
        for notice in args.notices:
            print(notice, file=sys.stderr)
        with closing(database(root)) as db:
            if args.command == "worker":
                worker = Worker(root, db, cfg, emit)
                worker.notices = args.notices
                worker.run(args.parent_pid)
                return 0
            models = Models(root, cfg)
            try:
                if args.command == "doctor":
                    if args.part == "ocr":
                        models.cfg["geometry"]["enable_direction"] = True
                    result = diagnose(models, db, args.part, emit)
                    result.update(status="ready", elapsed_ms=elapsed(start))
                    code = 0
                else:
                    if not args.input or not args.output:
                        raise ValueError("--input and --output required")
                    if cfg["batch"]["existing_output"] != "skip" or not Path(args.output).exists():
                        from .imaging import check_paths

                        check_paths(Path(args.input).absolute(), Path(args.output).absolute())
                        models.load()
                    cold = elapsed(start)
                    result = Task(db, models, vars(args), emit).run()
                    result.update(startup_ms=cold, model_identity=models.identity)
                    code = {
                        "edited": 0,
                        "unchanged": 0,
                        "rejected": 10,
                        "skipped": 11,
                        "error": 20,
                        "cancelled": 22,
                    }[result["status"]]
            finally:
                models.close()
        if args.events:
            emit("result", result)
        else:
            print(js(result), file=protocol, flush=True)
        return code
    except Exception as exc:
        logging.getLogger(__name__).exception("startup")
        error = {
            "status": "error",
            "reason_code": "STARTUP_FAILED",
            "reason_detail": str(exc),
            "output_committed": False,
        }
        if args and (args.events or args.command == "worker"):
            error.update(v=1, event="error", seq=seq + 1, time=now(), elapsed_ms=elapsed(start))
        print(json.dumps(error, ensure_ascii=False), file=protocol, flush=True)
        return 21


if __name__ == "__main__":
    sys.exit(main())
