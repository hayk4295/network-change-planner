import copy
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from planner import make_report, parse_changes

HERE = Path(__file__).resolve().parent
SAMPLE_TEXT = (HERE / "office-change.json").read_text(encoding="utf-8")


class PlannerTests(unittest.TestCase):
    def setUp(self):
        self.plan = json.loads(SAMPLE_TEXT)
        self.first, self.second = self.plan["changes"]

    def report(self):
        return make_report(parse_changes(self.plan))

    def invoke(self, raw):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "plan.json"
            path.write_text(raw, encoding="utf-8")
            return subprocess.run(
                [sys.executable, str(HERE / "planner.py"), str(path), "--json"],
                capture_output=True, text=True, timeout=10,
            )

    def test_sample_boundary_and_offset_conversion(self):
        result = self.invoke(SAMPLE_TEXT)
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads(result.stdout)
        self.assertTrue(report["ready"])
        a, b = report["changes"]
        self.assertEqual(a["end_utc"], b["start_utc"])
        self.assertEqual(b["latest_rollback_start_utc"], "2027-02-09T14:50:00Z")

    def test_same_asset_and_dependency_timing_conflicts(self):
        self.second["start"] = "2027-02-09T14:20:00Z"
        result = self.invoke(json.dumps(self.plan))
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(json.loads(result.stdout)["findings"], [
            "CH-202: dependency CH-201 ends after it starts",
            "CH-201 / CH-202: overlapping windows on office-switch-02",
        ])

    def test_disjoint_assets_allowed_but_site_wide_conflicts(self):
        self.second["start"] = "2027-02-09T14:20:00Z"
        self.second["depends_on"] = []
        self.second["assets"] = ["lab-switch-02"]
        self.assertTrue(self.report()["ready"])
        self.second["assets"] = ["*"]
        self.assertIn("site-wide impact", self.report()["findings"][0])

    def test_rollback_needs_time_for_work(self):
        self.second["rollback"]["minutes"] = 30
        report = self.report()
        self.assertFalse(report["ready"])
        self.assertIsNone(report["changes"][1]["latest_rollback_start_utc"])
        self.assertIn("rollback must leave time", report["findings"][0])

    def test_approval_and_rollback_are_required(self):
        self.first["approval_ref"] = " "
        with self.assertRaisesRegex(ValueError, "approval_ref"):
            self.report()
        self.first["approval_ref"] = "CAB-01"
        self.first["rollback"]["steps"] = []
        with self.assertRaisesRegex(ValueError, "rollback steps"):
            self.report()
        self.first["rollback"]["steps"] = ["Stop the edit."]
        self.first["rollback"]["minutes"] = True
        with self.assertRaisesRegex(ValueError, "integer"):
            self.report()

    def test_reject_ambiguous_or_invalid_timestamp(self):
        for stamp in ("2027-02-09T14:30:00", "2027-02-09T14:30:00-00:00",
                      "2027-02-09T14:30:00+04:60", "2027-02-30T14:30:00Z"):
            with self.subTest(stamp=stamp):
                self.second["start"] = stamp
                with self.assertRaisesRegex(ValueError, "timestamp"):
                    self.report()

    def test_unknown_dependency_and_cycle(self):
        self.first["depends_on"] = ["CH-999"]
        with self.assertRaisesRegex(ValueError, "unknown dependency CH-999"):
            self.report()
        self.first["depends_on"] = ["CH-202"]
        self.assertIn("Dependency cycle: CH-201 -> CH-202 -> CH-201", self.report()["findings"])

    def test_duplicate_fields_and_duplicate_ids(self):
        result = self.invoke(SAMPLE_TEXT.replace('"changes":', '"changes": [], "changes":', 1))
        self.assertEqual(result.returncode, 2)
        self.assertIn("duplicate JSON key", result.stderr)
        self.plan["changes"].append(copy.deepcopy(self.first))
        with self.assertRaisesRegex(ValueError, "duplicate change id"):
            self.report()


if __name__ == "__main__":
    unittest.main()
