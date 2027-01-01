"""Opt-in review sites carry no origin, applicability or failure claim."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

from deploom_mcp import migration_usage

PARSER = Path(os.environ.get("DEPLOOM_MCP_TYPESCRIPT_PATH", "/parser-unconfigured"))
PACKAGES = ["axios", "@tanstack/react-query", "@playwright/test"]
FORMS = {"POSITIONAL_ARRAY_KEY", "REPLACE_REQUEST_HEADERS", "PAGE_ACCESSIBILITY_SNAPSHOT"}
IMPORTS = """
import http from 'axios';
import {useQuery as q, QueryClient as Client} from '@tanstack/react-query';
import { test as it } from '@playwright/test';
const api = http.create(), client = new Client();
"""
RISK = """
q(['private-value'], fn);
client.fetchQuery(['private-value'], fn);
api.interceptors.request.use(c => { c.headers = {hidden:'private-value'}; return c; });
it('private-value', async ({page: p}) => p.accessibility.snapshot());
"""


@unittest.skipUnless(PARSER.is_file(), "requires pinned TypeScript")
class MigrationSiteTests(unittest.TestCase):
    def parse(self, body, *, enabled=True, extras=()):
        with tempfile.TemporaryDirectory() as work:
            payload = Path(work) / "input.json"
            payload.write_text(json.dumps({"packages": PACKAGES, "jsx": enabled, "files": [
                {"path": "src/main.ts", "text": IMPORTS + body}, *extras]}))
            result = subprocess.check_output(
                ["node", str(Path(migration_usage.__file__).with_suffix(".cjs")), str(PARSER), str(payload)],
                timeout=15)
        self.assertNotIn(b"private-value", result)
        response = json.loads(result)
        self.assertFalse(response["projectImportsResolved"])
        self.assertFalse(response["sourceEvaluationPerformed"])
        self.assertEqual(0, response["parseErrors"])
        sites = [r for r in response["observations"] if r["form"] in FORMS]
        for site in sites:
            self.assertIs(site["executionOrUseProven"], False)
            self.assertEqual("UNKNOWN", site["semanticApplicability"])
        return [r["form"] for r in sites]

    def test_explicit_syntax_sites_and_opt_out(self):
        self.assertCountEqual([*FORMS, "POSITIONAL_ARRAY_KEY"], self.parse(RISK))
        self.assertEqual([], self.parse(RISK, enabled=False))
        self.assertEqual([], self.parse(RISK, extras=[
            {"path": "tsconfig.json", "text": '{"compilerOptions":{"paths":{"a":["b"]}}}'}]))

    def test_repaired_rest_and_shadowed_forms_abstain(self):
        self.assertEqual([], self.parse("""
q({queryKey:['a'],queryFn:fn});
client.fetchQuery({queryKey:['a'],queryFn:fn});
api.interceptors.request.use(c => { c.headers.set('x','y'); return c; });
api.interceptors.request.use((...args) => { args.headers = {}; });
api.interceptors.request.use(c => { function nested(c){c.headers={}} return c; });
it('a', async ({page:p}) => p.locator('main').ariaSnapshot());
it('b', async ({page}) => { function nested(page){page.accessibility.snapshot()} });
it('c', async (...{page}) => page.accessibility.snapshot());
function shadow(q,api,it,client){""" + RISK + " }"))

    def test_specific_sites_survive_generic_call_saturation_with_a_bound(self):
        self.assertEqual(["POSITIONAL_ARRAY_KEY"] * 8,
                         self.parse("q({queryKey:[]});" * 17 + "q([],fn);" * 12))

    def test_workspace_replacement_report_keeps_only_site_metadata(self):
        from unittest.mock import patch
        from deploom_mcp.workspace_edits import _replacement_impact

        with tempfile.TemporaryDirectory() as work:
            root = Path(work).resolve()
            project = root / "project"
            project.mkdir()
            (project / "main.ts").write_text(IMPORTS + RISK, encoding="utf-8")
            with patch.dict(os.environ, DEPLOOM_MCP_STATE_DIR=str(root / "state")):
                report = _replacement_impact(project, PACKAGES)
        self.assertEqual("SYNTAX_ONLY", report["authority"])
        self.assertNotIn("private-value", json.dumps(report))
        sites = [s for pkg in report["packages"] for s in pkg["sites"] if s["form"] in FORMS]
        self.assertCountEqual([*FORMS, "POSITIONAL_ARRAY_KEY"], [s["form"] for s in sites], report)
        self.assertTrue(all(set(s) == {"path", "line", "form"} for s in sites))
