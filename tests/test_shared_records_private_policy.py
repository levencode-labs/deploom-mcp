"""Single and batch readers must honor the same host-selected trust domain."""
from contextlib import nullcontext
import unittest
from unittest.mock import patch

from deploom_mcp import host_evidence_policy, shared_records, shared_knowledge_batch as batch
from deploom_mcp.shared_knowledge_evidence import lookup_evidence
import test_shared_knowledge_batch as fixtures


class SingleKnowledgePrivatePolicyTests(unittest.TestCase):
    def setUp(self):
        settings = {
            "DEPLOOM_MCP_PRIVATE_SCOPES": "@org",
            "DEPLOOM_MCP_PRIVATE_KNOWLEDGE_DIR": "",
            "DEPLOOM_MCP_RECORDS_MIRROR_ONLY": "0",
            "DEPLOOM_MCP_LOCAL_CACHE_ONLY": "0",
            "DEPLOOM_MCP_DISABLE_EXTERNAL_EVIDENCE": "0",
            "DEPLOOM_MCP_MIGRATION_OFFLINE": "0",
            "DEPLOOM_MCP_KNOWLEDGE_DISABLED": "0",
        }
        environment = patch.dict("os.environ", settings)
        environment.start()
        self.addCleanup(environment.stop)
        self.fixture = fixtures.SignedBatchKnowledgeTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        public = self.fixture._record()
        public["package"] = public["evidence"]["claim"]["package"] = "@org/widget"
        public["id"] = "public-same-name-widget"
        self.fixture.records.append(public)
        self.fixture._publish()
        offline = patch("socket.getaddrinfo", side_effect=AssertionError("Lookup must remain offline"))
        offline.start()
        self.addCleanup(offline.stop)

    def pair(self, package="@org/widget"):
        single = shared_records.lookup(self.fixture.root, package, "18.2.0", "18.3.1")
        multiple = batch.lookup_batch(self.fixture.root, [fixtures.query(package)])
        return single, multiple["results"][0]

    def test_private_scope_without_snapshot_never_uses_public_same_name(self):
        single, multiple = self.pair()
        self.assertEqual("skipped-private-scope", multiple["status"])
        self.assertEqual(multiple["status"], single["status"])
        self.assertEqual([], single["knowledge"])
        self.assertEqual("none", single["snapshotSource"])
        self.assertEqual([], single["observations"])
        self.assertEqual([], single["recipes"])

    def test_operator_signed_private_snapshot_is_used_by_both_readers(self):
        _, settings = self.fixture._private_snapshot()
        with patch.dict("os.environ", settings):
            single, multiple = self.pair()
        self.assertEqual("found", single["status"])
        self.assertEqual("verified-private-local", single["snapshotSource"])
        self.assertEqual(settings["DEPLOOM_MCP_PRIVATE_KNOWLEDGE_SHA256"], single["snapshotSha256"])
        self.assertEqual(2, single["snapshotSchema"])
        self.assertEqual(multiple["knowledge"], single["knowledge"])
        self.assertEqual("b" * 40, single["knowledge"][0]["sourceCommit"])
        self.assertEqual("ADVISORY_ONLY", single["authority"])
        self.assertTrue(single["requiresProjectVerification"])

    def test_private_snapshot_failure_does_not_fall_back_to_public_same_name(self):
        _, settings = self.fixture._private_snapshot()
        for overrides in (
            {"DEPLOOM_MCP_PRIVATE_KNOWLEDGE_SHA256": "a" * 64},
            {"DEPLOOM_MCP_PRIVATE_KNOWLEDGE_PUBLIC_KEY": "a" * 64},
            {"DEPLOOM_MCP_PRIVATE_KNOWLEDGE_SOURCE": "https://other.example.invalid/team/knowledge/-/blob/"},
        ):
            with self.subTest(overrides=overrides), patch.dict("os.environ", settings | overrides):
                single, multiple = self.pair()
            self.assertEqual("private-snapshot-unavailable", multiple["status"])
            self.assertEqual(multiple["status"], single["status"])
            self.assertEqual([], single["knowledge"])
            self.assertEqual("none", single["snapshotSource"])

    def test_unreadable_scope_policy_cannot_admit_a_signed_private_corpus(self):
        record = self.fixture._record()
        record["evidence"]["source"] = "https://git.example.invalid/team/knowledge/-/blob/" + "b" * 40 + "/fixtures/widget/check.cjs"
        _, settings = self.fixture._private_snapshot(records=[record])
        with patch.dict("os.environ", settings | {"DEPLOOM_MCP_PRIVATE_SCOPES": "@org"}):
            for result in self.pair():
                self.assertEqual("private-snapshot-unavailable", result["status"], result)
        for missing_core in (False, True):
            scopes = "@org" if missing_core else "@org,@@bad"
            policy = patch.object(host_evidence_policy, "_scope_normalizer", side_effect=ValueError("Missing Core policy"))
            with self.subTest(missing_core=missing_core), patch.dict("os.environ", settings | {
                "DEPLOOM_MCP_PRIVATE_SCOPES": scopes,
            }), (policy if missing_core else nullcontext()):
                single, multiple = self.pair("react-dom")
                detail = lookup_evidence(self.fixture.root, "react-dom", "18.2.0", "18.3.1")
                for result in (single, multiple, detail):
                    self.assertEqual("private-snapshot-unavailable", result["status"], result)
                    self.assertEqual([], result["knowledge"])

    def test_private_no_match_does_not_fall_back_to_public_same_name(self):
        record = self.fixture._record()
        record["package"] = record["evidence"]["claim"]["package"] = "@org/another"
        record["evidence"]["source"] = "https://git.example.invalid/team/knowledge/-/blob/" + "b" * 40 + "/fixtures/widget/check.cjs"
        _, settings = self.fixture._private_snapshot(records=[record])
        with patch.dict("os.environ", settings):
            single, multiple = self.pair()
        self.assertEqual("no-matching-record", multiple["status"])
        self.assertEqual(multiple["status"], single["status"])
        self.assertEqual("verified-private-local", single["snapshotSource"])
        self.assertEqual([], single["knowledge"])

    def test_mirror_opt_in_and_disabled_policy_precede_private_reads(self):
        _, settings = self.fixture._private_snapshot()
        without_opt_in = settings | {
            "DEPLOOM_MCP_RECORDS_MIRROR_ONLY": "0", "DEPLOOM_MCP_DISABLE_EXTERNAL_EVIDENCE": "0",
        }
        with patch.dict("os.environ", without_opt_in), patch.object(
            batch.private, "_read_bytes", side_effect=AssertionError("Private opt-in required"),
        ):
            single, multiple = self.pair()
        self.assertEqual("skipped-private-scope", single["status"])
        self.assertEqual(single["status"], multiple["status"])
        for overrides in (
            {"DEPLOOM_MCP_KNOWLEDGE_DISABLED": "1"},
            {"DEPLOOM_MCP_RECORDS_MIRROR_ONLY": "0", "DEPLOOM_MCP_DISABLE_EXTERNAL_EVIDENCE": "1"},
        ):
            with patch.dict("os.environ", settings | overrides), patch.object(
                batch.private, "load_snapshot", side_effect=AssertionError("Disabled"),
            ):
                single = shared_records.lookup(self.fixture.root, "@org/widget", "18.2.0", "18.3.1")
                multiple = batch.lookup_batch(self.fixture.root, [fixtures.query("@org/widget")])
            self.assertEqual("disabled-by-policy", single["status"])
            self.assertEqual(single["status"], multiple["status"])

    def test_public_signed_lookup_and_legacy_bundled_fallback_stay_available(self):
        single, multiple = self.pair("react-dom")
        self.assertEqual("found", single["status"])
        self.assertEqual("verified-pages", single["snapshotSource"])
        self.assertEqual(single["knowledge"][0]["id"], multiple["knowledge"][0]["id"])
        legacy = shared_records.lookup(None, "react-dom", "18.2.0", "18.3.1")
        self.assertEqual("bundled", legacy["snapshotSource"])
        self.assertEqual("found", legacy["status"])
        self.assertTrue(legacy["observations"])


if __name__ == "__main__":
    unittest.main()
