"""Real pinned host TypeScript syntax boundary, never project-source execution."""
import hashlib,json,os,tempfile,time,unittest
from pathlib import Path
from unittest.mock import patch
from deploom_mcp.migration_usage import inspect_usage
HOST_PARSER=Path(os.environ.get('DEPLOOM_MCP_TYPESCRIPT_PATH') or Path(__file__).resolve().parents[3]/'desktop/node_modules/typescript/lib/typescript.js')

class MissingParserTests(unittest.TestCase):
    def test_missing_host_parser_is_unknown_not_unused(self):
        with tempfile.TemporaryDirectory() as temp,patch.dict(os.environ,{'DEPLOOM_MCP_TYPESCRIPT_PATH':'','DEPLOOM_MCP_TYPESCRIPT_SHA256':''}):
            result=inspect_usage(Path(temp),['vite'],Path(temp)/'state',deadline=time.monotonic()+5,source_identity='a'*64)
        self.assertEqual(result['status'],'UNKNOWN');self.assertEqual(result['unusedControls'],[])

class InspectionOptionTests(unittest.IsolatedAsyncioTestCase):
    async def test_inspection_is_explicit_and_never_changes_planning_authority(self):
        from deploom_mcp import workspace_edits as edits
        request = dict(schemaVersion=3, goalKind="TARGETED_UPGRADE", responseMode="EDITS", editsStrategy="NATIVE_INTENT")
        blocked = dict(ok=False, error={"code": "HELD_LOCK_PROVIDER_CHANGED"}, inventoryDigest="a"*64,
                       executionReady=False, applyAuthorized=False)
        with patch.object(edits, "_plan_native_intent", side_effect=lambda *args: blocked.copy()) as plan, \
                patch.object(edits, "_replacement_impact", return_value={"status": "UNKNOWN"}) as inspect:
            for invalid in [None, [], ["a"]*2, "a", ["../a"], [{}], ["a","b","c","d"]]:
                result = await edits.plan_workspace_edits(".", dict(request, inspectPackages=invalid))
                self.assertEqual(result["error"]["code"], "INVALID_INSPECT_PACKAGES")
            plan.assert_not_called()
            self.assertEqual(await edits.plan_workspace_edits(".", request), blocked)
            inspect.assert_not_called()
            deep = dict(request, inspectPackages=["@demo/kit"])
            result = await edits.plan_workspace_edits(".", deep)
            plan.assert_called_with(Path("."), request)
            inspect.assert_called_once_with(Path("."), deep["inspectPackages"])
            self.assertEqual(result, dict(blocked, replacementImpact={"status": "UNKNOWN"}))
            plan.side_effect = lambda *args: {"ok": False, "error": {"code": "INVALID_REQUEST"}}
            self.assertNotIn("replacementImpact", await edits.plan_workspace_edits(".", deep))
            self.assertEqual(inspect.call_count, 1)
            stripped = {"ok": False, "error": {"code": "NATIVE_INTENT_BASELINE_ARTIFACT_UNPROVEN"}}
            plan.side_effect = lambda *args: stripped.copy()
            self.assertEqual(await edits.plan_workspace_edits(".", deep),
                             dict(stripped, replacementImpact={"status": "UNKNOWN"}))


@unittest.skipUnless(HOST_PARSER.is_file(),'requires explicitly configured existing host TypeScript6.0.3; unavailable means production UNKNOWN')
class ActualTypeScriptBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup);self.root=Path(self.temp.name);self.project=self.root/'project';self.project.mkdir();self.state=self.root/'state'
        self.sha=hashlib.sha256(HOST_PARSER.read_bytes()).hexdigest();self.env=patch.dict(os.environ,{'DEPLOOM_MCP_TYPESCRIPT_PATH':str(HOST_PARSER),'DEPLOOM_MCP_TYPESCRIPT_SHA256':self.sha});self.env.start();self.addCleanup(self.env.stop)
    def inspect(self):return inspect_usage(self.project,['strip-json-comments','vite'],self.state,deadline=time.monotonic()+15,source_identity='a'*64)
    def write(self,name,text):p=self.project/name;p.parent.mkdir(parents=True,exist_ok=True);p.write_text(text,encoding='utf-8')
    def test_opt_in_jsx_follows_imports_excludes_shadowed_tags_and_values(self):
        from deploom_mcp.workspace_edits import _replacement_impact
        self.write("editor.tsx", """
            import Box, { Editor as Write, type Hidden } from 'kit';
            import * as UI from 'kit/sub';
            const view = <Box><Write value="private" {...rest} /><UI.Tool open /></Box>;
            const hidden = (Write) => <Write ignored />;
            const wrong = <Hidden />;
            const label = Box['private'];
            import { "private" as Private } from "kit/sub?private";
            const maybe = <Private />;
            export { "private123" } from "kit";
        """)
        def normal():
            return inspect_usage(self.project, ["kit"], self.state, deadline=time.monotonic()+15,
                                 source_identity=None, sample=True)
        before = normal()
        from deploom_mcp.migration_usage import syntax_cache
        with patch.dict(os.environ, {"DEPLOOM_MCP_STATE_DIR": str(self.state)}), \
                patch.object(syntax_cache, "select", side_effect=AssertionError), \
                patch.object(syntax_cache, "remember", side_effect=AssertionError):
            result = _replacement_impact(self.project, ["kit", "indirect"])
        self.assertNotIn("private", json.dumps(result))
        first, second = result["packages"]
        self.assertEqual(second["filesObserved"], 0)
        self.assertEqual(first["filesObserved"], 1)
        self.assertEqual([(x["component"], x["props"], x["spread"]) for x in first["sites"]
                          if x["form"] == "JSX_COMPONENT"],
                         [("default", [], False), ("Editor", ["value"], True), ("Tool", ["open"], False)])
        self.assertEqual(before["observations"], normal()["observations"])
        self.assertFalse(any(x["form"] == "JSX_COMPONENT" for x in before["observations"]))

    def test_incremental_cache_reparses_changed_bindings_configs_and_paths(self):
        from deploom_mcp import migration_usage as usage
        self.write('a.cjs', "const v = require('vite'); v.build();")
        self.write('b.js', "import strip from 'strip-json-comments';")
        self.write('tool.json', '{"mode":"old"}')
        real = usage.run_process
        batches = []

        def trace(args, **kwargs):
            if os.name == "posix":
                self.assertEqual(Path(args[-1]).stat().st_mode & 0o077, 0)
            inp = json.loads(Path(args[-1]).read_bytes())
            batches.append([row['path'] for row in inp['files']])
            return real(args, **kwargs)

        def inspect(selectors):
            import re
            return usage.inspect_usage(self.project, ['strip-json-comments', 'vite'], self.state,
                                       deadline=time.monotonic() + 20, source_identity='identity',
                                       config_keys=[(re.compile(r'tool[.]json'), 'vite', selectors)])

        with patch.object(usage, 'run_process', side_effect=trace):
            first = inspect(['mode'])
            with patch.object(usage, '_node_digest', wraps=usage._node_digest) as toolchain:
                self.assertEqual(inspect(['mode'])['observations'], first['observations'])
                toolchain.assert_called_once()
            self.assertEqual(batches, [['a.cjs', 'b.js', 'tool.json']])
            (self.project / 'b.js').rename(self.project / 'c.js')
            changed = inspect(['other'])
            self.assertEqual(batches[-1], ['c.js', 'tool.json'])
            self.assertFalse(any(row['path'] == 'b.js' for row in changed['observations']))
            (self.project / 'c.js').unlink()
            after = inspect(['other'])
            self.assertFalse(any(row['path'] == 'c.js' for row in after['observations']))
            self.assertNotEqual(after['fileManifestDigest'], changed['fileManifestDigest'])
            self.assertEqual(len(batches), 2)
            self.write('a.cjs', "let v = require('vite'); v = other; v.build();")
            changed_binding = inspect(['other'])
            self.assertEqual(batches[-1], ['a.cjs'])
            self.assertFalse(any(row.get('knownImportedSymbols') == ['build'] for row in changed_binding['observations']))

    def test_incremental_partial_output_cap_falls_back_to_full_order(self):
        from deploom_mcp import migration_usage as usage

        packages = ['alpha', 'beta', 'gamma']
        self.write('a.ts', ''.join(f"import '{name}';\n" * 16 for name in packages))
        self.write('b.ts', 'export const value = 1;')
        real = usage.run_process
        batches = []

        def trace(args, **kwargs):
            payload = json.loads(Path(args[-1]).read_bytes())
            observed = real(args, **kwargs)
            self.assertEqual(kwargs['max_output_bytes'], 65536)
            self.assertLessEqual(kwargs['timeout'], 10)
            batches.append(([row['path'] for row in payload['files']], len(observed.stdout.encode('utf-8'))))
            return observed

        def inspect():
            return usage.inspect_usage(self.project, packages, self.state,
                                       deadline=time.monotonic() + 20, source_identity='synthetic')

        with patch.object(usage, 'run_process', side_effect=trace):
            warm = inspect()
            self.assertEqual(warm['status'], 'OBSERVED_SYNTAX_ONLY')
            self.assertEqual(len(warm['observations']), 48)
            self.assertEqual([paths for paths, _ in batches], [['a.ts', 'b.ts']])
            members = ','.join(f'v{index:02d}' + 'x' * 77 for index in range(12))
            self.write('b.ts', ''.join(
                f"import {{{members}}} from '{name}/" + 'z' * 229 + "';\n"
                for name in packages for _ in range(16)
            ))
            batches.clear()
            result = inspect()
            self.assertEqual(batches[0], (['b.ts'], 65536))
            self.assertEqual(result['reason'], 'PARTIAL_OR_DYNAMIC_SCOPE')
            self.assertEqual([paths for paths, _ in batches], [['b.ts'], ['a.ts', 'b.ts']])
            self.assertLess(batches[-1][1], 65536)
            with patch.object(usage.syntax_cache, 'select', side_effect=lambda files, *_: ({}, {}, files)):
                reference = inspect()
        self.assertEqual(result['status'], 'UNKNOWN')
        self.assertEqual(len(result['observations']), 48)
        self.assertEqual(result['observations'], reference['observations'])
        self.assertEqual(result['localCoverage'], reference['localCoverage'])
        self.assertEqual(result['localCoverage']['omittedObservations'], 48)
        self.assertEqual(result['localCoverage']['omittedSymbols'], 0)
        self.assertEqual(result['fileManifestDigest'], reference['fileManifestDigest'])
        self.assertFalse(list(self.state.glob('migration-usage-input-*')))

    def test_incremental_fallback_preserves_full_failure_and_absolute_deadline(self):
        from deploom_mcp import migration_usage as usage
        from deploom_mcp.process_runner import ProcessRun

        self.write('a.ts', "import 'vite';")
        self.write('b.ts', 'export const value = 1;')
        self.assertEqual(self.inspect()['status'], 'OBSERVED_SYNTAX_ONLY')
        self.write('b.ts', "import 'strip-json-comments';")
        batches = []

        def incomplete(args, **kwargs):
            payload = json.loads(Path(args[-1]).read_bytes())
            paths = [row['path'] for row in payload['files']]
            batches.append(paths)
            return ProcessRun(0, '[]', '') if paths == ['b.ts'] else ProcessRun(7, '', '')

        deadline = time.monotonic() + 20
        with patch.object(usage, 'run_process', side_effect=incomplete), patch.object(
            usage, '_parse_files', wraps=usage._parse_files,
        ) as parser:
            result = usage.inspect_usage(self.project, ['strip-json-comments', 'vite'], self.state,
                                         deadline=deadline, source_identity='synthetic')
        self.assertEqual(batches, [['b.ts'], ['a.ts', 'b.ts']])
        self.assertEqual([call.args[-1] for call in parser.call_args_list], [deadline, deadline])
        self.assertEqual(result['status'], 'UNKNOWN')
        self.assertEqual(result['reason'], 'USAGE_PARSER_INCOMPLETE')
        self.assertEqual(result['observations'], [])

        deadline = time.monotonic() + 20
        failure = usage.GoalContractError('USAGE_DEADLINE')
        with patch.object(usage, '_parse_files', side_effect=failure) as parser:
            result = usage.inspect_usage(self.project, ['strip-json-comments', 'vite'], self.state,
                                         deadline=deadline, source_identity='synthetic')
        parser.assert_called_once()
        self.assertEqual(parser.call_args.args[-1], deadline)
        self.assertEqual(result['reason'], 'USAGE_DEADLINE')

    def test_incremental_cache_revalidates_live_bytes_before_using_hit(self):
        from deploom_mcp import migration_usage as usage
        self.write('entry.js', "import strip from 'strip-json-comments';")
        self.assertEqual(self.inspect()['status'], 'OBSERVED_SYNTAX_ONLY')
        real = usage._read_bytes
        reads = 0

        def mutate(path, *args, **kwargs):
            nonlocal reads
            if Path(path).name == 'entry.js':
                reads += 1
                if reads == 2:
                    self.write('entry.js', 'export const n = 3;')
            return real(path, *args, **kwargs)

        with patch.object(usage, '_read_bytes', side_effect=mutate), patch.object(usage, 'run_process') as run:
            self.assertEqual(self.inspect()['reason'], 'USAGE_SOURCE_CHANGED')
            run.assert_not_called()

    def test_literal_import_require_and_config_observations(self):
        self.write('entry.ts',"import strip from 'strip-json-comments'; const old = require('strip-json-comments'); import {defineConfig as cfg} from 'vite'; export default cfg({css:{preprocessorOptions:{scss:{api:'legacy'}}}});")
        result=self.inspect();forms={r['form'] for r in result['observations']}
        self.assertEqual(result['status'],'OBSERVED_SYNTAX_ONLY');self.assertTrue({'DEFAULT_IMPORT','REQUIRE_LITERAL','VITE_SASS_API_LITERAL'}<=forms)
        self.assertEqual(result['semanticApplicability'],'UNKNOWN');self.assertEqual(result['sourceIdentity'],'a'*64)
        self.assertEqual(result['parser']['sha256'],self.sha);self.assertFalse(list(self.state.glob('migration-usage-input-*')))
    def test_project_source_is_parsed_not_executed(self):
        sentinel=self.root/'MUST_NOT_EXIST'
        self.write('danger.js',"require('node:fs').writeFileSync("+json.dumps(str(sentinel))+",'executed'); throw Error('must not execute'); const x = require('strip-json-comments');")
        result=self.inspect();self.assertFalse(sentinel.exists());self.assertTrue(result['observations'])
    def test_dynamic_import_and_require_are_unknown(self):
        self.write('dynamic.js',"const name = 'strip-json-comments'; const x=require(name); const y=import(name);")
        result=self.inspect();self.assertEqual(result['status'],'UNKNOWN');self.assertEqual(result['localCoverage']['dynamicLoads'],2)
    def test_require_alias_not_invented_unused(self):
        self.write('alias.js',"const load = require; const x=load('strip-json-comments');")
        result=self.inspect();self.assertEqual(result['status'],'UNKNOWN');self.assertEqual(result['localCoverage']['aliasLoads'],1);self.assertEqual(result['unusedControls'],[])
    def test_commonjs_members_follow_lexical_bindings(self):
        self.write('usage.cjs', """
            const V = require('vite');
            const alias = V;
            alias['preview']();
            V.build();
            const {createServer: start} = alias;
            const {resolveConfig: resolve} = require('vite');
            const command = require('vite')['defineConfig'];
            function nested(V, require) {
                V.transform();
                require('vite').loadEnv();
            }
            const Vite = { build() {} };
            Vite.build();
            Vite.require = unrelated; // A property write does not replace the CommonJS loader.
        """)
        result = self.inspect()
        self.assertEqual(result['status'], 'OBSERVED_SYNTAX_ONLY')
        self.assertEqual(
            {(row['form'], symbol) for row in result['observations'] for symbol in row.get('knownImportedSymbols', [])},
            {('REQUIRED_MEMBER_ACCESS', 'preview'), ('REQUIRED_MEMBER_ACCESS', 'build'),
             ('API_CALL', 'preview'), ('API_CALL', 'build'),
             ('REQUIRED_DESTRUCTURE', 'createServer'), ('REQUIRE_LITERAL', 'resolveConfig'),
             ('REQUIRE_LITERAL', 'defineConfig')},
        )

    def test_commonjs_export_write_invalidates_repeated_requires_of_the_same_specifier(self):
        self.write('repeat.cjs', """
            const first = require('vite');
            first.build = localImplementation;
            const again = require('vite');
            again.build();
            const { build: buildAgain } = require('vite');
            require('vite').build();
            require('strip-json-comments').unrelated();
        """)
        result = self.inspect()
        seen = {(row['specifier'], name) for row in result['observations']
                for name in row.get('knownImportedSymbols', [])}
        self.assertEqual(seen, {('strip-json-comments', 'unrelated')})
        self.assertEqual(result['status'], 'UNKNOWN')
        self.assertEqual(result['unusedControls'], [])

    def test_commonjs_does_not_attribute_mutated_bindings_or_write_targets(self):
        self.write('mutation.cjs', """
            let V = require('vite');
            const stable = V;
            ({V} = unrelated);
            V.preview();
            stable.build();
            let {createServer, resolveConfig: configure, loadEnv = fallback} = require('vite');
            ++createServer;
            for (configure of values) {}
            const tools = require('vite');
            const alias = tools;
            alias.defineConfig = custom;
            tools.defineConfig();
            require('vite').transform = custom;
            delete (require('vite')['ssrLoadModule']);
            function nested(require) { require('vite').shadowed(); }
        """)
        result = self.inspect()
        self.assertEqual(result['status'], 'UNKNOWN')
        self.assertEqual(len(result['observations']), 5)
        self.assertTrue(all(row['form'] == 'REQUIRE_LITERAL' for row in result['observations']))
        self.assertTrue(all(row['knownImportedSymbols'] == [] for row in result['observations']))

    def test_assignment_to_global_require_blocks_literal_attribution(self):
        self.write('usage.cjs', "require = bootstrap; require('vite').build();")
        result = self.inspect()
        self.assertEqual(result['observations'], [])
        self.assertEqual(result['status'], 'UNKNOWN')

    def test_nested_spread_config_is_unknown(self):
        self.write('vite.config.js',"import {defineConfig} from 'vite'; export default defineConfig({css:{preprocessorOptions:{scss:{...options,api:'legacy'}}}})")
        result=self.inspect();self.assertEqual(result['status'],'UNKNOWN');self.assertGreater(result['localCoverage']['dynamicConfigs'],0)
    def test_computed_or_callback_config_is_unknown(self):
        self.write('vite.config.js',"import {defineConfig} from 'vite'; export default defineConfig(()=>({css:{}}))")
        result=self.inspect();self.assertEqual(result['status'],'UNKNOWN')
    def test_denied_directory_keeps_coverage_unknown(self):
        def denied_walk(*args,**kwargs):
            kwargs['onerror'](PermissionError('engineering-denied-directory'))
            return iter([])
        with patch('deploom_mcp.migration_usage.os.walk',side_effect=denied_walk):result=self.inspect()
        self.assertEqual(result['status'],'UNKNOWN');self.assertEqual(result['localCoverage']['unreadable'],1)
        self.assertEqual(result['unusedControls'],[])
    def test_no_match_is_only_scoped_absence(self):
        self.write('other.js','export const value=42;')
        result=self.inspect();self.assertEqual(result['status'],'NOT_OBSERVED_SCOPED');self.assertIn('NOT_RUNTIME_OR_WHOLE_PROJECT',result['absenceClaimScope']);self.assertEqual(result['unusedControls'],[])
    def test_unsupported_file_and_parse_errors_remain_unknown(self):
        self.write('component.vue','<script>import x from "vite"</script>');self.write('broken.ts','import { from "vite"')
        result=self.inspect();self.assertEqual(result['status'],'UNKNOWN');self.assertGreater(result['localCoverage']['unsupported'],0);self.assertGreater(result['localCoverage']['parseErrors'],0)
    def test_file_count_limit_keeps_denominator(self):
        for n in range(257):self.write(str(n)+'.js','export const x=1;')
        result=self.inspect();self.assertEqual(result['status'],'UNKNOWN');self.assertEqual(result['localCoverage']['eligible'],257);self.assertEqual(result['localCoverage']['scanned'],256)
    def test_rejects_project_owned_node_binary(self):
        local = self.project / ("node.exe" if os.name == "nt" else "node")
        local.write_bytes(b"not an executable")
        with patch("deploom_mcp.migration_usage.shutil.which", return_value=str(local)), patch(
            "deploom_mcp.migration_usage.run_process"
        ) as run:
            result = self.inspect()
        self.assertEqual(result["reason"], "PROJECT_NODE_EXECUTABLE_REJECTED")
        run.assert_not_called()

    def test_bundled_parser_is_used_without_host_settings(self):
        self.write('entry.js', "import strip from 'strip-json-comments';")
        settings = {key: value for key, value in os.environ.items()
                    if key not in {'DEPLOOM_MCP_TYPESCRIPT_PATH', 'DEPLOOM_MCP_TYPESCRIPT_SHA256'}}
        with patch.dict(os.environ, settings, clear=True), patch(
            'deploom_mcp.migration_usage._BUNDLED_PARSER', HOST_PARSER,
        ):
            result = self.inspect()
        self.assertEqual(result['status'], 'OBSERVED_SYNTAX_ONLY')
        self.assertEqual(result['parser']['sha256'], self.sha)

    def test_reuses_one_bound_directory_per_pass(self):
        from deploom_mcp import migration_usage

        for filename in ('src/first.js', 'src/second.js', 'src/third.js'):
            self.write(filename, "import strip from 'strip-json-comments';")
        with patch.object(migration_usage, 'bound_directory', wraps=migration_usage.bound_directory) as bound:
            result = self.inspect()
        self.assertEqual(result['status'], 'OBSERVED_SYNTAX_ONLY')
        self.assertEqual(len(result['observations']), 3)
        self.assertEqual(bound.call_count, 2)
        self.assertTrue(all(call.args[1].name == 'src' for call in bound.call_args_list))

    def test_oversized_source_keeps_coverage_incomplete(self):
        self.write('big.js', ' ' * 131073)
        result = self.inspect()
        self.assertEqual(result['status'], 'UNKNOWN')
        self.assertTrue(result['localCoverage']['limitReached'])
        self.assertEqual(result['localCoverage']['unreadable'], 0)

    def test_changed_parser_hash_rejected_before_loading(self):
        with patch.dict(os.environ,{'DEPLOOM_MCP_TYPESCRIPT_SHA256':'b'*64}):result=self.inspect()
        self.assertEqual(result['reason'],'HOST_PARSER_IDENTITY_REJECTED');self.assertFalse(self.state.exists())
    def test_pinned_helper_cannot_promote_changed_source(self):
        self.write('entry.js',"const x=require('strip-json-comments');")
        from deploom_mcp import migration_usage
        actual=migration_usage.run_process
        def mutate(*args,**kwargs):
            result=actual(*args,**kwargs);self.write('entry.js','changed');return result
        with patch.object(migration_usage,'run_process',side_effect=mutate):result=self.inspect()
        self.assertEqual(result['status'],'STALE');self.assertEqual(result['reason'],'USAGE_SOURCE_CHANGED')
