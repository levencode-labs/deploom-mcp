"""Only independent, input-bound candidate evidence can clear a finding."""
import asyncio
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
from datetime import datetime, timedelta, timezone

from deploom_mcp.audit_evidence import AuditError
from deploom_mcp.distribution import resolve_core_dir
from deploom_mcp.parent_trial import compare_findings, verify_parent_upgrade


class ParentTrialTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.base = self.root / "source"
        self.copy = self.root / "trial"
        self.registry = "https://approved.invalid"
        self.options = {"DEPLOOM_MCP_STATE_DIR": str(self.root / "state"),
                        "DEPLOOM_MCP_DISABLE_EXTERNAL_EVIDENCE": "1"}
        self.fixture(self.base, "1.0.0", "1.0.0")
        self.fixture(self.copy, "2.0.0", "2.0.0")

    def fixture(self, path, parent, child, *, age=0, affected=None, alias=False, middle=None):
        path.mkdir(exist_ok=True)
        spec = "npm:real-parent@" + parent if alias else parent
        (path / "package.json").write_text(json.dumps({"dependencies": {"parent": spec}}))
        (path / "yarn.lock").write_text(
            f'# yarn lockfile v1\nparent@{spec}:\n  version "{parent}"\n'
            f'  resolved "{self.registry}/parent-{parent}.tgz#{"a" * 40}"\n'
            f'  dependencies:\n    child "{child}"\nchild@{child}:\n  version "{child}"\n'
            f'  resolved "{self.registry}/child-{child}.tgz"\n')
        if middle:
            lock = path / "yarn.lock"
            text = lock.read_text()
            prefix = text.split("  dependencies:")[0]
            text = (prefix + f'  dependencies:\n    middle "{middle}"\nmiddle@{middle}:\n'
                    f'  version "1.2.0"\n  resolved "{self.registry}/middle-1.2.0.tgz"\n'
                    + (text[len(prefix):] if path == self.base else ""))
            lock.write_text(text)
        hit = int(child == "1.0.0" if affected is None else affected)
        raw = json.dumps({
            "auditReportVersion": 2, "metadata": {"dependencies": {"total": 3 if middle and path == self.base else 2},
                "vulnerabilities": {"critical": hit, "high": 0, "moderate": 0, "low": 0, "info": 0, "total": hit}},
            "vulnerabilities": {"child": {"name": "child", "severity": "critical",
                "nodes": ["node_modules/dependency-roadmap-audit-000001"],
                "via": [{"source": 123, "severity": "critical"}]}} if hit else {},
        }).encode()
        with patch.object(sys, "path", [str(resolve_core_dir()), *sys.path]):
            import manual_dependency_audit as manual
            deps = manual.direct_dependencies(path)
            with patch.object(manual, "run", side_effect=[(0, self.registry, ""), (hit, raw.decode(), "")]):
                audit = manual._yarn_inventory_audit(path, self.registry)
            saved = json.dumps({"schemaVersion": 2, "generatedAt": (
                datetime.now(timezone.utc) - timedelta(days=age)).isoformat(),
                "dependencyInputHash": manual.dependency_input_identity(path)[0], "registry": self.registry,
                "packageManager": "yarn", "auditComplete": True, "audit": audit,
                "lag": [dict(deps[0], policyMonths=12, status="ok")]}).encode()
        directory = self.root / (path.name + "-audit")
        directory.mkdir(exist_ok=True)
        (directory / "manual-audit.json").write_bytes(saved)
        (directory / "yarn-inventory-npm-audit.json").write_bytes(raw)
        role = "AUDIT" if path == self.base else "CANDIDATE"
        self.options[f"DEPLOOM_MCP_{role}_SNAPSHOT_DIR"] = str(directory)
        self.options[f"DEPLOOM_MCP_{role}_SNAPSHOT_SHA256"] = hashlib.sha256(saved + b"\0" + raw).hexdigest()

    def invoke(self, target="2.0.0"):
        with patch.dict(os.environ, self.options):
            return asyncio.run(verify_parent_upgrade(str(self.base), str(self.copy), "parent",
                                                     target, self.registry, "snapshot"))

    def test_single_trial_can_clear_a_finding_without_applying(self):
        original = (self.base / "yarn.lock").read_bytes()
        result = self.invoke()
        self.assertEqual("TARGET_FINDINGS_CLEARED", result["status"], result)
        self.assertNotEqual(result["baseline"]["sourceInputSha256"], result["candidate"]["sourceInputSha256"])
        self.assertFalse(result["projectModified"])
        self.assertEqual(original, (self.base / "yarn.lock").read_bytes())

    def test_changed_parent_with_same_child_is_not_a_fix(self):
        self.fixture(self.copy, "2.0.0", "1.0.0")
        result = self.invoke()
        self.assertEqual("STILL_VIA_PARENT", result["findings"][0]["status"])
        self.assertEqual("FINDINGS_REMAIN", result["status"])

    def test_changed_advisory_for_same_version_is_unknown(self):
        self.fixture(self.copy, "2.0.0", "1.0.0", affected=False)
        self.assertEqual("UNKNOWN", self.invoke()["status"])

    def test_stale_candidate_and_mismatched_pin_fail_closed(self):
        self.fixture(self.copy, "2.0.0", "2.0.0", age=2)
        self.assertEqual("trial-candidate-incomplete", self.invoke()["error"]["code"])
        self.options["DEPLOOM_MCP_CANDIDATE_SNAPSHOT_SHA256"] = self.options["DEPLOOM_MCP_AUDIT_SNAPSHOT_SHA256"]
        self.assertEqual("audit-snapshot-untrusted", self.invoke()["error"]["code"])

    def test_new_selector_cannot_hide_a_changed_edge_of_the_same_artifact(self):
        self.fixture(self.base, "1.0.0", "1.0.0", middle="^1")
        self.fixture(self.copy, "2.0.0", "2.0.0", middle="~1.2")
        self.assertEqual("trial-artifact-drift", self.invoke()["error"]["code"])

    def test_alias_cannot_turn_into_an_unrelated_registry_package(self):
        self.fixture(self.base, "1.0.0", "1.0.0", alias=True)
        self.assertEqual("trial-invalid-parent", self.invoke()["error"]["code"])

    def test_drift_rejected_before_comparison(self):
        self.assertEqual("trial-manifest-drift", self.invoke("3.0.0")["error"]["code"])
        self.assertEqual("trial-invalid-target", self.invoke("1.0.0")["error"]["code"])
        (self.copy / ".npmrc").write_text("ignore-scripts=true")
        self.assertEqual("trial-config-changed", self.invoke()["error"]["code"])

    def test_nested_version_of_parent_is_still_a_transitive_risk(self):
        def findings(package, paths):
            return {"package": package, "severity": "critical", "versions": [{
                "version": "1.0.0", "rootCount": len(paths), "paths": [
                    {"directPackage": path[0], "chain": path} for path in paths]}]}

        before = {"findings": [findings("child", [["parent", "child"]]),
                               findings("parent", [["parent"], ["other", "parent"]])]}
        after = {"findings": [findings("parent", [["parent", "helper", "parent"], ["other", "parent"]])]}
        result = compare_findings("parent", before, after, {("parent", "1.0.0")}, set())
        self.assertEqual([{"package": "parent", "version": "1.0.0"}], result["newViaParent"])
        self.assertEqual(["child"], [row["package"] for row in result["findings"]])

    def test_other_roots_new_findings_and_incomplete_attribution(self):
        def row(package, parents):
            return {"package": package, "severity": "high", "versions": [{"version": "1.0.0",
                    "rootCount": len(parents), "paths": [{"directPackage": name} for name in parents]}]}
        before = {"findings": [row("child", ["parent", "second"]), row("known", ["second"])]}
        after = {"findings": [row("child", ["second"]), row("another", ["parent"]),
                              row("known", ["second", "parent"])]}
        result = compare_findings("parent", before, after, {("child", "1.0.0")}, set())
        self.assertEqual("OTHER_PARENTS_REMAIN", result["findings"][0]["status"])
        self.assertEqual(["another"], result["newOrEscalatedHighCritical"])
        self.assertEqual(["another", "known"], [item["package"] for item in result["newViaParent"]])
        after["findings"][0]["versions"][0]["rootCount"] = 5
        with self.assertRaises(AuditError):
            compare_findings("parent", before, after, set(), set())
