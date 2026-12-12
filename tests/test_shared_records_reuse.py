"""Content-addressed reuse still verifies every byte before edition activation."""
import copy
import hashlib
import sqlite3
import unittest
from contextlib import closing
from threading import Barrier

from deploom_mcp import shared_records_v2 as signed, source_diagnostics as diagnostics
import test_shared_records_v2 as fixtures


INDEX_URLS = [signed.BASE + part for part in ("index.json", "index.sig", "freshness.json", "freshness.sig")]


class SignedShardReuseTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.SharedKnowledgeV2Tests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.records = [copy.deepcopy(self.fixture.record)]
        another = copy.deepcopy(self.fixture.record)
        another["id"] = "react-second-bucket"
        another["package"] = another["evidence"]["claim"]["package"] = "react"
        self.records.append(another)
        self._edition(29)
        self.assertTrue(signed.refresh(self.fixture.root, self.fixture.fetch))
        self.fixture.calls.clear()
        with closing(sqlite3.connect(self.fixture.root / signed.DB)) as db:
            self.previous_shards = {r[0] for r in db.execute("SELECT data FROM shard")}

    def _edition(self, revision):
        buckets = {}
        for record in self.records:
            bucket = hashlib.sha256(record["package"].encode()).hexdigest()[:2]
            buckets.setdefault(bucket, []).append(record)
        index = {"schema": 2, "revision": revision, "sourceSha256": "c" * 64,
                 "recordCount": len(self.records), "buckets": {}}
        resources = {}
        for bucket, rows in buckets.items():
            raw = fixtures.encode({"schema": 2, "records": rows})
            digest = hashlib.sha256(raw).hexdigest()
            path = f"shards/{bucket}/{digest}.json"
            resources[signed.BASE + path] = raw
            index["buckets"][bucket] = [{"path": path, "sha256": digest, "bytes": len(raw), "records": len(rows)}]
        raw = fixtures.encode(index)
        resources[signed.BASE + "index.json"] = raw
        resources[signed.BASE + "index.sig"] = self.fixture.key.sign(signed.DOMAIN + hashlib.sha256(raw).digest())
        self.fixture.resources = resources
        self.index = index

    def test_due_unchanged_edition_reads_only_signed_index_metadata(self):
        with closing(sqlite3.connect(self.fixture.root / signed.DB)) as db, db:
            db.execute("UPDATE edition SET checked=0")
        self.assertTrue(signed.refresh(self.fixture.root, self.fixture.fetch, if_due=True))
        self.assertEqual(INDEX_URLS, self.fixture.calls)
        self.assertEqual("found", signed.lookup(self.fixture.root, "react", "18.2.0", "18.3.1")["status"])

    def test_one_changed_bucket_fetches_only_new_shard(self):
        self.records[0]["summary"] = "A separately pinned new observation."
        self._edition(30)
        self.assertTrue(signed.refresh(self.fixture.root, self.fixture.fetch))
        self.assertEqual(INDEX_URLS + [signed.BASE + self.index["buckets"][
            self.fixture.bucket][0]["path"]], self.fixture.calls)
        hit = signed.lookup(self.fixture.root, "react-dom", "18.2.0", "18.3.1")
        self.assertEqual(self.records[0]["summary"], hit["knowledge"][0]["summary"])

    def test_corrupt_cached_shard_is_refetched_even_when_path_is_unchanged(self):
        bucket = hashlib.sha256(b"react-dom").hexdigest()[:2]
        path = self.index["buckets"][bucket][0]["path"]
        with closing(sqlite3.connect(self.fixture.root / signed.DB)) as db, db:
            db.execute("UPDATE shard SET data=? WHERE path=?", (b"corrupt", path))
        self.assertTrue(signed.refresh(self.fixture.root, self.fixture.fetch))
        self.assertEqual(INDEX_URLS + [signed.BASE + path], self.fixture.calls)
        self.assertEqual("found", signed.lookup(self.fixture.root, "react-dom", "18.2.0", "18.3.1")["status"])

    def test_changed_invalid_shard_never_activates_partial_edition(self):
        self.records[0]["summary"] = "A separately pinned new observation."
        self._edition(30)
        bucket = hashlib.sha256(b"react-dom").hexdigest()[:2]
        path = self.index["buckets"][bucket][0]["path"]
        self.fixture.resources[signed.BASE + path] = b"corrupt"
        self.assertFalse(signed.refresh(self.fixture.root, self.fixture.fetch))
        with closing(sqlite3.connect(self.fixture.root / signed.DB)) as db, db:
            self.assertEqual(29, signed._read(db)[0]["revision"])
        self.assertEqual("Source-backed mismatch evidence.", signed.lookup(
            self.fixture.root, "react-dom", "18.2.0", "18.3.1")["knowledge"][0]["summary"])


    def test_parallel_failure_beyond_sample_limit_reports_all_workers_and_rolls_back(self):
        for i in range(8):
            record = copy.deepcopy(self.records[0])
            record["id"] = f"parallel-observation-{i}"
            record["package"] = record["evidence"]["claim"]["package"] = f"fixture-{i}"
            self.records.append(record)
        self._edition(30)
        index = signed.verified_index(self.fixture.resources[signed.BASE + "index.json"],
                                      self.fixture.resources[signed.BASE + "index.sig"])
        paths = [desc["path"] for bucket in index["buckets"].values() for desc in bucket
                 if self.fixture.resources[signed.BASE + desc["path"]] not in self.previous_shards]
        failures = {paths[4]: TimeoutError("private-canary"), paths[7]: ConnectionError("private-canary")}
        started = Barrier(4, timeout=5)

        def read(path, limit):
            if path in paths[4:]:
                started.wait()
            if path in failures:
                problem = failures[path]
                diagnostics.observe(signed.BASE + path, error=problem)
                raise problem
            diagnostics.observe(signed.BASE + path, http_status=200)
            return self.fixture.fetch(signed.BASE + path, limit)[0]

        with diagnostics.capture() as report:
            self.assertFalse(signed.refresh_from_mirror(self.fixture.root, read, parallel=True))
        result = diagnostics.projection(report)
        self.assertEqual((12, 8, True), (result["total"], len(result["events"]), result["truncated"]))
        self.assertTrue(all("mechanism" not in event for event in result["events"]))
        self.assertEqual({"TIMEOUT": 1, "CONNECTION_FAILURE": 1}, result["failureCounts"])
        self.assertEqual(result["failureCounts"], result["workerFailureCounts"])
        self.assertEqual("TIMEOUT", result["failure"]["mechanism"])
        self.assertNotIn("private-canary", str(result))
        with closing(sqlite3.connect(self.fixture.root / signed.DB)) as db:
            self.assertEqual(29, signed._read(db)[0]["revision"])
            self.assertEqual(self.previous_shards, {r[0] for r in db.execute("SELECT data FROM shard")})


if __name__ == "__main__":
    unittest.main()
