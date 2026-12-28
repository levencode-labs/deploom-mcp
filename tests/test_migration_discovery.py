"""Directed migration discovery and page boundaries with the pinned parser."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from deploom_mcp import migration_discovery as discovery
from deploom_mcp.migration_usage import inspect_usage
from deploom_mcp.workspace_migration_card import describe_requested_migrations


@unittest.skipUnless(os.environ.get('DEPLOOM_MCP_TYPESCRIPT_PATH'), 'requires the pinned host parser')
class DirectedMigrationTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.project, self.state = self.root / 'project', self.root / 'state'
        self.project.mkdir()
        self.write('package.json', '{}')

    def write(self, name, content):
        path = self.project / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding='utf-8')
        return path

    def inspect(self, packages=('@demo/hook',), **scope):
        return inspect_usage(self.project, list(packages), self.state, deadline=time.monotonic() + 20,
                             source_identity=None, sample=True, **scope)

    def test_finds_late_direct_imports_without_attributing_lookalikes(self):
        for index in range(120):
            self.write(f'a/{index:03}.ts', "export const sibling = '@demo/hook-other';")
        self.write('a/comment.js', "// import hook from '@demo/hook';")
        self.write('a/dynamic.js', 'export const deferred = import(externalName);')
        sentinel = self.root / 'must-not-execute'
        self.write('z/actual.js', "require('node:fs').writeFileSync(" + json.dumps(str(sentinel))
                   + ", 'executed'); export {default as hook} from '@demo/hook/subpath';")
        self.write('z/escaped.ts', r"import hook from '\u0040demo/\x68ook'; export default hook;")
        self.write('z/required.cjs', r"const hook = requir\u0065('@demo/hook');")
        self.write('node_modules/ignored/visitor.ts', "import '@demo/hook';")

        output = self.inspect()
        self.assertEqual({(row['path'], row['specifier']) for row in output['observations']}, {
            ('z/actual.js', '@demo/hook/subpath'), ('z/escaped.ts', '@demo/hook'), ('z/required.cjs', '@demo/hook'),
        })
        coverage = output['localCoverage']
        self.assertEqual(output['status'], 'UNKNOWN')
        self.assertTrue(coverage['enumerationComplete'])
        self.assertFalse(coverage['discoveryHasMore'])
        self.assertEqual(coverage['eligible'], 125)
        self.assertEqual(coverage['prefilteredFiles'], 121)
        self.assertEqual(coverage['candidateFiles'], 4)
        self.assertEqual(coverage['scanned'], 4)
        self.assertEqual(coverage['excludedDirectories'], 1)
        self.assertNotIn('continuation', coverage)
        self.assertFalse(sentinel.exists())

    def test_candidate_pages_report_deferred_files_and_reject_stale_token(self):
        for index in range(5):
            self.write(f'{index}.ts', "import '@demo/hook';")
        with patch.object(discovery, '_MAX_AST_FILES', 2):
            first = self.inspect()
            coverage = first['localCoverage']
            self.assertTrue(coverage['enumerationComplete'])
            self.assertEqual(coverage['deferredCandidates'], 3)
            self.assertEqual(first['status'], 'UNKNOWN')
            token = coverage['continuation']
            second = self.inspect(continuation=token)
            third = self.inspect(continuation=second['localCoverage']['continuation'])
            self.assertEqual([[row['path'] for row in page['observations']] for page in [first, second, third]],
                             [['0.ts', '1.ts'], ['2.ts', '3.ts'], ['4.ts']])
            self.assertEqual(third['status'], 'UNKNOWN')
            self.assertNotIn('continuation', third['localCoverage'])
            self.write('0.ts', "import '@demo/hook/subpath';")
            self.assertEqual(self.inspect(continuation=token)['reason'], 'USAGE_CONTINUATION_STALE')
            self.assertEqual(self.inspect(continuation='../project/0.ts')['reason'], 'USAGE_CONTINUATION_INVALID')

    def test_directory_entry_budget_resumes_across_a_split_in_walk_order(self):
        for folder in ('a', 'z'):
            for index in range(4):
                self.write(f'{folder}/{index}.ts', "import '@demo/hook';")
        with patch.object(discovery, '_MAX_ENTRIES', 8):
            first = self.inspect()
            coverage = first['localCoverage']
            self.assertFalse(coverage['enumerationComplete'])
            self.assertTrue(coverage['discoveryHasMore'])
            self.assertEqual(coverage['discoveryStopReason'], 'DISCOVERY_ENTRY_BUDGET')
            second = self.inspect(continuation=coverage['continuation'])
        self.assertEqual({row['path'] for row in first['observations']}, {f'a/{index}.ts' for index in range(4)})
        self.assertEqual({row['path'] for row in second['observations']}, {f'z/{index}.ts' for index in range(4)})
        self.assertFalse(second['localCoverage']['discoveryHasMore'])
        self.assertFalse(second['localCoverage']['enumerationComplete'])
        self.assertEqual(second['status'], 'UNKNOWN')

    def test_public_continuation_is_bound_to_exact_transition_and_host_state(self):
        self.write('a.ts', "import '@demo/hook';")
        self.write('z.ts', "import '@demo/hook';")
        requested = {"package": "@demo/hook", "from_version": "1.0.0", "to_version": "2.0.0"}
        with patch.object(discovery, '_MAX_AST_FILES', 1), patch(
            'deploom_mcp.workspace_impact.configured_state_root', return_value=self.state
        ):
            first = describe_requested_migrations(self.project, [requested])
            token = first['projectImpact']['coverage']['files']['continuation']
            second = describe_requested_migrations(self.project, [requested], continuation=token)
            self.assertEqual(second['projectImpact']['transitions'][0]['affectedFiles'], ['z.ts'])
            changed = dict(requested, to_version='3.0.0')
            stale = describe_requested_migrations(self.project, [changed], continuation=token)
            self.assertFalse(stale['ok'])
            self.assertEqual(stale['error']['code'], 'USAGE_CONTINUATION_STALE')
            with patch.object(discovery, '_RECEIPT_TTL', -1):
                expired = describe_requested_migrations(self.project, [requested], continuation=token)
            self.assertEqual(expired['error']['code'], 'USAGE_CONTINUATION_STALE')
        receipt, = (self.state / 'migration-usage-continuations').glob('*.json')
        self.assertNotIn('@demo/hook', receipt.read_text(encoding='utf-8'))

    def test_linked_source_directory_is_never_followed(self):
        outside = self.root / 'outside'
        outside.mkdir()
        (outside / 'escaped.ts').write_text("import '@demo/hook';", encoding='utf-8')
        link = self.project / 'linked'
        try:
            if os.name == 'nt':
                subprocess.run([shutil.which('node'), '-e',
                                "require('node:fs').symlinkSync(process.argv[1], process.argv[2], 'junction')",
                                str(outside), str(link)], check=True, capture_output=True, timeout=5)
            else:
                link.symlink_to(outside, target_is_directory=True)
        except (OSError, subprocess.CalledProcessError) as error:
            self.skipTest(f'directory link creation unavailable: {error}')
        result = self.inspect()
        coverage = result['localCoverage']
        self.assertEqual(result['status'], 'UNKNOWN')
        self.assertEqual(coverage['unsafeEntries'], 1)
        self.assertEqual(coverage['eligible'], 0)
        self.assertEqual(result['observations'], [])

    def test_reparse_directory_and_source_entries_do_not_reach_the_parser(self):
        self.write('redirect/file.ts', "import '@demo/hook';")
        self.write('redirect.ts', "import '@demo/hook';")
        scandir = os.scandir

        def reparse_metadata(entry):
            modes = {'redirect': stat.S_IFDIR, 'redirect.ts': stat.S_IFREG}
            if entry.name not in modes:
                return entry
            info = SimpleNamespace(st_mode=modes[entry.name], st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT)
            return SimpleNamespace(name=entry.name, stat=lambda **_options: info)

        @contextmanager
        def reparse_entries(folder):
            with scandir(folder) as entries:
                yield map(reparse_metadata, entries)

        # Patching os.scandir globally breaks the POSIX descriptor capability check.
        with patch.object(discovery, 'os', SimpleNamespace(name=os.name, scandir=reparse_entries)):
            result = self.inspect()
        self.assertEqual(result['status'], 'UNKNOWN')
        self.assertEqual(result['localCoverage']['unsafeEntries'], 2)
        self.assertEqual(result['observations'], [])

    def test_unenumerated_wide_directory_is_reported_as_partial(self):
        for index in range(5):
            self.write(f'wide/{index}.ts', "import '@demo/hook';")
        self.write('z/visible.ts', "import '@demo/hook';")
        with patch.object(discovery, '_MAX_DIRECTORY_ENTRIES', 4):
            result = self.inspect()
        self.assertEqual([row['path'] for row in result['observations']], ['z/visible.ts'])
        self.assertEqual(result['status'], 'UNKNOWN')
        self.assertFalse(result['localCoverage']['enumerationComplete'])
        self.assertEqual(result['localCoverage']['directoryEntriesLimited'], 1)

    def test_skipped_oversized_and_invalid_utf8_inputs_are_counted(self):
        self.write('small.ts', "import '@demo/hook';")
        self.write('large.ts', ' ' * 131073)
        self.write('binary.ts', '').write_bytes(b'\xff')
        result = self.inspect()
        self.assertEqual([row['path'] for row in result['observations']], ['small.ts'])
        coverage = result['localCoverage']
        self.assertEqual(coverage['eligible'], 3)
        self.assertEqual(coverage['oversizedFiles'], 1)
        self.assertEqual(coverage['invalidEncodingFiles'], 1)
        self.assertTrue(coverage['limitReached'])
        self.assertEqual(result['status'], 'UNKNOWN')

    def test_transport_returns_valid_partial_output_under_large_findings(self):
        packages = ['alpha', 'beta', 'gamma']
        members = ','.join(f'v{index:02d}' + 'x' * 77 for index in range(12))
        self.write('a.ts', ''.join(
            f"import {{{members}}} from '{name}/" + 'z' * 229 + "';\n"
            for name in packages for _ in range(16)
        ))
        result = self.inspect(packages)
        self.assertEqual(result['status'], 'UNKNOWN')
        self.assertEqual({row['package'] for row in result['observations']}, set(packages))
        self.assertEqual(len(result['observations']) + result['localCoverage']['omittedObservations'], 48)
        self.assertGreater(result['localCoverage']['omittedObservations'], 0)
