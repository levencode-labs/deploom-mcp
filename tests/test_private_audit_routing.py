from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from hashlib import sha256
from pathlib import Path
from unittest.mock import patch

from deploom_mcp.audit_worker import Runner, execute, main
from deploom_mcp.dependency_audit import audit_dependencies
from deploom_mcp.process_runner import ProcessRun

CORE = Path(__file__).resolve().parents[1] / "upstream" / "deploom"
PUBLIC = "https://registry.npmjs.org"
APPROVED = "https://audit.example.test/npm"
CLEAN = json.dumps({
    "auditReportVersion": 2,
    "vulnerabilities": {},
    "metadata": {"vulnerabilities": {level: 0 for level in (
        "info", "low", "moderate", "high", "critical", "total",
    )}},
})


class PrivateAuditRoutingTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name).resolve()
        self.root = self.base / "project"
        self.root.mkdir()
        self.write("package.json", {"name": "fixture-root"})
        self.write("package-lock.json", {"lockfileVersion": 3, "packages": {"": {"name": "fixture-root"}}})
        self.env = {
            "HOME": str(self.base), "USERPROFILE": str(self.base),
            "DEPLOOM_MCP_PRIVATE_SCOPES": " Other, @CoMpAnY , company ",
        }
        scoped_modules = patch.object(sys, "path", [str(CORE), *sys.path])
        scoped_modules.start()
        self.addCleanup(scoped_modules.stop)
        import manual_dependency_audit
        original_run = patch.object(manual_dependency_audit, "run", manual_dependency_audit.run)
        original_run.start()
        self.addCleanup(original_run.stop)

    def write(self, path, content):
        file = self.root / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(content if isinstance(content, str) else json.dumps(content), encoding="utf-8")

    def worker(self, *, project=None, registry=None, environ=None, redirect=False, candidate=None):
        request = {
            "runId": "synthetic-run", "privateDir": tempfile.mkdtemp(dir=self.base),
            "root": str(self.root), "project": str(project or self.root),
            "coreDir": str(CORE), "provenance": {}, "includeLag": False,
            "packageManager": "npm" if candidate else "auto", "registry": registry,
        }
        if candidate:
            request["candidateBinding"] = candidate

        def dispatch(runner, argv, cwd):
            if argv[-1] == "--version":
                return 0, "11.0.0", ""
            if runner.scoped_audit_status:
                self.assertEqual(APPROVED, runner.env["DEPLOOM_AUDIT_GUARD_REGISTRY"])
                self.assertIn("standalone_audit_guard.cjs", runner.env["NODE_OPTIONS"])
                runner.scoped_audit_status.write_text("denied" if redirect else "observed", encoding="ascii")
            return 0, CLEAN, ""

        with (patch.dict(os.environ, self.env | (environ or {}), clear=True),
              patch.object(Runner, "run", autospec=True, side_effect=dispatch) as run):
            report = execute(request)
        return report, run

    def assert_blocked(self, code="private-audit-registry-not-approved", **kwargs):
        report, run = self.worker(**kwargs)
        run.assert_not_called()
        self.assertEqual(code, report["error"]["code"], report)
        self.assertEqual("UNKNOWN", report["security"]["verdict"])

    def test_private_manifest_without_npmrc(self):
        self.write("package.json", {"dependencies": {"@company/synthetic": "^1.0.0"}})
        for scope in ("@company", " Company ", "other, company"):
            with self.subTest(scope=scope):
                self.assert_blocked(environ={"DEPLOOM_MCP_PRIVATE_SCOPES": scope})

    def test_private_manifest_alias(self):
        self.write("package.json", {"dependencies": {"synthetic-alias": "npm:@COMPANY/synthetic@^1"}})
        self.assert_blocked()

    def test_private_workspace_manifest(self):
        self.write("package.json", {"workspaces": ["packages/*"]})
        self.write("packages/selected/package.json", {"peerDependencies": {"@other/synthetic": "^1"}})
        self.assert_blocked(project=self.root / "packages" / "selected")

    def test_private_npm_transitive_in_nested_lock_path(self):
        self.write("package-lock.json", {"lockfileVersion": 3, "packages": {
            "": {}, "node_modules/synthetic/node_modules/@company/leaf": {"version": "1.0.0"},
        }})
        self.assert_blocked(registry=PUBLIC, environ={"DEPLOOM_STANDALONE_AUDIT_EGRESS_REGISTRY": PUBLIC})

    def test_private_npm_transitive_windows_lock_path(self):
        self.write("package-lock.json", {"lockfileVersion": 3, "packages": {
            "": {}, r"node_modules\synthetic\node_modules\@company\leaf": {"version": "1.0.0"},
        }})
        self.assert_blocked()

    def test_private_npm_v1_transitive_alias(self):
        self.write("package-lock.json", {"lockfileVersion": 1, "dependencies": {
            "synthetic": {"version": "1.0.0", "dependencies": {
                "alias": {"version": "npm:@company/leaf@1.0.0"},
            }},
        }})
        self.assert_blocked()

    def test_private_yarn_classic_transitive_alias(self):
        (self.root / "package-lock.json").unlink()
        self.write("package.json", {"dependencies": {"synthetic": "^1"}})
        self.write("yarn.lock", """# yarn lockfile v1
synthetic@^1:
  version "1.0.0"
  dependencies:
    alias "npm:@company/leaf@^1"

"alias@npm:@company/leaf@^1":
  version "1.0.0"
""")
        self.assert_blocked()

    def test_private_berry_transitive(self):
        (self.root / "package-lock.json").unlink()
        self.write("yarn.lock", """__metadata:
  version: 8
"alias@npm:@company/leaf@^1":
  version: 1.0.0
  resolution: "@company/leaf@npm:1.0.0"
""")
        self.assert_blocked()

    def test_whitespace_scopes_route_only_to_approved_registry(self):
        self.write("package.json", {"dependencies": {"@company/synthetic": "1.0.0"}})
        scopes = {"DEPLOOM_MCP_PRIVATE_SCOPES": "tools\t@CoMpAnY, @extra"}
        self.assert_blocked(environ=scopes)
        report, run = self.worker(registry=APPROVED, environ={
            **scopes, "DEPLOOM_STANDALONE_AUDIT_EGRESS_REGISTRY": APPROVED,
        })
        self.assertEqual("NO_KNOWN_FINDINGS", report["security"]["verdict"], report)
        self.assertEqual(2, run.call_count)
        self.assertEqual(APPROVED, run.call_args.args[1][-1])

    def test_malformed_scope_blocks_even_public_only_inventory(self):
        self.assert_blocked("invalid-private-scopes", environ={"DEPLOOM_MCP_PRIVATE_SCOPES": "org,@@broken"})

    def test_conflicting_scoped_registry_is_rejected(self):
        self.write("package.json", {"dependencies": {"@company/synthetic": "1.0.0"}})
        self.write(".npmrc", f"@Company:registry={PUBLIC}\n")
        self.assert_blocked("private-audit-registry-conflict", registry=APPROVED,
                            environ={"DEPLOOM_STANDALONE_AUDIT_EGRESS_REGISTRY": APPROVED})

    def test_approved_registry_is_guarded_and_redirect_is_inconclusive(self):
        self.write("package.json", {"dependencies": {"@company/synthetic": "1.0.0"}})
        report, run = self.worker(registry=APPROVED, redirect=True,
                                  environ={"DEPLOOM_STANDALONE_AUDIT_EGRESS_REGISTRY": APPROVED + "/"})
        self.assertEqual("UNKNOWN", report["security"]["verdict"], report)
        self.assertEqual("standalone-audit-egress-denied", report["error"]["code"], report)
        self.assertEqual(2, run.call_count)
        self.assertEqual(APPROVED, run.call_args.args[1][-1])

    def test_call_chain_only_dispatches_to_approved_mirror(self):
        self.write("package.json", {"dependencies": {"@company/synthetic": "1.0.0"}})
        env = self.env | {"DEPLOOM_STANDALONE_AUDIT_EGRESS_REGISTRY": APPROVED}

        async def worker(argv, **options):
            with patch.object(sys, "argv", argv[-3:]):
                self.assertEqual(0, main())
            return ProcessRun(0, "", "")

        def dispatch(runner, argv, cwd):
            self.assertEqual(APPROVED, runner.env["DEPLOOM_AUDIT_GUARD_REGISTRY"])
            if argv[-1] == "--version":
                return 0, "11.0.0", ""
            self.assertEqual(APPROVED, argv[-1])
            runner.scoped_audit_status.write_text("observed", encoding="ascii")
            return 0, CLEAN, ""

        with (patch.dict(os.environ, env, clear=True),
              patch("deploom_mcp.dependency_audit._core_provenance", return_value=(CORE, {})),
              patch("deploom_mcp.process_runner.run_process_async", side_effect=worker) as spawn,
              patch.object(Runner, "run", autospec=True, side_effect=dispatch) as run):
            request = audit_dependencies(project_path=str(self.root), registry=APPROVED,
                                         output_dir=str(self.base / "reports"))
            with self.assertRaises(StopIteration) as completed:
                request.send(None)
        spawn.assert_awaited_once()
        self.assertEqual(2, run.call_count)
        self.assertEqual("NO_KNOWN_FINDINGS", completed.exception.value["security"]["verdict"])
        self.assertEqual("HOST_APPROVED_EXPLICIT", completed.exception.value["registry"]["auditSource"])

    def test_exact_candidate_requires_non_public_approval_for_private_inventory(self):
        self.write("package.json", {"dependencies": {"@company/synthetic": "1.0.0"}})
        files = {path.name: sha256(path.read_bytes()).hexdigest() for path in self.root.iterdir()}
        candidate = {
            "files": files, "lockSha256": files["package-lock.json"], "resolverIdentitySha256": "0" * 64,
            "registrySha256": sha256(PUBLIC.encode()).hexdigest(),
        }
        self.assert_blocked(registry=PUBLIC, candidate=candidate,
                            environ={"DEPLOOM_WORKSPACE_NPM_AUDIT_EGRESS_REGISTRY": PUBLIC})

    def test_scope_prefix_does_not_make_public_inventory_private(self):
        self.write("package-lock.json", {"lockfileVersion": 3, "packages": {
            "": {}, "node_modules/@company-open/synthetic": {"version": "1.0.0"},
        }})
        report, run = self.worker()
        self.assertEqual("NO_KNOWN_FINDINGS", report["security"]["verdict"], report)
        self.assertEqual(PUBLIC, run.call_args.args[1][-1])

    def test_cache_only_and_mirror_only_block_before_worker_or_native_dispatch(self):
        for flag in ("DEPLOOM_MCP_LOCAL_CACHE_ONLY", "DEPLOOM_MCP_RECORDS_MIRROR_ONLY"):
            with self.subTest(flag=flag):
                with (patch.dict(os.environ, self.env | {flag: "1"}, clear=True),
                      patch("deploom_mcp.dependency_audit._core_provenance") as provenance):
                    for binding in (None, {}):
                        request = audit_dependencies(project_path=str(self.root), package_manager="npm",
                                                     registry=APPROVED, _candidate_binding=binding)
                        with self.assertRaises(StopIteration) as completed:
                            request.send(None)
                        report = completed.exception.value
                        self.assertEqual("standalone-audit-external-evidence-disabled", report["error"]["code"])
                    provenance.assert_not_called()
                self.assert_blocked("standalone-audit-external-evidence-disabled", environ={flag: "1"})
