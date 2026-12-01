import importlib.util
import json
from pathlib import Path
import tempfile
import unittest

SOURCE = Path(__file__).resolve().parents[1] / "scripts/repeat_react_workspace.py"
SPEC = importlib.util.spec_from_file_location("react_repeat", SOURCE)
REPEAT = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(REPEAT)


class RepeatReceiptTests(unittest.TestCase):
    def test_all_assigned_attempts_are_required_without_retry_replacement(self):
        rows = REPEAT.planned()
        self.assertEqual(len(rows), 12)
        self.assertFalse(REPEAT.completed(rows))
        for row in rows:
            row["status"] = "PASS"
        self.assertTrue(REPEAT.completed(rows))
        self.assertFalse(REPEAT.completed(rows[:-1]))
        rows[0]["id"] = rows[1]["id"]
        self.assertFalse(REPEAT.completed(rows))

    def test_one_failed_attempt_cannot_be_averaged_or_rerun_into_success(self):
        rows = REPEAT.planned()
        for row in rows:
            row["status"] = "PASS"
        rows[4]["status"] = "FAIL"
        self.assertFalse(REPEAT.completed(rows))
        rows.append({"id": "attempt-05-retry", "status": "PASS"})
        self.assertFalse(REPEAT.completed(rows))

    def test_missing_native_receipts_or_changed_verification_cannot_pass(self):
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            (root / "report.json").write_text(json.dumps({"coreRevision": "a" * 40}))
            with self.assertRaises(ValueError):
                REPEAT.validate_success(root, "a" * 40)
            for filename in ("verification.json", "verification-diagnostics.json"):
                (root / filename).write_text("{}")
            with self.assertRaises(ValueError):
                REPEAT.validate_success(root, "a" * 40)


if __name__ == "__main__":
    unittest.main()
