"""Ownership refusal survives real tool serialization without granting success."""
from __future__ import annotations

import asyncio
from contextlib import ExitStack
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

from deploom_mcp.process_errors import ProcessRunnerError
from deploom_mcp.process_runner import run_process, run_process_async


CODES = ("PROCESS_TREE_OWNERSHIP_UNAVAILABLE", "PROCESS_TREE_STOP_UNCONFIRMED")
GOAL = {
    "schemaVersion": 1, "goalKind": "functional-maintenance", "healthPolicy": "REPORT_ONLY",
    "goalId": "maintenance", "exactTargets": {"express": "4.18.3"},
    "mutablePackages": ["express"], "immutablePackages": [], "excludedPackages": [],
    "requiredChecks": ["install", "build", "tests", "runtime"], "acceptPartial": False,
    "allowSourceRepair": False, "policyDigest": "a" * 64,
}


def assert_diagnostic(test, error, code):
    test.assertEqual(error["code"], code)
    test.assertEqual(error["phase"], "PROCESS_ADMISSION" if code == CODES[0] else "PROCESS_CLEANUP")
    test.assertIs(error["retryable"], False)
    test.assertTrue(error["missingEvidence"])
    test.assertTrue(error["nextActions"][0]["code"])
    test.assertNotIn("synthetic-secret", json.dumps(error))


class RunnerOwnershipDiagnosticTests(unittest.IsolatedAsyncioTestCase):
    @unittest.skipUnless(sys.platform == "linux", "Linux admission backend")
    async def test_missing_ownership_backend_never_starts_target_sync_or_async(self):
        # Exercise actual launch admission, not a mocked public tool result.
        with tempfile.TemporaryDirectory() as directory:
            marker = Path(directory) / "executed"
            command = [sys.executable, "-c", "from pathlib import Path; Path('executed').touch()"]
            for asynchronous in (False, True):
                with (self.subTest(asynchronous=asynchronous),
                      patch("os.memfd_create", side_effect=OSError("synthetic-secret")),
                      patch("deploom_mcp.process_runner.subprocess.Popen") as spawn):
                    with self.assertRaises(ProcessRunnerError) as raised:
                        if asynchronous:
                            await run_process_async(command, cwd=directory, env=dict(os.environ), timeout=5)
                        else:
                            run_process(command, cwd=directory, env=dict(os.environ), timeout=5)
                    spawn.assert_not_called()
                    self.assertFalse(marker.exists())
                    assert_diagnostic(self, raised.exception.details(), CODES[0])

    async def test_cleanup_failure_retains_distinct_nonretryable_phase(self):
        from deploom_mcp.process_runner import _stop_tree
        process = Mock(pid=123)
        with (patch("deploom_mcp.process_runner._parent_exited", side_effect=ChildProcessError("synthetic-secret")),
              patch("deploom_mcp.process_runner.os.killpg", create=True) as kill):
            with self.assertRaises(ProcessRunnerError) as raised:
                _stop_tree(process, None, time.monotonic() + 1)
        kill.assert_not_called()
        process.wait.assert_called_once()
        assert_diagnostic(self, raised.exception.details(), CODES[1])


class ToolProcessDiagnosticTests(unittest.IsolatedAsyncioTestCase):
    async def test_real_mcp_dispatch_preserves_diagnostic_for_planning_routes(self):
        from deploom_mcp.server import server
        project = str(Path("synthetic-project").absolute())
        cases = (
            ("observe_workspace_inventory_v1", {"project_path": project}, "workspace_tools"),
            ("plan_workspace_snapshot_v1", {"project_path": project, "request": {}}, "workspace_tools"),
            ("review_workspace_transitive_overrides_v1", {"project_path": project, "request": {
                "inventoryDigest": "a" * 64, "dependency": "sample",
                "affectedPaths": ["node_modules/sample"], "advisoryRanges": ["<2"],
            }}, "workspace_tools"),
            ("get_goal_plan", {"project_path": project, "goal": GOAL}, "goal_tools"),
        )
        for code in CODES:
            for name, arguments, module in cases:
                with (self.subTest(code=code, tool=name),
                      patch(f"deploom_mcp.{module}.run_process_async", new_callable=AsyncMock,
                            side_effect=ProcessRunnerError(code)) as run):
                    result = await server.call_tool(name, arguments)
                run.assert_awaited_once()
                self.assertTrue(result.is_error)
                payload = result.structured_content
                self.assertFalse(payload["ok"])
                self.assertFalse(payload["executionReady"])
                self.assertEqual(payload["verification"], "NOT_VERIFIED")
                self.assertEqual(json.loads(result.content[0].text), payload)
                assert_diagnostic(self, payload["error"], code)

    async def test_native_audit_is_unknown_and_private_request_files_are_removed(self):
        from deploom_mcp.dependency_audit import audit_dependencies
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            project = root / "project"
            project.mkdir()
            (project / "package.json").write_text('{"name":"fixture"}')
            (project / "package-lock.json").write_text('{"lockfileVersion":3,"packages":{"":{}}}')
            before = {p.name: p.read_bytes() for p in project.iterdir()}
            for code in CODES:
                with (self.subTest(code=code), patch.dict(os.environ, {}, clear=True),
                      patch("deploom_mcp.dependency_audit._core_provenance", return_value=(root, {})),
                      patch("deploom_mcp.process_runner.run_process_async", new_callable=AsyncMock,
                            side_effect=ProcessRunnerError(code)) as run):
                    result = await audit_dependencies(project_path=str(project), output_dir=str(root / "state"))
                run.assert_awaited_once()
                assert_diagnostic(self, result["error"], code)
                self.assertFalse(result["security"]["complete"])
                self.assertEqual(result["security"]["verdict"], "UNKNOWN")
                self.assertFalse(result["runtimeVerified"])
                self.assertNotIn("projectModified", result)
                self.assertFalse(list((root / "state").rglob("request.json")))
                self.assertEqual(before, {p.name: p.read_bytes() for p in project.iterdir()})

    async def test_verify_and_final_routes_never_grant_acceptance_on_process_failure(self):
        from deploom_mcp import goal_candidate as verify, goal_final_candidate as final
        registration = SimpleNamespace(deadline=time.time() + 60, candidate_files=())
        context = SimpleNamespace(registration=registration)
        for code in CODES:
            with (self.subTest(code=code), ExitStack() as patches):
                patches.enter_context(patch.object(verify, "load_host_registration", return_value=registration))
                patches.enter_context(patch.object(verify, "private_execution_budgets", return_value={"workerSeconds": 10}))
                patches.enter_context(patch.object(verify, "run_process_async", new_callable=AsyncMock,
                                              side_effect=ProcessRunnerError(code)))
                patches.enter_context(patch.object(final, "_completed_replay", return_value=None))
                patches.enter_context(patch.object(final, "supports_owned_process_tree", return_value=True))
                patches.enter_context(patch.object(final, "load_final_grant", return_value=context))
                patches.enter_context(patch.object(final, "consume_final_grant", return_value=context))
                patches.enter_context(patch.object(final, "final_worker_reservation", return_value=None))
                patches.enter_context(patch.object(final, "run_process_async", new_callable=AsyncMock,
                                              side_effect=ProcessRunnerError(code)))
                patches.enter_context(patch("deploom_mcp.goal_execution_registry.load_host_registration", return_value=registration))
                patches.enter_context(patch.object(final, "registered_current_proof_spec", return_value={}))
                patches.enter_context(patch.object(final, "supervised_current_read", new_callable=AsyncMock,
                                              side_effect=ProcessRunnerError(code)))
                results = [await verify.verify_goal_candidate("run", "candidate", "a" * 64),
                           await final.apply_goal_candidate("run", "candidate", "a" * 64),
                           await final.get_goal_checkpoint("run", "candidate", "a" * 64)]
            for result in results:
                self.assertFalse(result["ok"])
                self.assertFalse(result["fullAcceptance"])
                self.assertEqual(result["verification"], "NOT_VERIFIED")
                assert_diagnostic(self, result["error"], code)

    async def test_blueprint_sync_and_async_never_finalize_a_failed_process(self):
        from deploom_mcp import blueprint
        preparation = SimpleNamespace(run_id="synthetic-run", interpreter=sys.executable,
                                      argv=[], run_root=Path.cwd(), env={}, timeout=1)
        for code in CODES:
            with (self.subTest(code=code), patch.object(blueprint, "_prepare_generation", return_value=(None, preparation)),
                  patch.object(blueprint, "run_process", side_effect=ProcessRunnerError(code)),
                  patch.object(blueprint, "run_process_async", new_callable=AsyncMock, side_effect=ProcessRunnerError(code)),
                  patch.object(blueprint, "_finalize") as finalize):
                results = [blueprint.generate_upgrade_blueprint("unused"),
                           await blueprint.generate_upgrade_blueprint_async("unused")]
            finalize.assert_not_called()
            for result in results:
                self.assertFalse(result.ok)
                self.assertIsNone(result.blueprint)
                self.assertEqual(result.run_id, "synthetic-run")
                assert_diagnostic(self, result.error, code)

    async def test_optional_evidence_failure_preserves_plan_and_explicit_unknown(self):
        from deploom_mcp.migration_evidence import SCHEMA, attach_to_plan
        plan = {"ok": True, "authority": "PLANNING_ONLY", "verification": "NOT_VERIFIED",
                "executionReady": False, "binding": {"bindingDigest": "a" * 64}, "assignment": {"vite": "6.0.0"}}
        request = {"schema": SCHEMA, "mode": "ON_DEMAND", "detail": "summary", "localApplicability": "OFF",
                   "transitions": [{"package": "vite", "from": "5.0.0", "to": "6.0.0"}]}
        for code in CODES:
            with (self.subTest(code=code), patch("deploom_mcp.process_runner.run_process_async", new_callable=AsyncMock,
                                               side_effect=ProcessRunnerError(code))):
                result = await attach_to_plan(plan, str(Path.cwd()), request, 5)
            self.assertEqual({k: result[k] for k in plan}, plan)
            section = result["officialMigrationEvidence"]
            self.assertEqual(section["status"], "UNKNOWN")
            self.assertEqual(section["verificationAuthority"], "NONE")
            self.assertFalse(section["evidenceComplete"])
            assert_diagnostic(self, section["error"], code)

    async def test_task_cancellation_is_not_converted_into_a_tool_result(self):
        from deploom_mcp.workspace_tools import observe_workspace_inventory_v1
        with patch("deploom_mcp.workspace_tools.run_process_async", new_callable=AsyncMock,
                   side_effect=asyncio.CancelledError):
            with self.assertRaises(asyncio.CancelledError):
                await observe_workspace_inventory_v1(str(Path.cwd()))


class ReferenceProcessDiagnosticTests(unittest.TestCase):
    def test_official_release_worker_retains_one_unknown_per_request(self):
        from deploom_mcp.migration_release import collect_workspace_releases
        queries = [["vite", "5.0.0", "6.0.0", "synthetic-integrity"],
                   ["vitest", "1.0.0", "2.0.0", "synthetic-integrity"]]
        for code in CODES:
            with (self.subTest(code=code), patch("deploom_mcp.migration_release.run_process", side_effect=ProcessRunnerError(code))):
                result = collect_workspace_releases(Path.cwd(), queries, offline=False)
            self.assertEqual(len(result["rows"]), len(queries))
            for row in result["rows"]:
                self.assertEqual(row["status"], "UNKNOWN")
                assert_diagnostic(self, row["error"], code)
            self.assertFalse(result["metrics"]["responseBodyBytesComplete"])

    def test_parser_admission_failure_cannot_be_reported_as_unused_syntax(self):
        from deploom_mcp.migration_usage import inspect_usage
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            project = root / "project"
            project.mkdir()
            (project / "fixture.js").write_text("import 'vite';")
            # A host-authorized parser fixture reaches the process boundary;
            # no parser is executed and no semantic parser claim is made.
            parser = root / "typescript" / "lib" / "typescript.js"
            parser.parent.mkdir(parents=True)
            parser.write_bytes(b"synthetic-parser")
            (parser.parent.parent / "package.json").write_text('{"name":"typescript","version":"6.0.3"}')
            env = {"DEPLOOM_MCP_TYPESCRIPT_PATH": str(parser),
                   "DEPLOOM_MCP_TYPESCRIPT_SHA256": hashlib.sha256(parser.read_bytes()).hexdigest()}
            for code in CODES:
                with (self.subTest(code=code), patch.dict(os.environ, env),
                      patch("deploom_mcp.migration_usage.shutil.which", return_value=sys.executable),
                      patch("deploom_mcp.migration_usage.run_process", side_effect=ProcessRunnerError(code)) as run):
                    result = inspect_usage(project, ["vite"], root / "state", deadline=time.monotonic() + 5,
                                           source_identity="a" * 64)
                run.assert_called_once()
                self.assertEqual(result["status"], "UNKNOWN")
                self.assertEqual(result["observations"], [])
                self.assertEqual(result["unusedControls"], [])
                self.assertEqual(result["executionAuthority"], "NONE")
                assert_diagnostic(self, result["error"], code)
                self.assertFalse(list((root / "state").glob("migration-usage-input-*.json")))


if __name__ == "__main__":
    unittest.main()
