from pathlib import Path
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

    def test_held_recipe_source_is_never_read_or_resolved(self):
        edge = {**self.bridge, "sourceRepairs": [{"path": "apps/held/check.cjs",
                                                 "beforeSha256": "4" * 64, "afterSha256": "5" * 64}]}
        result, calls = self.search({"old": [edge]}, lambda *_: self.fail("held owner reached resolver"))
        self.assertEqual((result["status"], calls), ("NO_PROVEN_PATH", []))
        self.assertEqual(result["edges"][0]["reason"], "CAMPAIGN_HELD_OWNER_SELECTED")


if __name__ == "__main__":
    unittest.main()
