from __future__ import annotations

import asyncio
import json
import tempfile
import os
import sys
import unittest
from pathlib import Path
import deploom_mcp

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


class AuditStdioTests(unittest.TestCase):
    def test_extended_server_exposes_both_tools_and_rejects_invalid_audit(self):
        async def scenario():
            env = os.environ.copy()
            # Test the package imported by this runner, not a different globally
            # installed wheel selected by a fresh child's default sys.path.
            env["PYTHONPATH"] = str(Path(deploom_mcp.__file__).resolve().parent.parent)
            parameters = StdioServerParameters(command=sys.executable,
                args=["-m", "deploom_mcp.audit_server"], env=env)
            async with stdio_client(parameters) as (read, write):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    tools = await session.list_tools()
                    self.assertEqual({
                        "get_upgrade_plan", "evaluate_assignment", "explain_conflict", "audit_dependencies", "audit_upgrade", "verify_parent_upgrade",
                        "plan_parent_group", "verify_parent_group", "get_project_capabilities",
                        "get_goal_plan", "get_goal_report", "verify_goal_candidate", "apply_goal_candidate",
                        "get_goal_checkpoint", "observe_workspace_inventory_v1", "plan_workspace_snapshot_v1",
                        "get_workspace_plan_details", "model_workspace_upgrade_v1", "get_shared_migration_evidence",
                        "get_shared_migration_knowledge_batch", "get_installed_state", "diagnose_upgrade_failure",
                        "review_workspace_transitive_overrides_v1",
                    }, {tool.name for tool in tools.tools})
                    self.assertNotIn("preview_public_migration_check", {tool.name for tool in tools.tools})
                    tool = next(t for t in tools.tools if t.name == "diagnose_upgrade_failure")
                    self.assertEqual(tool.input_schema["properties"]["symptom"]["maxLength"], 240)
                    for args, expected in (
                        ({"phase": "build", "symptom": "ERR_REQUIRE_ESM"}, "MATCHED"),
                        ({"phase": "install", "symptom": "unrecognized private-input"}, "UNKNOWN"),
                        ({"phase": ["private-input"], "symptom": "ERESOLVE"}, "INVALID_REQUEST"),
                        ({"symptom": "private-input"}, "INVALID_REQUEST"),
                        ({"phase": "test", "symptom": "private-input\nsecond line"}, "INVALID_REQUEST"),
                    ):
                        reply = await session.call_tool(tool.name, args)
                        self.assertEqual(reply.is_error, expected == "INVALID_REQUEST")
                        self.assertEqual(reply.structured_content["status"], expected)
                        self.assertNotIn("private-input", reply.model_dump_json())
                    evidence = await session.call_tool("get_shared_migration_evidence", {
                        "package": "react-dom", "from_version": "18.2.0", "to_version": "18.3.1"})
                    self.assertFalse(evidence.is_error)
                    self.assertEqual("ADVISORY_ONLY", evidence.structured_content["authority"])
                    invalid = await session.call_tool("get_shared_migration_knowledge_batch", {
                        "transitions": [{"package": "../bad", "from_version": "1.0.0",
                                         "to_version": "2.0.0", "package_manager": "npm"}]})
                    self.assertTrue(invalid.is_error)
                    self.assertEqual("INVALID_KNOWLEDGE_BATCH",
                                     invalid.structured_content["error"]["code"])
                    empty = await session.call_tool("get_shared_migration_knowledge_batch", {
                        "transitions": [{"package": "react-dom", "from_version": "18.2.0",
                                         "to_version": "18.3.1", "package_manager": "npm"}]})
                    self.assertFalse(empty.is_error)
                    self.assertEqual("ADVISORY_ONLY", empty.structured_content["authority"])
                    diagnostic = await session.call_tool("get_installed_state", {})
                    self.assertEqual(diagnostic.structured_content["kind"], "installed-state")
                    self.assertTrue(diagnostic.structured_content["readOnly"])
                    self.assertEqual(diagnostic.structured_content["knowledgeStates"]["published"]["status"], "NOT_CHECKED")
                    result = await session.call_tool("audit_dependencies", {"project_path": "relative"})
                    self.assertTrue(result.is_error)
                    self.assertEqual("invalid-project", result.structured_content["error"]["code"])
                    self.assertEqual("UNKNOWN", result.structured_content["security"]["verdict"])
        asyncio.run(scenario())

    def test_workspace_details_schema_matches_page_guards(self):
        async def scenario():
            env = os.environ.copy()
            env["PYTHONPATH"] = str(Path(deploom_mcp.__file__).resolve().parent.parent)
            parameters = StdioServerParameters(command=sys.executable,
                args=["-m", "deploom_mcp.audit_server"], env=env)
            async with stdio_client(parameters) as (read, write):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    tools = await session.list_tools()
                    tool = next(t for t in tools.tools if t.name == "get_workspace_plan_details")
                    properties = tool.input_schema["properties"]
                    self.assertEqual(properties["section"]["enum"],
                                     ["dependencies", "devDependencies", "optionalDependencies"])
                    for name, minimum, maximum, default in (("offset", 0, 64, 0), ("limit", 1, 16, 8)):
                        self.assertEqual({key: properties[name][key] for key in
                                          ("type", "minimum", "maximum", "default")},
                                         {"type": "integer", "minimum": minimum,
                                          "maximum": maximum, "default": default})
                    arguments = {"plan_id": "a" * 43, "request_id": "b" * 64,
                        "candidate_id": None, "snapshot_sha256": "c" * 64,
                        "owner": "packages/app", "section": "dependencies"}
                    for name, value in (("limit", 0), ("limit", 100), ("offset", -1),
                                        ("offset", 65), ("section", "peerDependencies"),
                                        ("limit", True), ("offset", True)):
                        with self.subTest(argument=name, value=value):
                            result = await session.call_tool(tool.name, {**arguments, name: value})
                            self.assertTrue(result.is_error)
                            text = "\n".join(c.text for c in result.content if c.type == "text")
                            self.assertIn(name, text)
                            self.assertNotIn("WORKSPACE_DETAILS_UNAVAILABLE", text)
                    # Valid paging still reaches the capability guard; schema
                    # constraints must never grant access to an unissued handle.
                    result = await session.call_tool(tool.name, {**arguments, "offset": 64, "limit": 16})
                    self.assertTrue(result.is_error)
                    self.assertEqual(result.structured_content["error"]["code"],
                                     "WORKSPACE_DETAILS_UNAVAILABLE")
        asyncio.run(scenario())

    def test_partial_workspace_contract_through_real_stdio(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            manifest = {"name": "fixture", "version": "1.0.0", "workspaces": ["packages/*"]}
            member = {"name": "app", "version": "1.0.0", "dependencies": {"demo": "1.0.0"}}
            (root / "packages/app").mkdir(parents=True)
            (root / "package.json").write_text(json.dumps(manifest))
            (root / "packages/app/package.json").write_text(json.dumps(member))
            (root / "package-lock.json").write_text(json.dumps({"lockfileVersion": 3, "packages": {
                "": manifest, "packages/app": member, "node_modules/app": {"link": True, "resolved": "packages/app"},
                "node_modules/demo": {"version": "1.0.0"}}}))
            async def scenario():
                env = os.environ.copy()
                env["PYTHONPATH"] = str(Path(deploom_mcp.__file__).resolve().parent.parent)
                parameters = StdioServerParameters(command=sys.executable, args=["-m", "deploom_mcp.audit_server"], env=env)
                async with stdio_client(parameters) as (read, write):
                    async with ClientSession(read, write) as session:
                        await session.initialize()
                        inventory = (await session.call_tool("observe_workspace_inventory_v1",
                                     {"project_path": str(root)})).structured_content["inventory"]
                        request = {"schemaVersion": 2, "goalKind": "TARGETED_UPGRADE",
                            "inventoryDigest": inventory["inventoryDigest"], "environment": {}, "topology": None,
                            "targets": [{"selector": {"owner": "packages/app", "section": "dependencies", "name": "demo"},
                                "approvedLines": [1], "versions": ["1.1.0", "1.0.0"], "exactTarget": None}],
                            "packuments": {"demo": {"versions": {
                                "1.0.0": {"name": "demo", "version": "1.0.0"},
                                "1.1.0": {"name": "demo", "version": "1.1.0", "peerDependencies": {"new-peer": "^1"},
                                    "peerDependenciesMeta": {"new-peer": {"optional": True}}}}}}}
                        async def plan():
                            response = await session.call_tool("get_upgrade_plan", {"project_path": str(root), "workspace_request": request})
                            return response.structured_content
                        partial = await plan()
                        self.assertTrue(partial["ok"], partial)
                        self.assertEqual(partial["constraintModel"]["status"], "SAT_IN_MODELED_DOMAIN")
                        self.assertEqual(partial["constraintModel"]["domain"]["evidenceCoverage"], "PARTIAL")
                        details = partial["details"]
                        evidence = (await session.call_tool("get_workspace_plan_details", {
                            "plan_id": details["planId"], "request_id": partial["requestId"],
                            "candidate_id": partial["candidateId"], "snapshot_sha256": details["snapshotSha256"],
                            "owner": "packages/app", "section": "dependencies"})).structured_content
                        self.assertTrue(evidence["ok"], evidence)
                        request["targets"][0]["exactTarget"] = "1.1.0"
                        exact = await plan()
                        self.assertEqual(exact["constraintModel"]["status"], "UNKNOWN")
                        self.assertIsNone(exact["candidateId"])
                        request["schemaVersion"] = 99
                        self.assertEqual((await plan())["error"]["code"], "INVALID_WORKSPACE_REQUEST_VERSION")
            asyncio.run(scenario())


if __name__ == "__main__":
    unittest.main()
