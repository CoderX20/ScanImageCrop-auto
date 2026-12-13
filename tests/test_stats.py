import tempfile
import unittest

from scanimagecrop.evaluate import report


class Statistics(unittest.TestCase):
    def test_unreviewed(self):
        with tempfile.TemporaryDirectory() as folder:
            rows = [
                {"input": "a", "input_sha256": "same", "status": "edited", "output_committed": True},
                {"input": "b", "input_sha256": "same", "status": "manual_edited", "review": ["合格"]},
                {"input": "c", "status": "rejected", "ocr_executed": True},
            ]
            self.assertEqual(report(rows, folder, "test")["qualified"], "N/A")
            rows[0]["review"] = ["合格"]
            r = report(rows, folder, "final")
            self.assertEqual(r["qualified"], "1/3 (33.33%)")
            self.assertEqual(r["counts"]["方向拒绝"], 1)
            with self.assertRaises(ValueError):
                report(rows + rows, folder, "duplicate")
            self.assertEqual(report([], folder, "empty")["qualified"], "N/A")
            self.assertEqual(
                report([{"input": "x", "status": "cancelled"}], folder, "cancel")["qualified"], "N/A"
            )
