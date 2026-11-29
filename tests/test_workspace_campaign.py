from __future__ import annotations

from argparse import Namespace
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
