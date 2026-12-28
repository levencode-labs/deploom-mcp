"""Approval gates for compatible ordinary patch bindings alongside held peers."""
from copy import deepcopy
import unittest

import test_trial_verification as trial
from test_workspace_trial import package


class PatchBindingTests(unittest.TestCase):
    def setUp(self):
        self.approval = trial.ApprovalTests()
        self.addCleanup(self.approval.doCleanups)
        self.approval.setUp()
        self.fx = self.approval.fx
        self.approval.options.review_patch_bindings = True
        self.set_release("1.2.3", "1.2.4")
        self.consumer = self.add_consumer("other", dependencies={"lint": ">=0"}, peerDependencies={"lint": ">=0"})
        self.add_consumer("peer-anchor", peerDependencies={"plugin": ">=1"})

    def set_release(self, old, target):
        self.fx.req["scope"][0].update(exactTarget=target, approvedLines=[int(target.split(".")[0])])
        for rows, version in ((self.fx.base["packages"], old), (self.fx.rows, target)):
            rows[""]["dependencies"]["lint"] = version
            rows["node_modules/lint"] = package("lint", version)

    def add_consumer(self, name, **metadata):
        slot = f"node_modules/{name}"
        record = package(name, "1.0.0", **metadata)
        for rows in (self.fx.base["packages"], self.fx.rows):
            rows[""]["dependencies"][name] = "^1"
            rows[slot] = deepcopy(record)
        return slot

    def assert_blocked(self):
        result = self.approval.review()
        self.assertIn(result["status"], {"BLOCKED", "UNPROVEN"}, result)
        self.assertNotIn("reviewDigest", result)
        self.assertFalse(result["applyAuthorized"] or result["executionReady"])
        self.approval.run_copy.assert_not_called()
        return result

    def test_flag_and_digest_required_for_unchanged_compatible_patch_bindings(self):
        self.approval.options.review_patch_bindings = False
        self.assertEqual(self.assert_blocked()["reason"], "REVIEW_HELD_BINDINGS")
        self.approval.options.review_patch_bindings = True
        preview = self.approval.approve()
        self.assertEqual(preview["trial"]["lockCheck"]["code"], "HELD_LOCK_PROVIDER_CHANGED")
        ordinary, = preview["review"]["ordinaryPatchBindings"]
        self.assertEqual(ordinary, {"slot": self.consumer, "dependency": "lint", "section": "dependencies",
                                    "consumerVersion": "1.0.0", "range": ">=0", "from": "1.2.3", "to": "1.2.4"})
        peer, = preview["review"]["bindings"]
        self.assertEqual((peer["slot"], peer["peer"]), ("node_modules/peer-anchor", "plugin"))
        result = self.approval.review()
        self.assertEqual(result["status"], "REQUESTED_CHECKS_PASSED", result)
        self.assertFalse(result["applyAuthorized"] or result["executionReady"] or result["fullAcceptance"])
        self.approval.run_copy.assert_called_once()

    def test_nonpatch_zero_major_and_prerelease_are_blocked(self):
        for old, target in (("0.4.0", "0.4.1"), ("1.2.3", "1.3.0"), ("1.2.3", "2.0.0"),
                            ("1.2.3-beta.1", "1.2.4")):
            with self.subTest(old=old, target=target):
                self.set_release(old, target)
                self.assert_blocked()

    def test_changed_consumer_cannot_be_reviewed_as_held(self):
        self.fx.rows[self.consumer] = package("other", "1.0.1", dependencies={"lint": ">=0"},
                                              peerDependencies={"lint": ">=0"})
        result = self.assert_blocked()
        self.assertEqual(result["trial"]["lockCheck"]["code"], "HELD_LOCK_ARTIFACT_CHANGED")

    def test_optional_edge_or_different_shadowed_peer_stays_blocked(self):
        cases = {"optional provider": {"optionalDependencies": {"lint": ">=0"}},
                 "optional peer": {"peerDependenciesMeta": {"lint": {"optional": True}}},
                 "different peer range": {"peerDependencies": {"lint": ">=1"}}}
        for description, metadata in cases.items():
            with self.subTest(description=description):
                self.add_consumer("other", **{"dependencies": {"lint": ">=0"},
                                              "peerDependencies": {"lint": ">=0"}, **metadata})
                self.assert_blocked()

    def test_override_on_target_or_reference_cannot_authorize_binding(self):
        for overrides in ({"lint": "1.2.3"}, {"other": {"lint": "1.2.3"}}, {"other": "$lint"}):
            with self.subTest(overrides=overrides):
                self.fx.options["overrides"] = overrides
                self.assertEqual(self.assert_blocked()["reason"], "NATIVE_INTENT_OVERRIDES_UNSUPPORTED")

    def test_unchanged_consumer_itself_cannot_be_under_an_override(self):
        for rows in (self.fx.base["packages"], self.fx.rows):
            rows[""]["dependencies"]["other"] = "1.0.0"
        self.fx.options["overrides"] = {"other": "1.0.0"}
        self.assertEqual(self.assert_blocked()["reason"], "REVIEW_HELD_BINDINGS")

    def test_incomplete_core_conflict_excerpt_cannot_hide_ordinary_major_change(self):
        for index in range(7):
            self.add_consumer(f"consumer-{index:02}", dependencies={"lint": ">=0"})
        allowed = self.approval.review()
        self.assertEqual(allowed["status"], "AWAITING_APPROVAL", allowed)
        self.assertEqual(len(allowed["review"]["ordinaryPatchBindings"]), 8)
        hidden = self.add_consumer("zz-hidden", dependencies={"plugin": ">=1"})
        result = self.assert_blocked()
        lock_check = result["trial"]["lockCheck"]
        self.assertEqual(lock_check["code"], "HELD_LOCK_PROVIDER_CHANGED")
        self.assertGreater(lock_check["heldConflictCount"], len(lock_check["heldConflicts"]))
        self.assertNotIn(hidden, [row["path"] for row in lock_check["heldConflicts"]])

    def test_stale_digest_cannot_cover_changed_range_or_removed_flag(self):
        self.approval.approve()
        self.add_consumer("other", dependencies={"lint": ">=1"}, peerDependencies={"lint": ">=1"})
        result = self.approval.review()
        self.assertEqual(result["reason"], "TRIAL_STALE_OR_PARTIAL_APPROVAL", result)
        self.approval.options.review_patch_bindings = False
        self.assert_blocked()
