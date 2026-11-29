from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from deploom_mcp import workspace_path as path
from deploom_mcp.goal_contract import GoalContractError


class WorkspacePathTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(".")
        self.start = path.Candidate("old", self.root, "a" * 64, "b" * 64)
        self.selector = {"owner": "apps/tools", "section": "dependencies", "name": "is-number"}
        self.campaign = {"heldOwners": ["apps/held"]}
        self.limits = {"maxStates": 5, "maxTransitions": 8, "maxNativeInvocations": 16, "maxSeconds": 30}
        self.bridge = self.edge("bridge", "old", "middle", "5.0.0", "6.0.0")
        self.finish = self.edge("finish", "middle", "goal", "6.0.0", "7.0.0")

    def edge(self, identifier, start, end, old, new, cost=1):
        return {"id": identifier, "from": start, "to": end, "cost": cost,
                "cohort": {"id": identifier, "changes": [{**self.selector, "fromSpec": old, "toVersion": new}]}}

    def search(self, graph, answers, **bounds):
        calls = []

        def probe(current, edge, *_):
            calls.append((edge["id"], current.lock))
            return answers(edge, current)

        with patch.object(path, "_probe", side_effect=probe):
            outcome = path._search(self.start, self.root, self.campaign, graph, [".", "apps/tools", "apps/held"],
                                   "goal", {**self.limits, **bounds}, self.root, self.root, path._Budget(30))
        return outcome, calls

    def test_bridge_uses_previous_resolved_lock_and_repeats_the_exact_owner_declaration(self):
        direct = self.edge("direct", "old", "goal", "5.0.0", "7.0.0")

        def answer(edge, current):
            if edge == direct:
                return "BLOCKED", "LOCK_PEER_MISMATCH", None, {}
            lock = "c" * 64 if edge == self.bridge else "d" * 64
            return "LOCK_ADMISSIBLE", "LOCK_IMPACT_CLOSURE_MATCH", path.Candidate(edge["to"], self.root, lock, current.manifests), {}

        outcome, calls = self.search({"old": [direct, self.bridge], "middle": [self.finish]}, answer)
        self.assertEqual(outcome["status"], "PATH_PROVEN")
        self.assertEqual(outcome["cost"], 2)
        self.assertIn(("finish", "c" * 64), calls)
        self.assertEqual([cohort["changes"][0] for cohort in outcome["campaignPlan"]["cohorts"]],
                         [self.bridge["cohort"]["changes"][0], self.finish["cohort"]["changes"][0]])
        self.assertEqual(next(edge for edge in outcome["edges"] if edge["id"] == "direct")["status"], "BLOCKED")

    def test_unknown_is_not_a_path_or_exhausted_conclusive_graph(self):
        for spelling, expected in (("UNKNOWN", "UNKNOWN"), ("BLOCKED", "NO_PROVEN_PATH")):
            with self.subTest(spelling=spelling):
                result, calls = self.search({"old": [self.bridge]}, lambda *_: (spelling, "TEST_OUTCOME", None, {}))
                self.assertEqual(result["status"], expected)
                self.assertEqual(len(calls), 1)
                self.assertNotIn("campaignPlan", result)

    def test_native_budget_is_enforced_before_a_probe(self):
        result, calls = self.search({"old": [self.bridge]}, lambda *_: self.fail("unexpected native probe"),
                                    maxNativeInvocations=1)
        self.assertEqual((result["status"], result["reason"], calls), ("BUDGET_EXHAUSTED", "MAX_NATIVE_INVOCATIONS", []))

    def test_transition_and_state_budgets_prevent_unqualified_continuation(self):
        def pass_edge(edge, current):
            return "LOCK_ADMISSIBLE", "LOCK_IMPACT_CLOSURE_MATCH", path.Candidate(
                edge["to"], self.root, "c" * 64, current.manifests), {}

        for limits, reason in (({"maxTransitions": 1}, "MAX_TRANSITIONS"), ({"maxStates": 1}, "MAX_STATES")):
            with self.subTest(limits=limits):
                result, calls = self.search({"old": [self.bridge], "middle": [self.finish]}, pass_edge, **limits)
                self.assertEqual((result["status"], result["reason"]), ("BUDGET_EXHAUSTED", reason))
                self.assertEqual(len(calls), 1)
                self.assertNotIn("campaignPlan", result)

    def test_state_budget_keeps_distinct_native_locks_for_the_same_vector(self):
        branch = self.edge("other", "old", "middle", "5.0.0", "6.0.0", cost=2)

        def answer(edge, current):
            if edge == self.finish and current.lock == "c" * 64:
                return "BLOCKED", "HELD_LOCK_PROVIDER_CHANGED", None, {}
            lock = "c" * 64 if edge == self.bridge else "d" * 64
            return "LOCK_ADMISSIBLE", "LOCK_IMPACT_CLOSURE_MATCH", path.Candidate(edge["to"], self.root, lock, current.manifests), {}

        result, calls = self.search({"old": [self.bridge, branch], "middle": [self.finish]}, answer)
        self.assertEqual(result["status"], "PATH_PROVEN")
        self.assertEqual([entry["id"] for entry in result["path"]], ["other", "finish"])
        self.assertEqual([lock for edge, lock in calls if edge == "finish"], ["c" * 64, "d" * 64])

    def test_negative_resolver_evidence_must_bind_the_live_parent_and_receipt(self):
        path._core()
        from workspace_npm_preflight import WORKSPACE_NPM_POLICY

        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            base, scratch, cache = (root / name for name in ("base", "scratch", "cache"))
            native = scratch / "resolver"
            base.mkdir()
            native.mkdir(parents=True)
            cache.mkdir()
            manifest, lock = b"{}", b"prior locked workspace"
            hash_bytes = lambda raw: sha256(raw).hexdigest()
            (base / "package-lock.json").write_bytes(lock)
            (native / "package-lock.json").write_bytes(lock)
            (native / "package.json").write_bytes(manifest)
            (native / "apps/tools").mkdir(parents=True)
            (native / "apps/tools/package.json").write_bytes(manifest)
            manifests = {".": hash_bytes(manifest), "apps/tools": hash_bytes(manifest)}
            current = path.Candidate("old", base, hash_bytes(lock), path.canonical_digest(manifests))
            tools = {"nodeSha256": "2" * 64, "npmCliSha256": "3" * 64}
            campaign = {**self.campaign, "toolchain": tools, "registry": "https://registry.npmjs.org"}
            key = list(path._selector(self.selector))
            identity = {"nodeBinarySha256": tools["nodeSha256"], "npmEntrypointSha256": tools["npmCliSha256"],
                        "baselineLockSha256": current.lock, "sourceManifestSha256": manifests,
                        "candidateManifestSha256": manifests, "registrySha256": hash_bytes(campaign["registry"].encode()),
                        "npmPolicy": ["install", "--package-lock-only", *WORKSPACE_NPM_POLICY],
                        "reauthor": None, "mutable": [key], "assignment": [[*key, "6.0.0"]]}

            controls = [
                ({}, lock, None, "NO_PROVEN_PATH", "ERESOLVE"),
                ({}, lock, {}, "UNKNOWN", "WORKSPACE_PATH_RESOLVER_RECEIPT_UNBOUND"),
                ({}, b"different prior lock", None, "UNKNOWN", "WORKSPACE_PATH_RESOLVER_IDENTITY_DRIFT"),
                ({"sourceManifestSha256": {".": "4" * 64}}, lock, None, "UNKNOWN", "WORKSPACE_PATH_RESOLVER_IDENTITY_DRIFT"),
            ]
            for drift, source_lock, disk, expected, reason in controls:
                with self.subTest(drift=drift, source_lock=source_lock, disk=disk):
                    (base / "package-lock.json").write_bytes(source_lock)
                    observed = {**identity, **drift}
                    receipt = {"status": "RESOLUTION_FAILED", "code": "ERESOLVE", "authority": "LOCKFILE_ONLY",
                               "baselineLockSha256": current.lock, "candidateLockSha256": hash_bytes(lock),
                               "resolverIdentitySha256": hash_bytes(json.dumps(observed, sort_keys=True).encode())}
                    raw = json.dumps({"identity": observed, "receipt": receipt if disk is None else disk}).encode()
                    (native / "receipt.json").write_bytes(raw)
                    with patch.object(path, "_resolve_cohort", return_value={**receipt, "workspace": str(native)}):
                        result = path._search(current, base, campaign, {"old": [self.bridge]}, {".": "x"},
                                              "goal", self.limits, scratch, cache, path._Budget(30))
                    self.assertEqual(result["status"], expected)
                    edge = result["edges"][0]
                    self.assertEqual(edge["reason"], reason)
                    if expected == "NO_PROVEN_PATH":
                        self.assertEqual(edge["resolverIdentitySha256"], receipt["resolverIdentitySha256"])
                        self.assertEqual(edge["resolverReceiptSha256"], hash_bytes(raw))
                        self.assertEqual(edge["resolverToolchain"], tools)
                    else:
                        self.assertNotIn("resolverReceiptSha256", edge)

    def test_early_native_failure_without_a_receipt_is_unknown(self):
        path._core()
        with patch.object(path, "_resolve_cohort", return_value={"status": "RESOLUTION_FAILED",
                                                                 "code": "HELD_LOCK_PROVIDER_CHANGED"}):
            self.assertEqual(path._probe(self.start, self.bridge, self.campaign,
                                         self.root, self.root, path._Budget(30), ()),
                             ("UNKNOWN", "WORKSPACE_PATH_RESOLVER_RECEIPT_UNBOUND", None, {}))

    def test_held_recipe_source_is_never_read_or_resolved(self):
        edge = {**self.bridge, "sourceRepairs": [{"path": "apps/held/check.cjs",
                                                 "beforeSha256": "4" * 64, "afterSha256": "5" * 64}]}
        result, calls = self.search({"old": [edge]}, lambda *_: self.fail("held owner reached resolver"))
        self.assertEqual((result["status"], calls), ("NO_PROVEN_PATH", []))
        self.assertEqual(result["edges"][0]["reason"], "CAMPAIGN_HELD_OWNER_SELECTED")


if __name__ == "__main__":
    unittest.main()
