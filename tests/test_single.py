import json
import tempfile
import unittest
from pathlib import Path

from PIL import Image
from scanimagecrop.config import DEFAULT
from scanimagecrop.imaging import check_paths, commit, decode, preview, render
from scanimagecrop.vlm.backend import digest
from scanimagecrop.vlm.contract import Decision, original_box, parse


class Contract(unittest.TestCase):
    def test_map(self):
        self.assertEqual(original_box([125, 82, 876, 945], 6000, 4000), (750, 328, 5256, 3780))
        self.assertEqual(original_box([1, 1, 999, 999], 11, 17), (0, 0, 11, 17))

    def test_invalid(self):
        for box in ([False, 0, 7, 8], [0.0, 0, 7, 8], [0, 0, 7, "8"], [0, 0, 1, 1001], [2, 1, 2, 3], []):
            with self.assertRaises(ValueError):
                original_box(box, 100, 100)
        raw = '{"action":"CROP","bbox":[0,0,1000,1000]}'
        self.assertEqual(parse(raw, 1)[0]["action"], "CROP")
        for bad in (
            raw[:-1],
            raw + raw,
            "~~~" + raw,
            raw.replace("{", '{"action":"CROP",'),
            raw.replace("{", '{"unused":null,'),
            "[]",
            '{"action":"reject","reason":"OTHER"}',
        ):
            with self.assertRaises(ValueError):
                parse(bad, 1)

    def test_direction(self):
        for angle in (None, 0, 90, 180, 270):
            raw = json.dumps(
                {"action": "CROP", "bbox": [100, 0, 900, 1000], "rotation_clockwise": angle}
            )
            with self.assertRaises(ValueError):
                parse(raw, 1)

    def test_pixels(self):
        im = Image.new("L", (3, 2))
        im.putpixel((0, 0), 255)
        for angle, point in [(0, (0, 0)), (90, (1, 0)), (180, (2, 1)), (270, (0, 2))]:
            out = render(im, Decision("edited", box_px=(0, 0, 3, 2), rotation_clockwise=angle))
            self.assertEqual(out.getpixel(point), 255)
        self.assertEqual(preview(im, 100).size, im.size)


class Files(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        self.src, self.dst = root / "样 张.PNG", root / "out/样 张.PNG"
        Image.new("RGB", (60, 30), "white").save(self.src, exif=self.exif())
        self.sha = digest(self.src)
        self.image = decode(self.src, 10000)[0]

    def exif(self):
        exif = Image.Exif()
        exif[274] = 6
        return exif

    def save(self, d, callback=lambda *_: None):
        return commit(self.src, self.dst, self.sha, self.image, d, DEFAULT, callback)

    def test_exif(self):
        self.assertEqual(self.image.size, (30, 60))
        self.save(Decision("edited", box_px=(0, 0, 25, 50), rotation_clockwise=90))
        out = decode(self.dst, 10000)[0]
        self.assertEqual(out.size, (50, 25))
        self.assertEqual(out.getexif()[274], 1)
        self.assertEqual(digest(self.src), self.sha)

    def test_copy(self):
        self.assertEqual(self.save(Decision("rejected")), self.sha)
        self.assertEqual(digest(self.dst), self.sha)

    def test_source_changed(self):
        with self.assertRaisesRegex(ValueError, "SOURCE_CHANGED"):
            self.save(Decision("rejected"), lambda *_: self.src.write_bytes(b"changed"))
        self.assertFalse(self.dst.exists())
        self.assertFalse(list(self.dst.parent.iterdir()))

    def test_paths(self):
        with self.assertRaises(ValueError):
            check_paths(self.src, self.src)
        self.dst.parent.mkdir()
        self.dst.hardlink_to(self.src)
        with self.assertRaises(ValueError):
            check_paths(self.src, self.dst)

    def test_limit(self):
        with self.assertRaisesRegex(ValueError, "PIXEL_LIMIT"):
            decode(self.src, 10)


class Migration(unittest.TestCase):
    def test_upgrade_v1(self):
        from scanimagecrop.config import migrate

        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "settings.json"
            raw = b'{"schema_version":1,"ocr":{"direction_ratio":0.7}}'
            path.write_bytes(raw)
            data = migrate(path)
            self.assertTrue(data["vlm"]["stage2"]["enabled"])
            self.assertEqual(data["ocr"]["direction_ratio"], 0.7)
            self.assertEqual(path.with_suffix(".v1.bak").read_bytes(), raw)
            self.assertEqual(migrate(path), data)

    def test_multiframe(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "two.tif"
            im = Image.new("RGB", (30, 30))
            im.save(path, save_all=True, append_images=[im.copy()])
            with self.assertRaisesRegex(ValueError, "MULTIFRAME"):
                decode(path, 10000)
