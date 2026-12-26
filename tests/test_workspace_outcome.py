"""Synthetic projection cases. No row here is an execution receipt for a user project."""
import hashlib
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from deploom_mcp.goal_contract import canonical_digest
from deploom_mcp.workspace_outcome import _report
from deploom_mcp.workspace_verification_attempt import workspace_verification_admission, workspace_verification_profile


class OutcomeTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        self.args = SimpleNamespace(mode="deliver-targeted", project=root / "private", check=[
            "node test.js --token=secret", "npm test https://private.invalid"],
            expected_source_key="a" * 32, expected_baseline_source_key="b" * 32, expected_lock_sha256="c" * 64,
            expected_resolver_identity_sha256="d" * 64, attempt_receipt=root / "attempt.json")
        self.before = json.dumps({"packages": {"": {}, "node_modules/x": {"version": "1.0.0"},
                                              "node_modules/y/node_modules/x": {"version": "1.5.0"},
                                              "node_modules/z": {"version": "1.0.0"}}}).encode()
        self.plan = dict(approvedLockSha256="c" * 64, baselineLockSha256=hashlib.sha256(self.before).hexdigest(),
                         resolverIdentitySha256="d" * 64, resolverToolchain={"nodeSha256": "e" * 64},
                         registrySha256="f" * 64, obligationPlanDigest="0" * 64, workspaceOwners={"": {}},
                         workspaceLinks={}, instances=[
                             dict(path="node_modules/x", name="x", version="2.0.0", held=False),
                             dict(path="node_modules/y/node_modules/x", name="x", version="1.5.0", held=True)])
        self.resolver_version = "11.16.0"
        self.runtime = dict(npmVersion="11.16.0", environment="1" * 32)
        runtime = patch("deploom_mcp.workspace_outcome.host_runtime", return_value=self.runtime)
        runtime.start()
        self.addCleanup(runtime.stop)
        profile = workspace_verification_profile(self.plan, self.args.check, True)
        admission = workspace_verification_admission(self.args.project, "a" * 32, self.plan, profile)
        self.ops = [dict(operation="project-command" if i else "strict-frozen-install", commandIndex=i,
                         returnCode=0, timedOut=False, cancelled=False, supervision="guaranteed-tree",
                         descendantsRemaining=0, durationMs=10) for i in [None, 1, 2]]
        self.proof = dict(status="CURRENT_WORKSPACE_PROFILE_OBSERVED", verificationAttemptId="2" * 32,
                          verificationAdmissionSha256=canonical_digest(admission), outcomeRuntime=self.runtime,
                          materializedDependencyObligations={"materializedTreeObservationDigest": "3" * 64},
                          ownerOperationObservations=self.ops)
        self.final = dict(status="TARGETED_WORKSPACE_SOURCE_DELIVERED", attemptId="2" * 32,
                          profileSha256=canonical_digest(profile), sourceSnapshotKey="a" * 32,
                          baselineSourceSnapshotKey="b" * 32, deliveredSourceSnapshotKey="a" * 32,
                          resolverIdentitySha256="d" * 64, lockSha256="c" * 64, checkCount=2,
                          toolchain=self.plan["resolverToolchain"], exactFileDeltaSha256="4" * 64,
                          installation="FRESH_COLD_FROZEN_INSTALL_OBSERVED")
        self.pin()

    def pin(self):
        self.args.attempt_receipt.write_text(json.dumps(self.proof))
        self.args.expected_receipt_sha256 = self.final["verificationReceiptSha256"] = canonical_digest(self.proof)

    def report(self):
        return _report(self.args, self.plan, self.before, self.runtime, resolver_version=self.resolver_version,
                       final=self.final)

    def incomplete(self, view):
        self.assertEqual(view["status"], "INCOMPLETE")
        self.assertTrue(view["firstBlocker"])
        self.assertNotIn("verified for", view["prSummary"])
        self.assertNotEqual(view["stages"][-1]["status"], "PASS")

    def test_exact_delivery_and_pr_allowlist(self):
        view = self.report()
        self.assertEqual(view["status"], "PROFILE_SATISFIED")
        self.assertFalse(view["applyAuthorized"] or view["fullAcceptance"])
        self.assertNotEqual(view["binding"]["lockBefore"], view["binding"]["lockAfter"])
        self.assertEqual([row["delta"] for row in view["instances"]], ["CHANGE", "HOLD", "REMOVE"])
        self.assertEqual(view["instances"][1]["observed"]["version"], "1.5.0")
        for value in ("secret", "private", str(self.args.project), self.args.expected_source_key):
            self.assertNotIn(value, view["prSummary"])
        self.assertNotIn("secret", json.dumps(view))
        self.assertTrue(all(row["evaluatedAt"] and row["basis"] for row in view["stages"]))

    def test_unapproved_resolver_or_lock_never_starts_platform_verification(self):
        import sys
        from deploom_mcp.workspace_acceptance import main
        from deploom_mcp.distribution import resolve_core_dir

        root = self.args.project.parent
        self.args.project.mkdir()
        (root / "receipt.json").write_text(json.dumps({"receipt": {"resolverIdentitySha256": "a" * 64}}))
        lock = root / "package-lock.json"
        lock.write_bytes(b"{}")
        digest = hashlib.sha256(lock.read_bytes()).hexdigest()
        with patch.object(sys, "path", [str(resolve_core_dir()), *sys.path]), \
                patch("workspace_npm_obligations.compile_npm_workspace_obligations") as compile_plan, \
                patch("deploom_mcp.workspace_acceptance._candidate_manifests", return_value={}):
            for expected, resolver in [(digest, "b" * 64), ("c" * 64, "a" * 64)]:
                self.assertEqual(main(["verify", str(self.args.project), "--expected-source-key", "f" * 32,
                                       "--expected-lock-sha256", expected, "--expected-resolver-identity-sha256", resolver,
                                       "--baseline-lock", str(lock), "--resolver-dir", str(root), "--cache", str(root),
                                       "--output", str(root / "output.json"), "--platform-archive-dir", str(root),
                                       "--check", "node test.js"]), 1)
            compile_plan.assert_not_called()

    def test_platform_omission_is_never_an_installed_version(self):
        self.plan["platformAbsenceProof"] = {"node_modules/y/node_modules/x": {}}
        row = self.report()["instances"][1]
        self.assertIsNone(row["observed"])
        self.assertEqual(row["absence"], "VERIFIED_PLATFORM_INAPPLICABLE")
        self.assertEqual(row["expected"]["version"], "1.5.0")
        unverified = _report(self.args, self.plan, self.before, self.runtime)
        self.assertNotIn("absence", unverified["instances"][1])

    def test_no_final_or_detached_log(self):
        self.incomplete(_report(self.args, self.plan, self.before, self.runtime))
        self.args.attempt_receipt.write_text('{"status":"CLIENT_REPORTED","log":"ok"}')
        view = self.report()
        self.incomplete(view)
        self.assertIsNone(view["instances"][0]["observed"])

    def test_any_unbound_approval_stops_success(self):
        for key in ("profileSha256", "attemptId", "verificationReceiptSha256", "sourceSnapshotKey",
                    "baselineSourceSnapshotKey", "deliveredSourceSnapshotKey", "lockSha256", "resolverIdentitySha256",
                    "toolchain", "installation", "checkCount"):
            with self.subTest(key=key), patch.dict(self.final, {key: None}):
                self.incomplete(self.report())
        self.before += b" "
        self.assertEqual(self.report()["firstBlocker"], "model")

    def test_manager_change_legacy_version_and_missing_operation(self):
        for version in (None, "11.15.0"):
            self.resolver_version = version
            view = self.report()
            self.incomplete(view)
            self.assertEqual(view["firstBlocker"], "environment")
        self.resolver_version = "11.16.0"
        for runtime in [None, dict(self.runtime, npmVersion="11.17.0"), dict(self.runtime, environment="5" * 32)]:
            self.proof["outcomeRuntime"] = runtime
            self.pin()
            self.assertEqual(self.report()["firstBlocker"], "environment")
        self.proof["outcomeRuntime"] = self.runtime
        self.ops.pop()
        self.pin()
        self.assertEqual(self.report()["firstBlocker"], "check-2")

    def test_operation_order_supervision_and_timeout(self):
        for key, value in (("commandIndex", True), ("returnCode", False), ("timedOut", True),
                           ("supervision", "best-effort"), ("cancelled", True), ("descendantsRemaining", 1)):
            with self.subTest(key=key), patch.dict(self.ops[1], {key: value}):
                self.pin()
                self.incomplete(self.report())
        self.ops.append(self.ops[1])
        self.pin()
        self.incomplete(self.report())

    def test_policy_is_separate_from_execution(self):
        self.args.mode = "deliver-policy"
        self.args.expected_audit_sha256 = "7" * 64
        self.final.update(status="POLICY_WORKSPACE_SOURCE_DELIVERED", finalPolicy="PASS",
                          policyEvidence=dict(auditSha256="7" * 64, policySha256="8" * 64, targetLevel="yellow"))
        self.assertEqual(self.report()["binding"]["targetLevel"], "yellow")
        self.args.expected_audit_sha256 = "9" * 64
        view = self.report()
        self.incomplete(view)
        self.assertEqual(view["firstBlocker"], "policy")
        self.assertEqual(next(s for s in view["stages"] if s["stage"] == "install")["status"], "PASS")

    def test_failed_check_keeps_observed_install_and_later_gap(self):
        self.args.mode, self.args.install = "verify", True
        self.ops[1]["returnCode"] = 1
        self.proof.update(status="WORKSPACE_VERIFICATION_UNPROVEN", error="CURRENT_WORKSPACE_COMMAND_FAILED",
                          operations=self.ops[:2])
        del self.proof["ownerOperationObservations"]
        view = _report(self.args, self.plan, self.before, self.runtime, resolver_version=self.resolver_version,
                       receipt=self.proof)
        self.incomplete(view)
        self.assertEqual(view["firstBlocker"], "check-1")
        self.assertEqual([s["difference"] for s in view["stages"][3:6]], [None, "NONZERO_EXIT", "MISSING_OPERATION"])

    def test_policy_error_survives_missing_history(self):
        self.args.mode = "deliver-policy"
        self.args.attempt_receipt = self.args.attempt_receipt.with_name("absent.json")
        view = _report(self.args, self.plan, self.before, self.runtime, error="WORKSPACE_DELIVERY_POLICY_NOT_MET",
                       policy_pending=True)
        self.incomplete(view)
        self.assertEqual(view["firstBlocker"], "policy")
        self.assertIn("POLICY_UNPROVEN", view["prSummary"])

    def test_failed_gate_is_more_specific_than_skipped_downstream_checks(self):
        for error, stage in [("WORKSPACE_FINALIZATION_TREE_CHANGED", "lock"),
                             ("MaterializedDependencyObligationError", "lock"),
                             ("WORKSPACE_FINALIZATION_SOURCE_CHANGED", "source"),
                             ("WORKSPACE_FINALIZATION_PROFILE_MISMATCH", "profile"),
                             ("CURRENT_WORKSPACE_INSTALL_NOT_VERIFIED", "install")]:
            view = _report(self.args, self.plan, self.before, self.runtime, error=error)
            self.incomplete(view)
            self.assertEqual(view["firstBlocker"], stage)
