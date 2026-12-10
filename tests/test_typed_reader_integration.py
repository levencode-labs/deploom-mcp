"""One reader-first rollout: explicit refresh, diagnostics, plan and retained proofs."""
from contextlib import closing
import copy
from hashlib import sha256
import io
import json
import os
import sqlite3
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

from deploom_mcp import cache_status, installed_diagnostics as installed, knowledge_freshness as lifetime
from deploom_mcp import public_cache, refresh_history, shared_records, shared_records_v2 as signed
from deploom_mcp import shared_records_v3 as scoped, shared_records_v4 as typed
from deploom_mcp import shared_knowledge_batch as batch, shared_knowledge_evidence as evidence
import test_knowledge_predicates as fixtures
from test_knowledge_freshness import NOW, POSITIONAL, QUERY, publish
from test_shared_knowledge_batch import compact


class Response(io.BytesIO):
    status = 200
    headers = {}


class TypedReaderIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.SignedTypedKnowledgeTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.root = self.fixture.fx.root
        self.osv = self.root / "osv-cache"
        self.osv.mkdir()
        self.clock = self.enterContext(patch("time.time", return_value=NOW))
        self.enterContext(patch.dict(os.environ, {
            "DEPLOOM_MCP_RECORDS_DIR": str(self.root), "DEPLOOM_MCP_KNOWLEDGE_V4": "0",
            "DEPLOOM_MCP_LOCAL_CACHE_ONLY": "0", "DEPLOOM_MCP_DISABLE_EXTERNAL_EVIDENCE": "0",
            "DEPLOOM_MCP_MIGRATION_OFFLINE": "0", "DEPLOOM_MCP_RECORDS_MIRROR_ONLY": "0",
            "DEPLOOM_MCP_KNOWLEDGE_DISABLED": "0",
        }))
        self.enterContext(patch("socket.socket", side_effect=AssertionError("No real network")))
        self.resources = dict(self.fixture.fx.resources)
        self.calls = []
        self.edition(scoped, bounded=False)
        self.edition(typed, bounded=True)
        self.enterContext(patch.object(public_cache, "build_opener", return_value=self))
        self.enterContext(patch.object(public_cache, "refresh", return_value="osv-fixture"))
        self.enterContext(patch.object(shared_records, "refresh", return_value=True))

    def edition(self, reader, *, bounded):
        record = copy.deepcopy(self.fixture.record)
        if reader is scoped:
            record["schema"] = 2
            del record["applicability"]
        raw = compact({"schema": record["schema"], "records": [record]})
        bucket = sha256(record["package"].encode()).hexdigest()[:2]
        digest = sha256(raw).hexdigest()
        path = f"shards/{bucket}/{digest}.json"
        index = compact({"schema": reader.SCHEMA, "revision": 71 if bounded else 30,
                         "sourceSha256": "b" * 64, "recordCount": 1,
                         "buckets": {bucket: [{"path": path, "sha256": digest, "bytes": len(raw), "records": 1}]}})
        key = self.fixture.fx.key
        self.resources.update({reader.BASE + path: raw, reader.BASE + "index.json": index,
                               reader.BASE + "index.sig": key.sign(reader.DOMAIN + sha256(index).digest())})
        if bounded:
            publish(self.resources, reader.BASE, key)
        else:
            for name in ("freshness.json", "freshness.sig"):
                self.resources.pop(reader.BASE + name, None)

    def open(self, request, timeout):
        url = request.full_url
        self.calls.append(url)
        if url not in self.resources:
            raise HTTPError(url, 404, "Fixture unavailable", {}, None)
        return Response(self.resources[url])

    def diagnose(self):
        before = list(self.calls)
        report = installed.get_installed_state(osv_root=self.osv, records_root=self.root, knowledge_query=QUERY)
        self.assertEqual(before, self.calls, "Local diagnostics must not fetch an edition")
        return report

    def activate(self):
        with patch.dict(os.environ, {"DEPLOOM_MCP_KNOWLEDGE_V4": "1"}):
            result = public_cache.refresh_all(self.osv)
        self.assertEqual("READY", result["status"], result)
        self.assertEqual("READY", result["sources"]["knowledgeV4"]["status"])
        self.assertTrue(any(url.startswith(typed.BASE) for url in self.calls))
        self.assertNotIn("react-dom", json.dumps(self.calls))
        self.assertEqual("READY", refresh_history.read(self.osv, self.root)["sources"]["knowledgeV4"]["status"])

    def test_reader_first_refresh_then_activate_and_retain_proof_across_all_routes(self):
        old = public_cache.refresh_all(self.osv)
        self.assertEqual("READY", old["status"], old)
        self.assertNotIn("knowledgeV4", old["sources"])
        self.assertFalse(any(url.startswith(typed.BASE) for url in self.calls))
        self.assertFalse((self.root / typed.DB).exists())
        disabled = self.diagnose()
        self.assertEqual("NOT_CONFIGURED", disabled["sources"]["knowledgeV4"]["status"])
        self.assertEqual(3, disabled["selectedKnowledgeSnapshot"]["schema"])
        old_pin = batch.lookup_batch(self.root, [QUERY])["results"][0]["evidenceRequest"]
        self.activate()
        ready = self.diagnose()
        self.assertEqual([1, 2, 3, 4], ready["runtime"]["supportedKnowledgeSchemas"])
        self.assertEqual(4, ready["selectedKnowledgeSnapshot"]["schema"])
        self.assertEqual(4, ready["knowledgeQuery"]["snapshotSchema"])
        self.assertEqual("VERIFIED", ready["sources"]["knowledgeV4"]["dimensions"]["publicationSignature"])
        self.assertEqual(4, shared_records.lookup(self.root, *POSITIONAL)["snapshotSchema"])
        self.assertIn("knowledgeV4: READY", installed.human_readable(ready))
        self.clock.return_value = NOW + lifetime.AGE
        expired = self.diagnose()
        self.assertIsNone(expired["selectedKnowledgeSnapshot"])
        self.assertEqual("EXPIRED", expired["knowledgeQuery"]["diagnosis"]["code"])
        self.assertEqual("COMPLETE", expired["sources"]["knowledgeV4"]["dimensions"]["completeness"])
        self.assertEqual("READY", expired["sources"]["knowledgeV3"]["status"])
        for response in (shared_records.lookup(self.root, *POSITIONAL), batch.lookup_batch(self.root, [QUERY]),
                         evidence.lookup_evidence(self.root, **old_pin)):
            self.assertEqual(lifetime.EXPIRED, response["reason"])
        with patch.object(installed, "_osv_directory", return_value=None):
            report = installed.get_installed_state(records_root=self.root)
            self.assertIsNone(report["selectedKnowledgeSnapshot"])

    def test_damaged_index_and_failed_update_do_not_erase_the_bound_window(self):
        self.activate()
        self.resources[typed.BASE + "index.sig"] = bytes(64)
        result = public_cache.refresh_all(self.osv)
        self.assertEqual("PARTIAL", result["status"])
        retained = self.diagnose()
        self.assertEqual(4, retained["selectedKnowledgeSnapshot"]["schema"])
        self.assertEqual("UNKNOWN", retained["sources"]["knowledgeV4"]["lastRefresh"]["status"])
        self.assertEqual("SIGNATURE_INVALID", retained["sources"]["knowledgeV4"]["lastRefresh"]["observations"]["failure"]["mechanism"])
        with closing(sqlite3.connect(self.root / typed.DB)) as db, db:
            db.execute("UPDATE edition SET sig=?", (bytes(64),))
        damaged = self.diagnose()
        self.assertIsNone(damaged["selectedKnowledgeSnapshot"])
        row = damaged["sources"]["knowledgeV4"]
        self.assertEqual("INVALID", row["dimensions"]["signature"])
        self.assertEqual("VERIFIED", row["dimensions"]["publicationSignature"])
        self.assertEqual(lifetime.INDEX_UNAVAILABLE, shared_records.lookup(self.root, *POSITIONAL)["reason"])
        self.assertEqual(lifetime.INDEX_UNAVAILABLE, batch.lookup_batch(self.root, [QUERY])["reason"])

    def test_timeless_v4_cannot_override_older_bounded_v3(self):
        self.edition(typed, bounded=False)
        self.edition(scoped, bounded=True)
        self.activate()
        current = self.diagnose()
        self.assertEqual(3, current["selectedKnowledgeSnapshot"]["schema"])
        self.assertEqual(3, current["knowledgeQuery"]["snapshotSchema"])
        self.assertEqual(3, shared_records.lookup(self.root, *POSITIONAL)["snapshotSchema"])
        self.clock.return_value = NOW + lifetime.AGE
        self.assertIsNone(self.diagnose()["selectedKnowledgeSnapshot"])
        self.assertEqual(lifetime.EXPIRED, batch.lookup_batch(self.root, [QUERY])["reason"])

    def test_explicit_activation_does_not_override_cache_only_or_mirror_only(self):
        for variable in ("DEPLOOM_MCP_LOCAL_CACHE_ONLY", "DEPLOOM_MCP_RECORDS_MIRROR_ONLY",
                         "DEPLOOM_MCP_DISABLE_EXTERNAL_EVIDENCE", "DEPLOOM_MCP_KNOWLEDGE_DISABLED"):
            with self.subTest(variable=variable), patch.dict(os.environ, {variable: "1", "DEPLOOM_MCP_KNOWLEDGE_V4": "1"}):
                result = public_cache.refresh_all(self.osv)
                self.assertEqual("UNKNOWN", result["sources"]["knowledgeV4"]["status"])
                self.assertFalse(any(url.startswith(typed.BASE) for url in self.calls))
                self.assertFalse((self.root / typed.DB).exists())
