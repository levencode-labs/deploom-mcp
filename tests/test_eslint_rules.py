import json
from pathlib import Path
import tempfile
import unittest

from deploom_mcp.eslint_rules import compare, observation
from deploom_mcp.goal_contract import GoalContractError


class RuleTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.report = {"files": [{"filePath": str(self.root / f), "messages": [], "errorCount": 0,
                                  "warningCount": 0, "fatalErrorCount": 0, "profile": key * 64}
                                 for f, key in (("a.js", "a"), ("b.js", "b"))],
                       "profiles": {key * 64: [["no-debugger", 2, "f" * 64]] for key in "ab"}}

    def observe(self):
        return observation("plugin warning\nDEPLOOM_ESLINT_REPORT=" + json.dumps(self.report), self.root, 0)[0]

    def test_equal_coverage_does_not_hide_weaker_rule_on_one_path(self):
        before = self.observe()
        self.report["profiles"]["b" * 64][0][1] = 1
        delta = compare(before, self.observe())
        self.assertEqual(delta["status"], "RULE_REGRESSION")
        self.assertEqual(delta["weakened"]["examples"], [
            {"file": "b.js", "rule": "no-debugger", "before": 2, "after": 1}])
        self.report["profiles"]["b" * 64] = []
        self.assertEqual(compare(before, self.observe())["disabled"]["count"], 1)

    def test_options_are_reviewed_separately_and_values_stay_private(self):
        before = self.observe()
        self.assertEqual(compare(before, before)["status"], "NO_WEAKENING_OBSERVED")
        self.report["profiles"]["b" * 64][0][2] = "d" * 64
        delta = compare(before, self.observe())
        self.assertEqual(delta["status"], "OPTIONS_REVIEW_REQUIRED")
        self.assertNotIn("d" * 64, json.dumps(delta))
        self.assertEqual(compare(before, {})["status"], "UNPROVEN")

    def test_repeated_diagnostics_do_not_disappear_into_a_set(self):
        row = self.report["files"][0]
        row["messages"] = [{"ruleId": "no-debugger", "severity": 1, "line": 2, "column": 4,
                            "message": "c" * 64}] * 2
        row["warningCount"] = 2
        before = self.observe()
        row["messages"].pop()
        row["warningCount"] = 1
        delta = compare(before, self.observe())
        self.assertEqual(delta["noLongerReported"]["count"], 1)
        self.assertNotIn("c" * 64, json.dumps(delta))

    def test_bad_evidence_cannot_be_a_clean_result(self):
        entry = ["no-debugger", 2, "a" * 64]
        for invalid in ([entry, entry], [["rule", True, "a" * 64]], [["rule", 2, "raw"]], None):
            self.report["profiles"]["a" * 64] = invalid
            with self.assertRaises(GoalContractError):
                self.observe()
        del self.report["profiles"]["a" * 64]
        with self.assertRaises(GoalContractError):
            self.observe()
        with self.assertRaises(GoalContractError):
            observation("{}", self.root, 0)
