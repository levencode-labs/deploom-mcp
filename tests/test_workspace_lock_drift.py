"""Lock drift can explain a refusal. It cannot authorize a different lock."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from deploom_mcp import workspace_lock_drift as drift
from deploom_mcp.distribution import resolve_core_dir


def project(root, version):
    manifest = {"name": "sample", "dependencies": {"dep": version}}
    record = {"version": version, "integrity": "sha512-" + "A" * 86 + "==",
              "resolved": f"https://registry.npmjs.org/dep/-/dep-{version}.tgz"}
    lock = {"lockfileVersion": 3, "packages": {"": manifest, "node_modules/dep": record}}
    (root / "package.json").write_text(json.dumps(manifest), encoding="utf-8")
    (root / "package-lock.json").write_text(json.dumps(lock), encoding="utf-8")
    return lock


class LockDriftTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(sys, "path", [str(resolve_core_dir()), *sys.path]))
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.base, self.trial, self.cache = (Path(work.name).resolve() / d for d in ("base", "trial", "cache"))
        for folder in (self.base, self.trial, self.cache):
            folder.mkdir()
        self.old = project(self.base, "1.0.0")
        self.new = project(self.trial, "2.0.0")
        for fn, value in (("_workspace_npm_command", ["node", "npm-cli.js"]), ("npm_package_version", "11.16.0")):
            handle = patch("workspace_npm_preflight." + fn, return_value=value)
            handle.start()
            self.addCleanup(handle.stop)

    def test_registry_workspace_metadata_is_inert_but_root_and_links_still_stop(self):
        row = self.old["packages"]["node_modules/dep"]
        row["workspaces"] = ["subprojects/*"]
        self.assertEqual(drift._lock(json.dumps(self.old).encode()), self.old)
        for key, value in (("link", True), ("resolved", "file:subprojects"),
                           ("workspaces", [None]), ("integrity", "")):
            with self.subTest(key=key), patch.dict(row, {key: value}), self.assertRaises(drift.GoalContractError):
                drift._lock(json.dumps(self.old).encode())
        self.old["packages"][""]["workspaces"] = ["subprojects/*"]
        with self.assertRaises(drift.GoalContractError):
            drift._lock(json.dumps(self.old).encode())

    def test_partial_peer_range_requires_an_observed_stable_match(self):
        rows = self.old["packages"]
        rows["node_modules/consumer"] = {
            "version": "1.0.0", "integrity": "sha512-" + "A" * 86 + "==",
            "resolved": "https://registry.npmjs.org/consumer/-/consumer-1.0.0.tgz",
            "peerDependencies": {"dep": "next || >=1.0.0 <2.0.0"},
        }
        raw = json.dumps(self.old).encode()
        with self.assertRaisesRegex(drift.GoalContractError, "LOCK_DRIFT_UNSUPPORTED_PEER_RANGE"):
            drift._lock(raw)
        self.assertEqual(drift._lock(raw, held={}), self.old)
        rows["node_modules/consumer"]["peerDependenciesMeta"] = {"dep": {"optional": True}}
        for peer, provider in (("next", {"version": "1.0.0"}),
                               ("next || >=2.0.0", {"version": "1.0.0"}),
                               ("next >=2.0.0 || >=1.0.0", {"version": "1.0.0"}),
                               ("next || ", {"version": "1.0.0"}),
                               ("next || >=1.0.0", {"version": "1.1.0-beta.0"}),
                               ("next || >=1.0.0", {"version": "1.1.0+build"}),
                               ("next || >=1.0.0", {"version": "1.0.0", "name": "aliased"}),
                               ("next || >=1.0.0", None)):
            rows["node_modules/consumer"]["peerDependencies"]["dep"] = peer
            original = rows.pop("node_modules/dep")
            if provider is not None:
                rows["node_modules/dep"] = {**original, **provider}
            with self.subTest(peer=peer, provider=provider), self.assertRaisesRegex(
                drift.GoalContractError, "LOCK_DRIFT_UNSUPPORTED_PEER_RANGE"
            ):
                drift._lock(json.dumps(self.old).encode(), held={})
            rows["node_modules/dep"] = original

    def test_compare_full_rows_including_removals_and_divergent_metadata(self):
        def lock(**kw):
            return {"packages": kw}

        changes = drift._changes(lock(a={}, b={}, c={}, d={"dev": True}),
                                 lock(b={}, d={"dev": False}),
                                 lock(b={"dev": True}, c={}, d={"dev": 0}))
        self.assertEqual(changes["alsoInControl"]["slots"], ["a"])
        self.assertEqual(changes["candidateOnly"]["slots"], ["b"])
        self.assertEqual(changes["controlOnly"]["slots"], ["c"])
        self.assertEqual(changes["differentResults"]["slots"], ["d"])

    def test_same_baseline_three_times_without_permission(self):
        with patch.object(drift, "_resolve", side_effect=[self.old, self.new, self.old]) as resolve:
            result = drift.diagnose_lock_drift(self.base, self.trial, self.cache)
        self.assertEqual(result["status"], "LOCK_DRIFT_OBSERVED")
        self.assertFalse(result["applyAuthorized"])
        self.assertEqual(result["installation"], "NOT_RUN")
        self.assertEqual(result["changes"]["candidateOnly"]["slots"], ["", "node_modules/dep"])
        self.assertEqual([c.args[2] for c in resolve.call_args_list],
                         [(self.base / "package-lock.json").read_bytes()] * 3)
        self.assertEqual([c.args[1] for c in resolve.call_args_list],
                         [(p / "package.json").read_bytes() for p in (self.base, self.trial, self.base)])

    def test_unreproducible_or_unstable_is_not_evidence(self):
        for outputs, reason in (([self.old, self.old], "LOCK_DRIFT_CANDIDATE_NOT_REPRODUCED"),
                                ([self.old, self.new, self.new], "LOCK_DRIFT_UNSTABLE_CONTROL"),
                                ([OSError()], "LOCK_DRIFT_INPUT_OR_RUNTIME_UNAVAILABLE")):
            with self.subTest(reason=reason), patch.object(drift, "_resolve", side_effect=outputs):
                result = drift.diagnose_lock_drift(self.base, self.trial, self.cache)
                self.assertEqual(result["reason"], reason)
                self.assertNotIn("changes", result)
                self.assertFalse(result["applyAuthorized"])

    def test_input_drift_is_unproven(self):
        def resolve(folder, *args):
            if folder.name == "repeat":
                project(self.base, "3.0.0")
            return self.new if folder.name == "candidate" else self.old

        with patch.object(drift, "_resolve", side_effect=resolve):
            result = drift.diagnose_lock_drift(self.base, self.trial, self.cache)
        self.assertEqual(result["reason"], "LOCK_DRIFT_INPUT_CHANGED")

    def test_unsupported_sources_are_rejected_before_npm(self):
        for change in ({"resolved": "file:../package"}, {"dependencies": {"x": "git+https://example.invalid"}},
                       {"dependencies": {"x": ".."}}, {"integrity": "sha512-xxx"}, {"link": True}):
            with self.subTest(change=change), patch.object(drift, "_resolve") as resolve:
                lock = project(self.trial, "2.0.0")
                lock["packages"]["node_modules/dep"].update(change)
                (self.trial / "package-lock.json").write_text(json.dumps(lock))
                result = drift.diagnose_lock_drift(self.base, self.trial, self.cache)
                self.assertEqual(result["status"], "LOCK_DRIFT_UNPROVEN")
                resolve.assert_not_called()

    def test_unrelated_json_type_change_stops_before_execution(self):
        for project_path, flag in ((self.base, True), (self.trial, 1)):
            path = project_path / "package.json"
            value = json.loads(path.read_bytes())
            value["config"] = {"flag": flag}
            path.write_text(json.dumps(value))
        with patch.object(drift, "_resolve") as resolve:
            result = drift.diagnose_lock_drift(self.base, self.trial, self.cache)
            self.assertEqual(result["reason"], "LOCK_DRIFT_DEPENDENCY_CHANGES_ONLY")
            resolve.assert_not_called()

    def test_no_project_config_or_overlapping_cache(self):
        with patch.object(drift, "_resolve") as resolve:
            self.assertEqual(drift.diagnose_lock_drift(self.base, self.trial, self.base)["status"],
                             "LOCK_DRIFT_UNPROVEN")
            (self.base / ".npmrc").write_text("legacy-peer-deps=true\n")
            self.assertEqual(drift.diagnose_lock_drift(self.base, self.trial, self.cache)["reason"],
                             "LOCK_DRIFT_ROOT_ONLY")
            resolve.assert_not_called()
