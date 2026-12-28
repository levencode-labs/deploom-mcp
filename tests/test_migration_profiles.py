"""Profiles keep explicit candidate selection, syntax and diagnostic inference separate."""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from deploom_mcp.failure_diagnosis import diagnose_local_upgrade_failures
from deploom_mcp.workspace_migration_card import describe_requested_migrations


def query(package, before, after, **scope):
    return {"package": package, "from_version": before, "to_version": after, **scope}


class MigrationProfileTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.project = Path(temp.name).resolve() / "project"
        self.project.mkdir()
        state = patch("deploom_mcp.workspace_impact.configured_state_root", return_value=self.project.parent / "state")
        state.start()
        self.addCleanup(state.stop)
        self.write("package.json", '{"workspaces":["packages/*"],"overrides":{"react":"$react"}}')
        self.write("package-lock.json", "{unreadable lock")
        self.write("packages/app/package.json", '{"dependencies":{"react":"^18.2.0","react-dom":"^18.2.0"}}')
        self.write("packages/other/package.json", '{"dependencies":{"react-dom":"^18.2.0"}}')

    def write(self, name, content):
        path = self.project / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")

    @unittest.skipUnless(os.environ.get("DEPLOOM_MCP_TYPESCRIPT_PATH"), "requires the pinned host parser")
    def test_exact_profiles_localize_legacy_usage_and_link_applicable_codemods(self):
        requests = [query("react", "18.2.0", "19.2.0", owner="packages/app"),
                    query("react-dom", "18.2.0", "19.2.0", owner="packages/app"),
                    query("vite", "6.4.0", "7.0.0", owner="packages/app")]
        for index in range(13):
            self.write(f"packages/app/src/a{index:02}.tsx", "import React from 'react'; import ReactDOM from 'react-dom/client';")
        self.assertTrue(describe_requested_migrations(self.project, requests)["ok"])
        for index in range(13, 18):
            self.write(f"packages/app/src/a{index:02}.tsx", "import React from 'react'; import ReactDOM from 'react-dom/client';")
        self.write("packages/app/src/z-mount.tsx",
                   "import * as DOM from 'react-dom'; DOM.hydrate(app, mount);"
                   "import {act as update} from 'react-dom/test-utils'; update(run);"
                   "import {findDOMNode as find} from 'react-dom'; find(widget);")
        self.write("packages/app/src/z-old.ts", "import {createFactory as make} from 'react'; make('button');")
        self.write("packages/app/tsconfig.json", '{"compilerOptions":{"jsx":"react"}}')
        self.write("packages/app/vite.config.ts",
                   "import {defineConfig, splitVendorChunkPlugin as vendor} from 'vite';"
                   "export default defineConfig({plugins:[vendor()],css:{preprocessorOptions:{scss:{api:'legacy'}}}});")
        self.write("packages/other/entry.js", "import {render} from 'react-dom'; render(app, mount);")
        with patch("socket.getaddrinfo", side_effect=AssertionError("Must remain offline")):
            answer = describe_requested_migrations(self.project, requests)
        self.assertTrue(answer["ok"], answer)
        self.assertEqual(answer["selection"], "REQUESTED_NOT_LOCK_VERIFIED")
        self.assertEqual(answer["status"], "AVAILABLE")
        self.assertEqual(answer["projectImpact"]["evidenceMetrics"]["httpTransactions"], 0)
        rows = {row["package"]: row for row in answer["projectImpact"]["transitions"]}
        react, dom, vite = (rows[name] for name in ("react", "react-dom", "vite"))
        expected = {
            "react": {"react-create-factory", "react-classic-jsx"},
            "react-dom": {"react-dom-hydrate", "react-dom-find-dom-node", "react-dom-test-act"},
            "vite": {"vite-split-vendor-chunks", "vite-sass-legacy-api"},
        }
        for row in (react, dom, vite):
            plan = row["migrationPlan"]
            self.assertEqual({repair["id"] for repair in plan["repairs"]}, expected[row["package"]])
            self.assertEqual(plan["verification"]["status"], "NOT_RUN")
            for repair in plan["repairs"]:
                for matched in repair["matchedPatterns"]:
                    self.assertTrue(row["matchedPatterns"][matched]["path"].startswith("packages/app/"))
        self.assertEqual({codemod["id"] for codemod in dom["availableCodemods"]},
                         {"react/19/replace-reactdom-render", "react/19/replace-act-import"})
        self.assertEqual(dom["migrationPlan"]["scope"], "PARTIAL_OR_UNAVAILABLE")
        self.assertEqual(vite["dependencyOwners"], [])
        self.assertEqual(vite["requestedOwners"], ["packages/app"])
        self.assertNotIn("recipePatchPreviews", answer["projectImpact"])
        self.assertEqual((self.project / "package-lock.json").read_text(), "{unreadable lock")

    @unittest.skipUnless(os.environ.get("DEPLOOM_MCP_TYPESCRIPT_PATH"), "requires the pinned host parser")
    def test_modern_entry_and_wrong_transition_do_not_suggest_a_repair(self):
        self.write("packages/app/index.ts", "import {createRoot} from 'react-dom/client'; createRoot(container).render(app);")
        self.write("packages/app/tsconfig.json", '{"compilerOptions":{"jsx":"react-jsx"}}')
        app = "packages/app"
        result = describe_requested_migrations(
            self.project, [query("react-dom", "18.2.0", "19.0.0", owner=app),
                           query("react", "18.2.0", "18.3.1", owner=app)],
        )
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["status"], "PARTIAL")
        dom, react = result["projectImpact"]["transitions"]
        self.assertEqual(dom["migrationPlan"]["repairs"], [])
        self.assertEqual(dom["availableCodemods"], [])
        self.assertNotIn("migrationPlan", react)

    @unittest.skipUnless(os.environ.get("DEPLOOM_MCP_TYPESCRIPT_PATH"), "requires the pinned host parser")
    def test_requested_discovery_prefilters_unrelated_files_with_honest_coverage(self):
        self.write("packages/app/a.ts", "import {render} from 'react-dom'; render(app, mount);")
        for index in range(110):
            self.write(f"packages/app/z{index:03}.ts", "export const apple = 1;")
        result = describe_requested_migrations(self.project, [query("react-dom", "18.2.0", "19.0.0", owner="packages/app")])
        self.assertTrue(result["ok"], result)
        coverage = result["projectImpact"]["coverage"]
        self.assertEqual(coverage["status"], "UNKNOWN")
        self.assertIs(coverage["files"]["enumerationComplete"], True)
        self.assertEqual(coverage["files"]["eligible"], 111)
        self.assertEqual(coverage["files"]["prefilteredFiles"], 110)
        self.assertEqual(coverage["files"]["scanned"], 1)
        plan = result["projectImpact"]["transitions"][0]["migrationPlan"]
        self.assertEqual(plan["scope"], "PARTIAL_OR_UNAVAILABLE")
        self.assertEqual([repair["id"] for repair in plan["repairs"]], ["react-dom-render"])

    @unittest.skipUnless(os.environ.get("DEPLOOM_MCP_TYPESCRIPT_PATH"), "requires the pinned host parser")
    def test_undiscovered_workspace_is_not_a_root_repair(self):
        self.write("package.json", '{"workspaces":["packages/**"],"dependencies":{"react-dom":"^18"}}')
        self.write("packages/other/entry.js", "import {render} from 'react-dom'; render(app, mount);")
        result = describe_requested_migrations(self.project, [query("react-dom", "18.2.0", "19.0.0")])
        impact = result["projectImpact"]
        self.assertEqual(impact["coverage"]["reason"], "WORKSPACE_OWNERSHIP_UNPROVEN")
        self.assertIn("packages/other/entry.js", impact["unassignedFiles"])
        row, = impact["transitions"]
        self.assertEqual(row["affectedWorkspaces"], [])
        self.assertEqual(row["migrationPlan"]["repairs"], [])
        self.assertEqual(row["availableCodemods"], [])

    def test_legacy_cards_do_not_read_another_package_as_root_code(self):
        for folder in ("src", "tests"):
            self.write(folder + "/package.json", json.dumps({"name": folder}))
        self.write("src/main.cjs", "const strip = require('strip-json-comments');")
        self.write("tests/.eslintrc.json", '{"env":{"mocha":true}}')
        self.write(".eslintrc.json", "{}")
        self.write("root.cjs", "const strip = require('strip-json-comments');")
        for patterns in (["src", "tests"], ["src", "tests", "examples/**"]):
            self.write("package.json", json.dumps({"workspaces": patterns}))
            result = describe_requested_migrations(self.project, [
                query("strip-json-comments", "3.1.1", "5.0.0"), query("eslint", "8.57.1", "9.0.0")])
            strip, eslint = result["transitions"]
            self.assertEqual([o["path"] for o in strip["observations"]], ["root.cjs"])
            self.assertEqual(strip["localObservation"], "PARTIAL")
            self.assertEqual(eslint["nestedTestConfigObservations"], [])

    def test_requested_input_validation_rejects_versions_and_unsafe_owners(self):
        for row in (query("react", "^18", "19.0.0"), query("react", "18.2.0", "18.2.0"),
                    query("react", "18.2.0", "19.0.0", owner="../outside")):
            self.assertEqual(describe_requested_migrations(self.project, [row])["error"]["code"],
                             "INVALID_MIGRATION_TRANSITIONS")

    def test_local_diagnostics_link_context_and_never_return_log_content(self):
        self.write("diagnostics.log", '\x1b[31mC:/private/secret.ts(7,2): error TS2305:\x1b[0m '
                                      'Module "react-dom" has no exported member "render". TOKEN=hidden\n'
                                      'src/Unrelated.ts:1:2 - error TS2305: Module "private" has no exported member "render".\n'
                                      'error TS2345: private argument details\n'
                                      'node: Vite requires Node.js version 20.19+ or 22.12+.\n'
                                      'src/vite.mjs (2:1): "splitVendorChunkPlugin" is not exported by "node_modules/vite/dist/node/index.js"')
        transitions = [query("react-dom", "18.2.0", "19.0.0"), query("vite", "6.4.0", "7.0.0")]
        with patch("socket.getaddrinfo", side_effect=AssertionError("Must remain offline")):
            result = diagnose_local_upgrade_failures(self.project, "build", "diagnostics.log", transitions=transitions)
        self.assertTrue(result["ok"], result)
        self.assertEqual([row["signature"] for row in result["diagnostics"]],
                         ["TS2305", "TS2305", "TS2345", "VITE_NODE_VERSION", "VITE_BUILD_MISSING_EXPORT"])
        hints = [row["transitionHints"] for row in result["diagnostics"]]
        self.assertEqual(hints[0][0]["repairId"], "react-dom-render")
        self.assertEqual(hints[0][0]["transitionIndex"], 0)
        self.assertEqual(hints[1:3], [[], []])
        self.assertEqual(hints[3][0]["status"], "CHECK_PREREQUISITE")
        self.assertEqual(hints[4][0]["repairId"], "vite-split-vendor-chunks")
        self.assertEqual(hints[4][0]["transitionIndex"], 1)
        self.assertNotRegex(json.dumps(result), "private|hidden|diagnostics.log|secret.ts")
        self.assertFalse(diagnose_local_upgrade_failures(self.project, "build", "../outside.log")["ok"])
        self.write("large.log", "x" * (512 * 1024 + 1))
        self.assertEqual(diagnose_local_upgrade_failures(self.project, "build", "large.log")["error"]["code"],
                         "WORKSPACE_INPUT_LIMIT")
