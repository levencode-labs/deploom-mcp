"""Memo cannot replace current byte, policy, lifetime or recipient checks."""
import copy
import hashlib
import json
import unittest
from unittest.mock import patch

from deploom_mcp import knowledge_contract_v2 as contract
from deploom_mcp import record_contract as json_contract
from deploom_mcp import shared_knowledge_batch as batch
from deploom_mcp import shared_records_v2 as signed
from deploom_mcp import verified_object_cache as memo
import test_shared_knowledge_batch as fixture
from test_shared_knowledge_batch import compact, query


class VerifiedObjectMemoTests(unittest.TestCase):
    def setUp(self):
        memo.clear()
        self.addCleanup(memo.clear)
        self.fx = fixture.SignedBatchKnowledgeTests()
        self.fx.setUp()
        self.addCleanup(self.fx.doCleanups)
        self.raw = self.fx.resources[signed.BASE + "index.json"]
        self.sig = self.fx.resources[signed.BASE + "index.sig"]
        self.index = signed.verified_index(self.raw, self.sig)
        self.bucket = next(iter(self.index["buckets"]))
        self.desc = self.index["buckets"][self.bucket][0]
        self.shard = self.fx.resources[signed.BASE + self.desc["path"]]
        signed.verified_shard(self.shard, self.desc, self.bucket)

    def test_exact_bytes_reuse_decode_and_validation_without_exposing_mutable_cache(self):
        with patch.object(signed, "parse", side_effect=AssertionError("Unchanged bytes must not decode")):
            index = signed.verified_index(self.raw, self.sig)
            rows = signed.verified_shard(self.shard, self.desc, self.bucket)
        index["buckets"].clear()
        rows[0]["conditions"].clear()
        self.assertTrue(signed.verified_index(self.raw, self.sig)["buckets"])
        self.assertTrue(signed.verified_shard(self.shard, self.desc, self.bucket)[0]["conditions"])

    def test_same_size_corruption_bad_signature_key_domain_schema_and_scope_are_rejected(self):
        from cryptography.exceptions import InvalidSignature
        bad = self.raw.replace(b'"schema":2', b'"schema":3')
        self.assertEqual(len(bad), len(self.raw))
        for raw, sig, settings in ((bad, self.sig, {}), (self.raw, b"x" * 64, {}),
                                   (self.raw, self.sig, {"domain": b"other\x00"}),
                                   (self.raw, self.sig, {"schema": 3})):
            with self.subTest(settings=settings), self.assertRaises((ValueError, InvalidSignature)):
                signed.verified_index(raw, sig, **settings)
        old = self.fx.pin.read_text()
        self.fx.pin.write_text("01" * 32)
        with self.assertRaises((ValueError, InvalidSignature)):
            signed.verified_index(self.raw, self.sig)
        self.fx.pin.write_text(old)
        for options in ({"require_scope": True}, {"typed": True}):
            with self.assertRaises(ValueError):
                signed.verified_shard(self.shard, self.desc, self.bucket, **options)
        changed = self.shard.replace(b"React", b"ReacX")
        with self.assertRaises(ValueError):
            signed.verified_shard(changed, self.desc, self.bucket)

    def test_stricter_active_limits_are_checked_before_warm_reuse(self):
        for module, name, limit, call in (
            (signed, "INDEX_LIMIT", len(self.raw) - 1, lambda: signed.verified_index(self.raw, self.sig)),
            (signed, "SHARD_LIMIT", len(self.shard) - 1, lambda: signed.verified_shard(self.shard, self.desc, self.bucket)),
            (json_contract, "LIMIT", 2, lambda: signed.verified_index(self.raw, self.sig)),
            (contract, "MAX_RECORD_BYTES", 2, lambda: signed.verified_shard(self.shard, self.desc, self.bucket)),
        ):
            with self.subTest(limit=name), patch.object(module, name, limit), self.assertRaises(ValueError):
                call()

    def test_current_private_policy_is_applied_after_warm_public_validation(self):
        first = batch.lookup_batch(self.fx.root, [query()])
        self.assertEqual("found", first["results"][0]["status"])
        with patch.dict("os.environ", {"DEPLOOM_MCP_KNOWLEDGE_DISABLED": "1"}):
            self.assertEqual("disabled-by-policy", batch.lookup_batch(self.fx.root, [query()])["status"])
        with patch.dict("os.environ", {"DEPLOOM_MCP_PRIVATE_SCOPES": "@org"}):
            result = batch.lookup_batch(self.fx.root, [query("@org/private", "1.0.0", "2.0.0")])
            self.assertEqual("skipped-private-scope", result["results"][0]["status"])

    def test_project_input_changes_are_reobserved_after_warm_validation(self):
        from test_knowledge_predicates import SignedTypedKnowledgeTests
        fixture = SignedTypedKnowledgeTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        fixture.publish()
        before = fixture.lookup()
        self.assertEqual("APPLICABLE", before["results"][0]["knowledge"][0]["applicability"]["status"])
        path = fixture.project / "package.json"
        manifest = json.loads(path.read_text())
        manifest["workspaces"] = ["packages/*"]
        path.write_text(json.dumps(manifest))
        child = fixture.project / "packages" / "app"
        child.mkdir(parents=True)
        (child / "package.json").write_text('{"name":"recipient-app","version":"1.0.0"}')
        lock = {"lockfileVersion": 3, "packages": {"": manifest,
                "packages/app": {"name": "recipient-app", "version": "1.0.0"},
                "node_modules/recipient-app": {"resolved": "packages/app", "link": True}}}
        (fixture.project / "package-lock.json").write_text(json.dumps(lock))
        after = fixture.lookup()
        self.assertNotEqual(before["projectObservation"]["inputDigest"], after["projectObservation"]["inputDigest"])
        self.assertEqual("NOT_APPLICABLE", after["results"][0]["knowledge"][0]["applicability"]["status"])

    def test_memo_is_bounded_and_failures_are_not_remembered(self):
        with patch.object(memo, "MAX_RAW_BYTES", 10), patch.object(memo, "MAX_ENTRIES", 2):
            memo.clear()
            for value in range(10):
                memo.remember(("test", value), 6, {"number": value})
            self.assertLessEqual(memo._raw_bytes, 10)
            self.assertLessEqual(len(memo._entries), 2)
            self.assertIsNone(memo.get(("test", 8)))
            self.assertEqual({"number": 9}, memo.get(("test", 9)))
        before = len(memo._entries)
        with self.assertRaises(ValueError):
            signed.verified_shard(b"bad", self.desc, self.bucket)
        self.assertEqual(before, len(memo._entries))
