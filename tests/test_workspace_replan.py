"""Alternative trials never grant install authority or mutate an original target."""
import json
import unittest
from unittest.mock import patch

from deploom_mcp import workspace_replan as search
from deploom_mcp.goal_contract import canonical_digest, GoalContractError
from deploom_mcp.workspace_plan_snapshot import _project_registry
import test_trial_verification as fixtures


class SearchTests(unittest.TestCase):
    def setUp(self):
        harness = self.harness = fixtures.ApprovalTests()
        self.addCleanup(harness.doCleanups)
        harness.setUp()
        self.fx = harness.fx
        harness.review()

    def run_search(self, *choices, **kw):
        fx = self.fx
        fx.request.write_text(json.dumps(fx.req))
        result = search.replan(fx.project, fx.request, fx.cache, choices, **kw)
        self.harness.run_copy.assert_not_called()
        self.assertFalse(result["applyAuthorized"] or result["fullAcceptance"] or result["executionReady"])
        self.assertEqual(result["security"], "NOT_EVALUATED")
        return result

    def test_exact_first_exclusions_bound_and_no_install(self):
        initial = self.run_search("lint=2.1.0", "other=2.0.0", budget=1)
        self.assertEqual(initial["status"], "REVIEW_REQUIRED", initial)
        self.assertFalse(initial["domainExhausted"])
        first, = initial["attempts"]
        digest = canonical_digest(self.fx.req)
        self.assertEqual(first["request"], self.fx.req)
        self.assertEqual(first["requestDigest"], digest)
        self.assertEqual(first["requestDigest"], initial["preferredRequestDigest"])
        result = self.run_search("other=2.0.0", "lint=2.1.0", exclude=[digest])
        self.assertTrue(result["domainExhausted"])
        self.assertEqual(result["excluded"], [digest])
        trials = result["attempts"]
        self.assertEqual(len({t["requestDigest"] for t in trials}), 3)
        self.assertEqual({tuple(t["additionalTargets"]) for t in trials}, {(), ("other",)})
        self.assertEqual({tuple(t["changedTargets"]) for t in trials}, {(), ("lint",)})
        self.assertTrue(all(not t["originalGoal"] for t in trials))
        self.assertEqual(result["status"], "NO_REVIEWABLE_OPTION")

    def test_internal_temp_uses_canonical_parent_without_relaxing_input_checks(self):
        import os
        import ctypes
        parent = self.fx.request.parent / "temporary directory for review"
        parent.mkdir()
        alias = str(parent)
        if os.name == "nt":
            buffer = ctypes.create_unicode_buffer(32768)
            size = ctypes.windll.kernel32.GetShortPathNameW(alias, buffer, len(buffer))
            if 0 < size < len(buffer):
                alias = buffer.value
        with patch.object(search.tempfile, "tempdir", alias):
            result = self.run_search(budget=1)
        self.assertEqual(result["status"], "REVIEW_REQUIRED", result)
        self.assertEqual(list(parent.iterdir()), [])
        with patch.object(search.tempfile, "tempdir", str(self.fx.project)), patch.object(search, "trial_lock") as trial:
            self.assertEqual(self.run_search()["reason"], "REPLAN_UNSAFE_TEMP")
            trial.assert_not_called()

    def test_unchanged_peer_prioritizes_compatible_alternative(self):
        self.fx.base["packages"]["node_modules/other"]["peerDependencies"] = {"lint": ">=2.2"}
        self.harness.review()
        result = self.run_search("lint=2.1.0", "lint=2.3.0", budget=2)
        original, revised = result["attempts"]
        self.assertGreater(original["riskCount"], revised["riskCount"])
        self.assertEqual(revised["request"]["scope"][0]["exactTarget"], "2.3.0")
        self.assertIsNone(result["preferredRequestDigest"])

    def test_invalid_inputs_never_reach_trial(self):
        with patch.object(search, "trial_lock") as trial:
            for option in ("other=0.1.0", "plugin=3.0.0", "lint=2.0.0", "transitive=2.3.0", "lint=2.1.0-rc"):
                self.assertEqual(self.run_search(option)["status"], "UNPROVEN", option)
            for kwargs in ({"budget": 9}, {"exclude": ["bad"]}):
                self.assertEqual(self.run_search(**kwargs)["status"], "UNPROVEN")
            for key, value in (("registry", "https://example.com/?token=secret"), ("environment", {"npm": "secret"}),
                               ("compactEdits", "secret"), ("preflight", "secret")):
                self.fx.req[key] = value
                result = self.run_search()
                self.assertEqual(result["status"], "UNPROVEN", key)
                self.assertNotIn("secret", json.dumps(result))
                del self.fx.req[key]
                if key == "registry":
                    self.fx.req[key] = "https://registry.npmjs.org"
            trial.assert_not_called()

    def test_no_proposals_on_stale_snapshot_or_incomplete_proof(self):
        for result, reason in (({"status": "UNPROVEN", "inventoryDigest": "0"*64}, "REPLAN_SNAPSHOT_CHANGED"),
                               ({"status": "AWAITING_APPROVAL"}, "REPLAN_INCOMPLETE_TRIAL")):
            with patch.object(search, "trial_lock", return_value=result):
                report = self.run_search()
                self.assertEqual(report["reason"], reason)
                self.assertNotIn("attempts", report)

    def test_request_changed_during_trial_discards_whole_shortlist(self):
        def changed(*args, **kw):
            self.fx.request.write_text("{}")
            return {"status": "UNPROVEN"}
        with patch.object(search, "trial_lock", side_effect=changed):
            self.assertEqual(self.run_search()["reason"], "REPLAN_SNAPSHOT_CHANGED")

    def test_only_empty_native_save_prefix_with_save_exact(self):
        for prefix in (b"", b'""'):
            inputs = {".npmrc": b"save-exact=true\nsave-prefix=" + prefix}
            self.assertIsNone(_project_registry(inputs, native_intent=True))
            with self.assertRaises(GoalContractError):
                _project_registry(inputs)
        for cfg in (b"save-prefix=", b"save-exact=false\nsave-prefix=", b"save-exact=true\nsave-prefix=^"):
            with self.assertRaises(GoalContractError):
                _project_registry({".npmrc": cfg}, native_intent=True)
