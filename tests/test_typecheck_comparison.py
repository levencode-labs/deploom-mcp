"""Paired compiler results are suggestions, never acceptance."""
import asyncio
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from deploom_mcp.goal_contract import GoalContractError, canonical_digest
from deploom_mcp.typecheck_comparison import compare, local_comparison, prioritize

OLD = "private.ts(1,2): error TS2554: Expected 1 arguments, but got 0.\n"
REF = "hidden.tsx(3,2): error TS2322: Type 'RefObject<T | null>' is invalid.\n  secret\n"


class ComparisonTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.spec = dict(directory=str(self.root), baselineExit=0, candidateExit=2)
        (self.root / "baseline.log").write_bytes(b"")
        (self.root / "candidate.log").write_text(REF, encoding="utf-8")

    def test_exact_multiset_and_continuations(self):
        report = compare((OLD + OLD + REF, 2), (OLD + REF.replace("secret", "modified") + REF, 1))
        self.assertEqual([report[k] for k in ("unchanged", "added", "removed", "affectedFiles")], [2, 1, 1, 1])
        group, = report["repairPlan"]
        self.assertEqual((group["hypothesis"], group["candidateLogLines"]), ("REF_NULLABILITY", [2]))
        for marker in ("secret", "hidden", "private", "modified"):
            self.assertNotIn(marker, json.dumps(report))

    def test_group_order_caps_and_unknowns(self):
        logs = OLD * 20 + "a.ts(2,1): error TS2613: Module 'use-resize-observer' has no default export.\n"
        logs += "".join(f"a.ts(1,2): error TS{4000+i}: other\n" for i in range(20))
        report = compare(("", 0), (logs, 2))
        self.assertEqual(report["repairPlan"][0]["hypothesis"], "RESIZE_IMPORT")
        self.assertEqual(len(report["repairPlan"][1]["candidateLogLines"]), 6)
        self.assertEqual((report["added"], report["omittedGroups"]), (41, 10))
        self.assertEqual(compare((OLD, 2), ("", 0))["removed"], 1)

    def test_explicit_checkout_prefixes_do_not_create_false_new_import_errors(self):
        for side in ("baseline", "candidate"):
            path = (self.root / side / "node_modules" / "types").as_posix()
            (self.root / (side + ".log")).write_text(OLD.replace("Expected", path))
        opts = dict(self.spec, baselineExit=2)
        self.assertEqual(local_comparison(opts)["added"], 1)
        opts["baselineRoot"] = str(self.root / "baseline")
        self.assertFalse(local_comparison(opts)["ok"])
        opts["candidateRoot"] = str(self.root / "candidate")
        self.assertEqual(local_comparison(opts)["unchanged"], 1)

    def test_bad_output_is_not_clean(self):
        for log, code in [("", 2), (OLD, 0), ("terminated", 1), (OLD + "unrecognized", 1),
                          ("", False), (OLD, 3), ("\x00", 0), (OLD + "x" * 17000, 1)]:
            with self.assertRaises(ValueError):
                compare(("", 0), (log, code))

    def test_local_input_is_explicit_and_bounded(self):
        for extra in ({"directory": "../"}, {"directory": "//remote/path"}, {"bad": 1}, {"baselineExit": True}):
            self.assertFalse(local_comparison({**self.spec, **extra})["ok"])
        self.assertTrue(local_comparison(self.spec)["ok"])
        (self.root / "candidate.log").write_bytes(b"x" * (4 * 1024 * 1024 + 1))
        self.assertFalse(local_comparison(self.spec)["ok"])

    def test_network_and_redirected_inputs_stop_before_file_reads(self):
        with patch("deploom_mcp.typecheck_comparison.bound_directory") as bind:
            for name in ("//server/share/data", r"\\?\C:\data", r"\/server\share\data"):
                self.assertFalse(local_comparison(dict(self.spec, directory=name))["ok"])
            bind.assert_not_called()
        with patch("deploom_mcp.typecheck_comparison.bound_directory", side_effect=OSError), \
             patch("deploom_mcp.typecheck_comparison._read_bytes") as read, \
             patch("deploom_mcp.typecheck_comparison._read") as read_result:
            self.assertFalse(local_comparison(self.spec)["ok"])
            with self.assertRaises(OSError):
                prioritize([], [self.root / "result.json"])
            read.assert_not_called()
            read_result.assert_not_called()

    @unittest.skipUnless(os.name == "nt", "Windows junction")
    def test_junction_parent_never_reaches_diagnostic_files(self):
        import _winapi

        target = self.root / "folder"
        (target / "inner").mkdir(parents=True)
        link = self.root / "shortcut"
        _winapi.CreateJunction(str(target), str(link))
        with patch("deploom_mcp.typecheck_comparison._read_bytes") as read:
            self.assertFalse(local_comparison(dict(self.spec, directory=str(link / "inner")))["ok"])
            read.assert_not_called()

    def test_tool_modes_do_not_mix(self):
        from deploom_mcp.server import diagnose_upgrade_failure_tool as tool

        result = asyncio.run(tool(phase="typecheck", typecheck_logs=self.spec))
        self.assertFalse(result.is_error)
        self.assertNotIn("hidden", str(result))
        self.assertNotIn("baselineDigest", result.structured_content)
        for args in ({"phase": "build"}, {"phase": "typecheck", "symptom": "TS2554"}):
            self.assertTrue(asyncio.run(tool(**args, typecheck_logs=self.spec)).is_error)

    def test_replan_requires_every_option_and_current_review(self):
        rows, paths = [], []
        for i, (text, code) in enumerate(((OLD + REF, 2), (OLD, 2), ("", 0))):
            review = {"compareTypescript": True, "candidateDigest": str(i), "sourceKey": "same",
                      "toolHashes": ["node", "npm"], "projectDigest": "project", "tsconfig": "tsconfig.json"}
            key = canonical_digest(review)
            rows.append({"reviewDigest": key, "requestDigest": str(i)})
            data = compare(("", 0), (text, code))
            record = {"reviewDigest": key, "review": review, "typecheckComparison": data,
                      "baselineCompilation": {"exit": 0, "emittedJavaScript": 1},
                      "compilation": {"exit": code, "emittedJavaScript": int(not code)},
                      "installation": "OFFLINE_CI_PASSED", "status": "STOPPED" if code else "REQUESTED_CHECKS_PASSED",
                      "reason": "TRIAL_COMPILE_FAILED" if code else None}
            path = self.root / str(i)
            path.write_text(json.dumps(record))
            paths.append(path)
        self.assertEqual(prioritize(rows, paths[:2])["nextReview"], "2")
        self.assertEqual(rows[0]["requestDigest"], "0")
        self.assertEqual(prioritize(rows, paths)["status"], "RANKED")
        self.assertEqual([r["requestDigest"] for r in rows], ["2", "1", "0"])
        for bad in ([paths[0], paths[0]], paths * 3):
            with self.assertRaises(GoalContractError):
                prioritize(rows, bad)
        for change in ({"added": True}, {"baselineDigest": "f" * 64}, {"groups": 1}):
            paths[-1].write_text(json.dumps({**record, "typecheckComparison": {**data, **change}}))
            with self.assertRaises(GoalContractError):
                prioritize(rows, paths)
        record["review"]["sourceKey"] = "changed"
        record["reviewDigest"] = rows[0]["reviewDigest"] = canonical_digest(record["review"])
        paths[-1].write_text(json.dumps(record))
        with self.assertRaises(GoalContractError):
            prioritize(rows, paths)
        record["review"]["candidateDigest"] = "stale"
        paths[-1].write_text(json.dumps(record))
        with self.assertRaises(GoalContractError):
            prioritize(rows, paths)
