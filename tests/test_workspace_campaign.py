from __future__ import annotations

from argparse import Namespace
from hashlib import sha256
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from deploom_mcp import workspace_campaign as campaign
from deploom_mcp.goal_contract import GoalContractError, canonical_digest


class WorkspaceCampaignTest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.parent = Path(temp.name).resolve()
        self.project = self.parent / "original"
        self.project.mkdir()
        self.state_dir = self.parent / "run"
        self.state_dir.mkdir()
        self.plan = {"schemaVersion": 1, "goal": "TARGETED_UPGRADE", "registry": "https://registry.npmjs.org",
                     "checks": ["npm test"], "heldOwners": ["apps/held"], "sourceSnapshotKey": "a" * 32,
                     "baselineLockSha256": "b" * 64, "toolchain": {"nodeSha256": "c" * 64, "npmCliSha256": "d" * 64},
                     "cohorts": [{"id": "joint", "changes": [{"owner": "apps/app", "section": "dependencies",
                                                                    "name": "react", "fromSpec": "18.3.1",
                                                                    "toVersion": "19.0.0"}]}]}
        self.state = {"schemaVersion": 1, "campaignId": "a" * 32, "planDigest": canonical_digest(self.plan),
                      "plan": self.plan, "phase": "READY", "stopReason": None, "attemptId": None,
                      "projectPath": str(self.project), "statePathDigest": canonical_digest(str(self.state_dir)),
                      "prepared": None, "checkpoints": []}
        self.campaign = self.state["campaignId"]
        self.digest = self.state["planDigest"]
        campaign._core()

    def args(self, operation, **fields):
        return Namespace(**{"campaign_operation": operation, "campaign_id": self.campaign, "plan_digest": self.digest,
                            "expect_checkpoint": "initial", **fields})

    def command(self, operation, **fields):
        return campaign._command(self.state_dir, self.args(operation, **fields), campaign._Budget(30))

    def test_held_owner_never_enters_the_mutable_declaration_plan(self):
        selected = self.plan["cohorts"][0]["changes"][0]
        selected["owner"] = "apps/held"
        with self.assertRaisesRegex(GoalContractError, "CAMPAIGN_HELD_OWNER_SELECTED"):
            campaign._plan(self.plan)

    def test_orphaned_operation_keeps_last_accepted_checkpoint(self):
        payload = {"attemptId": "1" * 32, "cohortId": "baseline", "parentCheckpointId": "initial",
                   "campaignId": self.campaign, "planDigest": self.digest, "sourceSnapshotKey": "a" * 32}
        checkpoint = {**payload, "checkpointId": canonical_digest(payload)}
        self.state.update(phase="PREPARING", attemptId="2" * 32, checkpoints=[checkpoint])
        campaign._save(self.state_dir, self.state)

        orphan = self.command("status")
        self.assertEqual((orphan["phase"], orphan["stopReason"]), ("PAUSED", "CAMPAIGN_OPERATION_INTERRUPTED"))
        self.assertEqual(orphan["activeCheckpoint"], checkpoint)
        with patch.object(campaign, "_source", return_value=self.project) as checked:
            with self.assertRaisesRegex(GoalContractError, "CAMPAIGN_CONTINUATION_IDENTITY_MISMATCH"):
                self.command("resume")
            checked.assert_not_called()
            resumed = self.command("resume", expect_checkpoint=checkpoint["checkpointId"])
        self.assertEqual(resumed["activeCheckpoint"], checkpoint)
        self.assertEqual(resumed["phase"], "READY")
        self.assertEqual(resumed["nextCohort"], "joint")
        self.assertIsNone(campaign._load(self.state_dir)["attemptId"])

    def test_copied_state_cannot_continue_the_same_campaign_at_a_foreign_path(self):
        campaign._save(self.state_dir, self.state)
        foreign = self.parent / "copy"
        foreign.mkdir()
        (foreign / "state.json").write_bytes((self.state_dir / "state.json").read_bytes())
        with self.assertRaisesRegex(GoalContractError, "CAMPAIGN_STATE_CHANGED"):
            campaign._command(foreign, self.args("status"), campaign._Budget(30))

    def test_status_on_unowned_path_leaves_no_writer_artifacts(self):
        from run_writer_lock import acquire

        before = set(self.parent.rglob("*"))
        with patch("run_writer_lock.acquire", wraps=acquire) as guard:
            with self.assertRaisesRegex(GoalContractError, "CAMPAIGN_NOT_FOUND"):
                campaign._command(self.project, self.args("status"), campaign._Budget(30))
            guard.assert_not_called()
        self.assertEqual(set(self.parent.rglob("*")), before)

    def test_foreign_resume_never_recovers_an_orphan_or_acquires_writer(self):
        from run_writer_lock import acquire

        self.state.update(phase="PREPARING", attemptId="2" * 32)
        path = self.state_dir / "state.json"
        for identity in ("campaign_id", "plan_digest", "expect_checkpoint"):
            with self.subTest(identity=identity):
                campaign._save(self.state_dir, self.state)
                original = path.read_bytes()
                before = set(self.parent.rglob("*"))
                with patch("run_writer_lock.acquire", wraps=acquire) as guard:
                    with self.assertRaisesRegex(GoalContractError, "CAMPAIGN_CONTINUATION_IDENTITY_MISMATCH"):
                        self.command("resume", **{identity: "wrong"})
                    self.assertEqual(path.read_bytes(), original)
                    guard.assert_not_called()
                self.assertEqual(set(self.parent.rglob("*")), before)

    def _begin_fixture(self):
        from source_snapshot import source_snapshot_fingerprint

        fixture = json.loads(Path(__file__).with_name("fixtures").joinpath("react_workspace.json").read_bytes())
        for name, text in fixture["source"].items():
            path = self.project / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(text.encode())
        lock = self.project / "package-lock.json"
        lock.write_bytes(json.dumps(fixture["baselineLock"]).encode())
        plan = {**self.plan, "sourceSnapshotKey": source_snapshot_fingerprint(self.project),
                "baselineLockSha256": sha256(lock.read_bytes()).hexdigest(), "heldOwners": ["packages/legacy"],
                "cohorts": [{"id": "joint", "changes": [{"owner": "packages/app", "section": "dependencies",
                                                             "name": "react", "fromSpec": "18.3.1",
                                                             "toVersion": "19.0.0"}]}]}
        request = self.parent / "plan.json"
        request.write_bytes(json.dumps(plan).encode())
        return Namespace(project=self.project, state=self.parent / "new-run", plan=request,
                         expected_plan_sha256=sha256(request.read_bytes()).hexdigest())

    @unittest.skipUnless(os.name == "nt", "native Windows directory notifications")
    def test_begin_leaves_no_transient_writes_in_original_checkout(self):
        from source_snapshot import _DirectoryWatcher, _drain_watcher

        args = self._begin_fixture()
        watcher = _DirectoryWatcher(self.parent)
        self.assertTrue(watcher.start())
        self.addCleanup(watcher.stop)
        with patch.object(campaign, "workspace_toolchain", return_value=self.plan["toolchain"]):
            result = campaign._begin(args, campaign._Budget(60))
        self.assertTrue(result["ok"])
        self.assertTrue(_drain_watcher(watcher, self.parent))
        self.assertFalse(watcher.errors)
        prefix = self.project.name + "/"
        self.assertEqual([name for _action, name in watcher.events if name.replace(chr(92), "/").startswith(prefix)], [])

    def test_begin_refuses_edited_source_without_reverting_the_operator_edit(self):
        from source_snapshot import persist_source_snapshot

        args = self._begin_fixture()
        live = self.project / "packages/app/main.cjs"
        operator_bytes = live.read_bytes() + b"\n// operator edit\n"

        def meanwhile(*args, **kwargs):
            snapshot = persist_source_snapshot(*args, **kwargs)
            live.write_bytes(operator_bytes)
            return snapshot

        with patch.object(campaign, "workspace_toolchain", return_value=self.plan["toolchain"]), \
                patch("source_snapshot.persist_source_snapshot", side_effect=meanwhile):
            with self.assertRaisesRegex(GoalContractError, "CAMPAIGN_BASELINE_SOURCE_CHANGED"):
                campaign._begin(args, campaign._Budget(60))
        self.assertEqual(live.read_bytes(), operator_bytes)
        self.assertFalse(args.state.exists())

    def test_substituted_delivery_receipt_cannot_replace_the_incumbent(self):
        from deploom_mcp.workspace_verification_attempt import workspace_verification_admission, workspace_verification_profile

        lock = b"candidate lock"
        baseline = {"attemptId": "1" * 32, "cohortId": "baseline", "parentCheckpointId": "initial",
                    "campaignId": self.campaign, "planDigest": self.digest, "sourceSnapshotKey": "a" * 32}
        incumbent = {**baseline, "checkpointId": canonical_digest(baseline)}
        pending = {"attemptId": "2" * 32, "cohortId": "joint", "checkpointId": incumbent["checkpointId"],
                   "campaignId": self.campaign, "planDigest": self.digest, "sourceSnapshotKey": "e" * 32,
                   "lockSha256": sha256(lock).hexdigest(), "resolverIdentitySha256": "f" * 64}
        stage = self.state_dir / "attempts" / pending["attemptId"]
        trial = stage / "project"
        trial.mkdir(parents=True)
        (trial / "package-lock.json").write_bytes(lock)
        cache = self.parent / "cache"
        cache.mkdir()
        resolver = {"identity": {"sourceManifestSha256": {".": "1" * 64}, "candidateManifestSha256": {".": "1" * 64}}}
        plan = {"resolverToolchain": self.plan["toolchain"], "approvedLockSha256": pending["lockSha256"],
                "resolverIdentitySha256": pending["resolverIdentitySha256"], "obligationPlanDigest": "2" * 64,
                "baselineLockSha256": self.plan["baselineLockSha256"], "registrySha256": "3" * 64}
        profile = workspace_verification_profile(plan, self.plan["checks"], True)
        admission = workspace_verification_admission(trial, pending["sourceSnapshotKey"], plan, profile)
        verification = {"status": "CURRENT_WORKSPACE_PROFILE_OBSERVED", "verificationAttemptId": "4" * 32,
                        "verificationAdmissionSha256": canonical_digest(admission),
                        "materializedDependencyObligations": {"materializedTreeObservationDigest": "5" * 64}}
        proof = {"schemaVersion": 1, "status": "TARGETED_WORKSPACE_SOURCE_DELIVERED", "finalPolicy": "NOT_ASSESSED",
                 "sourceSnapshotKey": pending["sourceSnapshotKey"], "baselineSourceSnapshotKey": baseline["sourceSnapshotKey"],
                 "deliveredSourceSnapshotKey": pending["sourceSnapshotKey"], "lockSha256": pending["lockSha256"],
                 "resolverIdentitySha256": pending["resolverIdentitySha256"], "profileSha256": canonical_digest(profile),
                 "verificationReceiptSha256": canonical_digest(verification), "attemptId": verification["verificationAttemptId"],
                 "admissionSha256": canonical_digest(admission), "toolchain": self.plan["toolchain"], "checkCount": 1,
                 "installation": "FRESH_COLD_FROZEN_INSTALL_OBSERVED", "sourceSnapshotDirectory": "verified-source",
                 "applyAuthorized": False, "fullAcceptance": False, "physicalTreeSha256": "5" * 64}

        cases = [
            ({}, {"physicalTreeSha256": "6" * 64}, "CAMPAIGN_DELIVERY_RECEIPT_CHANGED"),
            ({"baselineSourceSnapshotKey": "7" * 32}, {}, "CAMPAIGN_DELIVERY_BINDING_MISMATCH"),
            ({"sourceSnapshotKey": "7" * 32}, {}, "CAMPAIGN_DELIVERY_BINDING_MISMATCH"),
            ({"toolchain": {"nodeSha256": "7" * 64, "npmCliSha256": "8" * 64}}, {}, "CAMPAIGN_DELIVERY_BINDING_MISMATCH"),
            ({"profileSha256": "8" * 64}, {}, "CAMPAIGN_DELIVERY_BINDING_MISMATCH"),
        ]
        prepared = {**pending, "sha256": canonical_digest(pending)}
        self.state.update(checkpoints=[incumbent], phase="PREPARED", attemptId=pending["attemptId"], prepared=prepared)
        for result_drift, persisted_drift, reason in cases:
            with self.subTest(result_drift=result_drift, persisted_drift=persisted_drift):
                issued = {**proof, **result_drift}

                def deliver(path, *_args, **_kwargs):
                    path.mkdir(exist_ok=True)
                    (path / "receipt.json").write_bytes(json.dumps({**issued, **persisted_drift}).encode())
                    return issued

                campaign._save(self.state_dir, self.state)
                with (
                    patch.object(campaign, "_source", return_value=self.project),
                    patch.object(campaign, "_receipt_plan", return_value=(resolver, plan)),
                    patch.object(campaign, "run_workspace_attempt", return_value=verification),
                    patch.object(campaign, "deliver_workspace_source", side_effect=deliver),
                    patch("source_snapshot.source_snapshot_fingerprint", return_value=pending["sourceSnapshotKey"]),
                ):
                    result = self.command("advance", expect_checkpoint=incumbent["checkpointId"], cache=cache,
                                          approve=prepared["sha256"], audit_report=None, audit_sha256=None)
                self.assertFalse(result["ok"])
                self.assertEqual(result["stopReason"], reason)
                self.assertEqual(result["activeCheckpoint"], incumbent)
                self.assertEqual(campaign._load(self.state_dir)["checkpoints"], [incumbent])

    def test_preparation_approval_mismatch_never_reaches_the_verifier(self):
        pending = {"attemptId": "1" * 32, "cohortId": "baseline", "checkpointId": "initial",
                   "campaignId": self.campaign, "planDigest": self.digest}
        self.state.update(phase="PREPARED", attemptId=pending["attemptId"],
                          prepared={**pending, "sha256": canonical_digest(pending)})
        campaign._save(self.state_dir, self.state)
        with patch.object(campaign, "_source", return_value=self.project), \
                patch.object(campaign, "run_workspace_attempt") as verify:
            refused = self.command("advance", approve="f" * 64)
            verify.assert_not_called()
        self.assertFalse(refused["ok"])
        self.assertEqual(refused["error"]["code"], "CAMPAIGN_PREPARATION_APPROVAL_MISMATCH")
        self.assertEqual(refused["phase"], "PREPARED")
        self.assertIsNone(refused["activeCheckpoint"])


if __name__ == "__main__":
    unittest.main()
