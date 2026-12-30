import hashlib
import json
import sqlite3
from contextlib import closing
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from deploom_mcp import shared_records_v2 as v2
from deploom_mcp import knowledge_contract_v2, source_diagnostics as diagnostics


def encode(data):
    return (json.dumps(data, sort_keys=True, separators=(",", ":")) + "\n").encode()


class SharedKnowledgeV2Tests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.key = Ed25519PrivateKey.generate()
        pub = self.key.public_key().public_bytes(
            encoding=serialization.Encoding.Raw, format=serialization.PublicFormat.Raw)
        self.pin = self.root / "pin.hex"
        self.pin.write_text(pub.hex())
        self.original_pin = v2.public_key_file
        v2.public_key_file = self.pin
        self.addCleanup(setattr, v2, "public_key_file", self.original_pin)
        self.record = {
            "schema": 2, "id": "react-dom-peer-renderer-alignment-18",
            "kind": "incompatibility", "package": "react-dom",
            "fromMajor": 18, "toMajor": 18, "packageManagers": ["npm"],
            "verifiedTransitions": [{"from": "18.2.0", "to": "18.3.1"}],
            "title": "Renderer peer requirements",
            "summary": "Source-backed mismatch evidence.",
            "conditions": ["React DOM renderer has a peer requirement."],
            "actions": ["Only align the React provider if host scope permits."],
            "verification": ["Strict frozen install", "Renderer tests"],
            "negativeControls": [{"name": "mismatch", "expected": "reject",
                                  "fixtureAssertion": "ERESOLVE"}],
            "evidence": {
                "source": "https://github.com/levencode-labs/deploom-npm/blob/" +
                          "36216f29d52bacd92e0b64e87433c8ed3e84b5a4/fixtures/react-renderers/check.cjs",
                "fixtureSha256": "a" * 64,
                "claim": {"package": "react-dom", "from": "18.2.0",
                          "to": "18.3.1", "check": "install", "outcome": "passed"}
            }
        }
        knowledge_contract_v2.validate_record(self.record)
        self.bucket = hashlib.sha256(b"react-dom").hexdigest()[:2]
        self.shard = encode({"schema": 2, "records": [self.record]})
        self.shard_sha = hashlib.sha256(self.shard).hexdigest()
        self.path = f"shards/{self.bucket}/{self.shard_sha}.json"
        self.index = {"schema": 2, "revision": 29, "sourceSha256": "c" * 64,
                      "recordCount": 1, "buckets": {self.bucket: [
                          {"path": self.path, "sha256": self.shard_sha,
                           "bytes": len(self.shard), "records": 1}]}}
        self._update()
        self.calls = []

    def _update(self):
        self.raw = encode(self.index)
        self.signature = self.key.sign(v2.DOMAIN + hashlib.sha256(self.raw).digest())
        self.resources = {v2.BASE + "index.json": self.raw,
                          v2.BASE + "index.sig": self.signature,
                          v2.BASE + self.path: self.shard}

    def fetch(self, url, limit, etag=None):
        self.calls.append(url)
        if url not in self.resources:
            raise FileNotFoundError(url)
        raw = self.resources[url]
        if len(raw) > limit:
            raise ValueError("oversized")
        return raw, None

    def test_persistent_pages_503_is_terminal_and_retains_previous_edition(self):
        from urllib.error import HTTPError
        from deploom_mcp import public_cache
        self.assertTrue(v2.refresh(self.root, self.fetch))
        before = v2.lookup(self.root, "react-dom", "18.2.0", "18.3.1")
        self.assertEqual(before["status"], "found")
        with patch.object(public_cache, "build_opener") as factory, \
                patch.object(public_cache.time, "sleep"), diagnostics.capture() as report:
            opener = factory.return_value
            opener.open.side_effect = [HTTPError(v2.BASE + "index.json", 503, "temporary", {}, None)
                                       for _ in range(2)]
            self.assertFalse(v2.refresh(self.root))
            self.assertEqual(opener.open.call_count, 2)
            self.assertEqual(report["failure"]["httpStatus"], 503)
        self.assertEqual(v2.lookup(self.root, "react-dom", "18.2.0", "18.3.1"), before)

    def test_configured_mirror_preserves_external_and_offline_policy(self):
        def read(path, limit):
            return self.fetch(v2.BASE + path, limit)[0]

        with patch.dict("os.environ", {
            "DEPLOOM_MCP_DISABLE_EXTERNAL_EVIDENCE": "1",
            "DEPLOOM_MCP_LOCAL_CACHE_ONLY": "0",
            "DEPLOOM_MCP_MIGRATION_OFFLINE": "0",
        }):
            self.assertFalse(v2.refresh(self.root, self.fetch))
            self.assertEqual(self.calls, [])
            self.assertTrue(v2.refresh_from_mirror(self.root, read))
            self.assertEqual(v2.lookup(self.root, "react-dom", "18.2.0", "18.3.1")["snapshotSource"],
                             "verified-pages")
            self.calls.clear()
            for flag in ("DEPLOOM_MCP_LOCAL_CACHE_ONLY", "DEPLOOM_MCP_MIGRATION_OFFLINE"):
                with patch.dict("os.environ", {flag: "1"}):
                    self.assertFalse(v2.refresh_from_mirror(self.root, read))
                    self.assertEqual(self.calls, [])

    def test_host_mirror_mode_reads_signed_queries_without_public_fallback(self):
        from deploom_mcp import shared_records
        from deploom_mcp.shared_knowledge_batch import lookup_batch

        def read(path, limit):
            return self.fetch(v2.BASE + path, limit)[0]

        query = dict(package="react-dom", from_version="18.2.0", to_version="18.3.1", package_manager="npm")
        with patch.dict("os.environ", {"DEPLOOM_MCP_RECORDS_MIRROR_ONLY": "1",
                                      "DEPLOOM_MCP_DISABLE_EXTERNAL_EVIDENCE": "0"}):
            self.assertFalse(v2.refresh(self.root, self.fetch))
            self.assertFalse(shared_records.refresh(self.root, self.fetch))
            self.assertEqual(self.calls, [])
            self.assertEqual(shared_records.lookup(self.root, "react-dom", "18.2.0", "18.3.1")["status"],
                             "snapshot-unavailable")
            self.assertTrue(v2.refresh_from_mirror(self.root, read))
            self.calls.clear()
            with patch.dict("os.environ", {"DEPLOOM_MCP_DISABLE_EXTERNAL_EVIDENCE": "1"}):
                hit = shared_records.lookup(self.root, "react-dom", "18.2.0", "18.3.1")
                self.assertEqual(hit["snapshotSource"], "verified-pages")
                batch = lookup_batch(self.root, [query])
                self.assertEqual(batch["results"][0]["status"], "found")
                with patch.dict("os.environ", {"DEPLOOM_MCP_KNOWLEDGE_DISABLED": "1"}):
                    self.assertFalse(v2.refresh_from_mirror(self.root, read))
                    self.assertEqual(lookup_batch(self.root, [query])["status"], "disabled-by-policy")
            self.assertEqual(self.calls, [])

    def test_source_exact_and_major_candidacy_without_network(self):
        self.assertTrue(v2.refresh(self.root, self.fetch))
        self.calls.clear()
        hit = v2.lookup(self.root, "react-dom", "18.2.0", "18.3.1")
        self.assertEqual("found", hit["status"])
        self.assertEqual("verified-pages", hit["snapshotSource"])
        self.assertEqual(2, hit["snapshotSchema"])
        self.assertEqual([], hit["recipes"])
        self.assertEqual("incompatibility", hit["knowledge"][0]["kind"])
        self.assertEqual("verified-exact-transition", hit["knowledge"][0]["matchStrength"])
        candidate = v2.lookup(self.root, "react-dom", "18.1.0", "18.3.2")
        self.assertEqual("major-line-candidate", candidate["knowledge"][0]["matchStrength"])
        self.assertTrue(candidate["knowledge"][0]["requiresProjectVerification"])
        composed = v2.lookup(self.root, "react-dom", "17.0.0", "18.3.1")
        self.assertEqual("intermediate-transition-candidate", composed["knowledge"][0]["matchStrength"])
        self.assertTrue(composed["knowledge"][0]["requiresProjectVerification"])
        self.assertEqual("no-matching-record", v2.lookup(self.root, "react-dom", "17.0.0", "18.0.0")["status"])
        self.assertEqual([], self.calls)

    def test_signature_corruption_rejected(self):
        self.resources[v2.BASE + "index.sig"] = b"\0" * 64
        self.assertFalse(v2.refresh(self.root, self.fetch))
        self.assertIsNone(v2.lookup(self.root, "react-dom", "18.2.0", "18.3.1"))

    def test_bad_shard_keeps_previous_trusted_edition(self):
        self.assertTrue(v2.refresh(self.root, self.fetch))
        self.index["revision"] = 30
        # A valid local content-addressed shard is reusable. Exercise a genuinely
        # new descriptor so the corrupted response must be fetched and rejected.
        self.record["summary"] = "A new source-exact observation."
        self.shard = encode({"schema": 2, "records": [self.record]})
        self.shard_sha = hashlib.sha256(self.shard).hexdigest()
        self.path = f"shards/{self.bucket}/{self.shard_sha}.json"
        self.index["buckets"][self.bucket] = [{"path": self.path, "sha256": self.shard_sha,
                                               "bytes": len(self.shard), "records": 1}]
        self._update()
        self.resources[v2.BASE + self.path] = self.shard[:-1]
        self.assertFalse(v2.refresh(self.root, self.fetch))
        self.assertEqual("found", v2.lookup(self.root, "react-dom", "18.2.0", "18.3.1")["status"])

    def test_revision_rollback_and_equal_revision_substitution(self):
        self.assertTrue(v2.refresh(self.root, self.fetch))
        self.index["revision"] = 28
        self._update()
        self.assertFalse(v2.refresh(self.root, self.fetch))
        self.index["revision"] = 29
        self.index["sourceSha256"] = "d" * 64
        self._update()
        self.assertFalse(v2.refresh(self.root, self.fetch))
        self.assertEqual("found", v2.lookup(self.root, "react-dom", "18.2.0", "18.3.1")["status"])

    def test_wrong_bucket_and_traversal_rejected(self):
        wrong = json.loads(self.raw)
        wrong["buckets"][self.bucket][0]["path"] = "../escape.json"
        bad = encode(wrong)
        signature = self.key.sign(v2.DOMAIN + hashlib.sha256(bad).digest())
        with self.assertRaises(ValueError):
            v2.verified_index(bad, signature)
        wrong_bucket = "ff" if self.bucket != "ff" else "ee"
        with self.assertRaises(ValueError):
            v2.verified_shard(self.shard, self.index["buckets"][self.bucket][0], wrong_bucket)

    def test_custom_mirror_callback_stays_on_caller_thread_by_default(self):
        with closing(sqlite3.connect(":memory:")) as store:
            store.execute("CREATE TABLE payload (path TEXT, data BLOB)")
            store.executemany("INSERT INTO payload VALUES (?,?)",
                              [(name.removeprefix(v2.BASE), data) for name, data in self.resources.items()])
            def read(path, limit):
                row = store.execute("SELECT data FROM payload WHERE path=?", (path,)).fetchone()
                if row is None:
                    raise FileNotFoundError(path)
                self.assertLessEqual(len(row[0]), limit)
                return row[0]
            self.assertTrue(v2.refresh_from_mirror(self.root, read))

    def test_stalled_shard_allows_concurrent_newer_activation(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Event

        started, resume = Event(), Event()
        def suspended(url, limit):
            if "/shards/" in url:
                started.set()
                if not resume.wait(8):
                    raise TimeoutError("Concurrent writer did not complete")
            return self.fetch(url, limit)

        newer = dict(self.resources)
        raw = encode(dict(self.index, revision=30))
        newer[v2.BASE + "index.json"] = raw
        newer[v2.BASE + "index.sig"] = self.key.sign(v2.DOMAIN + hashlib.sha256(raw).digest())
        def next_edition(url, limit):
            if url not in newer:
                raise FileNotFoundError(url)
            return newer[url], None

        with ThreadPoolExecutor(max_workers=2) as pool:
            older = pool.submit(v2.refresh, self.root, suspended)
            try:
                self.assertTrue(started.wait(4))
                active = pool.submit(v2.refresh, self.root, next_edition)
                self.assertTrue(active.result(timeout=4), "Writer blocked by another updater's network I/O")
            finally:
                resume.set()
            self.assertFalse(older.result(timeout=4), "Slower stale writer replaced the newer edition")
        with closing(sqlite3.connect(self.root / v2.DB)) as db:
            self.assertEqual(v2._read(db)[0]["revision"], 30)

    def test_cold_downloads_four_at_a_time_and_reuses_verified_shards_on_warm_refresh(self):
        from threading import Barrier, Event, Lock

        descriptors, payloads = [], {}
        for i in range(8):
            record = dict(self.record, id=f"react-dom-bounded-{i}")
            raw = encode({"schema": 2, "records": [record]})
            digest = hashlib.sha256(raw).hexdigest()
            path = f"shards/{self.bucket}/{digest}.json"
            descriptors.append({"path": path, "sha256": digest, "bytes": len(raw), "records": 1})
            payloads[v2.BASE + path] = raw
        self.index.update(recordCount=8, buckets={self.bucket: descriptors})
        self._update()
        self.resources.update(payloads)
        started = Barrier(4, timeout=5)
        lock = Lock()
        urls = list(payloads)
        completes = {url: Event() for url in urls}
        active = peak = count = 0

        def observed_fetch(url, limit):
            diagnostics.observe(url, http_status=200 if url in self.resources else 404)
            return self.fetch(url, limit)

        def fetch(url, limit):
            nonlocal active, peak, count
            if url not in payloads:
                return observed_fetch(url, limit)
            with lock:
                active += 1
                count += 1
                peak = max(peak, active)
            try:
                started.wait()
                index = urls.index(url)
                if index % 4 != 3:
                    self.assertTrue(completes[urls[index + 1]].wait(5))
                return observed_fetch(url, limit)
            finally:
                with lock:
                    active -= 1
                completes[url].set()

        with diagnostics.capture() as parallel:
            self.assertTrue(v2.refresh(self.root, fetch, parallel=True))
        self.assertEqual((peak, count), (4, 8))
        with diagnostics.capture() as sequential:
            self.assertTrue(v2.refresh(self.root / "sequential", observed_fetch))
        self.assertEqual(diagnostics.projection(sequential), diagnostics.projection(parallel))
        self.assertEqual((12, 8, True), (parallel["total"], len(parallel["events"]), parallel["truncated"]))
        with diagnostics.capture() as warm:
            self.assertTrue(v2.refresh(self.root, fetch, parallel=True))
        self.assertEqual((4, 4, False), (warm["total"], len(warm["events"]), warm["truncated"]))
        self.assertEqual(count, 8)
        self.assertEqual(len(v2.lookup(self.root, "react-dom", "18.2.0", "18.3.1")["knowledge"]), 8)

    def test_interrupted_parallel_refresh_drains_current_batch_without_committing(self):
        from concurrent.futures import Future
        from threading import Event, Timer

        for i in range(2):
            record = dict(self.record, id=f"react-dom-cancel-{i}")
            raw = encode({"schema": 2, "records": [record]})
            digest = hashlib.sha256(raw).hexdigest()
            path = f"shards/{self.bucket}/{digest}.json"
            self.index["buckets"][self.bucket].append({"path": path, "sha256": digest, "bytes": len(raw), "records": 1})
            self.resources[v2.BASE + path] = raw
        self.index["recordCount"] = 3
        self.resources[v2.BASE + "index.json"] = encode(self.index)
        self.resources[v2.BASE + "index.sig"] = self.key.sign(
            v2.DOMAIN + hashlib.sha256(self.resources[v2.BASE + "index.json"]).digest())
        active = Event()
        finished = Event()

        def read(url, limit):
            if url == v2.BASE + self.path:
                active.set()
                finished.wait(4)
            return self.fetch(url, limit)

        class InterruptedFuture(Future):
            def result(self, timeout=None):
                if not finished.is_set():
                    assert active.wait(2)
                    timer.start()
                    raise KeyboardInterrupt()
                return super().result(timeout)

        timer = Timer(0.15, finished.set)
        try:
            with patch.object(v2, "Future", InterruptedFuture), self.assertRaises(KeyboardInterrupt):
                v2.refresh(self.root, read, parallel=True)
            self.assertTrue(finished.is_set())
            self.assertIsNone(v2.lookup(self.root, "react-dom", "18.2.0", "18.3.1"))
        finally:
            finished.set()
            if timer.ident is not None:
                timer.join()

    def test_keyboard_interrupt_during_drain_preserves_cancellation_and_waits(self):
        from threading import Event, Timer
        from concurrent.futures import wait as real_wait

        record = dict(self.record, id="react-dom-drain-held")
        raw = encode({"schema": 2, "records": [record]})
        digest = hashlib.sha256(raw).hexdigest()
        path = f"shards/{self.bucket}/{digest}.json"
        self.index["buckets"][self.bucket].append({"path": path, "sha256": digest, "bytes": len(raw), "records": 1})
        self.index["recordCount"] = 2
        self._update()
        self.resources[v2.BASE + path] = raw
        active = Event()
        release = Event()
        complete = Event()
        def fetch(url, limit):
            if url == v2.BASE + self.path:
                assert active.wait(2)
                raise OSError("First shard refused")
            if url == v2.BASE + path:
                active.set()
                try:
                    assert release.wait(4)
                    return self.fetch(url, limit)
                finally:
                    complete.set()
            return self.fetch(url, limit)

        timer = Timer(0.15, release.set)
        def interrupt_on_first_wait(results):
            if timer.ident is None:
                timer.start()
                raise KeyboardInterrupt()
            return real_wait(results)

        try:
            with patch.object(v2, "wait", side_effect=interrupt_on_first_wait), self.assertRaises(KeyboardInterrupt):
                v2.refresh(self.root, fetch, parallel=True)
            self.assertTrue(complete.is_set())
        finally:
            release.set()
            if timer.ident is not None:
                timer.join()
        self.assertIsNone(v2.lookup(self.root, "react-dom", "18.2.0", "18.3.1"))

    def test_background_shard_read_does_not_delay_process_exit(self):
        import subprocess
        import sys

        script = """
import sys
from pathlib import Path
from threading import Event, Thread
sys.path[:0] = [str(Path('src').resolve()), str(Path('tests').resolve())]
from test_shared_records_v2 import SharedKnowledgeV2Tests, v2
f = SharedKnowledgeV2Tests()
f.setUp()
started = Event()
def wait_for_shard(url, limit):
    if '/shards/' in url:
        started.set()
        Event().wait(30)
    return f.fetch(url, limit)
Thread(target=v2.refresh, args=(f.root, wait_for_shard), daemon=True).start()
assert started.wait(5)
"""
        with tempfile.TemporaryDirectory() as temp:
            import os
            child = subprocess.run([sys.executable, "-c", script], cwd=Path(__file__).resolve().parents[1],
                                   env={**os.environ, "TEMP": temp, "TMP": temp, "TMPDIR": temp},
                                   capture_output=True, text=True, timeout=10)
            self.assertEqual(child.returncode, 0, child.stderr)

    def test_private_mode_has_no_external_fetches(self):
        with patch.dict("os.environ", {"DEPLOOM_MCP_LOCAL_CACHE_ONLY": "1"}):
            self.assertFalse(v2.refresh(self.root, self.fetch))
        self.assertEqual([], self.calls)


if __name__ == "__main__":
    unittest.main()

