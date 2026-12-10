import hashlib
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from deploom_mcp.workspace_impact import build_project_impact
from deploom_mcp.workspace_recipes import Edit, patch_preview, preview_recipe_patches, snapshot_recipe_peer


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def target(package, before, after, **evidence):
    return {"declaration": [".", "dependencies", package], "baselineLock": [f"node_modules/{package}", before],
            "selectedVersion": after, **evidence}


class RecipePatchTests(unittest.TestCase):
    def test_byte_preflight_rejects_stale_conflicting_wrong_span_and_wrong_postimage(self):
        old, new = b"abcdef", b"abXYef"
        edit = Edit(2, 4, "cd", "XY")
        self.assertEqual(patch_preview(old, sha(old), [edit], sha(new)),
                         {"status": "PREVIEW_ONLY", "afterSha256": sha(new)})
        self.assertEqual(patch_preview(new, sha(old), [edit], sha(new))["status"], "ALREADY_APPLIED")
        self.assertEqual(patch_preview(b"abcdeF", sha(old), [edit], sha(new))["status"], "STALE")
        for edits in ([edit, Edit(3, 5, "de", "zz")], [Edit(2, 4, "de", "zz")], [edit, edit]):
            self.assertEqual(patch_preview(old, sha(old), edits)["status"], "CONFLICT")
        self.assertEqual(patch_preview(old, sha(old), [edit], sha(b"wrong"))["status"], "CONFLICT")

    def test_planning_preview_fails_closed_on_mutation_and_different_observation_hashes(self):
        with tempfile.TemporaryDirectory() as temp:
            project = Path(temp).resolve()
            project.joinpath("entry.js").write_bytes(b"moved")
            row = {"beforeSha256": sha(b"before")}
            candidates = {"entry.js": [("example", row)]}
            self.assertEqual(preview_recipe_patches(project, candidates, time.monotonic() + 5)[0]["status"], "STALE")
            candidates["entry.js"].append(("other", {"beforeSha256": sha(b"other")}))
            self.assertEqual(preview_recipe_patches(project, candidates, time.monotonic() + 5)[0]["status"], "CONFLICT")

    def test_baseline_peer_observation_does_not_fall_through_a_local_link_or_alias(self):
        top = "node_modules/@vitejs/plugin-vue"
        nested = f"packages/app/{top}"
        packages = {top: {"version": "4.5.0"}, nested: {"version": "4.5.0", "link": True}}

        def slots(peer, owner):
            self.assertEqual(peer, "@vitejs/plugin-vue")
            self.assertEqual(owner, "packages/app")
            return nested, top

        args = "vite", "5.0.10", "8.3.8", "packages/app", packages, slots, "a" * 64
        self.assertEqual(snapshot_recipe_peer(*args), {})
        packages[nested] = {"version": "4.5.0", "name": "custom-vue"}
        self.assertEqual(snapshot_recipe_peer(*args), {})
        del packages[nested]
        self.assertEqual(snapshot_recipe_peer(*args), {"recipePeer": {
            "package": "@vitejs/plugin-vue", "version": "4.5.0", "lockEntry": top, "beforeSha256": "a" * 64,
        }})


@unittest.skipUnless(os.environ.get("DEPLOOM_MCP_TYPESCRIPT_PATH"), "requires the pinned host parser")
class TypedWorkspaceRecipeTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.project = Path(temp.name).resolve() / "project"
        self.project.mkdir()
        state = patch("deploom_mcp.workspace_impact.configured_state_root", return_value=self.project.parent / "state")
        state.start()
        self.addCleanup(state.stop)

    def inspect(self, *targets):
        return build_project_impact(self.project, targets, ["."], "f" * 64)

    def write(self, name, text):
        raw = text.encode("utf-8")
        (self.project / name).write_bytes(raw)
        return raw

    def test_exact_recipe_catalog_localizes_all_predicate_types(self):
        self.write("setup.ts", "import '@testing-library/jest-dom/extend-expect';\n"
                               "import label from 'date-fns/formatDistanceStrict';")
        self.write("usage.cjs", "const ns = require('msw'); const handlers = ns; handlers.rest.get('/');\n"
                                "const {format: render} = require('prettier'); render(text);\n"
                                "const chalk = require('chalk'); chalk.cyan('hello');")
        self.write("tsconfig.json", '{"compilerOptions":{"baseUrl":"."}}')
        self.write("jest.config.mjs", "export default {testEnvironment: 'jsdom'};")
        self.write("entry-server.ts", "import Router from 'vue-router';\nimport {createRenderer} from 'vue-server-renderer';")
        self.write("entry-client.ts", "import Router from 'vue-router';\n"
                                      "import {ApolloProvider, useQuery} from '@apollo/client';")

        first_targets = (
            target("@testing-library/jest-dom", "5.17.0", "6.1.5"), target("date-fns", "2.30.0", "3.6.0"),
            target("msw", "1.3.0", "2.13.4"), target("prettier", "2.8.8", "3.0.0"),
            target("typescript", "5.9.2", "6.0.3"), target("chalk", "4.1.2", "5.6.2"),
            target("jest", "27.5.1", "28.1.3"), target("vue-router", "3.6.5", "4.5.1"),
        )
        second_targets = (
            target("vite", "5.0.10", "8.3.8", recipePeer={"package": "@vitejs/plugin-vue", "version": "4.5.0",
                "lockEntry": "node_modules/@vitejs/plugin-vue", "beforeSha256": "f" * 64}),
            target("@apollo/client", "3.9.5", "4.2.10"),
        )
        with_aliases = [impact["typedRecipes"][0]
                        for result in (self.inspect(*first_targets), self.inspect(*second_targets))
                        for impact in result["transitions"]]
        for card in with_aliases:
            with self.subTest(unresolved_alias_recipe=card["id"]):
                self.assertEqual("APPLICABLE" if card["predicate"]["kind"] in {"CONFIG", "PEER"} else "UNKNOWN",
                                 card["status"])
        # Preserve every catalog-positive assertion, with package attribution
        # established in a separate source scope that has no unresolved aliases.
        self.write("tsconfig.json", '{"compilerOptions":{}}')
        without_aliases = [impact["typedRecipes"][0]
                           for result in (self.inspect(*first_targets), self.inspect(*second_targets))
                           for impact in result["transitions"]]
        cards = [old if old["predicate"]["kind"] == "CONFIG" else current
                 for old, current in zip(with_aliases, without_aliases, strict=True)]
        self.assertEqual(len({card["id"] for card in cards}), 10)
        self.assertEqual({card["predicate"]["kind"] for card in cards}, {"IMPORT", "CONFIG", "SYMBOL", "MODULE", "PEER", "SSR"})
        for card in cards:
            with self.subTest(recipe=card["id"]):
                self.assertEqual(card["status"], "APPLICABLE")
                self.assertEqual(card["verificationScope"], "DONOR_ONLY")
                self.assertEqual(card["recipientVerification"], "RECIPIENT_PROBE_REQUIRED")
                self.assertEqual(card["authority"], "RECOMMENDATION_ONLY")
                self.assertEqual(card["checks"][0]["status"], "NOT_RUN")
                self.assertTrue(card["failureLocalization"]["symptomToCheck"])
                self.assertTrue(all(len(row["beforeSha256"]) == 64 for row in card["failureLocalization"]["locations"]))
        ssr = next(card for card in cards if card["predicate"]["kind"] == "SSR")
        self.assertEqual([row["path"] for row in ssr["failureLocalization"]["locations"]], ["entry-server.ts"])

    def test_preview_edits_compose_preserving_BOM_CRLF_unicode_and_alias(self):
        previous = self.write("setup.ts", "\ufeff// \u03a9\r\nimport '@testing-library/jest-dom/extend-expect';\r\n"
                                           'import local from "date-fns/format";\r\n')
        requests = (target("@testing-library/jest-dom", "5.17.0", "6.1.5"), target("date-fns", "2.30.0", "3.6.0"))
        result = self.inspect(*requests)
        preview, = result["recipePatchPreviews"]
        self.assertEqual(preview["status"], "PREVIEW_ONLY")
        self.assertEqual(preview["beforeSha256"], sha(previous))
        self.assertEqual(preview["recipeIds"], ["date-fns3-named-imports", "jest-dom6-entrypoint"])
        self.assertEqual(len(preview["edits"]), 3)
        self.assertEqual(self.project.joinpath("setup.ts").read_bytes(), previous)
        updated = self.write("setup.ts", "\ufeff// \u03a9\r\nimport '@testing-library/jest-dom';\r\n"
                                          'import { format as local } from "date-fns";\r\n')
        self.assertEqual(preview["afterSha256"], sha(updated))
        repeated = self.inspect(*requests)
        self.assertNotIn("recipePatchPreviews", repeated)
        self.assertEqual([row["typedRecipes"][0]["status"] for row in repeated["transitions"]],
                         ["NOT_APPLICABLE", "NOT_APPLICABLE"])

    def test_commonjs_config_uses_the_actual_module_binding(self):
        requested = target("jest", "27.5.1", "28.1.3")
        config = "module.exports = {testEnvironment: 'jsdom'};"
        controls = [
            (config, "APPLICABLE"),
            ("const module = {exports:{}}; " + config, "NOT_APPLICABLE"),
            (config + "module.exports = {testEnvironment: 'node'};", "UNKNOWN"),
        ]
        for source, expected in controls:
            with self.subTest(expected=expected):
                self.write("jest.config.cjs", source)
                recipe, = self.inspect(requested)["transitions"][0]["typedRecipes"]
                self.assertEqual(recipe["status"], expected)

    def test_jest_commonjs_observes_the_final_direct_environment_write(self):
        requested = target("jest", "27.5.1", "28.1.3")
        config = "module.exports = {testEnvironment: 'jsdom'}; "
        controls = [
            (config + "module.exports.testEnvironment = 'node';", "NOT_APPLICABLE"),
            ("module.exports = {}; module.exports.testEnvironment = 'jsdom';", "APPLICABLE"),
            (config + "module.exports.testEnvironment = environment;", "UNKNOWN"),
            (config + "if (conditional) module.exports.testEnvironment = 'node';", "UNKNOWN"),
            (config + "module.exports[key] = 'node';", "UNKNOWN"),
            (config + "Object.assign(module.exports, {testEnvironment: 'node'});", "UNKNOWN"),
            (config + "const exported = module.exports; exported.testEnvironment = 'node';", "UNKNOWN"),
            ("module.exports.testEnvironment = 'node'; " + config, "UNKNOWN"),
            (config + "{ const module = {exports: {}}; module.exports.testEnvironment = 'node'; }", "APPLICABLE"),
        ]
        for source, expected in controls:
            with self.subTest(source=source):
                self.write("jest.config.cjs", source)
                recipe, = self.inspect(requested)["transitions"][0]["typedRecipes"]
                self.assertEqual(recipe["status"], expected)

    def test_vue_ssr_ignores_inline_type_only_markers(self):
        requested = target("vue-router", "3.6.5", "4.5.1")
        controls = [
            ("import {type Renderer} from 'vue-server-renderer';", "NOT_APPLICABLE"),
            ("export {type Renderer} from 'vue-server-renderer';", "NOT_APPLICABLE"),
            ("import {type Renderer, createRenderer} from 'vue-server-renderer';", "APPLICABLE"),
            ("import legacy, {type Renderer} from 'vue-server-renderer';", "APPLICABLE"),
        ]
        for renderer, expected in controls:
            with self.subTest(renderer=renderer):
                self.write("entry-server.ts", "import Router from 'vue-router'; " + renderer)
                recipe, = self.inspect(requested)["transitions"][0]["typedRecipes"]
                self.assertEqual(recipe["status"], expected)

    def test_msw_awaited_literal_import_observes_stable_destructured_symbols(self):
        requested = target("msw", "1.3.0", "2.13.4")
        controls = [
            ("const {rest} = await import('msw'); rest.get('/');", "APPLICABLE"),
            ("const {rest: handlers} = (await (import('msw'))); handlers.get('/');", "APPLICABLE"),
            ("const {http} = await import('msw'); http.get('/');", "NOT_APPLICABLE"),
            ("let {rest} = await import('msw'); rest = local; rest.get('/');", "UNKNOWN"),
            ("const {rest = local} = await import('msw'); rest.get('/');", "UNKNOWN"),
            ("const {rest} = await import(packageName); rest.get('/');", "UNKNOWN"),
        ]
        for source, expected in controls:
            with self.subTest(source=source):
                self.write("handlers.mjs", source)
                recipe, = self.inspect(requested)["transitions"][0]["typedRecipes"]
                self.assertEqual(recipe["status"], expected)

    def test_msw_awaited_literal_import_tracks_namespace_members(self):
        requested = target("msw", "1.3.0", "2.13.4")
        load = "const api = await import('msw'); "
        controls = [
            ("(await import('msw')).rest.get('/');", "APPLICABLE"),
            (load + "api.rest.get('/');", "APPLICABLE"),
            (load + "const handlers = api; handlers['rest'].get('/');", "APPLICABLE"),
            (load + "const {rest} = api; rest.get('/');", "APPLICABLE"),
            ("let api = await import('msw'); api = local; api.rest.get('/');", "UNKNOWN"),
            (load + "api.rest = local; api.rest.get('/');", "UNKNOWN"),
            (load + "api.rest.get = local;", "UNKNOWN"),
            (load + "function handlers(api) { return api.rest.get('/'); }", "NOT_APPLICABLE"),
            (load + "api.http.get('/');", "NOT_APPLICABLE"),
            (load + "const unused = api;", "NOT_APPLICABLE"),
            ("await import('msw'); import('msw');", "NOT_APPLICABLE"),
            (load + "api[key].get('/');", "UNKNOWN"),
            (load + "consume(api);", "UNKNOWN"),
            (load + "export {api as exposed};", "UNKNOWN"),
            (load + "export default api;", "UNKNOWN"),
            ("export const api = await import('msw');", "UNKNOWN"),
            ("function handlers() { return api.rest.get('/'); } " + load + "handlers();", "UNKNOWN"),
            ("consume(await import('msw'));", "UNKNOWN"),
            ("import('msw').then(api => api.rest.get('/'));", "UNKNOWN"),
            ("const promise = import('msw'); const api = await promise; api.rest.get('/');", "UNKNOWN"),
            ("(await import('other')).rest.get('/'); const api = await import('msw/native'); api.rest.get('/');",
             "NOT_APPLICABLE"),
        ]
        for source, expected in controls:
            with self.subTest(source=source):
                self.write("handlers.mjs", source)
                recipe, = self.inspect(requested)["transitions"][0]["typedRecipes"]
                self.assertEqual(recipe["status"], expected)

    def test_negative_and_unknown_observations_remain_distinct(self):
        self.write("entry-client.js", "import Router from 'vue-router';")
        self.write("unrelated-server.ts", "import {createRenderer} from 'vue-server-renderer';")
        self.write("usage.js", "import type {rest} from 'msw';\n"
                               "function factory(require) { return require('chalk'); }")
        self.write("jest.config.mjs", "export default {testEnvironment: 'node'};")
        selected = (target("vue-router", "3.6.5", "4.5.1"), target("msw", "1.3.0", "2.13.4"),
                    target("chalk", "4.1.2", "5.6.2"), target("jest", "27.5.1", "28.1.3"),
                    target("vite", "5.0.10", "8.3.8"), target("date-fns", "2.30.0", "3.5.0"))
        result = self.inspect(*selected)
        states = [row.get("typedRecipes", [{}])[0].get("status") for row in result["transitions"]]
        self.assertEqual(states, ["NOT_APPLICABLE"] * 4 + ["UNKNOWN", None])

        self.write("jest.config.mjs", "export default makeConfig({testEnvironment: 'jsdom'});")
        self.write("usage.js", "const {rest} = require('msw'); rest = unrelated;")
        result = self.inspect(*selected)
        states = [row.get("typedRecipes", [{}])[0].get("status") for row in result["transitions"]]
        self.assertEqual(states, ["UNKNOWN"] * 5 + [None])
        self.assertNotIn("recipePatchPreviews", result)
