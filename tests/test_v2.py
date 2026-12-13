import tempfile
import unittest
from pathlib import Path

from PIL import Image
from scanimagecrop.config import DEFAULT, merged, migrate, validate
from scanimagecrop.db import database, details, recover
from scanimagecrop.geometry import apply
from scanimagecrop.ocr.orientation import geometry, select, skew, vote
from scanimagecrop.pipeline import Models, Task
from scanimagecrop.vlm.backend import digest
from scanimagecrop.worker import Worker, storage


class Geometry(unittest.TestCase):
    def test_vote_threshold(self):
        for dirs, expected in (
            ([0, 0, 90, 90, 90], 270),
            ([0, 90, 90, 0, 180], None),
            ([90, 90], None),
            ([], None),
        ):
            r = vote([{"direction": a} for a in dirs], DEFAULT["ocr"])
            self.assertEqual(r["rotation_clockwise"], expected)
        self.assertIsNone(vote([{"direction": 0}] * 3 + [{}] * 4, DEFAULT["ocr"])["rotation_clockwise"])

    def test_skew(self):
        g = DEFAULT["geometry"]
        for angle in (-10, -3, -0.2, 0, 0.2, 3, 10):
            self.assertEqual(skew([angle] * 3 + [33], g)[0], -angle)
        self.assertEqual(skew([17] * 4, g)[2], "SKEW_TOO_LARGE")
        self.assertEqual(skew([-4, 0, 4], g)[2], "SKEW_UNCERTAIN")
        self.assertEqual(skew([2, 2, 2], g)[0] + 270, 268)

    def test_mapping(self):
        im = Image.new("RGB", (100, 250))
        for a in [90, 180, 270, -10, 0.2, -3, 3]:
            rendered, m, _ = apply(im, [{"rotate": a}], [0, 0, 0], 1000000)
            for x, y in [(0, 0), (100, 0), (100, 250), (0, 250)]:
                u, v, _ = m @ [x, y, 1]
                self.assertTrue(0 <= u <= rendered.width and 0 <= v <= rendered.height)

    def test_dedup(self):
        low = {"poly": [[0, 0], [100, 0], [100, 20], [0, 20]], "score": 0.7}
        high = dict(low, score=0.95)
        self.assertEqual(select([low, high], 0.5), [high])
        self.assertTrue(geometry(high, DEFAULT["ocr"]))
        self.assertEqual(high["base"], 0)
        v = {"poly": [[0, 0], [20, 0], [20, 100], [0, 100]]}
        self.assertTrue(geometry(v, DEFAULT["ocr"]))
        self.assertEqual(v["base"], 90)
        self.assertFalse(geometry({"poly": [[0, 0], [30, 0], [30, 30], [0, 30]]}, DEFAULT["ocr"]))


class System(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.db = database(self.root)
        self.addCleanup(self.db.close)
        self.src = self.root / "中文 图.png"
        self.dst = self.root / "out" / self.src.name
        Image.new("RGB", (100, 50), "red").save(self.src)
        self.req = {"input": str(self.src), "output": str(self.dst)}
        self.worker = Worker(self.root, self.db, DEFAULT, lambda *a: None)

    def test_manual(self):
        r = self.worker.command(
            dict(self.req, action="manual_save", operations=[{"crop": [1, 2, 80, 40]}, {"rotate": 90}])
        )
        self.assertEqual(r["status"], "manual_edited")
        with Image.open(self.dst) as result:
            self.assertEqual(result.size, (38, 79))
        r2 = self.worker.command(dict(self.req, action="copy_original", parent_task_id=r["task_id"]))
        self.assertEqual(r2["status"], "manual_original")
        self.assertEqual(digest(self.src), digest(self.dst))
        self.assertEqual(len(details(self.db, r["task_id"])["manual_edit"]), 1)
        self.assertFalse(self.worker.ready()["vlm_ready"])
        self.assertFalse(self.worker.ready()["ocr_ready"])
        self.assertEqual(Task(self.db, self.worker.models, self.req).run()["status"], "skipped")

    def test_manual_conflict(self):
        with self.assertLogs(level="ERROR"):
            result = self.worker.command(
                dict(self.req, action="manual_save", operations=[{"rotate": 90}], input_sha256="stale")
            )
        self.assertEqual(result["status"], "error")
        self.assertFalse(self.dst.exists())

    def test_missing_models(self):
        with self.assertRaises(FileNotFoundError):
            Models(self.root, DEFAULT).load("vlm")

    def test_cancel(self):
        r = Task(self.db, self.worker.models, self.req, cancel=lambda: True).run()
        self.assertEqual(r["status"], "cancelled")
        self.assertFalse(self.dst.exists())

    def test_config(self):
        for k, v in [
            ("ocr.direction_ratio", 0.5),
            ("geometry.min_deskew_deg", 19),
            ("geometry.hybrid_padding_px", -2),
            ("background.rgb", [0, 255, 256]),
            ("batch.timeout_sec", False),
            ("background.morph_kernel", 2),
        ]:
            with self.assertRaises(ValueError):
                validate(merged(DEFAULT, {k: v}))
        path = self.root / "cfg.json"
        path.write_text('{"schema_version":2,"mode":"vlm","vlm":{"prompt_id":"page_v1"}}')
        cfg = migrate(path)
        self.assertEqual(cfg["schema_version"], 4)
        self.assertEqual(cfg["vlm"]["stage1"]["prompt_id"], "overall_v21")
        self.assertTrue(path.with_suffix(".v2.bak").exists())
        path.write_text('{"schema_version":10}')
        with self.assertRaises(ValueError):
            migrate(path)
        self.assertEqual(path.read_text(), '{"schema_version":10}')

    def test_recovery(self):
        task = self.worker.command(dict(self.req, action="copy_original"))["task_id"]
        self.db.execute("update image_task set status='prepared',output_committed=0 where id=?", (task,))
        self.db.commit()
        recover(self.db)
        r = details(self.db, task)["image_task"][0]
        self.assertEqual((r["status"], r["output_committed"]), ("manual_original", 1))
        self.dst.write_bytes(b"modified")
        self.db.execute("update image_task set status='prepared' where id=?", (task,))
        self.db.commit()
        recover(self.db)
        self.assertEqual(details(self.db, task)["image_task"][0]["status"], "interrupted")
        self.assertEqual(self.dst.read_bytes(), b"modified")

    def test_clear(self):
        folder = self.root / "cache/preview"
        folder.mkdir(parents=True)
        temp = folder / ("sic-" + "1" * 32 + ".png")
        temp.write_bytes(b"test")
        protected = folder / "archive.png"
        protected.write_bytes(b"user")
        storage(self.root, "cache", True)
        self.assertTrue(protected.exists() and not temp.exists() and self.src.exists())
        with self.assertRaises(ValueError):
            self.worker.command({"action": "clear_data", "kind": "data", "confirm": "data"})

    def test_previous_worker_crash(self):
        from scanimagecrop.db import js, now, process_identity

        owner = process_identity()
        for name, ref in [("live", owner), ("expired", [owner[0], owner[1] - 1]), ("legacy", None)]:
            self.db.execute(
                "INSERT INTO batch_task VALUES(?,?,?,?,?,?,?)",
                (name, "a", "b", js({"owner": ref}), now(), None, "running"),
            )
        self.db.commit()
        recover(self.db)
        recover(self.db)
        states = dict(self.db.execute("SELECT id,status FROM batch_task"))
        self.assertEqual(states, {"live": "running", "expired": "interrupted", "legacy": "interrupted"})

    def test_exited_process_handle(self):
        import subprocess
        import sys

        from scanimagecrop.db import process_identity

        with subprocess.Popen(
            [sys.executable, "-c", "import sys;sys.stdin.read()"], stdin=subprocess.PIPE
        ) as child:
            self.assertIsInstance(process_identity(child.pid), list)
            child.stdin.close()
            child.wait(timeout=8)
            self.assertIsNone(process_identity(child.pid))
