"""Verify jointly edited Yarn Classic parents with independently pinned audits."""
import asyncio
from collections import Counter
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from deploom_mcp.distribution import resolve_core_dir
from deploom_mcp.parent_trial import compare_findings, verify_parent_group


class ParentGroupTrialTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.base, self.candidate = self.root / "base", self.root / "candidate"
        self.registry = "https://approved.invalid"
        self.env = {"DEPLOOM_MCP_STATE_DIR": str(self.root / "state"),
                    "DEPLOOM_MCP_DISABLE_EXTERNAL_EVIDENCE": "1"}
        self.fixture(self.base, {"lint": "1.0.0", "plugin": "1.0.0", "held": "1.0.0"}, [
            ("held", "1.0.0", {"residual": "1.0.0"}),
            ("lint", "1.0.0", {"postcss": "7.0.0", "residual": "1.0.0"}),
            ("plugin", "1.0.0", {"postcss": "7.0.0"}),
            ("postcss", "7.0.0", {}),
            ("residual", "1.0.0", {}),
        ], {"postcss": "high", "residual": "critical"})
        self.fixture(self.candidate, {"lint": "2.0.0", "syntax": "4.0.0", "held": "1.0.0"}, [
            ("held", "1.0.0", {"residual": "1.0.0"}),
            ("lint", "2.0.0", {"postcss": "8.0.0"}),
            ("postcss", "8.0.0", {}),
            ("residual", "1.0.0", {}),
            ("syntax", "4.0.0", {}),
        ], {"residual": "critical"})

    def fixture(self, project, manifest, entries, affected):
        project.mkdir()
        (project / "package.json").write_text(json.dumps({"devDependencies": manifest}), encoding="utf-8")
        lock = ["# yarn lockfile v1\n"]
        vulnerabilities = {}
        for index, (name, version, children) in enumerate(sorted(entries), start=1):
            lock.extend([f"{name}@{version}:", f'  version "{version}"',
                         f'  resolved "{self.registry}/{name}-{version}.tgz"'])
            if children:
                lock.append("  dependencies:")
                lock.extend(f'    {child} "{spec}"' for child, spec in children.items())
            if name in affected:
                severity = affected[name]
                vulnerabilities[name] = {"name": name, "severity": severity, "isDirect": False,
                    "nodes": [f"node_modules/dependency-roadmap-audit-{index:06d}"],
                    "via": [{"source": 10 + index, "severity": severity}]}
        (project / "yarn.lock").write_text("\n".join(lock) + "\n", encoding="utf-8")
        counts = Counter(affected.values())
        raw = json.dumps({"auditReportVersion": 2, "vulnerabilities": vulnerabilities,
                          "metadata": {"dependencies": {"total": len(entries)}, "vulnerabilities": {
                              **{level: counts[level] for level in ("critical", "high", "moderate", "low", "info")},
                              "total": len(affected)}}}).encode()
        with patch.object(sys, "path", [str(resolve_core_dir()), *sys.path]):
            import manual_dependency_audit as manual
            deps = manual.direct_dependencies(project)
            with patch.object(manual, "run", side_effect=[(0, self.registry, ""), (1, raw.decode(), "")]):
                audit = manual._yarn_inventory_audit(project, self.registry)
            saved = json.dumps({"schemaVersion": 2, "generatedAt": datetime.now(timezone.utc).isoformat(),
                                "dependencyInputHash": manual.dependency_input_identity(project)[0],
                                "registry": self.registry, "packageManager": "yarn", "auditComplete": True,
                                "audit": audit, "lag": [dict(dep, policyMonths=12, status="ok") for dep in deps]}).encode()
        folder = self.root / (project.name + "-audit")
        folder.mkdir()
        (folder / "manual-audit.json").write_bytes(saved)
        (folder / "yarn-inventory-npm-audit.json").write_bytes(raw)
        role = "AUDIT" if project == self.base else "CANDIDATE"
        self.env[f"DEPLOOM_MCP_{role}_SNAPSHOT_DIR"] = str(folder)
        self.env[f"DEPLOOM_MCP_{role}_SNAPSHOT_SHA256"] = hashlib.sha256(saved + b"\0" + raw).hexdigest()

    def invoke(self, removals=("plugin",), additions=None):
        with patch.dict(os.environ, self.env):
            return asyncio.run(verify_parent_group(
                str(self.base), str(self.candidate), "postcss", {"lint": "2.0.0"},
                list(removals), {"syntax": "4.0.0"} if additions is None else additions,
                self.registry, "snapshot",
            ))

    def cache(self, name, versions, *, age=0, registry=None):
        import time
        import requests

        with patch.object(sys, "path", [str(resolve_core_dir()), *sys.path]):
            from registry_metadata_cache import DirectRegistryPackument, store_packument
            from registry_request_context import request_context
            from substrate_identity import tool_build_id

            registry = registry or self.registry
            with requests.Session() as session:
                session.trust_env = False
                context, durable = request_context(session, registry, tool_build_id(), allow_redirects=False)
            self.assertTrue(durable)
            records = {v: {"name": name, "version": v, "dist": {"tarball": f"{registry}/{name}-{v}.tgz"},
                           **row} for v, row in versions.items()}
            store_packument(self.root / "state" / "registry-metadata-cache", registry, name,
                            DirectRegistryPackument(name=name, versions=records),
                            now=time.time() - age, context=context)

    def plan(self, lines, removals=None, additions=None):
        from deploom_mcp.parent_group import plan_parent_group
        with patch.dict(os.environ, self.env):
            return asyncio.run(plan_parent_group(str(self.base), "postcss", self.registry, "snapshot",
                                                 "22.0.0", lines, removals, additions))

    def test_solve_joint_peers_and_engines_with_minimal_held_changes(self):
        self.cache("lint", {"1.0.0": {}, "2.0.0": {}, "2.1.0": {}, "2.2.0": {"engines": {"node": ">= 24"}},
                            "2.3.0": {"deprecated": "obsolete"}, "2.4.0-beta.1": {}, "3.0.0": {},
                            "2.5.0": {"dist": {"tarball": "https://foreign.invalid/pkg.tgz"}}})
        self.cache("plugin", {"1.0.0": {}, "1.1.0": {"peerDependencies": {"lint": ">= 2 < 3"}},
                              "1.2.0": {"dependencies": {"lint": "^3"}}})
        self.cache("held", {"1.0.0": {"peerDependencies": {"lint": "<3"}}, "2.0.0": {}})
        result = self.plan({"lint": [2, 3], "plugin": [1], "held": [2]})
        self.assertEqual("PROPOSED", result["status"], result)
        self.assertEqual("z3", result["solver"])
        self.assertEqual({"lint": "2.1.0", "plugin": "1.1.0"}, result["updates"])
        self.assertFalse(result["securityVerified"])
        self.assertEqual([], result["removals"])

    def test_removal_requires_permission_and_plan_feeds_real_trial(self):
        self.cache("lint", {"1.0.0": {}, "2.0.0": {"peerDependencies": {"plugin": "^1"},
                                                   "peerDependenciesMeta": {"plugin": {"optional": True}}},
                            "2.1.0": {"optionalDependencies": {"plugin": "1.0.0"}}})
        self.cache("plugin", {"1.0.0": {}, "1.1.0": {"peerDependencies": {"lint": "^1"}}})
        self.cache("held", {"1.0.0": {}})
        self.cache("syntax", {"4.0.0": {"peerDependencies": {"lint": "^2"}}})
        lines = {"lint": [2], "plugin": [1]}
        blocked = self.plan(lines)
        self.assertEqual("INCOMPATIBLE_ROOTS", blocked["reason"], blocked)
        self.assertNotIn("verification", blocked)
        result = self.plan(lines, ["plugin"], {"syntax": "4.0.0"})
        self.assertEqual(["plugin"], result["removals"])
        self.assertEqual({"lint": "2.0.0"}, result["updates"])
        call = result["verification"]
        self.assertEqual("verify_parent_group", call["tool"])
        with patch.dict(os.environ, self.env):
            proof = asyncio.run(verify_parent_group(**call["arguments"], candidate_project_path=str(self.candidate)))
        self.assertEqual("NOT_FOUND_IN_CANDIDATE", proof["targetStatus"], proof)
        self.assertEqual({"residual": ["held"]}, proof["remainingFindings"])
        self.assertEqual("PLAN_REMAINING_GAPS", proof["nextAction"])
        with patch.dict(os.environ, self.env):
            stale = asyncio.run(verify_parent_group(**{**call["arguments"], "expected_source_input_sha256": "0"*64},
                                                    candidate_project_path=str(self.candidate)))
        self.assertEqual("trial-plan-stale", stale["error"]["code"])

    def test_incomplete_scope_and_missing_or_stale_cache_never_propose(self):
        partial = self.plan({"lint": [2]})
        self.assertEqual("PARENTS_OUTSIDE_SCOPE", partial["reason"])
        self.assertEqual(["plugin"], partial["packages"])
        lines = {"lint": [2], "plugin": [1]}
        self.cache("held", {"1.0.0": {}}, registry="https://other.invalid")
        for age in (None, 90000):
            if age:
                self.cache("held", {"1.0.0": {}}, age=age)
            result = self.plan(lines)
            self.assertEqual("UNKNOWN", result["status"])
            self.assertEqual("group-metadata-unavailable", result["error"]["code"])
            self.assertNotIn("updates", result)

    def test_audit_surfaces_complete_shared_finding(self):
        from deploom_mcp.post_upgrade import audit_upgrade
        with patch.dict(os.environ, self.env):
            result = asyncio.run(audit_upgrade(str(self.base), self.registry, "snapshot"))
        self.assertEqual({"residual": ["held", "lint"]}, result["followup"]["sharedFindings"])
        self.assertEqual("plan_parent_group", result["followup"]["groupTool"])

    def test_target_clearance_is_separate_from_remaining_findings(self):
        original = (self.base / "package.json").read_bytes()
        result = self.invoke()
        self.assertTrue(result["ok"], result)
        self.assertEqual(["lint", "plugin"], result["requiredParents"])
        self.assertEqual("postcss", result["targetFinding"])
        self.assertEqual("NOT_FOUND_IN_CANDIDATE", result["targetStatus"])
        self.assertEqual("FINDINGS_REMAIN", result["status"])
        self.assertEqual("FAIL", result["candidate"]["status"])
        self.assertEqual(
            [("lint", "1.0.0", "2.0.0"), ("plugin", "1.0.0", None), ("syntax", None, "4.0.0")],
            [(row["parent"], row["from"], row["to"]) for row in result["edits"]],
        )
        self.assertEqual(original, (self.base / "package.json").read_bytes())

    def test_missing_parent_is_reported_before_candidate_audit(self):
        del self.env["DEPLOOM_MCP_CANDIDATE_SNAPSHOT_SHA256"]
        result = self.invoke(removals=())
        self.assertEqual("trial-uncovered-parents", result["error"]["code"])
        self.assertEqual(["plugin"], result["missingParents"])

    def test_rejects_candidate_with_unrelated_manifest_edit(self):
        manifest = self.candidate / "package.json"
        value = json.loads(manifest.read_bytes())
        value["resolutions"] = {"postcss": "8.0.0"}
        manifest.write_text(json.dumps(value), encoding="utf-8")
        self.assertEqual("trial-manifest-drift", self.invoke()["error"]["code"])

    def test_rejects_replaced_lock_selector_for_held_root(self):
        lock = self.candidate / "yarn.lock"
        content = lock.read_text(encoding="utf-8").replace("held@1.0.0:", "held@npm:1.0.0:")
        lock.write_text(content, encoding="utf-8")
        self.assertEqual("trial-held-lock-selector-lost", self.invoke()["error"]["code"])

    def test_rejects_adding_existing_held_declaration(self):
        result = self.invoke(additions={"held": "1.0.0"})
        self.assertEqual("trial-addition-already-declared", result["error"]["code"])

    def test_new_direct_version_of_a_known_finding_is_a_group_regression(self):
        def assessment(added):
            syntax = [{"version": "1.0.0", "rootCount": 1, "paths": [
                {"directPackage": "held", "chain": ["held", "syntax"]}]}]
            if added:
                syntax.append({"version": "2.0.0", "rootCount": 1, "paths": [
                    {"directPackage": "syntax", "chain": ["syntax"]}]})
            return {"findings": [{"package": "syntax", "severity": "high", "versions": syntax},
                                 {"package": "child", "severity": "high", "versions": [
                                     {"version": "1.0.0", "rootCount": 1, "paths": [
                                         {"directPackage": "lint", "chain": ["lint", "child"]}]}]}]}

        result = compare_findings(["lint", "syntax"], assessment(False), assessment(True), set(), set())
        self.assertEqual([{"package": "syntax", "version": "2.0.0", "parent": "syntax"}], result["newViaParent"])

    def test_clipped_candidate_is_inconclusive(self):
        baseline = {"ok": True, "sourceInputSha256": "abc", "postUpgradeAssessment": {
            "status": "FAIL", "findings": [{"package": "postcss", "versions": [{"rootCount": 2, "paths": [
                {"directPackage": n, "chain": [n, "postcss"]} for n in ("lint", "plugin")]}]}]}}
        clipped = {"ok": True, "postUpgradeAssessment": {"status": "PASS", "parentImpact": {}}, "artifacts": {}}
        with patch("deploom_mcp.parent_trial.audit_upgrade", side_effect=[baseline, clipped]):
            self.assertEqual("trial-output-limit", self.invoke()["error"]["code"])

    def test_added_path_within_group_is_reported_per_root(self):
        record = {"package": "child", "severity": "high"}
        def assessment(*parents):
            return {"findings": [{**record, "versions": [{
                "version": "1.0.0", "rootCount": len(parents),
                "paths": [{"directPackage": parent, "chain": [parent, "child"]} for parent in parents],
            }]}]}

        result = compare_findings(["lint", "plugin"], assessment("lint"), assessment("plugin"),
                                  {("child", "1.0.0")}, set())
        self.assertEqual("STILL_VIA_PARENT", result["findings"][0]["status"])
        self.assertEqual([{"package": "child", "version": "1.0.0", "parent": "plugin"}], result["newViaParent"])
