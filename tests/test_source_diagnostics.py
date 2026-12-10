"""Observable distinctions shared by installed CLI, MCP and report viewers."""
from contextlib import closing
import hashlib
import io
import json
import os
import socket
import sqlite3
import unittest
from unittest.mock import patch
from urllib.error import HTTPError, URLError

from deploom_mcp import cache_status, installed_diagnostics as installed, public_cache
from deploom_mcp import refresh_history, source_diagnostics as diagnostics, shared_records_v2 as v2
import test_knowledge_freshness as lifetime
import test_shared_records_v2 as fixtures


class SourceDistinctionTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.SharedKnowledgeV2Tests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.root = self.fixture.root
        self.clock = self.enterContext(patch('time.time', return_value=lifetime.NOW))
        self.fixture.index['revision'] = 71
        self.fixture._update()
        lifetime.publish(self.fixture.resources, v2.BASE, self.fixture.key)
        self.assertTrue(v2.refresh(self.root, self.fixture.fetch))

    def describe(self):
        return diagnostics.describe_source('knowledgeV2', cache_status.knowledge_status(self.root))

    def test_expired_signed_complete_bytes_have_three_independent_dimensions(self):
        self.clock.return_value = lifetime.NOW + lifetime.life.AGE
        before = {p.name: p.read_bytes() for p in self.root.iterdir() if p.is_file()}
        with patch('socket.socket', side_effect=AssertionError('unexpected network')):
            row = self.describe()
        self.assertEqual(row['status'], 'UNKNOWN')
        self.assertEqual(row['diagnosis']['code'], 'EXPIRED')
        self.assertEqual(row['dimensions']['signature'], 'VERIFIED')
        self.assertEqual(row['dimensions']['freshness'], 'EXPIRED')
        self.assertEqual(row['dimensions']['completeness'], 'COMPLETE')
        self.assertEqual(before, {p.name: p.read_bytes() for p in self.root.iterdir() if p.is_file()})

    def test_corrupt_shard_keeps_verified_index_signature_and_fresh_window(self):
        with closing(sqlite3.connect(self.root / v2.DB)) as db, db:
            db.execute('UPDATE shard SET data=?', (b'{}',))
        row = self.describe()
        self.assertEqual(row['diagnosis']['code'], 'INTEGRITY_REJECTED')
        self.assertEqual(row['dimensions']['signature'], 'VERIFIED')
        self.assertEqual(row['dimensions']['freshness'], 'FRESH')
        self.assertEqual(row['dimensions']['completeness'], 'INCOMPLETE')

    def test_missing_index_retains_window_and_is_never_an_empty_match(self):
        with closing(sqlite3.connect(self.root / v2.DB)) as db, db:
            db.execute('DELETE FROM edition')
        row = self.describe()
        self.assertEqual(row['reason'], lifetime.life.INDEX_UNAVAILABLE)
        self.assertEqual(row['dimensions']['freshness'], 'FRESH')
        self.assertEqual(row['dimensions']['signature'], 'NOT_OBSERVED')
        self.assertEqual(row['dimensions']['completeness'], 'NOT_CHECKED')
        self.assertNotEqual(row['diagnosis']['code'], 'VERIFIED_NO_MATCH')
        query = installed._query(self.root, lifetime.QUERY)
        self.assertNotEqual(query['diagnosis']['code'], 'VERIFIED_NO_MATCH')

    def test_bad_index_signature_keeps_its_failure_and_independent_retained_window(self):
        with closing(sqlite3.connect(self.root / v2.DB)) as db, db:
            db.execute('UPDATE edition SET sig=?', (b'\x00' * 64,))
        row = self.describe()
        self.assertEqual(row['reason'], lifetime.life.INDEX_UNAVAILABLE)
        self.assertEqual(row['diagnosis']['code'], 'INVALID_SIGNATURE')
        self.assertEqual(row['dimensions']['signature'], 'INVALID')
        self.assertEqual(row['dimensions']['publicationSignature'], 'VERIFIED')
        self.assertEqual(row['dimensions']['freshness'], 'FRESH')

    def test_exact_query_distinguishes_evidence_absence_and_private_scope_offline(self):
        with patch('socket.socket', side_effect=AssertionError('unexpected network')):
            hit = installed._query(self.root, lifetime.QUERY)
            miss = installed._query(self.root, {**lifetime.QUERY, 'from_version': '10.0.0', 'to_version': '10.0.1'})
            absent = installed._query(self.root / 'absent', lifetime.QUERY)
        self.assertEqual(hit['diagnosis']['code'], 'MATCH_FOUND')
        self.assertEqual(miss['diagnosis']['code'], 'VERIFIED_NO_MATCH')
        self.assertEqual(absent['diagnosis']['code'], 'MISSING_DATA')
        self.assertNotIn('package', hit)
        with patch.dict(os.environ, {'DEPLOOM_MCP_PRIVATE_SCOPES': '@private'}):
            private = installed._query(self.root, {**lifetime.QUERY, 'package': '@private/project-canary'})
        self.assertEqual(private['diagnosis']['code'], 'UNSUPPORTED_SCOPE')
        self.assertNotIn('project-canary', json.dumps(private))

    def test_bad_signature_is_reported_as_verifier_rejection_in_explicit_attempt(self):
        self.fixture.resources[v2.BASE + 'index.sig'] = b'\x00' * 64
        with diagnostics.capture() as observation:
            self.assertFalse(v2.refresh(self.root, self.fixture.fetch))
        self.assertEqual(observation['failure'], {'category': 'VERIFIER_REJECTED', 'mechanism': 'SIGNATURE_INVALID'})
        self.assertEqual(self.describe()['status'], 'READY')

    def test_private_status_is_explicit_and_never_opens_remote_files(self):
        with patch.dict(os.environ, {'DEPLOOM_MCP_PRIVATE_KNOWLEDGE_DIR': '/private/path-canary'}), \
             patch('socket.socket', side_effect=AssertionError('unexpected network')):
            report = installed._private_source()
        self.assertEqual(report['reason'], 'PRIVATE_SCOPE_NOT_ENABLED')
        self.assertNotIn('path-canary', json.dumps(report))


class TransportObservationTests(unittest.TestCase):
    def test_http_200_and_304_keep_the_observed_response_code(self):
        class Response(io.BytesIO):
            status = 200
            headers = {'ETag': 'opaque'}
        response = Response(b'')
        opener = type('Opener', (), {'open': lambda self, *args, **kwargs: response})()
        with patch.object(public_cache, 'build_opener', return_value=opener), diagnostics.capture() as report:
            self.assertEqual(public_cache.get(public_cache.POINTER, 32, 'opaque'), (b'', 'opaque'))
        self.assertEqual(report['events'][0]['httpStatus'], 200)
        exc = HTTPError(public_cache.POINTER, 304, 'Not modified', {}, io.BytesIO())
        with patch.object(public_cache, 'build_opener') as build, diagnostics.capture() as conditional:
            build.return_value.open.side_effect = exc
            self.assertEqual(public_cache.get(public_cache.POINTER, 32, 'opaque'), (None, 'opaque'))
        self.assertEqual(conditional['events'][0]['httpStatus'], 304)
        self.assertNotIn('failure', conditional)

    def test_mechanism_comes_from_types_and_never_raw_error_strings(self):
        self.assertEqual(diagnostics.failure(URLError(socket.gaierror() ))['mechanism'], 'DNS_FAILURE')
        self.assertEqual(diagnostics.failure(URLError('DNS_FAILURE credential-canary'))['mechanism'], 'UNCLASSIFIED')
        self.assertEqual(diagnostics.failure(ValueError('TLS_FAILURE'))['category'], 'UNCLASSIFIED')
        with diagnostics.capture() as report:
            for number in range(12):
                diagnostics.observe('https://user:canary@example.invalid/private?token=hidden', http_status=200)
            diagnostics.record_failure(HTTPError('https://example.invalid/?secret', 503, 'credential-canary', {}, None))
        projected = diagnostics.projection(report)
        self.assertEqual(len(projected['events']), diagnostics.MAX_EVENTS)
        self.assertTrue(projected['truncated'])
        self.assertEqual(projected['failure']['httpStatus'], 503)
        self.assertNotIn('canary', json.dumps(projected))
        self.assertEqual(diagnostics.resource_fingerprint('https://a:b@host.invalid/x?q=1'),
                         diagnostics.resource_fingerprint('https://host.invalid/x?q=2'))

    def test_partial_refresh_preserves_each_source_and_safe_history(self):
        import tempfile
        from pathlib import Path
        from deploom_mcp import shared_records, shared_records_v3
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            exc = HTTPError(public_cache.POINTER, 503, 'credential-canary', {}, None)
            with patch.object(public_cache, 'refresh', side_effect=exc), \
                 patch.object(shared_records, 'refresh', return_value=False), \
                 patch.object(v2, 'refresh', return_value=True), \
                 patch.object(shared_records_v3, 'refresh', return_value=True):
                result = public_cache.refresh_all(root)
            self.assertEqual(result['status'], 'PARTIAL')
            self.assertEqual(result['sources']['osv']['observations']['failure']['mechanism'], 'HTTP_ERROR')
            self.assertEqual(result['sources']['knowledgeV2']['status'], 'READY')
            history = refresh_history.read(root)
            self.assertEqual(history['sources']['osv']['observations']['failure']['httpStatus'], 503)
            self.assertEqual(history['sources']['knowledgeV1']['observations']['failure']['mechanism'], 'UNCLASSIFIED')
            self.assertNotIn('credential-canary', (root / refresh_history.FILE).read_text())
            row = diagnostics.describe_source('knowledgeV2', {'status': 'READY', 'signatureVerified': True,
                'lastRefresh': history['sources']['osv']})
            self.assertEqual(row['diagnosis']['code'], 'READY')
            self.assertIn('transport', row['lastRefresh']['explanation'])


class SkillIdentityTests(unittest.TestCase):
    def test_skill_verifies_actual_files_and_detects_tamper_without_claiming_activation(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            raw = b'# Fixture skill\n'
            (root / 'SKILL.md').write_bytes(raw)
            files = {'SKILL.md': hashlib.sha256(raw).hexdigest()}
            digest = hashlib.sha256(json.dumps(files, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
            contract = {'schemaVersion': 1, 'contractVersion': '2.0.33', 'bundleSha256': digest, 'files': files}
            data = json.dumps(contract).encode()
            (root / 'contract.json').write_bytes(data)
            manifest = {'skill': {'contractVersion': '2.0.33', 'bundleSha256': digest},
                        'skillManifestSha256': hashlib.sha256(data).hexdigest()}
            with patch.object(installed.distribution, 'skill_root', return_value=root):
                actual = installed._skill(manifest)
                self.assertEqual(actual['status'], 'MATCHES_RELEASE_INVENTORY')
                self.assertEqual(actual['loadedByClient'], 'NOT_OBSERVED')
                (root / 'SKILL.md').write_text('tampered')
                self.assertEqual(installed._skill(manifest)['status'], 'INCOMPATIBLE')


if __name__ == '__main__':
    unittest.main()
