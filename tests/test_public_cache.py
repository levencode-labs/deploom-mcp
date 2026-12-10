import gzip
import hashlib
import io
import json
import sqlite3
import tempfile
import time
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.error import HTTPError
from urllib.parse import urlsplit

from deploom_mcp import public_cache as cache


class PublicCacheTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        db = self.root / "test.sqlite"
        with closing(sqlite3.connect(db)) as conn:
            conn.execute("CREATE TABLE advisory (name,id,severity,versions,ranges)")
            conn.execute("INSERT INTO advisory VALUES ('example','TEST-01','HIGH','[]','[]')")
            conn.execute("PRAGMA user_version=1")
            conn.commit()
        self.blob = gzip.compress(db.read_bytes(), mtime=0)
        digest = hashlib.sha256(self.blob).hexdigest()
        now = int(time.time())
        self.manifest = dict(schema=1, ecosystem="npm", source=cache.SOURCE, published=now,
                             expires=now + cache.AGE, rows=1, sha256=digest, size=len(self.blob),
                             unpacked=db.stat().st_size, asset=f"npm-{digest}.sqlite.gz",
                             tag=f"osv-{now}-{digest[:16]}")
        self.calls = []
        self.etag = '"one"'

    def fetch(self, url, limit, etag=None):
        self.calls.append((url, etag))
        raw = json.dumps(self.manifest).encode()
        base = cache.RELEASES + self.manifest["tag"] + "/"
        if url == cache.POINTER:
            if self.etag == etag:
                return None, self.etag
            return json.dumps(dict(schema=1, tag=self.manifest["tag"], manifest=base + "manifest.json",
                                   sha256=hashlib.sha256(raw).hexdigest())).encode(), self.etag
        if url == base + "manifest.json":
            return raw, None
        if url == base + self.manifest["asset"]:
            return self.blob, None
        self.fail("Unexpected HTTP request")

    def test_two_profiles_use_identical_requests_and_warm_repeat_downloads_no_asset(self):
        first, second = self.root / "profile-a", self.root / "profile-b"
        cache.refresh(first, self.fetch)
        initial = self.calls[:]
        self.calls.clear()
        cache.refresh(second, self.fetch)
        self.assertEqual(initial, self.calls)
        self.calls.clear()
        cache.refresh(first, self.fetch)
        self.assertEqual([(cache.POINTER, self.etag)], self.calls)

    def test_failed_refresh_preserves_active_database_and_pointer(self):
        root = self.root / "profile"
        cache.refresh(root, self.fetch)
        before = (root / "active.json").read_bytes()
        self.etag = '"two"'
        for key, value in (("schema", 2), ("expires", 0), ("source", "unknown"), ("rows", 0)):
            with self.subTest(key=key):
                original = self.manifest[key]
                self.manifest[key] = value
                with self.assertRaises(ValueError):
                    cache.refresh(root, self.fetch)
                self.manifest[key] = original
                self.assertEqual((root / "active.json").read_bytes(), before)
        with self.assertRaises(OSError):
            cache.refresh(root, lambda *args: (_ for _ in ()).throw(OSError("offline")))
        self.assertTrue(cache.usable(root, json.loads(before)))

    def test_partial_download_never_activates(self):
        root = self.root / "profile"
        self.blob = self.blob[:-1]
        with self.assertRaisesRegex(ValueError, "digest or size"):
            cache.refresh(root, self.fetch)
        self.assertFalse((root / "active.json").exists())


class PublicCacheTransportTests(unittest.TestCase):
    url = cache.RELEASES + "osv-1795000000-" + "a" * 16 + "/manifest.json"
    redirected = "https://release-assets.githubusercontent.com/github-production-release-asset/test?jwt=expired"

    def reply(self, body=b"signed manifest", etag='"fresh"'):
        response = io.BytesIO(body)
        response.headers = {"ETag": etag}
        return response

    def expired(self, *, url=None, reason="jwt:expired", code=618):
        body = io.BytesIO(b"expired signed redirect")
        return HTTPError(url or self.redirected, code, reason, {}, body)

    def test_expired_release_redirect_retries_original_resource_once(self):
        error = self.expired()
        opener = Mock()
        opener.open.side_effect = [error, self.reply()]
        with patch.object(cache, "build_opener", return_value=opener):
            self.assertEqual((b"signed manifest", '"fresh"'), cache.get(self.url, 1024))
        first, retry = opener.open.call_args_list
        self.assertEqual(self.url, first.args[0].full_url)
        original = urlsplit(self.url)
        refreshed = urlsplit(retry.args[0].full_url)
        self.assertEqual((original.scheme, original.netloc, original.path),
                         (refreshed.scheme, refreshed.netloc, refreshed.path))
        self.assertRegex(refreshed.query, r"^deploom_retry=[0-9]+$")
        self.assertEqual("no-cache", retry.args[0].get_header("Cache-control"))
        self.assertTrue(error.fp.closed)
        self.assertTrue(0 < retry.kwargs["timeout"] <= first.kwargs["timeout"] <= 45)

    def test_rounded_deadline_never_exceeds_the_budget_on_either_attempt(self):
        opener = Mock()
        opener.open.side_effect = [self.expired(), self.reply()]
        with patch.object(cache, "build_opener", return_value=opener), patch.object(cache, "time") as clock:
            # A coarse clock can return the same observation on both attempts.
            # (467.007 + 45) - 467.007 rounds up to 45.00000000000006.
            clock.monotonic.return_value = 467.007
            clock.time_ns.return_value = 123
            self.assertEqual((b"signed manifest", '"fresh"'), cache.get(self.url, 1024))
        self.assertEqual([45, 45], [call.kwargs["timeout"] for call in opener.open.call_args_list])

    def test_expired_retry_retains_response_budget(self):
        opener = Mock()
        response = self.reply(b"oversized")
        opener.open.side_effect = [self.expired(), response]
        with patch.object(cache, "build_opener", return_value=opener):
            with self.assertRaisesRegex(ValueError, "exceeds limit"):
                cache.get(self.url, 2)
        self.assertTrue(response.closed)
        self.assertEqual(2, opener.open.call_count)

    def test_http_errors_outside_expired_trusted_release_are_not_retried(self):
        for original, error in (
                (cache.POINTER, self.expired()),
                (self.url + "?untrusted=value", self.expired()),
                (self.url, self.expired(url="https://untrusted.invalid/asset")),
                (self.url, self.expired(code=403)),
                (self.url, self.expired(reason="another failure"))):
            with self.subTest(original=original, error=error):
                opener = Mock()
                opener.open.side_effect = error
                with patch.object(cache, "build_opener", return_value=opener):
                    with self.assertRaises(HTTPError):
                        cache.get(original, 1024)
                self.assertEqual(1, opener.open.call_count)
                self.assertTrue(error.fp.closed)

    def test_second_expiry_is_terminal_and_both_responses_close(self):
        first, second = self.expired(), self.expired()
        opener = Mock()
        opener.open.side_effect = [first, second]
        with patch.object(cache, "build_opener", return_value=opener):
            with self.assertRaises(HTTPError) as raised:
                cache.get(self.url, 1024)
        self.assertIs(second, raised.exception)
        self.assertEqual(2, opener.open.call_count)
        self.assertTrue(first.fp.closed and second.fp.closed)

    def test_expired_redirect_does_not_restart_the_open_deadline(self):
        error = self.expired()
        opener = Mock()
        opener.open.side_effect = error
        with patch.object(cache, "build_opener", return_value=opener), patch.object(
                cache.time, "monotonic", side_effect=[100, 100, 145]):
            with self.assertRaises(HTTPError):
                cache.get(self.url, 1024)
        self.assertEqual(1, opener.open.call_count)
        self.assertTrue(error.fp.closed)

    def test_release_retry_does_not_expand_redirect_trust(self):
        from urllib.request import Request

        handler = cache.ReleaseRedirects()
        for destination in ("http://release-assets.githubusercontent.com/file",
                            "https://release-assets.githubusercontent.com.attacker.invalid/file",
                            "https://example.invalid/file", "https://user@github.com/file"):
            with self.subTest(destination=destination), self.assertRaisesRegex(ValueError, "Unexpected release redirect"):
                handler.redirect_request(Request(self.url), io.BytesIO(), 302, "Found", {}, destination)

    def test_conditional_not_modified_is_unchanged(self):
        error = self.expired(url=cache.POINTER, code=304, reason="Not Modified")
        opener = Mock()
        opener.open.side_effect = error
        with patch.object(cache, "build_opener", return_value=opener):
            self.assertEqual((None, '"old"'), cache.get(cache.POINTER, 1024, '"old"'))
        self.assertEqual(1, opener.open.call_count)
        self.assertEqual('"old"', opener.open.call_args.args[0].get_header("If-none-match"))
        self.assertTrue(error.fp.closed)
