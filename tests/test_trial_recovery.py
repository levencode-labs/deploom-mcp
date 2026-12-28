"""Tampered offline proof, reference and transitive lock controls."""
import base64
from copy import deepcopy
import hashlib
import json
import unittest

from deploom_mcp.trial_artifacts import artifact_gaps
import test_trial_verification as trial
from test_workspace_trial import package, REGISTRY


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        self.approval = trial.ApprovalTests()
        self.addCleanup(self.approval.doCleanups)
        self.approval.setUp()
        self.fx = self.approval.fx
        self.options = self.approval.options
        self.base = self.fx.base["packages"]
        self.rows = self.fx.rows

    def blocked(self):
        result = self.approval.review()
        self.assertNotIn("reviewDigest", result)
        self.approval.run_copy.assert_not_called()
        return result["reason"]

    def snapshot(self):
        data = b"mock archive"
        digest = hashlib.sha512(data).digest()
        key = digest.hex()
        self.blob = self.fx.cache / "_cacache" / "content-v2" / "sha512" / key[:2] / key[2:4] / key[4:]
        self.blob.parent.mkdir(parents=True)
        self.blob.write_bytes(data)
        row = self.base["node_modules/lint"]
        self.url = row.pop("resolved")
        row.pop("integrity")
        self.options.artifact_snapshot = self.fx.cache.parent / "host.json"
        self.proof = {"schemaVersion": 1, "registry": REGISTRY + "/",
                      "lockSha256": hashlib.sha256(json.dumps(self.fx.base).encode()).hexdigest(),
                      "artifacts": {self.url: "sha512-" + base64.b64encode(digest).decode()}}
        self.pin()

    def pin(self):
        raw = json.dumps(self.proof).encode()
        self.options.artifact_snapshot.write_bytes(raw)
        self.options.artifact_sha256 = hashlib.sha256(raw).hexdigest()

    def test_artifact_is_rechecked_before_install_and_original_is_unchanged(self):
        self.snapshot()
        result = self.approval.approve()
        self.assertEqual(result["review"]["artifactEvidence"]["verifiedArchives"], 1)
        self.assertEqual(artifact_gaps(self.fx.project, 0)["gapCount"], 1)
        self.blob.write_bytes(b"tamper")
        self.assertEqual(self.blocked(), "TRIAL_ARTIFACT_BYTES_MISMATCH")
        self.blob.unlink()
        self.assertEqual(self.blocked(), "TRIAL_ARTIFACT_BYTES_UNAVAILABLE")

    def test_recovered_url_must_keep_its_integrity_when_npm_moves_it(self):
        self.snapshot()
        self.rows["node_modules/plugin"]["dependencies"] = {"lint": "1.0.0"}
        self.rows["node_modules/plugin/node_modules/lint"] = package("lint", "1.0.0")
        self.assertEqual(self.blocked(), "TRIAL_ARTIFACT_INTEGRITY_CHANGED")

    def test_wrong_trust_anchor_registry_scope_and_lock(self):
        self.snapshot()
        self.options.artifact_sha256 = "0" * 64
        self.assertEqual(self.blocked(), "TRIAL_ARTIFACT_SNAPSHOT_CHANGED")
        for key in ("registry", "lockSha256"):
            previous = self.proof[key]
            self.proof[key] = "different"
            self.pin()
            self.assertEqual(self.blocked(), "TRIAL_ARTIFACT_SNAPSHOT_MISMATCH")
            self.proof[key] = previous
        self.proof["artifacts"]["extra"] = "unused"
        self.pin()
        self.assertEqual(self.blocked(), "TRIAL_ARTIFACT_EVIDENCE_CONFLICT")
        self.options.artifact_snapshot = self.fx.project / "host.json"
        self.pin()
        self.assertEqual(self.blocked(), "TRIAL_EXTERNAL_ARTIFACT_EVIDENCE_REQUIRED")

    def test_paged_inventory_is_separate_from_recovery(self):
        path = self.fx.project / "package-lock.json"
        rows = {"": {}, "packages/lib": {"version": "1.0.0"}}
        for i in range(65):
            rows["packages/lib/node_modules/dep" + str(i)] = {"version": "1.0.0"}
        path.write_text(json.dumps({"lockfileVersion": 3, "packages": rows}))
        first = artifact_gaps(self.fx.project, 0)
        second = artifact_gaps(self.fx.project, first["nextOffset"])
        self.assertEqual((len(first["gaps"]), len(second["gaps"]), second["nextOffset"]), (64, 1, None))
        self.assertEqual(artifact_gaps(self.fx.project, -1)["status"], "UNPROVEN")

    def test_explicit_peer_reference_needs_review_and_same_parent(self):
        for rows in self.base, self.rows:
            rows["node_modules/other"]["peerDependencies"] = {"lint": ">=1"}
        self.fx.options["overrides"] = {"other": {"lint": "$lint"}}
        self.assertEqual(self.blocked(), "NATIVE_INTENT_OVERRIDES_UNSUPPORTED")
        self.options.review_overrides = True
        result = self.approval.review()
        self.assertEqual(result["review"]["overrideReview"]["to"], "2.0.0")
        self.rows["node_modules/other"]["dev"] = True
        self.assertEqual(self.blocked(), "TRIAL_OVERRIDE_UNPROVEN")

    def related(self):
        self.options.review_related_lock = True
        for rows in self.base, self.rows:
            rows["node_modules/other"]["dependencies"] = {"child": "^1"}
        self.nested = "node_modules/other/node_modules/child"
        self.base[self.nested] = package("child", "1.0.0")
        self.rows["node_modules/plugin"]["dependencies"] = {"child": "^1"}
        self.rows["node_modules/child"] = deepcopy(self.base[self.nested])

    def test_dedup_needs_identical_artifact_and_all_held_owners(self):
        self.related()
        result = self.approval.review()
        self.assertEqual(result["review"]["relatedLock"]["deduplicated"], {self.nested: "node_modules/child"})
        from deploom_mcp.trial_verification import _related_slots

        previous = _related_slots(result["review"], "baseline")
        current = _related_slots(result["review"], "candidate")
        self.assertEqual(previous - current, {self.nested})
        self.assertEqual(current - previous, {"node_modules/child"})
        self.assertTrue(previous <= self.base.keys() and current <= self.rows.keys())
        self.rows["node_modules/child"]["dev"] = True
        self.blocked()
        self.rows["node_modules/child"].pop("dev")
        self.rows["node_modules/other"]["dev"] = True
        self.blocked()

    def test_same_version_change_identifies_the_exact_flag(self):
        self.related()
        for rows in self.base, self.rows:
            rows["node_modules/plugin"]["dependencies"]["flagged"] = "^1"
            rows["node_modules/flagged"] = package("flagged", "1.0.0")
        self.rows["node_modules/flagged"]["peer"] = True
        result = self.approval.review()
        row, = [v for v in result["review"]["relatedLock"]["changes"] if v["slot"] == "node_modules/flagged"]
        self.assertEqual(row["peerFlag"], {"from": None, "to": True})

    def test_unrelated_node_cannot_piggyback_on_review(self):
        self.related()
        self.rows["node_modules/foreign"] = package("foreign", "1.0.0")
        self.assertEqual(self.blocked(), "TRIAL_RELATED_LOCK_UNPROVEN")

    def test_transitive_increase_requires_both_ranges_and_same_major(self):
        self.related()
        slot = "node_modules/child"
        self.base[slot] = self.base.pop(self.nested)
        self.rows[slot] = package("child", "1.1.0")
        self.assertEqual(self.approval.review()["review"]["relatedLock"]["bindings"][0]["to"], "1.1.0")
        self.rows[slot] = package("child", "2.0.0")
        for rows in self.base, self.rows:
            rows["node_modules/other"]["dependencies"]["child"] = "*"
        self.rows["node_modules/plugin"]["dependencies"]["child"] = "*"
        self.blocked()
