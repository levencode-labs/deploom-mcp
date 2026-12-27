"""Paired lock-only controls: replacement, retention and collateral changes."""
import base64
from copy import deepcopy
import json
import os
from pathlib import Path
from subprocess import CompletedProcess
import sys
import tempfile
import unittest
from unittest.mock import patch

from deploom_mcp.distribution import resolve_core_dir
from deploom_mcp.goal_contract import GoalContractError, canonical_digest
from deploom_mcp.workspace_trial import trial_lock

REGISTRY = "https://registry.npmjs.org"


def package(name, version, **metadata):
    return {"version": version, "resolved": f"{REGISTRY}/{name}/-/{name}-{version}.tgz",
            "integrity": "sha512-" + base64.b64encode(bytes(64)).decode(), **metadata}


class TrialTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = Path(tmp.name).resolve()
        self.project = home / "input"
        self.project.mkdir()
        self.cache = home / "cache"
        self.cache.mkdir()
        self.request = home / "request.json"
        self.candidate = home / "candidate.json"
        self.enterContext(patch.dict(os.environ, {"DEPLOOM_WORKSPACE_NPM_REGISTRY": REGISTRY}))
        self.enterContext(patch.object(sys, "path", [str(resolve_core_dir()), *sys.path]))
        self.enterContext(patch("workspace_npm_preflight._workspace_npm_command", return_value=["node", "npm-cli.js"]))
        self.npm = self.enterContext(patch("workspace_npm_preflight.npm_package_version", return_value="11.16.0"))
        self.req = {"schemaVersion": 3, "responseMode": "EDITS", "editsStrategy": "NATIVE_INTENT",
                    "goalKind": "TARGETED_UPGRADE", "registry": REGISTRY, "scope": [
                        {"selector": {"owner": ".", "section": "dependencies", "name": name},
                         "approvedLines": [2], "exactTarget": "2.0.0"} for name in ("lint", "plugin")]}
        self.child = "node_modules/plugin/node_modules/utils"
        self.root = {"name": "sample", "version": "1.0.0",
                     "dependencies": {"lint": "1.0.0", "plugin": "1.0.0", "other": "1.0.0"}}
        self.options = {}
        self.base = {"lockfileVersion": 3, "packages": {
            "": self.root, "node_modules/lint": package("lint", "1.0.0"),
            "node_modules/other": package("other", "1.0.0"),
            "node_modules/plugin": package("plugin", "1.0.0", dependencies={"utils": "^1"}),
            self.child: package("utils", "1.0.0", peerDependencies={"lint": "^1"})}}
        self.next = deepcopy(self.base)
        self.rows = self.next["packages"]
        for name in ("lint", "plugin"):
            self.rows[""]["dependencies"][name] = "2.0.0"
            self.rows["node_modules/" + name] = package(name, "2.0.0")
        del self.rows[self.child]

    def review(self, offline=False, **options):
        for path, data in ((self.request, self.req), (self.candidate, self.next),
                           (self.project / "package.json", {**self.root, **self.options}),
                           (self.project / "package-lock.json", self.base)):
            path.write_text(json.dumps(data))
        inputs = {p: p.read_bytes() for p in self.project.iterdir()}
        args = {"cache": self.cache} if offline else {"candidate": self.candidate}
        result = trial_lock(self.project, self.request, **{**args, **options})
        self.assertEqual(inputs, {p: p.read_bytes() for p in self.project.iterdir()})
        self.assertFalse(result["executionReady"] or result["applyAuthorized"])
        self.assertNotIn("patch", result)
        self.assertNotIn("peerConsentRequest", result)
        return result

    def test_removed_slot_is_an_observation_and_never_permission(self):
        with patch("deploom_mcp.workspace_trial._resolve") as resolve:
            result = self.review()
            resolve.assert_not_called()
        self.assertEqual(result["status"], "REVIEW_ONLY", result)
        self.assertEqual(result["peerChanges"]["absentUnderUpdatedRoot"][0]["slot"], self.child)
        self.assertEqual(result["peerChanges"]["candidateIssueCount"], 0)

    def test_retained_or_hoisted_incompatible_peer_still_blocks(self):
        for path in (self.child, "node_modules/utils"):
            self.rows["node_modules/plugin"]["dependencies"] = {"utils": "^1"}
            self.rows[path] = self.base["packages"][self.child]
            result = self.review()
            self.assertEqual(result["status"], "HOLD", result)
            self.assertEqual(result["peerCheck"]["code"], "LOCK_PEER_MISMATCH")
            self.assertEqual(result["peerChanges"]["candidateIssues"][0]["slot"], path)
            del self.rows[path]

    def test_missing_and_mismatched_required_dependency_are_unproven(self):
        plugin = self.rows["node_modules/plugin"]
        plugin["dependencies"] = {"utils": "^2"}
        result = self.review()
        self.assertEqual(result["status"], "UNPROVEN")
        self.assertEqual(result["reason"], "TRIAL_REQUIRED_PROVIDER_MISSING")
        self.rows[self.child] = package("utils", "1.0.1")
        self.assertEqual(self.review()["reason"], "TRIAL_REQUIRED_PROVIDER_MISMATCH")
        del self.rows[self.child]
        plugin["optionalDependencies"] = {"utils": "^2"}
        self.assertEqual(self.review()["status"], "REVIEW_ONLY")

    def test_unrelated_parent_rule_does_not_override_other_consumers(self):
        self.rows["node_modules/plugin"]["dependencies"] = {"utils": "^2"}
        self.rows[self.child] = package("utils", "1.0.1")
        self.options["overrides"] = {"other": {"utils": "^1"}}
        self.assertEqual(self.review()["reason"], "TRIAL_REQUIRED_PROVIDER_MISMATCH")
        self.options["overrides"] = {"utils": "^1"}
        self.assertEqual(self.review()["status"], "REVIEW_ONLY")

    def test_unchanged_nested_consumer_is_held_even_if_hoisted(self):
        self.base["packages"][self.child]["peerDependencies"]["lint"] = ">=1"
        self.rows["node_modules/plugin"]["dependencies"] = {"utils": "^1"}
        for path in (self.child, "node_modules/utils"):
            self.rows[path] = self.base["packages"][self.child]
            result = self.review()
            self.assertEqual(result["nextAction"], "REVIEW_HELD_BINDINGS", result)
            self.assertEqual(result["peerChanges"]["retainedBindings"][0]["newSlot"], path)
            del self.rows[path]

    def test_optional_edge_may_be_absent_but_must_match_when_resolved(self):
        self.rows["node_modules/plugin"]["optionalDependencies"] = {"utils": "^2"}
        self.assertEqual(self.review()["status"], "REVIEW_ONLY")
        self.rows[self.child] = package("utils", "1.0.1")
        self.assertEqual(self.review()["reason"], "TRIAL_REQUIRED_PROVIDER_MISMATCH")

    def test_scoped_override_across_intermediate_package_is_unproven(self):
        self.options["overrides"] = {"wrapper": {"leaf": "^2"}}
        self.rows["node_modules/plugin"]["dependencies"] = {"wrapper": "^1"}
        for name, child in (("wrapper", "middle"), ("middle", "leaf"), ("leaf", None)):
            self.rows["node_modules/" + name] = package(name, "1.0.0", dependencies={child: "^1"} if child else {})
        self.assertEqual(self.review()["reason"], "TRIAL_OVERRIDE_UNPROVEN")

    def test_same_consumer_with_new_alias_still_uses_the_root_provider(self):
        self.base["packages"][self.child]["peerDependencies"]["lint"] = ">=1"
        self.rows["node_modules/plugin"]["dependencies"] = {"helper": "npm:utils@^1"}
        self.rows["node_modules/helper"] = {**self.base["packages"][self.child], "name": "utils"}
        result = self.review()
        self.assertEqual(result["nextAction"], "REVIEW_HELD_BINDINGS")
        self.assertEqual(result["peerChanges"]["retainedBindings"][0]["newSlot"], "node_modules/helper")
        self.rows["node_modules/helper"]["link"] = False
        self.assertEqual(self.review()["nextAction"], "REVIEW_HELD_BINDINGS")

    def test_independent_private_provider_does_not_count_as_retained_root_binding(self):
        for rows in (self.base["packages"], self.rows):
            rows["node_modules/other"]["dependencies"] = {"utils": "^1", "lint": "^1"}
            rows["node_modules/other/node_modules/utils"] = self.base["packages"][self.child]
            rows["node_modules/other/node_modules/lint"] = package("lint", "1.0.0")
        result = self.review()
        self.assertEqual(result["peerChanges"]["retainedBindingCount"], 0)
        self.assertEqual(result["status"], "REVIEW_ONLY", result)

    def test_root_dev_provider_can_also_be_a_peer(self):
        for root in (self.root, self.rows[""]):
            root["devDependencies"] = {"lint": root["dependencies"].pop("lint")}
            root["peerDependencies"] = {"lint": ">=1"}
        self.req["scope"][0]["selector"]["section"] = "devDependencies"
        self.assertEqual(self.review()["nextAction"], "REVIEW_HELD_BINDINGS")

    def test_trial_checks_unchanged_partial_peer_range_without_rewriting_it(self):
        slot = "node_modules/other"
        for rows in (self.base["packages"], self.rows):
            rows[slot]["peerDependencies"] = {"shared": ">=3.0.0 || insiders"}
            rows["node_modules/shared"] = package("shared", "3.4.4")
        report = self.review()
        self.assertEqual(report["status"], "REVIEW_ONLY", report)
        self.assertEqual(report["peerCheck"]["code"], "LOCK_ASSIGNMENT_AND_PEERS_MATCH")
        self.assertEqual(report["changedSlots"], 3)
        self.assertEqual(report["candidateDigest"], canonical_digest(self.next))
        for spec in (">=3.0.0 || next", ">=3.0.0"):
            self.rows[slot]["peerDependencies"]["shared"] = spec
            self.assertEqual(self.review()["reason"], "LOCK_DRIFT_UNSUPPORTED_PEER_RANGE")
        self.rows[slot]["peerDependencies"]["shared"] = ">=3.0.0 || insiders"
        self.rows["node_modules/shared"] = package("shared", "3.4.5")
        self.assertEqual(self.review()["reason"], "LOCK_DRIFT_UNSUPPORTED_PEER_RANGE")

    def test_reused_artifact_cannot_drop_its_peers(self):
        self.rows["node_modules/plugin"]["dependencies"] = {"utils": "^1"}
        self.rows[self.child] = package("utils", "1.0.0")
        self.assertEqual(self.review()["reason"], "TRIAL_ARTIFACT_METADATA_CHANGED")
        self.rows[self.child]["link"] = False
        self.assertEqual(self.review()["reason"], "TRIAL_ARTIFACT_METADATA_CHANGED")

    def test_scoped_rule_on_aliased_parent_is_unproven(self):
        self.options["overrides"] = {"wrapper": {"leaf": "^2"}}
        self.rows["node_modules/plugin"]["dependencies"] = {"wrapper": "npm:real@^1"}
        self.rows["node_modules/wrapper"] = {**package("real", "1.0.0"), "name": "real",
                                            "dependencies": {"leaf": "^1"}}
        self.rows["node_modules/leaf"] = package("leaf", "1.0.0")
        self.assertEqual(self.review()["reason"], "TRIAL_OVERRIDE_UNPROVEN")

    def test_dated_replay_is_explicit_and_never_admits_current_tree(self):
        cutoff = "2026-01-02T03:04:05Z"
        with patch("deploom_mcp.workspace_trial._resolve", return_value=self.next) as resolve:
            for stamp in ("yesterday", "2026-02-31T12:34:56Z", "--force"):
                self.assertEqual(self.review(True, before=stamp)["reason"], "TRIAL_INVALID_CUTOFF")
            self.assertEqual(self.review(before=cutoff)["reason"], "TRIAL_INVALID_CUTOFF")
            resolve.assert_not_called()
            result = self.review(True, before=cutoff)
            self.assertEqual(result["status"], "REVIEW_ONLY", result)
            self.assertEqual(result["source"], "OFFLINE_NPM_AS_OF")
            self.assertEqual(resolve.call_args.kwargs["before"], cutoff)

    def test_source_controls_precede_resolve_and_old_npm_fails_closed(self):
        with patch("verification_process_supervisor.run_supervised") as run:
            self.npm.return_value = "11.15.0"
            self.assertEqual(self.review(True)["reason"], "TRIAL_NPM_VERSION_UNPROVEN")
            run.assert_not_called()
            self.npm.return_value = "11.16.0"
            run.return_value = CompletedProcess([], 1, stdout="npm error code ETARGET\nprivate detail")
            report = self.review(True)
            self.assertEqual(report["reason"], "TRIAL_NPM_ETARGET")
            self.assertNotIn("private detail", str(report))
            argv = run.call_args.args[0]
            self.assertTrue({"--allow-file=none", "--allow-remote=none", "--allow-directory=none",
                             "--allow-git=none", "--offline=true", "--ignore-scripts=true",
                             "--package-lock-only", "--strict-peer-deps=true"}.issubset(argv))
            self.assertNotIn("NODE_OPTIONS", run.call_args.kwargs["base_env"])

    def test_new_required_peer_is_not_hidden_by_disappearing_consumer(self):
        self.rows["node_modules/plugin"]["peerDependencies"] = {"missing": "^1"}
        self.assertEqual(self.review()["peerCheck"]["code"], "LOCK_PEER_MISMATCH")

    def test_preserve_unrelated_and_held_checks(self):
        self.rows["node_modules/extra"] = package("extra", "1.0.0")
        self.assertEqual(self.review()["lockCheck"]["code"], "LOCK_UNRELATED_NODE_DELTA")
        del self.rows["node_modules/extra"]
        for rows in (self.rows, self.base["packages"]):
            rows["node_modules/other"]["peerDependencies"] = {"lint": ">=1"}
        result = self.review()
        self.assertEqual(result["status"], "HOLD")
        self.assertEqual(result["lockCheck"]["code"], "HELD_LOCK_PROVIDER_CHANGED")

    def test_missing_target_wrong_scope_and_cross_registry_fail_closed(self):
        self.rows["node_modules/lint"] = package("lint", "1.0.0")
        self.assertEqual(self.review()["reason"], "TRIAL_TARGET_OR_ROOT_MISSING")
        self.rows["node_modules/lint"] = package("lint", "2.0.0")
        self.rows[""]["dependencies"]["other"] = "2.0.0"
        self.assertEqual(self.review()["reason"], "TRIAL_ROOT_MISMATCH")
        self.rows["node_modules/other"]["resolved"] = "file:../project"
        self.assertEqual(self.review()["reason"], "LOCK_DRIFT_UNSUPPORTED_ARTIFACT")

    def test_range_repin_does_not_release_consumer_or_artifact(self):
        self.root["dependencies"]["other"] = "^1.0.0"
        self.req["scope"].append({"selector": {"owner": ".", "section": "dependencies", "name": "other"},
                                  "approvedLines": [1], "exactTarget": "1.0.0"})
        for rows in (self.base["packages"], self.rows):
            rows["node_modules/other"]["peerDependencies"] = {"lint": ">=1"}
        result = self.review()
        self.assertEqual(result["nextAction"], "REVIEW_HELD_BINDINGS", result)
        self.rows["node_modules/other"]["integrity"] = "sha512-" + base64.b64encode(b"x" * 64).decode()
        self.assertEqual(self.review()["lockCheck"]["code"], "HELD_LOCK_ARTIFACT_CHANGED")

    def test_transitive_registry_alias_must_resolve_to_named_artifact_and_range(self):
        self.rows["node_modules/plugin"]["dependencies"] = {"utils": "npm:real@^1.0.0"}
        self.rows[self.child] = package("real", "1.0.0")
        self.rows[self.child]["name"] = "real"
        self.assertEqual(self.review()["status"], "REVIEW_ONLY")
        for spec in ("npm:other@^1", "npm:real@^2", "npm:real@file:../project"):
            self.rows["node_modules/plugin"]["dependencies"]["utils"] = spec
            self.assertEqual(self.review()["status"], "UNPROVEN")

    def test_trial_rejects_consent_unsafe_inputs_and_overlapping_cache(self):
        with patch("deploom_mcp.workspace_trial._resolve") as resolve:
            self.req["peerConsent"] = {}
            self.assertEqual(self.review(True)["status"], "UNPROVEN")
            del self.req["peerConsent"]
            self.assertEqual(self.review(True, cache=self.project)["reason"], "TRIAL_SEPARATE_LOCAL_CACHE_REQUIRED")
            self.base["packages"][self.child]["peerDependencies"]["lint"] = "npm:lint@file:../outside"
            self.assertEqual(self.review(True)["status"], "UNPROVEN")
            resolve.assert_not_called()

    def test_offline_resolution_uses_group_and_rechecks_snapshot(self):
        def resolve(folder, raw, original, cache, command, **kwargs):
            self.assertEqual(json.loads(raw), self.rows[""])
            self.assertEqual(json.loads(original), self.base)
            self.assertFalse(folder.is_relative_to(self.project))
            self.assertEqual(cache, self.cache)
            return self.next

        with patch("deploom_mcp.workspace_trial._resolve", side_effect=resolve):
            result = self.review(True)
            self.assertEqual(result["status"], "NEXT_NATIVE_CHECKS", result)
        with patch("deploom_mcp.workspace_trial._resolve", side_effect=GoalContractError("LOCK_DRIFT_NPM_FAILED")):
            self.assertEqual(self.review(True)["status"], "UNPROVEN")

        def mutate(*args, **kwargs):
            self.request.write_text("{}")
            return self.next

        with patch("deploom_mcp.workspace_trial._resolve", side_effect=mutate):
            self.assertEqual(self.review(True)["reason"], "TRIAL_INPUT_CHANGED")
