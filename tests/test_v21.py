import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image, ImageDraw
from scanimagecrop.config import merged, migrate, validate
from scanimagecrop.db import database, details
from scanimagecrop.pipeline import Task
from scanimagecrop.task_cache import TaskCache, recover_tasks
from scanimagecrop.vlm.backend import Server, digest
from scanimagecrop.vlm.contract import expand_changed, parse, project
from scanimagecrop.vlm.prompts import prompt
from scanimagecrop.worker import catalog

FULL = '{"action":"CROP","bbox":[0,0,1000,1000]}'
KEEP = '{"action":"KEEP","bbox":null,"adjacent_side":"none"}'
LEFT = '{"action":"CROP","bbox":[210,0,1000,1000],"adjacent_side":"left"}'
REVIEW = '{"action":"REVIEW","bbox":null,"adjacent_side":"unknown"}'


class Queue:
    def __init__(self, root, replies, overrides):
        self.root = root
        self.cfg = validate(merged({}, overrides))
        self.vlm = self.ocr = self
        self.identity = {}
        self.replies = iter(replies)
        self.calls = []
        self.pages = []
        self.empty = False

    def load(self):
        return self

    def infer(self, im, system_prompt):
        self.calls.append((im.size, system_prompt))
        reply = next(self.replies)
        if isinstance(reply, Exception):
            raise reply
        return {"choices": [{"message": {"content": reply}, "finish_reason": "stop"}]}

    def detect(self, rgb):
        self.pages.append(rgb.shape[:2])
        return {
            "boxes": []
            if self.empty
            else [
                {"poly": [[2, y], [102, y], [102, y + 12], [2, y + 12]], "score": 0.99}
                for y in range(5, 105, 20)
            ]
        }

    def classify(self, lines):
        return [{"score": 1, "label": a} for a in [0, 0, 0, 180, 180]]


class Flow(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.db = database(self.root)
        self.addCleanup(self.db.close)
        self.src = self.root / "in/测试.png"
        self.dst = self.root / "out/测试.png"
        self.src.parent.mkdir()
        im = Image.new("RGB", (400, 300), "black")
        ImageDraw.Draw(im).polygon([(0, 0), (15, 75), (200, 290), (380, 25)], fill="gray")
        im.save(self.src)
        self.req = {"input": self.src, "output": self.dst}

    def process(self, *replies, empty=False, overrides=None, cancel=lambda: False):
        self.model = Queue(self.root, replies, overrides)
        self.model.empty = empty
        before = digest(self.src)
        self.events = []
        r = Task(
            self.db, self.model, self.req, lambda kind, d: self.events.append(d["stage"]), cancel
        ).run()
        self.assertEqual(digest(self.src), before)
        self.assertFalse(list((self.root / "cache/tasks").iterdir()))
        self.rows = details(self.db, r["task_id"])["crop_stage_v21"]
        self.assertEqual(len(self.rows), 2)
        if r["output_committed"] and r["output_action"] == "copy_original":
            self.assertEqual(before, digest(self.dst))
        return r

    def test_keep_irregular_and_skip(self):
        r = self.process(FULL, KEEP)
        self.assertEqual(r["status"], "unchanged")
        self.assertEqual(r["B1"], r["E"])
        self.assertEqual(r["direction_ratio"], 0.6)
        self.assertEqual(len(self.model.calls), 2)
        self.assertNotEqual(self.model.calls[0][1], self.model.calls[1][1])
        self.assertEqual(self.rows[1]["raw_response"], KEEP)
        self.assertEqual(self.events[-1], "cleanup")
        r = self.process()
        self.assertEqual(r["status"], "skipped")
        self.assertEqual(self.model.calls, [])

    def test_disabled(self):
        r = self.process(FULL, overrides={"vlm.stage2.enabled": False})
        self.assertEqual(r["stage2_action"], "SKIPPED")
        self.assertEqual(len(self.model.calls), 1)
        self.assertEqual(self.model.pages, [(300, 400)])

    def test_real_input_boundaries(self):
        r = self.process(FULL.replace("0,0,1000,1000", "100,100,900,900"), LEFT)
        self.assertEqual(r["B1"], (40, 30, 360, 270))
        self.assertEqual(self.model.calls[1][0], (320, 240))
        self.assertEqual(r["B"], (107, 30, 360, 270))
        self.assertEqual(r["E"], (104, 30, 360, 270))
        self.assertEqual(self.model.pages, [(240, 253)])
        with Image.open(self.dst) as im:
            self.assertEqual(im.size, (256, 240))

    def test_initial_reject(self):
        for raw in (
            FULL.replace("0,0,1000", "900,0,800"),
            FULL.replace("[0", '["0"'),
            FULL.replace("{", '{"action":"CROP",'),
            '{"action":"REVIEW","bbox":null}',
        ):
            r = self.process(raw, overrides={"batch.existing_output": "overwrite"})
            self.assertEqual(r["status"], "rejected")
            self.assertEqual(len(self.model.calls), 1)
            self.assertFalse(self.model.pages)
            self.assertTrue(r["needs_review"])

    def test_timeout(self):
        r = self.process(TimeoutError())
        self.assertEqual((r["status"], r["reason_code"]), ("error", "S1_TIMEOUT"))
        self.assertTrue(r["output_committed"])

    def test_fallback(self):
        first = FULL.replace("0,0,1000,1000", "100,100,900,900")
        for raw in (
            TimeoutError(),
            RuntimeError("inference"),
            LEFT.replace("210,0", "210,10"),
            REVIEW,
            "not json",
            LEFT.replace("210", "0"),
        ):
            r = self.process(first, raw, overrides={"batch.existing_output": "overwrite"})
            self.assertEqual(r["status"], "edited")
            self.assertEqual(r["stage2_action"], "FALLBACK_B1")
            self.assertEqual(r["E"], r["B1"])
            self.assertEqual(self.model.pages, [(240, 320)])
            self.assertTrue(r["needs_review"])
            items = catalog(self.db, {"input_dir": self.src.parent, "output_dir": self.dst.parent})
            self.assertTrue(items[0]["needs_review"])

    def test_ocr_overrules_fallback(self):
        r = self.process(FULL, REVIEW, empty=True)
        self.assertEqual(r["status"], "rejected")
        self.assertEqual(r["review_reasons"], ["S2_REVIEW", "INSUFFICIENT_TEXT_EVIDENCE"])

    def test_only_skew(self):
        r = self.process(FULL, KEEP, empty=True, overrides={"geometry.enable_direction": False})
        self.assertEqual(r["reason_code"], "SKEW_UNCERTAIN")

    def test_padding_consumed(self):
        r = self.process(FULL, LEFT.replace("210", "10"))
        self.assertIn("S2_PADDING_CANCELLED", r["review_reasons"])

    def test_cancel(self):
        for n in (1, 2):
            r = self.process(FULL, TimeoutError(), cancel=lambda n=n: len(self.model.calls) >= n)
            self.assertEqual(r["status"], "cancelled")
            self.assertFalse(self.dst.exists())

    def test_failure_keeps_existing(self):
        self.dst.parent.mkdir()
        self.dst.write_bytes(b"existing")
        with (
            patch("scanimagecrop.imaging.encode", side_effect=OSError("disk")),
            self.assertLogs(level="ERROR"),
        ):
            r = self.process(FULL, LEFT, overrides={"batch.existing_output": "overwrite"})
        self.assertEqual(r["status"], "error")
        self.assertEqual(self.dst.read_bytes(), b"existing")
        self.assertEqual(list(self.dst.parent.iterdir()), [self.dst])

    def test_exif(self):
        for angle in (6, 8):
            exif = Image.Exif()
            exif[274] = angle
            Image.new("RGB", (300, 400)).save(self.src, exif=exif)
            r = self.process(FULL, LEFT, overrides={"batch.existing_output": "overwrite"})
            self.assertEqual(r["B"], (84, 0, 400, 300))

    def test_migrate_db(self):
        self.db.execute("DROP TABLE crop_stage_v21")
        self.db.execute("PRAGMA user_version=3")
        self.db.commit()
        self.db.close()
        db = database(self.root)
        self.addCleanup(db.close)
        self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 4)
        self.assertEqual(db.execute("SELECT count(*) FROM crop_stage_v21").fetchone()[0], 0)

    def test_cache(self):
        with TaskCache(self.root) as cache:
            unknown = cache.path.parent / ("a" * 32)
            unknown.mkdir()
            (unknown / "user.txt").write_text("user")
            recover_tasks(self.root)
            self.assertTrue(cache.path.exists())
        self.assertEqual(cache.status, "CLEANED")
        code = "from scanimagecrop.task_cache import TaskCache;from pathlib import Path;import sys,os;c=TaskCache(Path(sys.argv[1]));c.__enter__();os._exit(1)"
        p = subprocess.run([sys.executable, "-c", code, str(self.root)], check=False)
        self.assertEqual(p.returncode, 1)
        self.assertEqual(len(list(unknown.parent.iterdir())), 2)
        recover_tasks(self.root)
        self.assertEqual(list(unknown.parent.iterdir()), [unknown])

    def test_settings(self):
        for mode in ("classic", "hybrid"):
            path = self.root / (mode + ".json")
            path.write_text(
                json.dumps(
                    {
                        "schema_version": 3,
                        "mode": mode,
                        "geometry": {"hybrid_padding_px": 5},
                        "background": {"rgb": [1, 2, 3]},
                    }
                )
            )
            notices = []
            cfg = migrate(path, notify=notices.append)
            self.assertEqual(cfg["render"]["fill_rgb"], [1, 2, 3])
            self.assertIn("5", notices[0])
            self.assertEqual(cfg, migrate(path))
            self.assertTrue(path.with_suffix(".v3.bak").exists())
        for value in (-1, 6, True, 2.5):
            with self.assertRaises(ValueError):
                validate(merged({}, {"vlm.stage2.padding_percent": value}))

    def test_system_prompt(self):
        v = merged({}, {"vlm.stage2.custom_prompt": "test"})["vlm"]
        server = Server.__new__(Server)
        server.cfg = merged({})
        with patch.object(server, "request") as send:
            server.infer(Image.new("RGB", (10, 10)), prompt(v, "stage2"))
            body = send.call_args.args[1]
            self.assertFalse(body["cache_prompt"])
            self.assertEqual([m["role"] for m in body["messages"]], ["system", "user"])
            self.assertIn("adjacent_side", body["messages"][0]["content"])
            self.assertEqual(len(body["messages"][1]["content"]), 2)

    def test_projection(self):
        p = project((0, 0, 4000, 3000), (100, 100, 900, 900))
        q = project(p, (210, 0, 1000, 1000))
        self.assertEqual(expand_changed(p, q, {"left"}), (1046, 300, 3600, 2700))
        self.assertEqual(project((3, 5, 104, 208), (1, 1, 999, 999)), (3, 5, 104, 208))
        for side, box in [
            ("top", [0, 80, 1000, 1000]),
            ("bottom", [0, 0, 1000, 800]),
            ("left", [100, 0, 1000, 1000]),
            ("right", [0, 0, 900, 1000]),
            ("multiple", [0, 20, 900, 1000]),
        ]:
            _, sides = parse(json.dumps({"action": "CROP", "bbox": box, "adjacent_side": side}), 2)
            core = project(p, box)
            e = expand_changed(p, core, sides)
            self.assertEqual(expand_changed(p, core, sides, 0), core)
            for i in range(4):
                self.assertTrue(min(core[i], p[i]) <= e[i] <= max(core[i], p[i]))

    def test_file_busy(self):
        cache = TaskCache(self.root)
        with self.assertLogs(level="WARNING"), cache:
            cache.save("stage1_input.png", Image.new("RGB", (4, 4)))
            fp = (cache.path / "stage1_input.png").open("rb")
        try:
            self.assertEqual(cache.status, "CACHE_CLEANUP_PENDING")
        finally:
            fp.close()
        recover_tasks(self.root)
        self.assertFalse(cache.path.exists())

    def test_invalid_stage2(self):
        for bad in (
            KEEP + " trailing",
            KEEP.replace("none", "left"),
            LEFT.replace("210", "NaN"),
            LEFT.replace("210", "210.0"),
            LEFT.replace("210", "true"),
            LEFT.replace("left", "multiple"),
            KEEP.replace("null", "[]"),
            LEFT.replace("210", "-1"),
            FULL,
            REVIEW.replace("unknown", "none"),
        ):
            with self.assertRaises(ValueError):
                parse(bad, 2)

    def test_crash_during_encoding(self):
        from scanimagecrop.db import recover

        def crash(*args):
            raise SystemExit(9)

        with (
            patch("scanimagecrop.imaging.encode", side_effect=crash),
            patch.object(Path, "unlink"),
            self.assertLogs(level="WARNING"),
            self.assertRaises(SystemExit),
        ):
            self.process(FULL, LEFT)
        self.assertEqual(len(list(self.dst.parent.iterdir())), 1)
        recover(self.db)
        self.assertEqual(list(self.dst.parent.iterdir()), [])
        recover_tasks(self.root)

    def test_cli(self):
        base = [
            sys.executable,
            "-X",
            "utf8",
            "-m",
            "scanimagecrop",
            "--app-root",
            str(self.root),
            "process",
        ]
        for args in (
            ["--mode", "classic"],
            ["--set", "background.rgb=[0,0,0]"],
            ["--set", "vlm.prompt_id=crop_v2"],
            ["--crop-padding", "2"],
            ["--stage2-padding-percent", "6"],
        ):
            r = subprocess.run(base + args, capture_output=True, check=False)
            self.assertEqual(r.returncode, 21)
            self.assertEqual(json.loads(r.stdout)["status"], "error")
        self.dst.parent.mkdir()
        self.dst.write_bytes(b"old")
        r = subprocess.run(
            [
                *base,
                "--input",
                str(self.src),
                "--output",
                str(self.dst),
                "--no-stage2",
                "--stage2-padding-percent",
                "0",
            ],
            capture_output=True,
            check=False,
        )
        self.assertEqual(r.returncode, 11)
        cfg = json.loads(r.stdout)["config"]["vlm"]["stage2"]
        self.assertEqual((cfg["enabled"], cfg["padding_percent"]), (False, 0))
        self.assertEqual(self.dst.read_bytes(), b"old")

    def test_catalog_after_restart(self):
        r = self.process(FULL, REVIEW)
        self.db.close()
        db = database(self.root)
        self.addCleanup(db.close)
        item = catalog(db, {"input_dir": self.src.parent, "output_dir": self.dst.parent})[0]
        self.assertEqual(item["task_id"], r["task_id"])
        self.assertTrue(item["needs_review"])
        self.assertEqual(item["stage2_action"], "FALLBACK_B1")
        self.assertEqual(item["B1"], list(r["B1"]))
        self.assertEqual(item["E"], list(r["E"]))
        self.assertFalse(list((self.root / "cache/tasks").iterdir()))

    def test_batch_snapshot_and_guards(self):
        from scanimagecrop.vlm.prompts import hashes
        from scanimagecrop.worker import Worker

        queue = Queue(self.root, [FULL, KEEP], {})
        worker = Worker(self.root, self.db, queue.cfg, lambda *a: None)
        worker.models = queue
        self.addCleanup(worker.cache.close)
        batch = worker.command(
            {"action": "begin_batch", "input_dir": self.src.parent, "output_dir": self.dst.parent}
        )
        cfg = json.loads(
            self.db.execute(
                "SELECT config_json FROM batch_task WHERE id=?", (batch["batch_id"],)
            ).fetchone()[0]
        )
        self.assertEqual(cfg["prompt_hashes"], hashes(queue.cfg["vlm"]))
        with self.assertRaises(ValueError):
            worker.command({"action": "save_settings", "config": queue.cfg})
        with self.assertRaises(ValueError):
            worker.command({**self.req, "action": "process", "overrides": {"vlm.stage2.enabled": False}})
        r = worker.command({**self.req, "action": "process"})
        self.assertEqual(r["batch_id"], batch["batch_id"])
        self.assertEqual(len(queue.calls), 2)
        worker.command({"action": "end_batch"})

    def test_unchanged_no_ocr(self):
        r = self.process(
            FULL, KEEP, overrides={"geometry.enable_direction": False, "geometry.enable_deskew": False}
        )
        self.assertEqual(r["status"], "unchanged")
        self.assertFalse(r["ocr_executed"])
        self.assertEqual(self.model.pages, [])

    def test_unrecoverable_io(self):
        with self.assertLogs(level="ERROR"):
            r = self.process(FULL, OSError("device"))
        self.assertEqual(r["status"], "error")
        self.assertEqual(r["reason_code"], "S2_FATAL")
        self.assertFalse(r["output_committed"])
        self.assertFalse(self.dst.exists())
        self.assertFalse(self.model.pages)
