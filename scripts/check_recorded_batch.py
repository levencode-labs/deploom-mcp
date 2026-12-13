"""Replay the 32 exact queries from mcp/main-inspection.json of the November audit."""
import asyncio
import hashlib
import os
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from deploom_mcp import shared_knowledge_batch as batch
from deploom_mcp.shared_knowledge_evidence import lookup_evidence


class RecordedBatchTests(unittest.TestCase):
    def test_revision_67_answers_every_query_with_pinned_detail(self):
        fixture = json.loads((Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "reaudit-batch-revision-67.json").read_bytes())
        site = Path(os.environ["DEPLOOM_BATCH_FIXTURE_V3"]).resolve()
        raw = (site / "index.json").read_bytes()
        self.assertEqual(fixture["indexSha256"], hashlib.sha256(raw).hexdigest())
        sig = bytes.fromhex(fixture["signatureHex"])
        index = batch.scoped.verified_index(raw, sig)
        self.assertEqual(fixture["revision"], index["revision"])
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            queries = fixture["queries"]
            self.assertEqual(32, len(queries))
            buckets = {hashlib.sha256(q["package"].encode()).hexdigest()[:2] for q in queries}
            with sqlite3.connect(root / batch.scoped.DB) as db:
                batch.signed._tables(db)
                db.execute("INSERT INTO edition VALUES (1,?,?,0)", (raw, sig))
                for bucket in buckets:
                    for descriptor in index["buckets"][bucket]:
                        name = descriptor["path"]
                        data = (site / name).read_bytes()
                        batch.scoped.verified_shard(data, descriptor, bucket)
                        db.execute("INSERT INTO shard VALUES (?,?)", (name, data))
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
                wire_bytes = len(message.encode("utf-8"))
                print(f"32-query signed replay, JSON-RPC response: {wire_bytes} UTF-8 bytes")
                self.assertLessEqual(wire_bytes, 32768)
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
                from deploom_mcp import workspace_impact
                selected = (("typescript", "5.9.2", "6.0.3"), ("prettier", "2.8.8", "3.0.0"),
                            ("tailwindcss", "3.4.4", "4.3.3"), ("react-test-renderer", "18.3.1", "19.3.0"),
                            ("jsdom", "26.1.0", "27.0.0"), ("vite", "7.3.6", "8.3.8"),
                            ("vitest", "2.1.2", "5.0.0"), ("react-dom", "18.2.0", "18.3.1"))
                transitions = [{"package": name, "fromVersion": before, "toVersion": after, "dependencyOwners": ["."]}
                               for name, before, after in selected]
                with patch.object(workspace_impact, "knowledge_directory", return_value=root):
                    workspace_impact._transition_evidence(root, root, transitions, {}, "", "CACHE_ONLY")
                summaries = []
                for transition in transitions:
                    evidence = transition["evidence"]["signedKnowledge"]
                    for card in evidence["records"]:
                        if card.get("detailLevel") == "summary":
                            summaries.append(card)
                            self.assertNotIn("conditions", card)
                            self.assertEqual("UNKNOWN", card["recipientApplicability"])
                            details = lookup_evidence(root, **evidence["evidenceRequest"], record_id=card["recordId"])
                            self.assertEqual(card["sourceCommit"], details["knowledge"][0]["sourceCommit"])
                self.assertTrue(summaries)
                observed = {"status":"OBSERVED","manager":"yarn","inputDigest":"a" * 64}
                with patch.object(batch, "project_observation", return_value=observed), \
                     patch("deploom_mcp.shared_records.directory", return_value=root):
                    blocked = asyncio.run(get_shared_migration_knowledge_batch_tool(queries, "."))
                projected = json.loads(blocked.content[0].text)
                self.assertTrue(projected["ok"], projected)
                self.assertLessEqual(len(blocked.model_dump_json(by_alias=True, exclude_none=True).encode()), 32768)
                for row in projected["results"]:
                    app = row["knowledge"][0]["applicability"]
                    self.assertEqual("NOT_APPLICABLE", app["status"])
                    conditions = (app["contradictedConditions"] if "contradictedConditions" in app
                                  else projected["contradictedConditions"][app["contradictionSet"]])
                    self.assertIn("query-manager", [entry["conditionId"] for entry in conditions])


if __name__ == "__main__":
    unittest.main()
