"""An approval authorizes just one disposable profile, never a project edit."""
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from deploom_mcp import trial_verification as verify
from deploom_mcp.goal_contract import GoalContractError
import test_workspace_trial as fixtures


class ApprovalTests(unittest.TestCase):
    def setUp(self):
        fx = self.fx = fixtures.TrialTests()
        self.addCleanup(fx.doCleanups)
        fx.setUp()
        self.enterContext(patch("npm_platform_obligations.observe_node_host",
                                return_value={"platform": "win32", "arch": "x64"}))
        self.options = SimpleNamespace(install=False, approved_review=None, tsconfig=None, lint=None)
        self.enterContext(patch("deploom_mcp.workspace_trial._resolve", return_value=fx.next))
        self.enterContext(patch.object(verify, "_tools", return_value=[Path(sys.executable)] * 2))
        self.hashes = self.enterContext(patch.object(verify, "_file_sha", return_value="a" * 64))
        self.snapshot = self.enterContext(patch.object(verify, "_snapshot", return_value="b" * 64))
        self.run_copy = self.enterContext(patch.object(verify, "_run_copy"))

    def review(self, offline=True, **kwargs):
        return self.fx.review(offline, verification=self.options, **kwargs)

    def approve(self):
        result = self.review()
        self.assertEqual(result["status"], "AWAITING_APPROVAL", result)
        self.assertFalse(result["operations"] or result["fullAcceptance"])
        self.run_copy.assert_not_called()
        self.options.install = True
        self.options.approved_review = result["reviewDigest"]
        return result

    def root_peer(self, spec):
        self.fx.req["scope"][0]["selector"]["section"] = "devDependencies"
        for root in (self.fx.root, self.fx.rows[""]):
            root["devDependencies"] = {"lint": root["dependencies"].pop("lint")}
            root["peerDependencies"] = {"lint": spec}

    def test_root_dev_target_with_unchanged_peer_needs_review(self):
        self.root_peer(">=1")
        result = self.approve()
        row, = result["review"]["bindings"]
        self.assertEqual((row["slot"], row["peer"], row["range"]), ("", "lint", ">=1"))
        self.assertEqual(result["trial"]["lockCheck"]["code"], "HELD_LOCK_PROVIDER_CHANGED")
        self.fx.rows[""]["peerDependencies"]["lint"] = ">=2"
        self.assertNotEqual(self.review()["status"], "REQUESTED_CHECKS_PASSED")
        self.run_copy.assert_not_called()

    def test_only_candidate_matches_root_peer(self):
        self.root_peer("^2")
        result = self.review()
        self.assertNotIn("reviewDigest", result)
        self.run_copy.assert_not_called()

    def test_incompatible_root_peer_remains_blocked(self):
        self.root_peer("^1")
        result = self.review()
        self.assertNotIn("reviewDigest", result)
        self.run_copy.assert_not_called()

    def test_retained_peer_requires_explicit_review_with_core_verdict(self):
        fx = self.fx
        fx.rows["node_modules/other"]["peerDependencies"] = {"lint": ">=1"}
        fx.base["packages"]["node_modules/other"]["peerDependencies"] = {"lint": ">=1"}
        result = self.approve()
        self.assertEqual(result["trial"]["status"], "HOLD")
        row, = result["review"]["bindings"]
        self.assertEqual((row["slot"], row["peer"], row["from"], row["to"]),
                         ("node_modules/other", "lint", "1.0.0", "2.0.0"))
        self.assertIn("--ignore-scripts=true", result["review"]["npmFlags"])
        observed = self.review()
        self.run_copy.assert_called_once()
        self.assertFalse(observed["fullAcceptance"])

    def test_changed_cache_profile_or_source_cannot_reuse_approval(self):
        self.approve()
        other = self.fx.cache.with_name("another")
        other.mkdir()
        for change in ("cache", "lint", "snapshot", "launcher", "profile"):
            with self.subTest(change=change):
                self.options.lint = "eslint" if change == "lint" else None
                self.snapshot.return_value = ("c" if change == "snapshot" else "b") * 64
                self.hashes.return_value = ("d" if change == "launcher" else "a") * 64
                with patch.object(verify, "_npm_flags", wraps=verify._npm_flags) as flags:
                    if change == "profile":
                        flags.return_value = []
                    result = self.review(cache=other if change == "cache" else self.fx.cache)
                self.assertEqual(result["reason"], "TRIAL_STALE_OR_PARTIAL_APPROVAL", result)
                self.run_copy.assert_not_called()

    def test_project_launcher_found_after_resolution_never_runs(self):
        with patch.object(verify, "_tools", return_value=[self.fx.project / "node.exe", Path(sys.executable)]), \
                patch("npm_platform_obligations.observe_node_host") as observe:
            self.assertEqual(self.review()["reason"], "TRIAL_PROJECT_TOOLCHAIN_REJECTED")
            observe.assert_not_called()
            self.run_copy.assert_not_called()

    def test_config_approval_covers_edits_and_css_only_cannot_validate_scss(self):
        self.options.lint = self.options.recipe = "stylelint"
        self.options.repair_config = ".stylelintrc.js"
        with patch("deploom_mcp.lint_config.propose", return_value={"afterSha256": "a" * 64}) as propose:
            self.approve()
            propose.return_value = {"afterSha256": "b" * 64}
            self.assertEqual(self.review()["reason"], "TRIAL_STALE_OR_PARTIAL_APPROVAL")
            self.run_copy.assert_not_called()
            propose.return_value = {"afterSha256": "a" * 64}
            self.run_copy.return_value = {"one.css"}
            result = self.review()
            self.assertEqual(result["reason"], "TRIAL_SCSS_COVERAGE_UNPROVEN")
            self.assertEqual(result["configRuleEffect"], "UNPROVEN")

    def test_command_order_is_bound_to_approval(self):
        proposal = self.approve()["review"]
        proposal["npmCommands"].reverse()
        self.assertNotEqual(verify.canonical_digest(proposal), self.options.approved_review)

    def test_history_and_external_lock_are_review_only(self):
        for result in (self.review(False), self.review(before="2026-01-02T03:04:05Z")):
            self.assertEqual(result["reason"], "TRIAL_LIVE_RESOLUTION_REQUIRED")
            self.assertNotIn("reviewDigest", result)
        self.run_copy.assert_not_called()

    def test_collateral_change_blocks_compatible_peer_review(self):
        fx = self.fx
        for lock in (fx.base, fx.next):
            lock["packages"]["node_modules/other"]["peerDependencies"] = {"lint": ">=1"}
        fx.rows["node_modules/unrelated"] = fixtures.package("unrelated", "1.0.0")
        result = self.review()
        self.assertEqual(result["status"], "BLOCKED", result)
        self.assertNotIn("reviewDigest", result)
        self.run_copy.assert_not_called()

    def test_moved_or_unknown_peer_does_not_get_approval(self):
        fx = self.fx
        fx.rows["node_modules/plugin"]["dependencies"] = {"utils": "^1"}
        for path, spec in (("node_modules/utils", ">=1"), (fx.child, "^1")):
            fx.base["packages"][fx.child]["peerDependencies"]["lint"] = spec
            fx.rows[path] = fx.base["packages"][fx.child]
            result = self.review()
            self.assertNotIn("reviewDigest", result)
            del fx.rows[path]
        self.run_copy.assert_not_called()

    def test_paired_compile_requires_new_review_and_preserves_failure(self):
        self.options.tsconfig = "tsconfig.json"
        (self.fx.project / "tsconfig.json").write_text("{}")
        single = self.review()
        self.options.compare_typescript = True
        paired = self.approve()
        self.assertNotEqual(single["reviewDigest"], paired["reviewDigest"])
        self.assertEqual(paired["review"]["cleanInstalls"], 2)

        def simulate(root, phase, *args, captures):
            result = args[-1]
            failed = phase == "candidate"
            output = "x.ts(1,2): error TS2554: Expected 1 arguments, but got 0." if failed else ""
            captures[phase] = output, int(failed), root / phase
            result["compilation" if failed else "baselineCompilation"] = {
                "exit": int(failed), "emittedJavaScript": int(not failed)}

        self.run_copy.side_effect = simulate
        result = self.review()
        self.assertEqual(result["reason"], "TRIAL_COMPILE_FAILED")
        self.assertEqual(result["typecheckComparison"]["added"], 1)
        self.assertEqual(result["typecheckComparison"]["repairPlan"][0]["examples"],
                         [{"file": "x.ts", "line": 1, "column": 2}])
        self.assertFalse(result["applyAuthorized"])

    def test_reject_escape_before_install(self):
        self.options.tsconfig = "../external.json"
        self.assertEqual(self.review()["reason"], "TRIAL_INVALID_TSCONFIG")
        self.run_copy.assert_not_called()

    def test_invalid_baseline_preserves_candidate_but_cannot_prove_coverage(self):
        self.options.lint = "eslint"
        review = self.approve()["review"]
        self.assertEqual(review["checkOrder"], ["candidate", "baseline"])
        phases = []

        def simulate(root, phase, *args):
            phases.append(phase)
            if phase == "baseline":
                raise GoalContractError("TRIAL_LOCK_TREE_FAILED")
            args[-1].update(candidateLintExit=0, installation="OFFLINE_CI_PASSED")
            return {"a.ts"}

        self.run_copy.side_effect = simulate
        result = self.review()
        self.assertEqual(phases, review["checkOrder"])
        self.assertEqual((result["status"], result["reason"]), ("STOPPED", "TRIAL_LOCK_TREE_FAILED"))
        self.assertEqual(result["coverage"], {"status": "COVERAGE_UNPROVEN", "phase": "baseline"})
        self.assertEqual(result["candidateLintExit"], 0)
        self.assertFalse(result["fullAcceptance"])

    def test_eslint_gate_rejects_weakened_rule_and_dirty_baseline(self):
        from collections import Counter

        self.options.lint = "eslint"
        proposal = self.approve()["review"]
        self.assertIn("eslintObserverSha256", proposal)
        for level, old_exit, reason in [(1, 0, "TRIAL_ESLINT_RULE_REGRESSION"),
                                        (2, 1, "TRIAL_BASELINE_LINT_FAILED"), (2, 0, None)]:
            def simulate(root, phase, *args):
                args[-1][phase + "LintExit"] = old_exit if phase == "baseline" else 0
                return {"a.js": ({"no-with": (2 if phase == "baseline" else level, "hash")}, Counter())}

            self.run_copy.side_effect = simulate
            result = self.review()
            self.assertEqual(result.get("reason"), reason, result)
            self.assertEqual(result["status"], "STOPPED" if reason else "REQUESTED_CHECKS_PASSED")

    def test_candidate_invocation_failure_stops_and_old_review_is_rejected(self):
        self.options.lint = "eslint"
        proposal = self.approve()["review"]
        del proposal["checkOrder"]
        digest = self.options.approved_review
        self.options.approved_review = verify.canonical_digest(proposal)
        self.assertEqual(self.review()["reason"], "TRIAL_STALE_OR_PARTIAL_APPROVAL")
        self.run_copy.assert_not_called()
        self.options.approved_review = digest
        self.run_copy.side_effect = GoalContractError("TRIAL_LINT_INVOCATION_FAILED")
        result = self.review()
        self.assertEqual(result["coverage"], {"status": "COVERAGE_UNPROVEN", "phase": "candidate"})
        self.assertEqual(result["status"], "STOPPED")
        self.run_copy.assert_called_once()

    def test_lost_file_even_at_equal_count_stops_verification(self):
        self.options.lint = "stylelint"
        self.assertEqual(self.approve()["review"]["cleanInstalls"], 2)

        def simulate(root, phase, *args):
            args[-1][phase + "LintExit"] = 0
            return {"a.css", "b.css"} if phase == "baseline" else {"a.css", "new.css"}

        self.run_copy.side_effect = simulate
        result = self.review()
        self.assertEqual(result["reason"], "TRIAL_COVERAGE_REGRESSION", result)
        self.assertEqual(result["coverage"]["missingFiles"], ["b.css"])


class InstalledTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.enterContext(patch.object(sys, "path", [str(fixtures.resolve_core_dir()), *sys.path]))
        self.host = {"platform": "win32", "arch": "ia32"}
        self.slot = "node_modules/@scope/plugin"
        self.path = self.root / self.slot
        self.path.mkdir(parents=True)
        self.row = {"version": "1.0.0", "peerDependencies": {"lint": "^2"}}
        self.lock = {"packages": {"": {}, self.slot: self.row}}
        self.hidden = self.root / "node_modules/.package-lock.json"
        self.hidden.write_text(json.dumps({"packages": {self.slot: self.row}}))
        self.manifest = self.path / "package.json"
        self.manifest.write_text(json.dumps({"name": "@scope/plugin", **self.row}))

    def inspect(self, changes=(), bindings=()):
        return verify._physical(self.root, self.lock, changes, bindings, self.host)

    def test_optional_uses_node_arch_even_on_x64_python(self):
        missing = self.lock["packages"]["node_modules/optional"] = {"optional": True, "cpu": ["ia32"]}
        with patch("platform.machine", return_value="AMD64"):
            with self.assertRaisesRegex(GoalContractError, "TRIAL_REQUIRED_SLOT_ABSENT"):
                self.inspect()
            missing["cpu"] = ["x64"]
            self.assertEqual(self.inspect()["omittedOptionalCount"], 1)

    def test_only_exclusively_foreign_consumers_allow_hoisted_optional_chain(self):
        rows = self.lock["packages"]
        rows[""]["optionalDependencies"] = {"wasm": "1"}
        rows["node_modules/wasm"] = {"version": "1.0.0", "optional": True, "cpu": ["wasm32"],
                                     "dependencies": {"runtime": "1"}}
        rows["node_modules/runtime"] = {"version": "1.0.0", "optional": True, "dependencies": {"leaf": "1"}}
        rows["node_modules/leaf"] = {"version": "1.0.0", "optional": True}
        self.assertEqual(self.inspect()["omittedViaPlatformParentCount"], 2)
        with self.assertRaisesRegex(GoalContractError, "TRIAL_REQUIRED_SLOT_ABSENT"):
            self.inspect(bindings=[{"slot": "node_modules/leaf", "peer": "@scope/plugin"}])
        rows[""]["optionalDependencies"]["leaf"] = "1"
        with self.assertRaisesRegex(GoalContractError, "TRIAL_REQUIRED_SLOT_ABSENT"):
            self.inspect()
        del rows[""]["optionalDependencies"]["leaf"]
        rows["node_modules/leaf"]["dependencies"] = {"runtime": "1"}
        with self.assertRaisesRegex(GoalContractError, "TRIAL_REQUIRED_SLOT_ABSENT"):
            self.inspect()

    def test_extra_nested_package_absent_from_hidden_lock(self):
        self.assertEqual(self.inspect()["installedCount"], 1)
        (self.path / "node_modules/extra").mkdir(parents=True)
        with self.assertRaisesRegex(GoalContractError, "TRIAL_UNEXPECTED_INSTALLED_SLOT"):
            self.inspect()

    def test_same_version_different_physical_peer(self):
        self.manifest.write_text(self.manifest.read_text().replace("^2", "^1"))
        with self.assertRaisesRegex(GoalContractError, "TRIAL_INSTALLED_METADATA_MISMATCH"):
            self.inspect()

    def test_missing_optional_requires_platform_evidence_and_no_reviewed_binding(self):
        slot = "node_modules/optional"
        missing = self.lock["packages"][slot] = {"optional": True}
        with self.assertRaisesRegex(GoalContractError, "TRIAL_REQUIRED_SLOT_ABSENT"):
            self.inspect()
        missing["os"] = ["linux"]
        self.assertEqual(self.inspect()["omittedOptional"], [slot])
        with self.assertRaisesRegex(GoalContractError, "TRIAL_REQUIRED_SLOT_ABSENT"):
            self.inspect(bindings=[{"slot": slot, "peer": "@scope/plugin"}])
        with self.assertRaisesRegex(GoalContractError, "TRIAL_REQUIRED_SLOT_ABSENT"):
            self.inspect(changes=[{"name": "optional"}])
