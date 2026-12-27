import json
import unittest
from unittest.mock import patch

import sys
from deploom_mcp.distribution import resolve_core_dir
from deploom_mcp.trial_paths import compare_paths


ROOT = ""
A = "node_modules/a"
B = "node_modules/b"
V = "node_modules/v"
ALIAS = "node_modules/renamed"
NESTED = A + "/node_modules/v"
ADV = {"1.0.0": True, "1.1.0": True, "2.0.0": False}


def row(version="1.0.0", **fields):
    return {"version": version, **fields}


class ComparePaths(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(sys, "path", [str(resolve_core_dir()), *sys.path]))

    def compare(self, before, after, affected=ADV):
        observed = compare_paths(before, after, "v", affected)
        self.assertEqual(observed, json.loads(json.dumps(observed)))
        return observed

    def test_removed_affected_branch_and_preserved_clean_instance(self):
        before = {
            ROOT: row(dependencies={"a": "*", "b": "*"}),
            A: row(dependencies={"v": "*"}),
            B: row(dependencies={"v": "*"}),
            NESTED: row(),
            V: row("2.0.0"),
        }
        after = {**before, NESTED: row("2.0.0")}
        observed = self.compare(before, after)
        self.assertEqual("REMOVED", observed["status"])
        self.assertEqual(1, observed["before"]["affectedCount"])
        self.assertEqual(0, observed["after"]["affectedCount"])
        copies = {item["slot"]: item for item in observed["before"]["instances"]}
        self.assertTrue(copies[NESTED]["affected"])
        self.assertFalse(copies[V]["affected"])
        self.assertEqual([B], [item["slot"] for item in copies[V]["dependents"]])
        self.assertEqual([B], [item["slot"] for item in copies[V]["rootOwners"]])
        self.assertEqual([[A, NESTED]], self.slots(observed, "removed"))
        self.assertEqual([], self.slots(observed, "remaining"))

    def test_hoist_with_two_parents_and_updated_affected_version(self):
        parent = row(dependencies={"v": "*"})
        baseline = {ROOT: row(dependencies={"a": "*", "b": "*"}), A: parent, B: parent, V: row(), NESTED: row()}
        candidate = {ROOT: baseline[ROOT], A: parent, B: parent, V: row("1.1.0")}
        observed = self.compare(baseline, candidate)
        self.assertEqual("REMAINING", observed["status"])
        self.assertEqual([[A, NESTED]], self.slots(observed, "removed"))
        self.assertEqual([[B, V]], self.slots(observed, "remaining"))
        self.assertEqual([[A, V]], self.slots(observed, "new"))
        kept = observed["paths"]["remaining"][0]
        self.assertEqual(("1.0.0", "1.1.0"), (kept["beforeVersion"], kept["afterVersion"]))
        copies = observed["after"]["instances"]
        self.assertEqual(1, len(copies))
        self.assertEqual([A, B], [item["slot"] for item in copies[0]["dependents"]])
        self.assertEqual([A, B], [item["slot"] for item in copies[0]["rootOwners"]])

    def test_real_name_alias_with_root_and_transitive_owners(self):
        tree = {
            ROOT: row(dependencies={"a": "*", "renamed": "npm:v@1.0.0", "v": "npm:other@1.0.0"}),
            A: row(dependencies={"renamed": "npm:v@1.0.0"}),
            ALIAS: row(name="v"),
            V: row(name="other"),
        }
        observed = self.compare(tree, tree)
        self.assertEqual("REMAINING", observed["status"])
        self.assertEqual([[A, ALIAS], [ALIAS]], self.slots(observed, "remaining"))
        only, = observed["after"]["instances"]
        self.assertEqual(ALIAS, only["slot"])
        self.assertEqual([ROOT, A], [edge["slot"] for edge in only["dependents"]])
        self.assertEqual(["renamed", "renamed"], [edge["dependency"] for edge in only["dependents"]])
        self.assertEqual([A, ALIAS], [edge["slot"] for edge in only["rootOwners"]])

    def test_undeclared_or_wrong_alias_does_not_clear_a_finding(self):
        tree = {ROOT: row(dependencies={"v": "*"}), V: row()}
        for spec in ("*", "npm:something@1"):
            after = {ROOT: row(dependencies={"v": spec}), V: row(name="other")}
            report = self.compare(tree, after)
            self.assertEqual(report["status"], "UNPROVEN")
            self.assertEqual(report["reason"], "PROVIDER_IDENTITY_MISMATCH")

    def test_cycles_and_distinct_routes_from_the_same_root_owner(self):
        tree = {
            ROOT: row(dependencies={"a": "*"}),
            A: row(dependencies={"b": "*", "v": "*"}),
            B: row(dependencies={"a": "*", "v": "*"}),
            V: row(),
        }
        observed = self.compare(tree, tree)
        self.assertEqual([[A, B, V], [A, V]], self.slots(observed, "remaining"))
        only, = observed["after"]["instances"]
        self.assertEqual([A], [edge["slot"] for edge in only["rootOwners"]])
        self.assertEqual([A, B], [edge["slot"] for edge in only["dependents"]])

    def test_platform_optional_and_optional_peers_are_absent_from_routes(self):
        owner = row(
            optionalDependencies={"v": "*"},
            dependencies={"v": "*"},
            peerDependencies={"other": "*"},
            peerDependenciesMeta={"other": {"optional": True}},
            devDependencies={"not-installed": "*"},
        )
        before = {ROOT: row(devDependencies={"a": "*"}), A: owner, V: row()}
        after = {ROOT: before[ROOT], A: owner}
        observed = self.compare(before, after)
        self.assertEqual("REMOVED", observed["status"])
        only, = observed["paths"]["removed"]
        self.assertEqual(["devDependencies", "optionalDependencies"], [edge["section"] for edge in only["steps"]])

    def test_peer_resolves_from_the_parent_context(self):
        tree = {
            ROOT: row(dependencies={"a": "*"}),
            A: row(peerDependencies={"v": "*"}),
            NESTED: row("2.0.0"),
            V: row(),
        }
        observed = self.compare(tree, tree)
        self.assertEqual([[A, V]], self.slots(observed, "remaining"))
        copies = {instance["slot"]: instance for instance in observed["after"]["instances"]}
        self.assertEqual([], copies[NESTED]["rootOwners"])
        self.assertEqual("peerDependencies", copies[V]["dependents"][0]["section"])

    def test_missing_coverage_is_unproven(self):
        before = {ROOT: row(dependencies={"v": "*"}), V: row()}
        after = {**before, V: row("2.0.0")}
        for affected in ({}, {"1.0.0": True, "2.0.0": 0}):
            with self.subTest(affected=affected):
                observed = self.compare(before, after, affected)
                self.assertEqual("UNPROVEN", observed["status"])
                self.assertEqual("AFFECTED_VERSION_UNPROVEN", observed["reason"])
                self.assertIsNone(observed["after"]["instances"][0]["affected"])
                self.assertNotIn("paths", observed)
        observed = self.compare(before, {ROOT: before[ROOT]})
        self.assertEqual("UNPROVEN", observed["status"])
        self.assertEqual("after", observed["phase"])
        self.assertEqual("REQUIRED_PROVIDER_UNPROVEN", observed["reason"])
        self.assertEqual(
            {"consumerSlot": ROOT, "section": "dependencies", "dependency": "v"},
            observed["unresolvedEdge"],
        )

    def test_a_physical_affected_slot_can_exist_without_a_root_path(self):
        empty = {ROOT: row()}
        orphan = {**empty, V: row()}
        observed = self.compare(empty, orphan)
        self.assertEqual("REMAINING", observed["status"])
        self.assertEqual(1, observed["after"]["affectedCount"])
        self.assertEqual([], self.slots(observed, "new"))
        self.assertEqual([], observed["after"]["instances"][0]["rootOwners"])

    def test_self_link_and_no_advisory_hit(self):
        tree = {ROOT: row("2.0.0", name="v", dependencies={"renamed": "file:."}),
                ALIAS: {"link": True, "resolved": ""}}
        observed = self.compare(tree, tree)
        self.assertEqual("NOT_OBSERVED", observed["status"])
        only, = observed["after"]["instances"]
        self.assertEqual(ROOT, only["linkedTo"])
        self.assertEqual([ALIAS], [owner["slot"] for owner in only["rootOwners"]])
        self.assertEqual({"removed": [], "remaining": [], "new": []}, observed["paths"])

    def test_limits_fail_closed(self):
        tree = {ROOT: row(dependencies={"a": "*"}), A: row(dependencies={"v": "*"}), V: row()}
        for limit, reason in (
            ("_MAX_SLOTS", "SLOT_LIMIT"),
            ("_MAX_DECLARATIONS", "DECLARATION_LIMIT"),
            ("_MAX_WALK", "PATH_WALK_LIMIT"),
            ("_MAX_PATH_HOPS", "PATH_HOP_LIMIT"),
            ("_MAX_REPORT_BYTES", "REPORT_SIZE_LIMIT"),
        ):
            with self.subTest(limit=limit), patch("deploom_mcp.trial_paths." + limit, 1):
                observed = self.compare(tree, tree)
                self.assertEqual("UNPROVEN", observed["status"])
                self.assertEqual(reason, observed["reason"])
                self.assertNotIn("paths", observed)

    @staticmethod
    def slots(observed, group):
        return [[edge["slot"] for edge in path["steps"]] for path in observed["paths"][group]]
