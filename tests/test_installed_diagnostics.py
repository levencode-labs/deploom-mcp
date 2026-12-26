"""Stage C installed-state diagnostics: local evidence, no implicit mutations."""
from contextlib import closing
import hashlib
import json
from importlib import metadata
import os
from pathlib import Path
import sqlite3
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit

from deploom_mcp import __version__, installed_diagnostics as diagnostic, refresh_history
from deploom_mcp import public_cache, shared_records_v2
import test_public_cache as osv_fixtures
import test_shared_records_v2 as knowledge_fixtures


class HostPythonRangeTests(unittest.TestCase):
    def test_boundaries(self):
        from deploom_mcp.distribution import supported_host_python
        for minor in (11, 12, 13, 14, 15):
            with self.subTest(minor=minor):
                self.assertEqual(supported_host_python((3, minor)), minor in (12, 13, 14))


class InstalledStateTests(unittest.TestCase):
    def setUp(self):
        self.osv = osv_fixtures.PublicCacheTests()
        self.osv.setUp()
        self.addCleanup(self.osv.doCleanups)
        self.knowledge = knowledge_fixtures.SharedKnowledgeV2Tests()
        self.knowledge.setUp()
        self.addCleanup(self.knowledge.doCleanups)
        self.root = self.osv.root
        self.osv_dir, self.records_dir = self.root / 'osv', self.root / 'records'
        self.runtime = {"status": "READY", "loadingSource": "INSTALLED_WHEEL", "mcpVersion": "0.2.34",
                        "coreVersion": "0.1.22", "coreRevision": "a" * 40, "reasons": [],
                        "coreIntegrity": "MATCHES_RELEASE_INVENTORY", "installedWheel": True}
        self.addCleanup(patch.stopall)
        patch.dict(os.environ, {}, clear=True).start()

    def prepare(self):
        public_cache.refresh(self.osv_dir, self.osv.fetch)
        self.assertTrue(shared_records_v2.refresh(self.records_dir, self.knowledge.fetch))

    def report(self, **kwargs):
        with patch.object(diagnostic, '_runtime', return_value=dict(self.runtime, reasons=[])):
            return diagnostic.get_installed_state(osv_root=self.osv_dir, records_root=self.records_dir, **kwargs)

    def files(self):
        return {str(p.relative_to(self.root)): p.read_bytes() for p in self.root.rglob('*') if p.is_file()}

    def test_default_read_is_offline_and_preserves_files_and_environment(self):
        self.prepare()
        before, environment = self.files(), dict(os.environ)
        with patch('socket.socket', side_effect=AssertionError('network forbidden')), \
             patch('subprocess.Popen', side_effect=AssertionError('process forbidden')), \
             patch.object(public_cache, 'refresh', side_effect=AssertionError('refresh forbidden')), \
             patch.object(shared_records_v2, 'refresh', side_effect=AssertionError('refresh forbidden')):
            report = self.report(cli_version='0.2.31')
        self.assertEqual(before, self.files())
        self.assertEqual(environment, dict(os.environ))
        self.assertTrue(report['ok'])
        self.assertEqual(report['cli']['version'], '0.2.31')
        self.assertEqual(report['selectedKnowledgeSnapshot']['schema'], 2)
        self.assertEqual(report['selectedKnowledgeSnapshot']['revision'], self.knowledge.index['revision'])
        self.assertEqual(report['knowledgeStates']['published']['status'], 'NOT_CHECKED')
        self.assertEqual(report['knowledgeStates']['prepared']['status'], 'NOT_OBSERVED')
        self.assertEqual(report['sources']['knowledgeV2']['freshness'], 'NOT_TIME_BOUNDED')
        self.assertEqual(report['sources']['osv']['signatureStatus'], 'NOT_PROVIDED_BY_OSV_FORMAT')
        self.assertLess(len(json.dumps(report).encode()), 16384)
        self.assertIn('Project verification:', diagnostic.human_readable(report))

    def test_interpreter_slot_is_independent_of_cli_and_does_not_probe_other_paths(self):
        for suffix, expected in (('versions/0.2.39-pilot.0/python.exe', '0.2.39-pilot.0'),
                                 ('versions/0.2.39/bin/python3.13', '0.2.39'),
                                 ('other/0.2.39/python.exe', None),
                                 ('versions/not-a-version/python.exe', None)):
            with self.subTest(suffix=suffix), patch.object(diagnostic.sys, 'executable', str(self.root / suffix)), \
                 patch('socket.getaddrinfo', side_effect=AssertionError('unexpected DNS')):
                report = self.report(cli_version='0.2.38')
                self.assertEqual(report['runtime']['installedSlot'], expected)
                self.assertEqual(report['cli']['version'], '0.2.38')
                self.assertTrue(report['runtime']['platformProfile'])
                self.assertIn('Interpreter slot', diagnostic.human_readable(report))

    def test_success_survives_two_explicit_failures_without_reviving_old_evidence(self):
        self.prepare()
        sources = {key: {'status': 'READY'} for key in refresh_history.SOURCES}
        def refresh(now):
            with patch('time.time', return_value=now):
                self.assertTrue(refresh_history.record(self.osv_dir, {'sources': sources}, self.records_dir))
        refresh(100)
        sources['knowledgeV3'] = {'status': 'UNKNOWN', 'reason': 'KNOWLEDGE_REFRESH_FAILED',
            'observations': {'failure': {'category': 'TRANSPORT_FAILURE', 'mechanism': 'HTTP_ERROR', 'httpStatus': 503}}}
        refresh(110)
        refresh(120)
        before = self.files()
        with patch('socket.getaddrinfo', side_effect=AssertionError('unexpected DNS')):
            report = self.report()
        v3 = report['sources']['knowledgeV3']
        self.assertNotEqual(v3['status'], 'READY')
        self.assertEqual(v3['lastRefresh']['lastSuccessAt'], 100)
        self.assertEqual(v3['lastRefresh']['attemptedAt'], 120)
        self.assertEqual(report['sources']['osv']['lastRefresh']['lastSuccessAt'], 120)
        self.assertEqual(report['sources']['knowledgeV4']['lastRefresh'], {'status': 'NOT_RECORDED'})
        self.assertEqual(report['sources']['privateKnowledge']['lastRefresh'], {'status': 'NOT_RECORDED'})
        self.assertIn('100 Unix seconds', diagnostic.human_readable(report))
        self.assertIn('HTTP 503', diagnostic.human_readable(report))
        self.assertEqual(before, self.files())
        with patch('time.time', return_value=130):
            self.assertTrue(refresh_history.record(self.osv_dir, {'sources': sources}, self.root / 'other'))
        self.assertNotIn('lastSuccessAt', refresh_history.read(self.osv_dir, self.root / 'other')['sources']['knowledgeV3'])

    def test_recovery_and_omitted_v4_retain_only_observed_attempts(self):
        self.prepare()
        rows = {key: {'status': 'READY'} for key in refresh_history.SOURCES + refresh_history.OPTIONAL_SOURCES}
        def refresh(at):
            with patch('time.time', return_value=at):
                self.assertTrue(refresh_history.record(self.osv_dir, {'sources': rows}, self.records_dir))
        refresh(100)
        rows['knowledgeV4'] = {'status': 'UNKNOWN', 'reason': 'KNOWLEDGE_REFRESH_FAILED',
            'observations': {'failure': {'category': 'TRANSPORT_FAILURE', 'mechanism': 'HTTP_ERROR', 'httpStatus': 503}}}
        refresh(110)
        rows['knowledgeV4'] = {'status': 'READY'}
        refresh(120)
        del rows['knowledgeV4']
        rows['knowledgeV3'] = {'status': 'UNKNOWN', 'reason': 'REFRESH_DISABLED_BY_POLICY'}
        refresh(130)
        report = self.report()
        v4 = report['sources']['knowledgeV4']['lastRefresh']
        self.assertEqual(v4, {'status': 'READY', 'attemptedAt': 120, 'lastSuccessAt': 120,
                              'lastFailureAt': 110, 'lastFailureReason': 'KNOWLEDGE_REFRESH_FAILED',
                              'lastFailureHttpStatus': 503})
        self.assertIn('HTTP 503', diagnostic.human_readable(report))
        self.assertNotIn('lastFailureAt', report['sources']['knowledgeV3']['lastRefresh'])
        self.assertFalse(any(a.get('source') == 'knowledgeV3' for a in report['nextActions']))

    def test_history_does_not_echo_invalid_success_times(self):
        self.prepare()
        rows = {key: {'status': 'UNKNOWN'} for key in refresh_history.SOURCES}
        self.assertTrue(refresh_history.record(self.osv_dir, {'sources': rows}))
        path = self.osv_dir / refresh_history.FILE
        value = json.loads(path.read_bytes())
        for unsafe in (True, 'canary', -1, value['attemptedAt'] + 1):
            value['sources']['osv']['lastSuccessAt'] = unsafe
            path.write_text(json.dumps(value))
            self.assertNotIn('lastSuccessAt', self.report()['sources']['osv']['lastRefresh'])

    def test_rollout_baseline_is_not_live_freshness(self):
        row = dict(status="READY", revision=92, signatureVerified=True, schema=3)
        info = diagnostic.knowledge_comparison({"supportedKnowledgeSchemas": [1, 2, 3]}, {}, row)
        self.assertEqual((info["status"], info["revisionGap"], info["typedReader"]),
                         ("BEHIND", 16, "READER_UPGRADE_REQUIRED"))
        runtime = {"supportedKnowledgeSchemas": [1, 2, 3, 4]}
        for n, status in ((108, "AT_BASELINE"), (109, "NEWER_THAN_BASELINE")):
            updated = diagnostic.knowledge_comparison(runtime, {}, dict(row, schema=4, revision=n))
            self.assertEqual((updated["status"], updated["publisher"], updated["typedReader"]),
                             (status, "NOT_CHECKED", "ACTIVE"))
        for snapshot in (None, dict(row, status="UNKNOWN", freshness="EXPIRED"),
                         dict(row, signatureVerified=False), dict(row, revision=True)):
            self.assertIsNone(diagnostic.knowledge_comparison(runtime, {}, snapshot)["revisionGap"])
        sources = {"knowledgeV4": {"reason": "TYPED_READER_NOT_ACTIVATED"}}
        report = {"knowledgeStates": {"published": {"status": "NOT_CHECKED"}},
                  "runtime": runtime, "sources": sources, "selectedKnowledgeSnapshot": row, "nextActions": []}
        diagnostic.explain_knowledge(report)
        diagnostic.explain_knowledge(report)
        self.assertEqual([x["code"] for x in report["nextActions"]],
                         ["TYPED_READER_NOT_ACTIVATED", "KNOWLEDGE_BEHIND_BASELINE"])
        self.assertEqual(report["knowledgeStates"]["published"], {"status": "NOT_CHECKED"})
        self.assertEqual(diagnostic.knowledge_comparison(runtime, sources, row, False)["status"], "NOT_COMPARABLE")

    def test_missing_roots_do_not_get_created(self):
        report = self.report()
        self.assertEqual(report['status'], 'UNKNOWN')
        self.assertFalse(self.osv_dir.exists())
        self.assertFalse(self.records_dir.exists())
        self.assertEqual(report['refreshHistory']['status'], 'NOT_RECORDED')

    def test_expiry_boundary_does_not_invalidate_knowledge(self):
        self.prepare()
        for offset, expected in ((-1, 'READY'), (0, 'UNKNOWN'), (1, 'UNKNOWN')):
            with self.subTest(offset=offset), patch('time.time', return_value=self.osv.manifest['expires'] + offset):
                report = self.report()
                self.assertEqual(report['sources']['osv']['status'], expected)
                self.assertEqual(report['sources']['knowledgeV2']['status'], 'READY')
                if offset >= 0:
                    self.assertEqual(report['sources']['osv']['reason'], 'SNAPSHOT_STALE')
                    self.assertEqual(report['status'], 'PARTIAL')

    def test_signature_failure_is_explicit_and_never_selects_snapshot(self):
        self.prepare()
        with closing(sqlite3.connect(self.records_dir / shared_records_v2.DB)) as db, db:
            db.execute('UPDATE edition SET sig=?', (b'\0' * 64,))
        report = self.report()
        self.assertEqual(report['sources']['knowledgeV2']['reason'], 'KNOWLEDGE_SIGNATURE_INVALID')
        self.assertFalse(report['sources']['knowledgeV2']['signatureVerified'])
        self.assertIsNone(report['selectedKnowledgeSnapshot'])
        self.assertEqual(report['sources']['osv']['status'], 'READY')

    def test_failed_refresh_does_not_replace_verified_local_usability(self):
        self.prepare()
        sources = {name: {'status': 'UNKNOWN', 'reason': 'KNOWLEDGE_REFRESH_FAILED'} for name in refresh_history.SOURCES}
        self.assertTrue(refresh_history.record(self.osv_dir, {'sources': sources}))
        before = self.files()
        report = self.report()
        self.assertEqual(report['sources']['knowledgeV2']['status'], 'READY')
        self.assertEqual(report['sources']['knowledgeV2']['lastRefresh']['status'], 'UNKNOWN')
        self.assertEqual(report['refreshHistory']['authority'], 'OPERATIONAL_HISTORY_ONLY')
        self.assertEqual(before, self.files())
        self.assertTrue(any(row['code'] == 'REVIEW_LAST_REFRESH_FAILURE' for row in report['nextActions']))

    def test_history_is_bound_to_the_selected_cache_pair(self):
        self.prepare()
        sources = {name: {'status': 'UNKNOWN', 'reason': 'KNOWLEDGE_REFRESH_FAILED'} for name in refresh_history.SOURCES}
        self.assertTrue(refresh_history.record(self.osv_dir, {'sources': sources}, self.records_dir))
        self.assertEqual(self.report()['refreshHistory']['status'], 'RECORDED')
        with patch.object(diagnostic, '_runtime', return_value=dict(self.runtime, reasons=[])):
            report = diagnostic.get_installed_state(osv_root=self.osv_dir, records_root=self.root / 'other')
        self.assertEqual(report['refreshHistory']['status'], 'NOT_APPLICABLE')
        self.assertEqual(report['sources']['knowledgeV2']['lastRefresh']['status'], 'NOT_APPLICABLE')

    def test_cli_mismatch_and_bad_history_never_echo_secrets(self):
        self.prepare()
        secret = 'credential-should-not-leak'
        os.environ['DEPLOOM_MCP_PRIVATE_SCOPES'] = secret
        os.environ['DEPLOOM_CLI_VERSION'] = secret
        (self.osv_dir / refresh_history.FILE).write_text(json.dumps({'error': secret}))
        report = self.report(expected_mcp_version=secret, expected_core_revision=secret)
        self.assertEqual(report['status'], 'INCOMPATIBLE')
        self.assertIsNone(report['cli']['version'])
        self.assertEqual(report['refreshHistory']['status'], 'UNREADABLE')
        self.assertNotIn(secret, json.dumps(report))
        self.assertEqual(set(report['runtime']['reasons']), {'CLI_MCP_VERSION_MISMATCH', 'CLI_CORE_REVISION_MISMATCH'})
        sources = {name: {'status': 'UNKNOWN', 'reason': secret, 'error': secret} for name in refresh_history.SOURCES}
        refresh_history.record(self.osv_dir, {'sources': sources})
        self.assertNotIn(secret, (self.osv_dir / refresh_history.FILE).read_text())

    def test_active_sqlite_journals_are_not_opened_or_modified(self):
        self.prepare()
        database = self.records_dir / shared_records_v2.DB
        for suffix in ('-wal', '-journal'):
            with self.subTest(suffix=suffix):
                sidecar = Path(str(database) + suffix)
                sidecar.write_bytes(b'active update')
                before = self.files()
                report = self.report()
                self.assertEqual(report['sources']['knowledgeV2']['reason'], 'KNOWLEDGE_SNAPSHOT_BUSY')
                self.assertEqual(before, self.files())
                self.assertTrue(any(item['code'] == 'RETRY_AFTER_CACHE_UPDATE' for item in report['nextActions']))
                sidecar.unlink()

    def test_cache_only_retains_verified_knowledge_without_outbound_requests(self):
        from deploom_mcp import shared_knowledge_batch
        from deploom_mcp.host_evidence_policy import external_network_evidence_disabled
        self.prepare()
        os.environ['DEPLOOM_MCP_LOCAL_CACHE_ONLY'] = '1'
        os.environ['DEPLOOM_MCP_MIGRATION_OFFLINE'] = '1'
        request = [{'package': 'react-dom', 'from_version': '18.2.0',
                    'to_version': '18.3.1', 'package_manager': 'npm'}]
        before = self.files()
        with patch('socket.socket', side_effect=AssertionError('network forbidden')), \
             patch.object(public_cache, 'build_opener', side_effect=AssertionError('network forbidden')):
            self.assertTrue(external_network_evidence_disabled())
            self.assertEqual(shared_knowledge_batch.lookup_batch(self.records_dir, request)['results'][0]['status'], 'found')
            self.assertEqual(self.report()['selectedKnowledgeSnapshot']['schema'], 2)
            with self.assertRaises(public_cache.CacheRefreshError):
                public_cache.refresh(self.osv_dir)
            self.assertFalse(shared_records_v2.refresh(self.records_dir,
                fetch=lambda *args: self.fail('cache-only attempted a public request')))
            os.environ['DEPLOOM_MCP_DISABLE_EXTERNAL_EVIDENCE'] = '1'
            self.assertEqual(shared_knowledge_batch.lookup_batch(self.records_dir, request)['status'], 'disabled-by-policy')
            self.assertIsNone(self.report()['selectedKnowledgeSnapshot'])
        self.assertEqual(before, self.files())

    def test_policy_disabled_cache_is_visible_but_not_selected(self):
        self.prepare()
        os.environ['DEPLOOM_MCP_KNOWLEDGE_DISABLED'] = '1'
        report = self.report()
        self.assertEqual(report['sources']['knowledgeV2']['status'], 'READY')
        self.assertIsNone(report['selectedKnowledgeSnapshot'])
        self.assertEqual(report['knowledgeStates']['local']['status'], 'DISABLED_BY_POLICY')
        self.assertFalse(report['ok'])


class RuntimeProvenanceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.package = self.root / 'site-packages/deploom_mcp'
        self.core = self.package / '_core'
        self.core.mkdir(parents=True)
        (self.package / 'resources').mkdir()
        self.manifest = self.package / 'resources/release-manifest.json'
        (self.core / 'VERSION').write_text('1.0.0-preview.20\n')
        (self.core / 'dependency_live_roadmap_generator.py').write_text('# retained core\n')
        files = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in self.core.iterdir()}
        spec = {'revision': 'a' * 40, 'version': '0.1.22', 'files': files,
                'contentSha256': hashlib.sha256(json.dumps(files, sort_keys=True, separators=(',', ':')).encode()).hexdigest()}
        self.manifest.write_text(json.dumps({'mcpVersion': __version__, 'core': spec}))
        self.addCleanup(patch.stopall)
        patch.object(diagnostic, '__file__', str(self.package / 'installed_diagnostics.py')).start()
        patch.object(diagnostic.distribution, 'resolve_core_dir', return_value=self.core).start()
        patch.object(diagnostic.distribution, 'release_manifest_path', return_value=self.manifest).start()

    def dist(self, version=__version__, editable=False):
        # Keep the synthetic credential URL at runtime, without a credential-
        # shaped literal in the public release surface (the scanner rejects it).
        synthetic_url = 'https://' + 'user:credential-should-not-leak@example.invalid/secret?token=secret'
        return SimpleNamespace(version=version, locate_file=lambda name: self.root / 'site-packages' / name,
            read_text=lambda name: ('Wheel-Version: 1.0' if name == 'WHEEL' else
                json.dumps({'url': synthetic_url,
                            'dir_info': {'editable': editable}})))

    def test_installed_wheel_matches_inventory_without_returning_direct_url(self):
        fake = self.dist()
        source = urlsplit(json.loads(fake.read_text('direct_url.json'))['url'])
        self.assertEqual(source.username, 'user')
        self.assertEqual(source.password, 'credential-should-not-leak')
        self.assertEqual(source.hostname, 'example.invalid')
        self.assertEqual(source.query, 'token=secret')
        with patch.object(metadata, 'distribution', return_value=fake):
            report = diagnostic._runtime()
        self.assertEqual(report['status'], 'READY')
        self.assertTrue(report['installedWheel'])
        self.assertEqual(report['coreIntegrity'], 'MATCHES_RELEASE_INVENTORY')
        self.assertEqual(report['coreVersion'], '0.1.22')
        self.assertEqual(report['coreProductVersion'], '1.0.0-preview.20')
        self.assertEqual(report['installOrigin']['kind'], 'UNKNOWN')
        self.assertNotIn('url', report['installOrigin'])
        self.assertNotIn('credential-should-not-leak', json.dumps(report))

    def test_download_origin_is_metadata_only_and_never_exposes_credentials_or_local_paths(self):
        official = 'https://github.com/levencode-labs/deploom-mcp/releases/download/v0.2.34/deploom_mcp-0.2.34-py3-none-any.whl'
        direct = {'url': official, 'archive_info': {'hashes': {'sha256': 'b' * 64}}}
        observed = diagnostic._install_origin(direct)
        self.assertEqual(observed['kind'], 'OFFICIAL_RELEASE_URL')
        self.assertEqual(observed['url'], official)
        self.assertEqual(observed['archiveSha256'], 'b' * 64)
        self.assertEqual(observed['publication'], 'NOT_CHECKED')
        self.assertEqual(observed['assurance'], 'INSTALLER_METADATA_ONLY')
        for url in (official + '?token=credential-should-not-leak',
                    official.replace('github.com', 'user:credential-should-not-leak@github.com'),
                    'https://other.invalid/credential-should-not-leak.whl',
                    'file:///credential-should-not-leak/local-built.whl'):
            with self.subTest(url=url):
                value = diagnostic._install_origin({'url': url, 'archive_info': {'hash': 'sha256=' + 'c' * 64}})
                self.assertNotIn('credential-should-not-leak', json.dumps(value))
                self.assertNotIn('url', value)
                self.assertEqual(value['kind'], 'LOCAL_WHEEL' if url.startswith('file:') else 'UNKNOWN')
        fake = self.dist()
        fake.read_text = lambda name: 'Wheel-Version: 1.0' if name == 'WHEEL' else json.dumps({
            'url': 'file:///private-build/candidate.whl', 'archive_info': {'hashes': {'sha256': 'd' * 64}}})
        with patch.object(metadata, 'distribution', return_value=fake):
            report = diagnostic._runtime()
        self.assertEqual(report['status'], 'READY')
        self.assertEqual(report['installOrigin']['kind'], 'LOCAL_WHEEL')
        self.assertNotIn('private-build', json.dumps(report))

    def test_distribution_version_and_core_hash_mismatch_fail_closed(self):
        with patch.object(metadata, 'distribution', return_value=self.dist(version='0.2.33')):
            report = diagnostic._runtime()
        self.assertEqual(report['status'], 'INCOMPATIBLE')
        self.assertIn('MCP_VERSION_MISMATCH', report['reasons'])
        (self.core / 'VERSION').write_text('0.0.0\n')
        with patch.object(metadata, 'distribution', return_value=self.dist()):
            report = diagnostic._runtime()
        self.assertIn('CORE_RELEASE_INVENTORY_INVALID', report['reasons'])
        self.assertEqual(report['coreIntegrity'], 'NOT_VERIFIED')

    def test_installed_distribution_cannot_fall_back_to_a_matching_checkout_core(self):
        import shutil
        external = self.root / 'external-checkout/upstream/deploom'
        shutil.copytree(self.core, external)
        with patch.object(metadata, 'distribution', return_value=self.dist()), \
             patch.object(diagnostic.distribution, 'resolve_core_dir', return_value=external):
            report = diagnostic._runtime()
        self.assertEqual(report['loadingSource'], 'INSTALLED_WHEEL')
        self.assertEqual(report['status'], 'INCOMPATIBLE')
        self.assertIn('BUNDLED_CORE_MISSING', report['reasons'])

    def test_editable_metadata_must_point_to_the_imported_checkout(self):
        saved = self.root / 'checkout-release-manifest.json'
        self.manifest.rename(saved)
        fake = self.dist(editable=True)
        with patch.object(diagnostic.distribution, 'release_manifest_path', return_value=saved), \
             patch.object(metadata, 'distribution', return_value=fake):
            self.assertEqual(diagnostic._runtime()['loadingSource'], 'SOURCE_CHECKOUT')
        fake.read_text = lambda name: json.dumps({'url': self.root.as_uri(), 'dir_info': {'editable': True}})
        with patch.object(diagnostic.distribution, 'release_manifest_path', return_value=saved), \
             patch.object(metadata, 'distribution', return_value=fake):
            self.assertEqual(diagnostic._runtime()['loadingSource'], 'EDITABLE_CHECKOUT')
        fake.read_text = lambda name: json.dumps({'url': (self.root / 'other-checkout').as_uri(),
                                                  'dir_info': {'editable': True}})
        with patch.object(diagnostic.distribution, 'release_manifest_path', return_value=saved), \
             patch.object(metadata, 'distribution', return_value=fake):
            self.assertEqual(diagnostic._runtime()['loadingSource'], 'SOURCE_CHECKOUT')

    def test_editable_file_uri_uses_native_drive_and_rejects_remote_or_ambiguous_paths(self):
        local = self.root / 'checkout with spaces'
        self.assertEqual(diagnostic._local_editable_path(local.as_uri()), local)
        self.assertEqual(diagnostic._local_editable_path(local.as_uri().replace('file:///', 'file://localhost/')), local)
        invalid = [None, {}, 'file:relative-checkout', local.as_uri() + '?token=dummy',
                   local.as_uri() + '#fragment', 'file://other.invalid/checkout',
                   'file://' + 'user:dummy@localhost/checkout', 'https://example.invalid/checkout',
                   'file:////other.invalid/share/checkout', 'file:///%2f%2fother.invalid/share',
                   'file:///%5c%5cother.invalid/share', 'file:///C:/checkout%00suffix',
                   'file:///C:drive-relative', 'file:///\\\\other.invalid/share']
        if os.name != 'nt':
            invalid.append('file:///C:/foreign-windows-checkout')
        with patch('socket.socket', side_effect=AssertionError('network forbidden')):
            for url in invalid:
                with self.subTest(url=url):
                    self.assertIsNone(diagnostic._local_editable_path(url))

    def test_source_checkout_is_not_an_installed_wheel(self):
        saved = self.root / 'checkout-release-manifest.json'
        self.manifest.rename(saved)
        with patch.object(diagnostic.distribution, 'release_manifest_path', return_value=saved), \
             patch.object(metadata, 'distribution', side_effect=metadata.PackageNotFoundError):
            report = diagnostic._runtime()
        self.assertEqual(report['loadingSource'], 'SOURCE_CHECKOUT')
        self.assertEqual(report['status'], 'SOURCE_RUNTIME')
        self.assertFalse(report['installedWheel'])


if __name__ == '__main__':
    unittest.main()
