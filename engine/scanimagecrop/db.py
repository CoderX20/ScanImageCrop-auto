import ctypes
import json
import math
import os
import sqlite3
import time
import uuid
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

from .vlm.backend import digest


def now():
    return datetime.now(UTC).isoformat()


def safe(obj):
    if hasattr(obj, "tolist"):
        return safe(obj.tolist())
    if isinstance(obj, float) and not math.isfinite(obj):
        return str(obj)
    if isinstance(obj, (tuple, list)):
        return [safe(v) for v in obj]
    if isinstance(obj, dict):
        return {str(k): safe(v) for k, v in obj.items()}
    return obj


def js(obj):
    return json.dumps(safe(obj), ensure_ascii=False, allow_nan=False)


@contextmanager
def exclusive(root, timeout=5):
    import msvcrt

    path = root / "data"
    path.mkdir(exist_ok=True)
    with (path / "writer.lock").open("a+b") as fp:
        fp.seek(0)
        end = time.monotonic() + timeout
        while True:
            try:
                msvcrt.locking(fp.fileno(), msvcrt.LK_NBLCK, 1)
                break
            except OSError:
                if time.monotonic() >= end:
                    raise RuntimeError("另一个实例正在处理文件")
                time.sleep(0.1)
        try:
            yield
        finally:
            fp.seek(0)
            msvcrt.locking(fp.fileno(), msvcrt.LK_UNLCK, 1)


def database(root):
    with exclusive(root):
        path = root / "data/processing.db"
        existing = path.exists()
        db = sqlite3.connect(path, timeout=5)
        db.row_factory = sqlite3.Row
        db.executescript("PRAGMA foreign_keys=ON; PRAGMA journal_mode=WAL; PRAGMA busy_timeout=5000;")
        version = db.execute("pragma user_version").fetchone()[0]
        if version > 4:
            raise RuntimeError("数据库版本过高")
        if version < 4:
            if existing:
                backup = sqlite3.connect(path.with_name("processing.pre-v4-" + uuid.uuid4().hex + ".db"))
                try:
                    db.backup(backup)
                finally:
                    backup.close()
            with db:
                db.executescript(
                    "BEGIN IMMEDIATE;" + Path(__file__).with_name("schema.sql").read_text("utf8")
                )
                for table, fields in {
                    "image_task": {
                        "batch_id": "TEXT",
                        "parent_task_id": "TEXT",
                        "result_json": "TEXT",
                        "planned_status": "TEXT",
                    },
                    "vlm_result": {"response_json": "TEXT"},
                }.items():
                    cols = {r[1] for r in db.execute("pragma table_info(" + table + ")")}
                    for key, kind in fields.items():
                        if key not in cols:
                            db.execute(f"ALTER TABLE {table} ADD COLUMN {key} {kind}")
                db.execute("pragma user_version=4")
        from .task_cache import recover_tasks

        recover_tasks(root)
        recover(db)
        return db


def process_identity(pid=None):
    # Pair a PID with its kernel creation timestamp to survive PID reuse.
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    pid = pid or os.getpid()
    kernel.OpenProcess.restype = ctypes.c_void_p
    handle = kernel.OpenProcess(0x101000, False, pid)
    if not handle:
        if ctypes.get_last_error() == 5:
            return "inaccessible"
        return None
    try:
        # The kernel can retain a terminated process while another handle is open.
        if kernel.WaitForSingleObject(ctypes.c_void_p(handle), 0) == 0:
            return None
        times = [ctypes.c_ulonglong() for _ in range(4)]
        if not kernel.GetProcessTimes(ctypes.c_void_p(handle), *[ctypes.byref(v) for v in times]):
            return "inaccessible"
        return [pid, times[0].value]
    finally:
        kernel.CloseHandle(ctypes.c_void_p(handle))


def recover(db):
    with db:
        running = db.execute("SELECT id,config_json FROM batch_task WHERE status='running'").fetchall()
        for row in running:
            owner = json.loads(row["config_json"]).get("owner")
            if isinstance(owner, list) and len(owner) == 2:
                current = process_identity(owner[0])
                if current in (owner, "inaccessible"):
                    continue
            db.execute(
                "UPDATE batch_task SET status='interrupted',ended_at=? WHERE id=? AND status='running'",
                (now(), row["id"]),
            )
        for row in db.execute(
            "SELECT * FROM image_task WHERE status IN ('processing','prepared')"
        ).fetchall():
            result = json.loads(row["result_json"] or "{}")
            reserved = result.pop("reserved_file", None)
            dst = Path(row["output_path"])
            tmp = Path(row["temp_path"]) if row["temp_path"] else None
            status, reason, sha = "interrupted", "INTERRUPTED", None
            try:
                if (
                    row["status"] == "prepared"
                    and tmp
                    and not tmp.exists()
                    and dst.is_file()
                    and not dst.is_symlink()
                    and digest(dst) == row["expected_sha256"]
                    and row["planned_status"]
                ):
                    sha = row["expected_sha256"]
                    status, reason = row["planned_status"], row["reason_code"]
                elif (
                    tmp
                    and tmp != dst
                    and tmp.parent == dst.parent
                    and tmp.name.startswith(".sic-")
                    and tmp.suffix == dst.suffix
                    and tmp.is_file()
                    and not tmp.is_symlink()
                    and not tmp.samefile(row["input_path"])
                    and tmp.stat().st_nlink == 1
                ):
                    stat = tmp.stat()
                    if (row["status"] == "prepared" and digest(tmp) == row["expected_sha256"]) or (
                        row["status"] == "processing"
                        and stat.st_ino
                        and reserved == [stat.st_dev, stat.st_ino, stat.st_ctime_ns]
                    ):
                        tmp.unlink()
            except OSError:
                pass
            db.execute(
                """UPDATE crop_stage_v21 SET state='INTERRUPTED',reason_code='INTERRUPTED',
                        detail='进程退出，阶段未完成' WHERE task_id=? AND state='RUNNING'""",
                (row["id"],),
            )
            db.execute(
                """UPDATE crop_stage_v21 SET reason_code='INTERRUPTED'
                        WHERE task_id=? AND state='SKIPPED' AND reason_code IS NULL""",
                (row["id"],),
            )
            result.update(
                status=status, reason_code=reason, output_committed=bool(sha), output_sha256=sha
            )
            if status == "interrupted":
                result.update(
                    needs_review=True, review_reasons=[*result.get("review_reasons", []), "INTERRUPTED"]
                )
            db.execute("UPDATE image_task SET result_json=? WHERE id=?", (js(result), row["id"]))
            db.execute(
                """UPDATE image_task SET status=?,reason_code=?,ended_at=?,output_committed=?,
                       output_sha256=? WHERE id=?""",
                (status, reason, now(), bool(sha), sha, row["id"]),
            )


def details(db, task):
    data = {}
    for table, key in (
        ("image_task", "id"),
        ("crop_stage_v21", "task_id"),
        ("vlm_result", "task_id"),
        ("crop_result", "task_id"),
        ("ocr_result", "task_id"),
        ("rotation_result", "task_id"),
        ("task_event", "task_id"),
        ("experiment_review", "task_id"),
        ("manual_edit", "task_id"),
    ):
        data[table] = [dict(r) for r in db.execute(f"SELECT * FROM {table} WHERE {key}=?", (task,))]
    if data["image_task"]:
        history = db.execute(
            """
            WITH RECURSIVE ancestry(id) AS (
              SELECT parent_task_id FROM image_task WHERE id=?
              UNION SELECT t.parent_task_id FROM image_task t JOIN ancestry a ON t.id=a.id
            )
            SELECT t.id,t.status,t.batch_id,t.started_at,t.result_json,
                   (SELECT verdict_json FROM experiment_review WHERE task_id=t.id ORDER BY id DESC LIMIT 1) AS review
            FROM ancestry a JOIN image_task t ON t.id=a.id ORDER BY t.rowid DESC
        """,
            (task,),
        )
        data["previous_tasks"] = [dict(r) for r in history]
    return data
