import ctypes
import json
import logging
import os
import queue
import re
import stat
import sys
import threading
import uuid
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from PIL import Image

from .config import DEFAULT, merged, save, validate
from .db import details, exclusive, js, now, process_identity
from .geometry import apply
from .imaging import FORMATS, check_paths, decode, preview
from .pipeline import Models, Task
from .vlm.backend import digest
from .vlm.prompts import DEFAULTS, hashes


def monitor(pid, stop):
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.restype = ctypes.c_void_p
    handle = kernel.OpenProcess(0x100000, 0, pid)
    if not handle:
        stop()
        return
    if kernel.WaitForSingleObject(ctypes.c_void_p(handle), 0xFFFFFFFF) == 0:
        stop()
    kernel.CloseHandle(ctypes.c_void_p(handle))


def catalog(db, req):
    src = Path(req["input_dir"]).resolve(strict=True)
    dst = Path(req["output_dir"]).resolve()
    if src == dst:
        raise ValueError("输入和结果目录不能相同")
    rows = []
    for p in src.iterdir():
        if (
            not p.is_file()
            or p.suffix.lower() not in FORMATS
            or p.name.startswith((".", "~"))
            or p.stat().st_file_attributes
            & (stat.FILE_ATTRIBUTE_HIDDEN | stat.FILE_ATTRIBUTE_REPARSE_POINT)
        ):
            continue
        target = dst / p.name
        record = db.execute(
            """SELECT * FROM image_task WHERE input_path=? AND output_path=?
                     AND status!='skipped' ORDER BY rowid DESC LIMIT 1""",
            (str(p), str(target)),
        ).fetchone()
        status = "external_modified" if target.exists() else "pending"
        r = {}
        if record:
            r = json.loads(record["result_json"] or "{}")
            status = record["status"]
            if (
                record["input_sha256"] != digest(p)
                or record["output_committed"]
                and (not target.is_file() or digest(target) != record["output_sha256"])
            ):
                status = "external_modified"
            r.update(
                task_id=record["id"],
                batch_id=record["batch_id"],
                output_committed=bool(record["output_committed"]),
            )
            review = db.execute(
                "SELECT verdict_json FROM experiment_review WHERE task_id=? ORDER BY id DESC LIMIT 1",
                (record["id"],),
            ).fetchone()
            if review:
                r["review"] = json.loads(review[0])
        rows.append(
            dict(
                {
                    k: r.get(k)
                    for k in (
                        "task_id",
                        "batch_id",
                        "box_px",
                        "render_box",
                        "B1",
                        "B",
                        "E",
                        "needs_review",
                        "review_reasons",
                        "reason_detail",
                        "stage2_action",
                        "stages",
                        "adjacent_side",
                        "ocr_ms",
                        "output_action",
                        "render_ms",
                        "cleanup_ms",
                        "encode_ms",
                        "cleanup_status",
                        "deskew_cw",
                        "rotation_clockwise",
                        "valid_count",
                        "direction_ratio",
                        "review",
                        "input_sha256",
                        "reason_code",
                        "output_committed",
                        "ocr_executed",
                    )
                },
                name=p.name,
                status=status,
            )
        )
    return rows


class PreviewCache:
    """Hold only reduced RGB copies. An epoch invalidates queued reads after navigation."""

    def __init__(self):
        self.items = OrderedDict()
        self.lock = threading.Lock()
        self.pool = ThreadPoolExecutor(max_workers=1)
        self.epoch = 0

    def read(self, path, limit, side):
        st = path.stat()
        key = (path, st.st_mtime_ns, st.st_size, limit, side)
        with self.lock:
            if key in self.items:
                self.items.move_to_end(key)
                return self.items[key]
        im, _, _ = decode(path, limit)
        value = preview(im, side), im.size
        if side <= 2000:
            with self.lock:
                self.items[key] = value
                while sum(p.width * p.height * 3 for p, _ in self.items.values()) > 64 * 1024 * 1024:
                    self.items.popitem(last=False)
        return value

    def prefetch(self, paths, limit):
        self.epoch += 1
        epoch = self.epoch

        def work():
            for path in paths[:2]:
                if epoch != self.epoch:
                    break
                try:
                    if path.is_file() and path.suffix.lower() in FORMATS:
                        self.read(path, limit, 2000)
                except (ValueError, OSError, Image.DecompressionBombError) as exc:
                    logging.getLogger(__name__).debug("preview %s", exc)

        if paths:
            self.pool.submit(work)

    def close(self):
        self.epoch += 1
        self.pool.shutdown(wait=False, cancel_futures=True)


def view(root, cfg, req, cache):
    src, dst = Path(req["input"]), Path(req["output"])
    check_paths(src, dst)
    path = dst if req.get("base") == "output" else src
    sha = digest(src)
    if req.get("input_sha256") and sha != req["input_sha256"]:
        raise ValueError("原图已变化，无法使用候选框")
    limit = cfg["geometry"]["max_decoded_pixels"]
    ops = req.get("operations", [])
    side = req.get("side", 2000)
    if ops:
        image, editable, _ = decode(path, limit)
        if not editable:
            raise ValueError("当前像素格式仅可使用原图")
        image, _, _ = apply(image, ops, cfg["render"]["fill_rgb"], limit)
        thumb, size = preview(image, side), image.size
    else:
        thumb, size = cache.read(path, limit, side)
    if "adjacent" in req:
        cache.prefetch([src.parent / name for name in req["adjacent"] if Path(name).name == name], limit)
    folder = root / "cache/preview"
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / ("sic-" + uuid.uuid4().hex + ".png")
    thumb.save(target, compress_level=1)
    return {
        "path": str(target),
        "width": size[0],
        "height": size[1],
        "input_sha256": sha,
        "output_sha256": digest(dst) if dst.is_file() else None,
    }


def storage(root, kind, clear=False):
    if kind not in ("logs", "cache", "data"):
        raise ValueError(kind)
    path = root / kind
    path.mkdir(exist_ok=True)
    total = 0
    for folder, dirs, files in os.walk(path, topdown=True, followlinks=False):
        base = Path(folder)
        if base.lstat().st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            dirs.clear()
            continue
        dirs[:] = [
            d
            for d in dirs
            if not (base / d).lstat().st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT
        ]
        for name in files:
            p = base / name
            if p.is_symlink() or not p.resolve().is_relative_to(path) or p.stat().st_nlink > 1:
                continue
            if clear and (
                (
                    kind == "logs"
                    and p.suffix == ".log"
                    and base == path
                    and (p.stem.removeprefix("llama-").isdigit())
                )
                or (
                    kind == "cache"
                    and base == path / "preview"
                    and re.fullmatch(r"sic-[a-f0-9]{32}\.png", name)
                )
            ):
                p.unlink()
            else:
                total += p.stat().st_size
    return {"path": str(path), "bytes": total}


class Worker:
    def __init__(self, root, db, cfg, emit):
        self.root, self.db, self.cfg, self.emit = root, db, cfg, emit
        self.cache = PreviewCache()
        self.models = Models(root, cfg)
        self.batch = None
        self.cancel = threading.Event()
        self.stopping = threading.Event()
        self.inbox = queue.Queue()
        self.current = None
        self.cancelled = set()

    def ready(self):
        return {
            "manual_ready": True,
            "vlm_ready": self.models.vlm is not None,
            "ocr_ready": self.models.ocr is not None,
            "stage2_enabled": self.models.cfg["vlm"]["stage2"]["enabled"],
            "identity": self.models.identity,
        }

    def configure(self, cfg):
        if cfg != self.models.cfg:
            self.models.close()
            self.models = Models(self.root, cfg)

    def command(self, req):
        action = req["action"]
        if self.batch and action not in ("process", "end_batch", "preview", "details"):
            raise ValueError("批处理中，设置和编辑已锁定")
        if action == "settings":
            return {
                "config": self.cfg,
                "defaults": DEFAULT,
                "prompts": DEFAULTS,
                "storage": {k: storage(self.root, k) for k in ("cache", "logs", "data")},
            }
        if action == "save_settings":
            cfg = validate(merged(req["config"]))
            save(self.root / "config/settings.json", cfg)
            self.configure(cfg)
            self.cfg = cfg
            return self.ready()
        if action == "diagnose":
            from .diagnostic import diagnose

            cfg = validate(merged(req.get("config", self.cfg)))
            part = req.get("part", "all")
            if part == "ocr":
                cfg = merged(cfg, {"geometry.enable_direction": True})
            self.configure(cfg)
            return diagnose(self.models, self.db, part, self.emit)
        if action == "begin_batch":
            cfg = validate(merged(self.cfg, req.get("overrides")))
            src, dst = Path(req["input_dir"]).resolve(strict=True), Path(req["output_dir"]).resolve()
            if src == dst:
                raise ValueError("同一目录")
            self.configure(cfg)
            # Validate the frozen model selection before accepting this batch.
            self.models.load()
            key = uuid.uuid4().hex
            snapshot = {
                "config": cfg,
                "version": "2.1",
                "owner": process_identity(),
                "prompt_hashes": hashes(cfg["vlm"]),
                "models": self.models.identity,
            }
            with self.db:
                self.db.execute(
                    "INSERT INTO batch_task VALUES(?,?,?,?,?,?,?)",
                    (key, str(src), str(dst), js(snapshot), now(), None, "running"),
                )
            self.batch = (key, src, dst)
            return dict(batch_id=key, **self.ready())
        if action == "end_batch":
            if self.batch:
                with self.db:
                    self.db.execute(
                        "UPDATE batch_task SET ended_at=?,status=? WHERE id=?",
                        (now(), req.get("status", "completed"), self.batch[0]),
                    )
                self.batch = None
            return {}
        if action in ("process", "manual_save", "copy_original"):
            if self.batch:
                if (
                    req.get("overrides")
                    or req.get("existing_output")
                    or Path(req["input"]).resolve().parent != self.batch[1]
                    or Path(req["output"]).resolve().parent != self.batch[2]
                ):
                    raise ValueError("批次配置或目录不一致")
                req["batch_id"] = self.batch[0]
            else:
                overrides = req.get("overrides", {})
                if "existing_output" in req:
                    overrides["batch.existing_output"] = req["existing_output"]
                self.configure(validate(merged(self.cfg, overrides)))
            return Task(self.db, self.models, req, self.emit, self.cancel.is_set).run()
        if action == "preview":
            return view(self.root, self.cfg, req, self.cache)
        if action == "query_tasks":
            return {"items": catalog(self.db, req)}
        if action == "export":
            from .evaluate import report

            folder = Path(req["directory"]).resolve(strict=True)
            rows = []
            for key in req["ids"]:
                item = self.db.execute("SELECT * FROM image_task WHERE id=?", (key,)).fetchone()
                if not item:
                    raise ValueError("任务不存在，请刷新目录")
                r = json.loads(item["result_json"] or "{}")
                r.update(
                    input=item["input_path"],
                    output=item["output_path"],
                    task_id=key,
                    status=item["status"],
                    input_sha256=item["input_sha256"],
                    output_sha256=item["output_sha256"],
                    output_committed=bool(item["output_committed"]),
                )
                verdict = self.db.execute(
                    "SELECT verdict_json FROM experiment_review WHERE task_id=? ORDER BY id DESC LIMIT 1",
                    (key,),
                ).fetchone()
                if verdict:
                    r["review"] = json.loads(verdict[0])
                rows.append(r)
            return report(rows, folder, "ScanImageCrop-" + uuid.uuid4().hex[:10])
        if action == "details":
            return details(self.db, req["task_id"])
        if action == "review":
            with self.db:
                self.db.execute(
                    "INSERT INTO experiment_review(task_id,verdict_json,reviewed_at) VALUES(?,?,?)",
                    (req["task_id"], js(req["verdict"]), now()),
                )
            return {}
        if action == "clear_data":
            kind = req["kind"]
            if req.get("confirm") != kind:
                raise ValueError("请确认清理范围")
            with exclusive(self.root):
                if self.db.execute("SELECT 1 FROM batch_task WHERE status='running' LIMIT 1").fetchone():
                    raise RuntimeError("其他批次仍在运行，无法清理")
                if kind == "data":
                    if req.get("confirm_long_term") is not True:
                        raise ValueError("需要二次确认")
                    with self.db:
                        for table in (
                            "experiment_review",
                            "task_event",
                            "manual_edit",
                            "rotation_result",
                            "ocr_result",
                            "crop_result",
                            "crop_stage_v21",
                            "vlm_result",
                            "image_task",
                            "batch_task",
                        ):
                            self.db.execute("DELETE FROM " + table)
                    self.db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                    self.db.execute("VACUUM")
                elif kind == "logs":
                    self.models.close()
                    for h in logging.getLogger().handlers:
                        h.close()
                return storage(self.root, kind, True)
        raise ValueError("未知命令 " + action)

    def cancel_current(self):
        self.cancel.set()
        server = self.models.vlm
        if server is not None:
            server.interrupt()

    def stop(self):
        self.stopping.set()
        self.cancel_current()
        self.inbox.put(None)

    def receive(self):
        try:
            for line in sys.stdin:
                try:
                    req = json.loads(line)
                    if (
                        not isinstance(req, dict)
                        or req.get("v") != 1
                        or not isinstance(req.get("action"), str)
                    ):
                        raise ValueError("NDJSON v1 required")
                    if req["action"] == "shutdown":
                        break
                    if req["action"] == "cancel":
                        key = req.get("task_id")
                        if not key or key == self.current:
                            self.cancel_current()
                        elif isinstance(key, str):
                            self.cancelled.add(key)
                    else:
                        self.inbox.put(req)
                except (ValueError, TypeError) as e:
                    self.emit("error", {"message": str(e)})
        finally:
            self.stop()

    def run(self, parent):
        if parent:
            threading.Thread(target=monitor, args=(parent, self.stop), daemon=True).start()
        threading.Thread(target=self.receive, daemon=True).start()
        self.emit(
            "ready",
            dict(
                worker_id=os.getpid(),
                notices=getattr(self, "notices", []),
                config=self.cfg,
                **self.ready(),
            ),
        )

        def pulse():
            while not self.stopping.wait(5):
                self.emit("heartbeat", {"task_id": self.current})

        threading.Thread(target=pulse, daemon=True).start()
        try:
            while True:
                req = self.inbox.get()
                if req is None:
                    break
                self.cancel.clear()
                self.current = req.get("task_id")
                if self.current in self.cancelled or self.stopping.is_set():
                    self.cancelled.discard(self.current)
                    self.cancel.set()
                info = {"request_id": req.get("request_id"), "task_id": self.current}
                try:
                    if req["action"] == "process":
                        self.emit("progress", {"task_id": self.current, "stage": "start", "data": {}})
                    data = self.command(req)
                    info.update(data, ok=True)
                except Exception as e:
                    logging.getLogger(__name__).exception("command %s", req.get("action"))
                    info.update(ok=False, status="error", reason_detail=str(e), output_committed=False)
                self.emit("result", info)
                self.current = None
        finally:
            if self.batch:
                self.command({"action": "end_batch", "status": "interrupted"})
            self.models.close()
            self.cache.close()
            self.emit("shutdown_ack", {})
