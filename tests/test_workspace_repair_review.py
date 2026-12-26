"""Local migration advice needs both a bound lock and a specific site."""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from deploom_mcp import workspace_impact as impact
from deploom_mcp.goal_contract import canonical_digest
from deploom_mcp.migration_usage import _buffer_profile
from deploom_mcp.workspace_inventory import observe_npm_workspace
from deploom_mcp.workspace_repair_review import BUFFER, RENDER, current_inputs, repair_review

PARSER = Path(os.environ.get("DEPLOOM_MCP_TYPESCRIPT_PATH", ""))
LIB = Path(os.environ.get("DEPLOOM_MCP_TS59_LIB", ""))
CONFIG = {"compilerOptions": {"target": "ES2022", "module": "ESNext", "strict": True,
          "lib": ["ES2022", "DOM"], "types": [], "noEmit": True, "skipLibCheck": False}, "files": ["entry.ts"]}


class RepairReviewTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.project = self.root / "project"
        self.project.mkdir()
        self.state = self.root / "state"

    def baseline(self, pair):
        name, before, after = pair
        slot = "node_modules/" + name
        manifest = {"name": "sample", "version": "1.0.0", "dependencies": {name: before}}
        lock = {"lockfileVersion": 3, "packages": {"": manifest, slot: {"version": before},
                "node_modules/other/" + slot: {"version": before}}}
        (self.project / "package.json").write_text(json.dumps(manifest), encoding="utf-8")
        (self.project / "package-lock.json").write_text(json.dumps(lock), encoding="utf-8")
        identity = observe_npm_workspace(self.project, allow_root_only=True)["identity"]
        self.digest = canonical_digest(identity)
        self.item = {"declaration": [".", "dependencies", name], "baselineLock": [slot, before], "selectedVersion": after}

    def scan(self, source):
        (self.project / "entry.ts").write_text(source, encoding="utf-8")
        with patch.object(impact, "configured_state_root", return_value=self.state), patch.object(
                impact, "knowledge_directory", return_value=self.state / "records"), patch.dict(
                os.environ, {"DEPLOOM_MCP_MIGRATION_OFFLINE": "1"}):
            result = impact.build_project_impact(self.project, [self.item], ["."], self.digest)
        row, = result["transitions"]
        review = row["repairReview"]
        self.assertFalse(review["required"])
        self.assertEqual(review["verification"], "NOT_RUN")
        self.assertEqual(review["authority"], "RECOMMENDATION_ONLY")
        if review["status"] == "REVIEW_REQUIRED":
            self.assertEqual(review["locations"][0]["path"], "entry.ts")
            if review["id"] == "typescript-dom-buffer":
                self.assertNotIn("entry.ts", row["affectedFiles"])
            self.assertTrue(review["suggestedCheck"])
        else:
            self.assertNotIn("suggestedAction", review)
            self.assertFalse(review["locations"])
        return review

    def test_digest_and_nearest_instance_both_matter(self):
        self.baseline(RENDER)
        self.assertIn((RENDER, "."), current_inputs(self.project, [self.item], self.digest))
        self.assertFalse(current_inputs(self.project, [self.item], "0" * 64))
        self.item["baselineLock"][0] = "node_modules/other/node_modules/react-dom"
        self.assertFalse(current_inputs(self.project, [self.item], self.digest))

    def test_library_replacement_in_the_lock_disables_builtin_dom_assumptions(self):
        self.baseline(BUFFER)
        path = self.project / "package-lock.json"
        lock = json.loads(path.read_bytes())
        lock["packages"]["node_modules/@typescript/lib-dom"] = {"name": "@types/web", "version": "0.0.200"}
        path.write_text(json.dumps(lock), encoding="utf-8")
        identity = observe_npm_workspace(self.project, allow_root_only=True)["identity"]
        self.assertFalse(current_inputs(self.project, [self.item], canonical_digest(identity)))

    def test_incomplete_or_ambiguous_never_suggests_edits(self):
        rows = [dict(form="API_CALL", directImport=True, knownImportedSymbols=["render"], specifier="react-dom")]
        complete = dict(status="OBSERVED_SYNTAX_ONLY", fileManifestDigest="x")
        for owners, data, omitted in [
            ({"."}, dict(complete, status="UNKNOWN"), 0), ({"."}, complete, 1),
            ({"."}, dict(complete, localCoverage={"unresolvedAliases": 1}), 0), ({".", "child"}, complete, 0),
        ]:
            result = repair_review(RENDER, owners, {(RENDER, "."): {"path": "x"}}, rows, data, omitted)
            self.assertEqual(result["status"], "UNKNOWN")
            self.assertNotIn("suggestedAction", result)

    def test_profile_requires_explicit_host_and_exact_config(self):
        files = [{"path": "tsconfig.json", "text": json.dumps(CONFIG)}, {"path": "entry.ts"}]
        for folder in ("", "relative", str(self.project)):
            with patch.dict(os.environ, {"DEPLOOM_MCP_TS59_LIB": folder}):
                self.assertIsNone(_buffer_profile(files, self.project))
        with patch.dict(os.environ, {"DEPLOOM_MCP_TS59_LIB": str(self.root)}):
            self.assertEqual(_buffer_profile(files, self.project)["entry"], "entry.ts")
            files[0]["text"] = json.dumps(dict(CONFIG, extends="./base"))
            self.assertIsNone(_buffer_profile(files, self.project))

    @unittest.skipUnless(PARSER.is_file(), "needs the pinned host parser")
    def test_react_scope_and_reused_source_cache(self):
        self.baseline(RENDER)
        source = "import {render as mount} from 'react-dom';\nmount(el, container);\n"
        match = self.scan(source)
        self.assertEqual(match["status"], "REVIEW_REQUIRED")
        self.assertEqual(match["locations"][0]["line"], 2)
        self.digest = "0" * 64
        self.assertEqual(self.scan(source)["reason"], "BASELINE_UNPROVEN")
        self.baseline(RENDER)
        self.assertEqual(self.scan("const o = {render(){}}; o.render();")["status"], "NOT_OBSERVED_IN_SCOPE")
        self.assertEqual(self.scan("export {render} from 'react-dom';")["status"], "UNKNOWN")
        (self.project / "barrel.ts").write_text(
            "import {render} from 'react-dom'; export {render as mount};", encoding="utf-8")
        barrel = self.scan("import {mount} from './barrel'; mount(el, container);")
        self.assertEqual(barrel["reason"], "UNRESOLVED_REEXPORT")
        for code, consumer in (
            ("import {render} from 'react-dom'; export const mount = render;", "{mount}"),
            ("import DOM from 'react-dom'; export default DOM.render;", "mount"),
        ):
            (self.project / "barrel.ts").write_text(code, encoding="utf-8")
            self.assertEqual(self.scan(f"import {consumer} from './barrel'; mount(el, node);")["status"], "UNKNOWN")

    @unittest.skipUnless(PARSER.is_file() and (LIB / "lib.dom.d.ts").is_file(), "needs TypeScript DOM profile")
    def test_types_and_untrusted_or_missing_profile(self):
        self.baseline(BUFFER)
        (self.project / "tsconfig.json").write_text(json.dumps(CONFIG), encoding="utf-8")
        source = "declare function send(b: BufferSource): void;\ndeclare let b: Uint8Array<ArrayBufferLike>;\nsend(b);"
        match = self.scan(source)
        self.assertEqual(match["status"], "REVIEW_REQUIRED")
        self.assertEqual(match["locations"][0]["line"], 3)
        self.assertEqual(self.scan(source.replace("ArrayBufferLike", "ArrayBuffer"))["status"], "NOT_OBSERVED_IN_SCOPE")
        self.assertEqual(self.scan("// @ts-nocheck\n" + source)["status"], "UNKNOWN")
        for folder in ("", str(self.root)):
            with patch.dict(os.environ, {"DEPLOOM_MCP_TS59_LIB": folder}):
                self.assertEqual(self.scan(source)["status"], "UNKNOWN")
