"""Incidental fields require a new opt-in approval and an independent graph check."""
from copy import deepcopy
import unittest
from unittest.mock import patch

import test_trial_verification as fixtures

from deploom_mcp.goal_contract import GoalContractError


class DriftTests(unittest.TestCase):
    def setUp(self):
        harness = fixtures.ApprovalTests()
        self.addCleanup(harness.doCleanups)
        harness.setUp()
        self.harness = harness
        self.fx = harness.fx
        self.slot = "node_modules/other"
        self.original = self.fx.base["packages"][self.slot]
        self.row = self.fx.rows[self.slot]
        self.options = harness.options
        self.options.review_lock_drift = True
        self.control = deepcopy(self.fx.base)

    def review(self, repeat=None):
        with patch("deploom_mcp.workspace_trial._resolve",
                   side_effect=[self.fx.next, self.control, self.control if repeat is None else repeat]):
            return self.harness.review()

    def test_license_addition_requires_visible_digest_bound_consent(self):
        self.row["license"] = "MIT"
        self.options.review_lock_drift = False
        self.assertEqual(self.review()["status"], "BLOCKED")
        self.options.review_lock_drift = True
        result = self.review()
        self.assertEqual(result["status"], "AWAITING_APPROVAL", result)
        self.assertEqual(result["trial"]["lockCheck"]["code"], "LOCK_UNRELATED_NODE_DELTA")
        self.assertEqual(result["review"]["lockDrift"]["entries"], [
            {"slot": self.slot, "field": "license", "added": "MIT", "alsoInControl": False}])
        self.options.install = True
        self.options.approved_review = result["reviewDigest"]
        self.row["license"] = "ISC"
        self.assertEqual(self.review()["reason"], "TRIAL_STALE_OR_PARTIAL_APPROVAL")
        self.harness.run_copy.assert_not_called()

    def test_optional_classification_only_when_repeated(self):
        self.original.update(dev=True, optional=True)
        self.row["optional"] = True
        self.control = deepcopy(self.fx.base)
        self.assertEqual(self.review()["status"], "BLOCKED")
        del self.control["packages"][self.slot]["dev"]
        result = self.review()
        self.assertEqual(result["status"], "AWAITING_APPROVAL", result)
        entry, = result["review"]["lockDrift"]["entries"]
        self.assertTrue(entry["alsoInControl"])
        self.assertEqual(entry["risk"], "PRODUCTION_CLASSIFICATION")
        self.assertEqual(self.review(self.fx.base)["reason"], "LOCK_DRIFT_UNSTABLE_CONTROL")

    def test_repeated_control_cannot_drop_slot_or_change_payload(self):
        self.row["license"] = "MIT"
        del self.control["packages"][self.slot]
        self.assertEqual(self.review()["status"], "BLOCKED")
        self.control = deepcopy(self.fx.base)
        self.row["hasInstallScript"] = True
        self.assertEqual(self.review()["status"], "BLOCKED")
        self.control["packages"][self.slot] = deepcopy(self.row)
        self.assertEqual(self.review()["status"], "BLOCKED")
        self.harness.run_copy.assert_not_called()

    def test_metadata_does_not_hide_unrelated_dependency(self):
        self.row["license"] = "MIT"
        self.row["dependencies"] = {"plugin": "*"}
        result = self.review()
        self.assertEqual(result["status"], "UNPROVEN")
        self.assertEqual(result["reason"], "TRIAL_ARTIFACT_METADATA_CHANGED")
        self.harness.run_copy.assert_not_called()

    def test_bad_union_is_diagnosed_instead_of_accepting_one_branch(self):
        self.original["peerDependencies"] = {"lint": ">=1.0.0 || insiders"}
        result = self.review()
        self.assertEqual(result["reason"], "LOCK_DRIFT_UNSUPPORTED_PEER_RANGE")
        self.harness.run_copy.assert_not_called()

    def test_failed_checks_are_attributed_to_the_tree_that_ran(self):
        self.options.lint = "eslint"
        self.harness.approve()
        for phase in ("baseline", "candidate"):
            def run(root, tree, *args):
                if phase == tree:
                    raise GoalContractError("TRIAL_LOCK_TREE_FAILED")
                return {}

            with self.subTest(phase=phase):
                self.harness.run_copy.side_effect = run
                result = self.review()
                self.assertEqual(result["status"], "STOPPED")
                self.assertEqual(result["phase"], phase)
                self.assertEqual("baselineIssue" in result, phase == "baseline")
                self.assertFalse(result["fullAcceptance"])
