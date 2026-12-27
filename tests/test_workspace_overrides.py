import unittest

from deploom_mcp.workspace_overrides import classify_overrides


class WorkspaceOverridesTests(unittest.TestCase):
    def test_absence_and_empty_object_have_no_evidence(self):
        self.assertIsNone(classify_overrides({}, {"edited"}))
        self.assertIsNone(classify_overrides({"overrides": {}}, {"edited"}))
        self.assertEqual(classify_overrides({"overrides": None}, {"edited"}), {
            "status": "BLOCKED", "reason": "OVERRIDES_INVALID", "ruleCount": 0,
        })

    def test_disjoint_nested_scoped_rules_and_unchanged_root_reference(self):
        manifest = {
            "devDependencies": {"@example/tool": "^2.1.0-beta.1"},
            "overrides": {
                "@example/parent": {
                    ".": "^1.0.0 || ~2.0.0",
                    "child": {"grandchild": "$@example/tool"},
                },
                "other": "1.0.0 - 2.0.0",
            },
        }
        self.assertEqual(classify_overrides(manifest, {"edited"}), {
            "status": "HELD", "reason": "OVERRIDES_DISJOINT", "ruleCount": 5,
        })

    def test_targets_are_blocked_as_selectors_and_references(self):
        for overrides, reason, count in (
            ({"edited": {"child": "1"}}, "OVERRIDE_EDITS_TARGET", 2),
            ({"parent": {"edited": "1"}, "another": "2"}, "OVERRIDE_EDITS_TARGET", 3),
            ({"parent": {"child": {".": "$edited"}}}, "OVERRIDE_REFERENCES_TARGET", 3),
        ):
            with self.subTest(reason=reason, overrides=overrides):
                self.assertEqual(classify_overrides({"overrides": overrides}, {"edited"}), {
                    "status": "BLOCKED", "reason": reason, "package": "edited", "ruleCount": count,
                })

    def test_rejects_malformed_or_non_registry_overrides_without_echoing_input(self):
        for overrides in (
            {".": "1"}, {"parent": {".": {"child": "1"}}}, {"package@^1.2.3": "1"},
            {"@example/tool@~2": "1"}, {"../package": "1"}, {"parent": {}},
            {"parent": []}, {"parent": 1}, {"parent": "file:../folder"},
            {"parent": "node-package@1.2.3"}, {"parent": "npm:edited@^1.0.0"},
            {"parent": "latest"}, {"parent": "1.0.0-rc.1"}, {"parent": "1.0.0 - nope"},
            {"parent": "||"},
        ):
            with self.subTest(overrides=overrides):
                evidence = classify_overrides({"overrides": overrides}, {"edited"})
                self.assertEqual(evidence["status"], "BLOCKED")
                self.assertEqual(set(evidence), {"status", "reason", "ruleCount"})

    def test_rejects_missing_ambiguous_or_non_registry_references(self):
        for declarations in (
            {}, {"dependencies": {"base": "1"}, "devDependencies": {"base": "1"}},
            {"dependencies": {"base": "npm:edited@1"}}, {"dependencies": {"base": "file:../base"}},
            {"dependencies": {"base": "latest"}},
        ):
            with self.subTest(declarations=declarations):
                manifest = {"overrides": {"parent": "$base"}, **declarations}
                self.assertEqual(classify_overrides(manifest, {"edited"}), {
                    "status": "BLOCKED", "reason": "OVERRIDE_REFERENCE_UNSUPPORTED", "ruleCount": 1,
                })

    def test_excessive_depth_or_rule_count_cannot_produce_held(self):
        deep = {"child": "1"}
        for _ in range(20):
            deep = {"parent": deep}
        for overrides in (deep, {f"sample-{i}": "1" for i in range(257)}):
            with self.subTest(root_count=len(overrides)):
                evidence = classify_overrides({"overrides": overrides}, {"edited"})
                self.assertEqual(evidence["status"], "BLOCKED")
                self.assertEqual(evidence["reason"], "OVERRIDES_LIMIT_EXCEEDED")
