"""Replay the 32 exact queries from mcp/main-inspection.json of the November audit."""
import asyncio
import json
import sqlite3
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from deploom_mcp import shared_knowledge_batch as batch
from deploom_mcp.shared_knowledge_evidence import lookup_evidence


class RecordedBatchTests(unittest.TestCase):
    def test_revision_67_answers_every_query_with_pinned_detail(self):
        archive = Path(__file__).parent / "fixtures" / "reaudit-batch-revision-67.zip"
        with tempfile.TemporaryDirectory() as tmp, zipfile.ZipFile(archive) as fixture:
            root = Path(tmp)
            queries = json.loads(fixture.read("queries.json"))
            self.assertEqual(32, len(queries))
            with sqlite3.connect(root / batch.scoped.DB) as db:
                batch.signed._tables(db)
                db.execute("INSERT INTO edition VALUES (1,?,?,0)", (fixture.read("index.json"), fixture.read("index.sig")))
                for name in fixture.namelist():
                    if name not in {"index.json", "index.sig", "queries.json"}:
                        db.execute("INSERT INTO shard VALUES (?,?)", (name, fixture.read(name)))
            db.close()
            with patch.dict("os.environ", {"DEPLOOM_MCP_LOCAL_CACHE_ONLY":"1","DEPLOOM_MCP_DISABLE_EXTERNAL_EVIDENCE":"0"}):
                result = batch.lookup_batch(root, queries)
                self.assertEqual(result, batch.lookup_batch(root, queries))
                self.assertEqual("d9e8c0f3f08539005d8282d5ef6109a9e54cc27213899096444fb72058a3c972", result["snapshotSha256"])
                self.assertEqual(55, sum(row["matchingCount"] for row in result["results"]))
                from deploom_mcp.server import get_shared_migration_knowledge_batch_tool
                with patch("deploom_mcp.shared_records.directory", return_value=root):
                    wire = asyncio.run(get_shared_migration_knowledge_batch_tool(queries))
                data = wire.model_dump(by_alias=True, exclude_none=True)
                message = json.dumps({"jsonrpc":"2.0","id":17,"result":data}, ensure_ascii=False, separators=(",", ":"))
                self.assertLessEqual(len(message.encode("utf-8")), 32768)
                structured = data["structuredContent"]
                self.assertEqual(structured, json.loads(wire.content[0].text))
                self.assertEqual(32, len(structured["results"]))
                for row in structured["results"]:
                    card = row["knowledge"][0]
                    self.assertTrue(card["title"])
                    self.assertEqual("UNKNOWN", card["applicability"]["status"])
                    self.assertEqual(row["matchingCount"], row["omittedCount"] + len(row["knowledge"]))
                self.assertLessEqual(batch._wire_size(result), 32 * 1024)
                for query, row in zip(queries, result["results"], strict=True):
                    with self.subTest(package=query["package"]):
                        self.assertTrue(row["knowledge"])
                        card = row["knowledge"][0]
                        self.assertEqual("UNKNOWN", card["applicability"]["status"])
                        self.assertEqual(row["matchingCount"], len(row["knowledge"]) + row["omittedCount"])
                        detail = lookup_evidence(root, **row["evidenceRequest"], record_id=card["recordId"])
                        self.assertEqual(card["title"], detail["knowledge"][0]["title"])
                        self.assertEqual(card["sourceCommit"], detail["knowledge"][0]["sourceCommit"])
                observed = {"status":"OBSERVED","manager":"yarn","inputDigest":"a" * 64}
                with patch.object(batch, "project_observation", return_value=observed), \
                     patch("deploom_mcp.shared_records.directory", return_value=root):
                    blocked = asyncio.run(get_shared_migration_knowledge_batch_tool(queries, "."))
                projected = json.loads(blocked.content[0].text)
                self.assertTrue(projected["ok"], projected)
                self.assertLessEqual(len(blocked.model_dump_json(by_alias=True, exclude_none=True).encode()), 32768)
                for row in projected["results"]:
                    app = row["knowledge"][0]["applicability"]
                    self.assertEqual("CONTRADICTED", app["status"])
                    conditions = (app["contradictedConditions"] if "contradictedConditions" in app
                                  else projected["contradictedConditions"][app["contradictionSet"]])
                    self.assertIn("query-manager", [entry["conditionId"] for entry in conditions])
