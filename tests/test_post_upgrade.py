"""Policy, scope and evidence checks for audit_upgrade. No external registry."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import stat
import sys
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import patch

from deploom_mcp.distribution import resolve_core_dir
from deploom_mcp.post_upgrade import audit_upgrade, followup


class UpgradeAuditTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.project = self.base / "packages" / "app"
        self.project.mkdir(parents=True)
        self.folder = self.base / "evidence"
        self.folder.mkdir()
        self.registry = "https://approved.invalid"
        self.lock = self.project / "yarn.lock"
        (self.project / "package.json").write_text(json.dumps({"dependencies": {"parent": "^1.0.0"}}))
        self.lock.write_text("""# yarn lockfile v1
parent@^1.0.0:
  version "1.0.0"
  dependencies:
    child "^1"

child@^1:
  version "1.0.0"
""", encoding="utf-8")
        self.raw = {
            "auditReportVersion": 2, "metadata": {"dependencies": {"total": 2},
                "vulnerabilities": {"critical": 1, "high": 0, "moderate": 0, "low": 0, "info": 0, "total": 1}},
            "vulnerabilities": {"child": {"name": "child", "severity": "critical",
                "nodes": ["node_modules/dependency-roadmap-audit-000001"],
                "via": [{"source": 123, "severity": "critical"}]}},
        }
        with patch.object(sys, "path", [str(resolve_core_dir()), *sys.path]):
            import manual_dependency_audit as manual
            deps = manual.direct_dependencies(self.project)
            with patch.object(manual, "run", side_effect=[(0, self.registry, ""), (1, json.dumps(self.raw), "")]):
                audit = manual._yarn_inventory_audit(self.project, self.registry)
            self.data = {"schemaVersion": 2, "generatedAt": datetime.now(timezone.utc).isoformat(),
                         "dependencyInputHash": manual.dependency_input_identity(self.project)[0],
                         "registry": self.registry, "packageManager": "yarn", "auditComplete": True,
                         "audit": audit, "lag": [dict(deps[0], policyMonths=12, status="ok")]}
        self.options = {"DEPLOOM_MCP_STATE_DIR": str(self.base / "state"),
                        "DEPLOOM_MCP_DISABLE_EXTERNAL_EVIDENCE": "1",
                        "DEPLOOM_MCP_AUDIT_SNAPSHOT_DIR": str(self.folder)}

    def invoke(self, *, bad_pin=False, source="snapshot", project=None):
        saved, raw = json.dumps(self.data).encode(), json.dumps(self.raw).encode()
        (self.folder / "manual-audit.json").write_bytes(saved)
        (self.folder / "yarn-inventory-npm-audit.json").write_bytes(raw)
        digest = hashlib.sha256(saved + b"\0" + raw).hexdigest()
        with patch.dict(os.environ, {**self.options, "DEPLOOM_MCP_AUDIT_SNAPSHOT_SHA256":
                                     "0" * 64 if bad_pin else digest}):
            return asyncio.run(audit_upgrade(str(project or self.project), self.registry, source,
                {"unrelated": [2], "parent": [1]}, allow_latest_in_approved_lines=True))

    def test_pinned_snapshot_replans_only_approved_parents(self):
        before = self.lock.read_bytes()
        result = self.invoke()
        self.assertTrue(result["ok"], result)
        assessment = result["postUpgradeAssessment"]
        self.assertEqual("FAIL", assessment["status"])
        self.assertEqual(self.data["generatedAt"], assessment["generatedAt"])
        call = result["followup"]["nextCall"]
        self.assertEqual("get_upgrade_plan", call["tool"])
        self.assertEqual({"parent": [1]}, call["arguments"]["approved_version_lines"])
        self.assertEqual(["parent"], call["arguments"]["mutable_packages"])
        self.assertEqual({"parent": ["child"]}, result["followup"]["directParents"])
        self.assertEqual(before, self.lock.read_bytes())
        self.assertFalse((self.project / "node_modules").exists())
        self.assertNotIn("commands", json.loads(Path(result["artifacts"]["report"]).read_bytes()))
        for approved, opt_in in [({"parent": [1]}, False), ({"unrelated": [2]}, True), ({"parent": []}, True)]:
            self.assertEqual("REVIEW_SCOPE", followup(assessment, approved, "app", self.registry,
                                                      allow_latest=opt_in)["action"])
        assessment["findings"][0]["versions"][0]["rootCount"] = 5
        self.assertEqual("REVIEW_SCOPE", followup(assessment, {"parent": [1]}, "app", self.registry,
                                                  allow_latest=True)["action"])

    def test_stale_evidence_never_renews_itself(self):
        self.data["generatedAt"] = (datetime.now(timezone.utc) - timedelta(days=2)).isoformat()
        result = self.invoke()
        self.assertEqual("UNKNOWN", result["postUpgradeAssessment"]["status"])
        self.assertEqual({"action": "REPEAT_AUDIT"}, result["followup"])

    def test_mixed_pair_with_valid_pin_cannot_turn_critical_into_pass(self):
        self.raw["metadata"]["vulnerabilities"].update(high=1, critical=0)
        row = self.raw["vulnerabilities"]["child"]
        row["severity"] = row["via"][0]["severity"] = "high"
        self.assertEqual("audit-snapshot-mismatch", self.invoke()["error"]["code"])

    def test_bad_pin_and_changed_lock_fail_closed(self):
        self.assertEqual("audit-snapshot-untrusted", self.invoke(bad_pin=True)["error"]["code"])
        self.lock.write_bytes(self.lock.read_bytes() + b"\n")
        self.assertEqual("audit-snapshot-mismatch", self.invoke()["error"]["code"])

    def test_workspace_member_cannot_claim_its_own_stale_lock(self):
        (self.base / "package.json").write_text(json.dumps({"workspaces": ["packages/*"]}))
        (self.base / "yarn.lock").write_text("# yarn lockfile v1\n")
        self.assertEqual("audit-upgrade-scope", self.invoke()["error"]["code"])

    def test_network_paths_refused_before_lookup(self):
        with patch("deploom_mcp.post_upgrade.audit_dependencies", side_effect=AssertionError("unexpected worker")):
            result = self.invoke(project=r"\\server.invalid\share\app")
        self.assertEqual("audit-local-path-required", result["error"]["code"])

    def test_linked_inputs_rejected_before_following_stat_or_worker(self):
        original = Path.lstat
        for name in ("package.json", "yarn.lock", ".npmrc", "package-lock.json", ".pnp.js"):
            def checked_lstat(path):
                if path == self.project / name:
                    return SimpleNamespace(st_mode=stat.S_IFREG, st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT)
                return original(path)

            with self.subTest(name=name), patch.object(Path, "lstat", checked_lstat), patch(
                    "deploom_mcp.post_upgrade.audit_dependencies", side_effect=AssertionError("unexpected worker")):
                self.assertEqual("audit-local-path-required", self.invoke()["error"]["code"])

    def test_worker_rechecks_links_when_opening_inputs(self):
        from deploom_mcp.audit_evidence import AuditError
        from deploom_mcp.goal_contract import GoalContractError
        from deploom_mcp.post_upgrade import standalone_inputs

        standalone_inputs(self.project, check_only=True)
        with patch("deploom_mcp.post_upgrade.open_bound_file", side_effect=GoalContractError("WORKSPACE_INPUT_CHANGED")):
            with self.assertRaises(AuditError) as error:
                standalone_inputs(self.project)
        self.assertEqual("audit-local-path-required", error.exception.code)

    def test_live_cannot_override_restricted_host(self):
        self.options["DEPLOOM_STANDALONE_AUDIT_EGRESS_REGISTRY"] = self.registry
        self.assertEqual("standalone-audit-external-evidence-disabled", self.invoke(source="live")["error"]["code"])

    def test_no_next_call_for_pass_or_unknown(self):
        for status in ("PASS", "UNKNOWN"):
            action = followup({"status": status, "nextAction": "CHECK"}, {"parent": [1]}, "app",
                              self.registry, allow_latest=True)
            self.assertNotIn("nextCall", action)
