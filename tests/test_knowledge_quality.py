"""Stage C user path and negative controls on locally signed fixed inputs."""
import copy
import hashlib
import json
import os
import sqlite3
import subprocess
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from deploom_mcp import shared_knowledge_batch as batch
from deploom_mcp import shared_knowledge_evidence as evidence
from deploom_mcp import shared_records_v3 as scoped
from deploom_mcp.knowledge_recommendations import recommendation_id, recommendation_identity
import test_shared_knowledge_batch as fixture
from test_shared_knowledge_batch import compact, query


class KnowledgeQualityTests(unittest.TestCase):
    def setUp(self):
        self.fx = fixture.SignedBatchKnowledgeTests()
        self.fx.setUp()
        self.addCleanup(self.fx.doCleanups)

    def publish(self, records):
        self.fx.records = records
        self.fx._publish()

    def publish_scoped_pair(self, records):
        self.publish([{k: v for k, v in row.items() if k != "evidenceScope"} for row in records])
        buckets, resources = {}, {}
        index = {"schema": 3, "revision": self.fx.revision, "sourceSha256": "b" * 64,
                 "recordCount": len(records), "buckets": {}}
        for record in records:
            prefix = hashlib.sha256(record["package"].encode()).hexdigest()[:2]
            buckets.setdefault(prefix, []).append(record)
        for prefix, rows in buckets.items():
            raw = compact({"schema": 2, "records": rows})
            digest = hashlib.sha256(raw).hexdigest()
            name = f"shards/{prefix}/{digest}.json"
            index["buckets"][prefix] = [{"path": name, "sha256": digest, "bytes": len(raw), "records": len(rows)}]
            resources[scoped.BASE + name] = raw
        raw = compact(index)
        resources[scoped.BASE + "index.json"] = raw
        resources[scoped.BASE + "index.sig"] = self.fx.key.sign(scoped.DOMAIN + hashlib.sha256(raw).digest())
        def fetch(url, limit, etag=None):
            if url not in resources:
                raise FileNotFoundError(url)
            return resources[url], None

        self.assertTrue(scoped.refresh(self.fx.root, fetch))

    def lookup(self, request=None, **kwargs):
        return batch.lookup_batch(self.fx.root, [request or query()], **kwargs)

    def test_equivalent_guidance_keeps_all_sources_and_paged_provenance(self):
        first = self.fx._record()
        second = copy.deepcopy(first)
        second.update(id="equivalent-other-source", title="Different editorial title", summary="A second source explains the same repair.")
        second["evidence"]["source"] = second["evidence"]["source"].replace("b79d3291010f068ebb87a3ecbcd72a8ab4f67130", "c" * 40)
        second["evidence"]["fixtureSha256"] = "c" * 64
        self.publish([first, second])
        row = self.lookup()["results"][0]
        self.assertEqual((2, 1, 1, 0), tuple(row[k] for k in ("matchingRecordCount", "matchingCount", "deduplicatedCount", "omittedCount")))
        card = row["knowledge"][0]
        self.assertEqual(2, card["sourceCount"])
        self.assertEqual(1, card["relatedRecordCount"])
        details = evidence.lookup_evidence(self.fx.root, **row["evidenceRequest"], recommendation_id=card["recommendationId"], limit=1)
        self.assertEqual(2, details["matchingRecordCount"])
        self.assertEqual(1, details["pagination"]["nextOffset"])
        next_page = evidence.lookup_evidence(self.fx.root, **details["evidenceRequest"], offset=1, limit=1)
        self.assertNotEqual(details["knowledge"][0]["recordId"], next_page["knowledge"][0]["recordId"])
        self.assertIsNone(next_page["pagination"]["nextOffset"])
        sources = {c["evidence"]["source"] for c in details["knowledge"] + next_page["knowledge"]}
        self.assertEqual({first["evidence"]["source"], second["evidence"]["source"]}, sources)

    def test_different_actions_conditions_managers_and_transitions_are_distinct(self):
        original = self.fx._record()
        variants = []
        for number in range(5):
            item = copy.deepcopy(original)
            item["id"] = f"different-meaning-{number}"
            variants.append(item)
        variants[1]["actions"] = ["Repair a different API."]
        variants[2]["conditions"] = ["This package is used without its DOM renderer."]
        variants[3]["packageManagers"] = ["npm", "yarn"]
        variants[4]["verifiedTransitions"][0]["from"] = "18.1.0"
        variants[4]["evidence"]["claim"]["from"] = "18.1.0"
        self.publish(variants)
        row = self.lookup()["results"][0]
        self.assertEqual(5, row["matchingCount"])
        self.assertEqual(5, len({card["recommendationId"] for card in row["knowledge"]}))
        self.assertTrue(all(card["relatedRecordCount"] == 0 for card in row["knowledge"]))

    def test_identity_is_canonical_and_shared_with_coverage(self):
        record = self.fx._record()
        reverse = copy.deepcopy(record)
        reverse["conditions"] = list(reversed(reverse["conditions"]))
        reverse["packageManagers"] = list(reversed(reverse["packageManagers"]))
        self.assertEqual(recommendation_id(record), recommendation_id(reverse))
        canonical = json.dumps(recommendation_identity(record), sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()
        self.assertEqual("rec-" + hashlib.sha256(canonical).hexdigest(), recommendation_id(record))
        vector = json.loads((Path(__file__).parent / "fixtures" / "recommendation_identity_vectors.json").read_text())
        for item in vector["vectors"]:
            self.assertEqual(item["recommendationId"], recommendation_id(item["record"]))

    def test_order_is_deterministic_and_exact_strength_is_separate_from_scope(self):
        cards = []
        for number in range(12):
            record = self.fx._record()
            record.update(id=f"ranked-record-{number:03d}", actions=[f"Repair distinct API {number}."])
            cards.append(record)
        cards[0]["evidenceScope"] = {"schema": 1, "level": "fixture-behavior", "retainedInputSha256": "b" * 64,
            "archiveStatus": "UNKNOWN", "archiveReason": "MISSING_ARCHIVE_EVIDENCE", "projectStatus": "UNKNOWN", "conditionsRequired": True}
        self.publish(cards)
        a = self.lookup()
        # Compare projections after another publication: the public revision and
        # index digest intentionally change, recommendation ordering does not.
        self.publish(list(reversed(cards)))
        b = self.lookup()
        for result in (a, b):
            row = result["results"][0]
            self.assertEqual(12, row["matchingRecordCount"])
            self.assertEqual(12, row["matchingCount"])
            self.assertEqual(4, row["omittedCount"])
            self.assertEqual(4, row["omittedSourceRecordCount"])
            self.assertEqual(8, row["displayedRecommendationCount"])
            self.assertEqual("ranked-record-000", row["knowledge"][0]["id"])
            card = row["knowledge"][0]
            self.assertEqual("verified-exact-transition", card["matchStrength"])
            self.assertEqual("fixture-behavior", card["evidenceScope"]["level"])
            self.assertEqual("UNKNOWN", card["applicability"]["status"])
            self.assertTrue(card["applicability"]["unknownConditions"])
        self.assertEqual([c["id"] for c in a["results"][0]["knowledge"]], [c["id"] for c in b["results"][0]["knowledge"]])
        row = b["results"][0]
        complete = []
        offset = 0
        while True:
            page = evidence.lookup_evidence(self.fx.root, **row["evidenceRequest"], offset=offset, limit=3)
            complete.extend(c["id"] for c in page["knowledge"])
            offset = page["pagination"]["nextOffset"]
            if offset is None:
                break
        self.assertEqual(12, len(complete))
        self.assertEqual(set(c["id"] for c in cards), set(complete))

    def test_detail_pin_rejects_revision_digest_schema_and_missing_local_edition(self):
        row = self.lookup()["results"][0]
        request = row["evidenceRequest"]
        current = evidence.lookup_evidence(self.fx.root, **request)
        self.assertEqual("found", current["status"])
        for altered in ({"snapshot_revision": request["snapshot_revision"] + 1}, {"snapshot_sha256": "f" * 64}):
            response = evidence.lookup_evidence(self.fx.root, **(request | altered))
            self.assertEqual("snapshot-changed", response["status"])
            self.assertEqual([], response["knowledge"])
        self.assertEqual("snapshot-unavailable", evidence.lookup_evidence(self.fx.root, **(request | {"snapshot_schema": 3}))["status"])
        self.publish(self.fx.records)
        self.assertEqual("snapshot-changed", evidence.lookup_evidence(self.fx.root, **request)["status"])
        self.assertEqual("invalid-request", evidence.lookup_evidence(self.fx.root, **query(), offset=1)["status"])

    def test_signature_and_shard_corruption_cannot_supply_details(self):
        request = self.lookup()["results"][0]["evidenceRequest"]
        for table, column, value in (("edition", "sig", b"x" * 64), ("shard", "data", b"{}")):
            with self.subTest(table=table):
                self.fx._publish()
                request = self.lookup()["results"][0]["evidenceRequest"]
                with closing(sqlite3.connect(self.fx.root / batch.signed.DB)) as db, db:
                    db.execute(f"UPDATE {table} SET {column}=?", (value,))
                response = evidence.lookup_evidence(self.fx.root, **request)
                self.assertEqual("snapshot-unavailable", response["status"])
                self.assertEqual([], response["knowledge"])

    def test_read_only_knowledge_rejects_writer_state_without_sidecars(self):
        request = self.lookup()["results"][0]["evidenceRequest"]
        database = self.fx.root / batch.signed.DB
        for suffix in ("-wal", "-journal"):
            marker = Path(str(database) + suffix)
            marker.write_bytes(b"writer-state")
            before = {p.name: p.read_bytes() for p in self.fx.root.iterdir() if p.is_file()}
            self.assertEqual("snapshot-unavailable", evidence.lookup_evidence(self.fx.root, **request)["status"])
            self.assertEqual("snapshot-unavailable", self.lookup()["status"])
            after = {p.name: p.read_bytes() for p in self.fx.root.iterdir() if p.is_file()}
            self.assertEqual(before, after)
            # Legacy three-argument evidence must not reopen rejected v2/v3
            # files via the historical reader (which can create WAL sidecars).
            with patch.object(batch.signed, "lookup", side_effect=AssertionError("No v2 retry")), patch.object(
                scoped, "lookup", side_effect=AssertionError("No v3 retry")):
                unpinned = evidence.lookup_evidence(self.fx.root, "react-dom", "18.2.0", "18.3.1")
                self.assertEqual("snapshot-unavailable", unpinned["status"])
                self.assertEqual("KNOWLEDGE_SNAPSHOT_BUSY", unpinned.get("reason"))
            self.assertEqual(before, {p.name: p.read_bytes() for p in self.fx.root.iterdir() if p.is_file()})
            marker.unlink()
        self.assertFalse(Path(str(database) + "-shm").exists())
        original = batch._stable_file
        calls = 0
        def changed(path):
            nonlocal calls
            calls += 1
            identity = original(path)
            return identity if calls == 1 else (*identity[:-1], identity[-1] + 1)
        with patch.object(batch, "_stable_file", side_effect=changed):
            self.assertEqual("snapshot-unavailable", evidence.lookup_evidence(self.fx.root, **request)["status"])

    def test_valid_large_v1_fallback_returns_honest_bounded_error(self):
        from deploom_mcp import shared_records as legacy
        directory = self.fx.root / "legacy"
        directory.mkdir()
        rows = [{"schema": 1, "package": "react-dom", "from": "18.2.0", "to": "18.3.1",
                 "source": f"https://github.com/levencode-labs/deploom-npm/blob/{number:040x}/fixtures/react-renderers/check.cjs",
                 "recipe": "align-react-renderers"} for number in range(400)]
        raw = compact({"schema": 1, "revision": 100, "history": [], "knowledge": rows})
        signature = self.fx.key.sign(legacy.DOMAIN + hashlib.sha256(raw).digest())
        with patch.object(legacy, "public_key_file", self.fx.pin):
            self.assertEqual(400, len(legacy.verified(raw, signature)["knowledge"]))
            with closing(sqlite3.connect(directory / legacy.DATABASE)) as db, db:
                db.execute("CREATE TABLE signed (id INTEGER PRIMARY KEY, data BLOB, sig BLOB, active INTEGER)")
                db.execute("INSERT INTO signed VALUES(1,?,?,1)", (raw, signature))
            response = evidence.lookup_evidence(directory, "react-dom", "18.2.0", "18.3.1")
        self.assertFalse(response["ok"])
        self.assertEqual("response-too-large", response["status"])
        self.assertEqual(400, response["legacyMatchingCount"])
        self.assertEqual(400, response["truncation"]["omittedRecords"])
        self.assertEqual([], response["recipes"])
        self.assertLessEqual(batch._wire_size(response), batch.MAX_OUTPUT_BYTES)

    def test_missing_evidence_is_honest_and_default_path_is_read_only(self):
        request = self.lookup()["results"][0]["evidenceRequest"]
        before = {p.name: p.read_bytes() for p in self.fx.root.iterdir() if p.is_file()}
        with (patch("socket.getaddrinfo", side_effect=AssertionError("No network")),
              patch("subprocess.run", side_effect=AssertionError("No execution")),
              patch("deploom_mcp.project_capabilities.get_project_capabilities", side_effect=AssertionError("No implicit project read"))):
            response = evidence.lookup_evidence(self.fx.root, **request)
            self.lookup()
        after = {p.name: p.read_bytes() for p in self.fx.root.iterdir() if p.is_file()}
        self.assertEqual(before, after)
        card = response["knowledge"][0]
        available = card["evidenceAvailability"]
        self.assertEqual("NOT_PROVIDED", available["retainedInputs"]["status"])
        self.assertFalse(available["retainedInputs"]["manifestAvailable"])
        self.assertFalse(available["fixtureSource"]["bytesAvailable"])
        self.assertEqual("NOT_IN_SIGNED_RECORD", available["reports"]["status"])
        self.assertEqual(card["verification"][0], card["nextProjectCheck"])
        self.assertEqual("ADVISORY_ONLY", card["authority"])

    def test_optional_local_manager_observation_confirms_or_contradicts_without_accepting_project(self):
        project = self.fx.root / "project"
        project.mkdir()
        (project / "package.json").write_text('{"name":"local-project","version":"1.0.0"}')
        lock = project / "package-lock.json"
        lock.write_text('{"name":"local-project","version":"1.0.0","lockfileVersion":3,"packages":{}}')
        a = self.lookup(project_path=str(project.resolve()))
        applicable = a["results"][0]["knowledge"][0]["applicability"]
        self.assertEqual("UNKNOWN", applicable["status"])
        self.assertEqual("npm", applicable["confirmedConditions"][0]["observed"])
        self.assertTrue(applicable["unknownConditions"])
        lock.unlink()
        (project / "yarn.lock").write_text('# yarn lockfile v1\n')
        b = self.lookup(project_path=str(project.resolve()))
        applicable = b["results"][0]["knowledge"][0]["applicability"]
        self.assertEqual("NOT_APPLICABLE", applicable["status"])
        self.assertEqual("yarn", applicable["contradictedConditions"][0]["observed"])
        self.assertEqual("yarn-classic", b["projectObservation"]["managerMode"])
        self.assertEqual("no-matching-record", self.lookup(query(manager="yarn"))["results"][0]["status"])

    def test_detail_byte_limit_preserves_next_offset_and_all_large_records(self):
        records = []
        for number in range(12):
            row = self.fx._record()
            row.update(id=f"large-evidence-{number:03d}", summary="S" * 1000,
                       actions=[f"Repair {number}: " + "A" * 450 for _ in range(1)],
                       conditions=[f"Condition {n}: " + "B" * 375 for n in range(8)],
                       verification=[f"Check {n}: " + "C" * 475 for n in range(4)])
            records.append(row)
        self.publish(records)
        summary = self.lookup()
        self.assertEqual(batch._wire_size(summary), summary["truncation"]["bytes"])
        request = summary["results"][0]["evidenceRequest"]
        offset, seen = 0, []
        while True:
            page = evidence.lookup_evidence(self.fx.root, **request, offset=offset, limit=8)
            self.assertTrue(page["ok"], page)
            self.assertLessEqual(batch._wire_size(page), batch.MAX_OUTPUT_BYTES)
            self.assertEqual(batch._wire_size(page), page["truncation"]["bytes"])
            self.assertEqual(page["pagination"]["returned"], len(page["knowledge"]))
            seen.extend(item["id"] for item in page["knowledge"])
            offset = page["pagination"]["nextOffset"]
            if offset is None:
                break
        self.assertEqual(12, len(seen))
        self.assertEqual(set(item["id"] for item in records), set(seen))

    def test_private_evidence_uses_private_digest_and_no_public_fallback(self):
        _, settings = self.fx._private_snapshot()
        with patch.dict("os.environ", settings), patch.object(batch, "read_edition", side_effect=AssertionError("No public DB")):
            lookup = batch.lookup_batch(None, [query("@org/widget")])
            request = lookup["results"][0]["evidenceRequest"]
            page = evidence.lookup_evidence(None, **request)
            self.assertEqual("found", page["status"])
            self.assertEqual("verified-private-local", page["snapshotSource"])
            self.assertIsNone(page["snapshotRevision"])
            self.assertEqual(settings["DEPLOOM_MCP_PRIVATE_KNOWLEDGE_SHA256"], page["snapshotSha256"])
            changed = evidence.lookup_evidence(None, **(request | {"snapshot_sha256": "f" * 64}))
            self.assertEqual("snapshot-changed", changed["status"])

    def test_mixed_public_v3_private_v2_plan_preserves_each_snapshot_schema(self):
        public = self.fx._record()
        public["evidenceScope"] = {"schema": 1, "level": "fixture-behavior", "retainedInputSha256": "b" * 64,
            "archiveStatus": "UNKNOWN", "archiveReason": "MISSING_ARCHIVE_EVIDENCE", "projectStatus": "UNKNOWN", "conditionsRequired": True}
        self.publish_scoped_pair([public])
        _, settings = self.fx._private_snapshot()
        from deploom_mcp.workspace_impact import build_project_impact
        project = self.fx.root / "mixed-project"
        project.mkdir()
        targets = [{"declaration": [".", "dependencies", name], "baselineLock": ["unused", "18.2.0"],
                    "selectedVersion": "18.3.1"} for name in ("react-dom", "@org/widget")]
        with patch.dict("os.environ", settings), patch("deploom_mcp.workspace_impact.knowledge_directory", return_value=self.fx.root):
            impact = build_project_impact(project, targets, ["."], "c" * 64,
                                          registry="https://registry.npmjs.org", evidence_mode="CACHE_ONLY")
        by_name = {row["package"]: row["evidence"]["signedKnowledge"] for row in impact["transitions"]}
        self.assertEqual(3, by_name["react-dom"]["snapshotSchema"])
        private = by_name["@org/widget"]
        self.assertEqual(2, private["snapshotSchema"])
        self.assertEqual(2, private["evidenceRequest"]["snapshot_schema"])
        self.assertIsNone(private["snapshotRevision"])
        self.assertEqual(settings["DEPLOOM_MCP_PRIVATE_KNOWLEDGE_SHA256"], private["snapshotSha256"])

    def test_reference_catalog_keeps_reviewed_bytes_under_git_autocrlf(self):
        from deploom_mcp import knowledge_references as refs
        path = "src/deploom_mcp/knowledge-reference-catalog.json"
        rule = b"/" + path.encode() + b" text eol=lf\n"
        attributes = (Path(__file__).resolve().parents[1] / ".gitattributes").read_bytes()
        self.assertIn(rule, attributes)
        original = refs.CATALOG.read_bytes()
        self.assertEqual(refs.CATALOG_SHA256, hashlib.sha256(original).hexdigest())
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            target = root / path
            target.parent.mkdir(parents=True)
            target.write_bytes(original)
            (root / ".gitattributes").write_bytes(attributes)

            def git(*args):
                return subprocess.run(["git", "-C", str(root), "-c", "core.autocrlf=true",
                    "-c", "core.safecrlf=false", "-c", f"core.attributesFile={os.devnull}", *args],
                    check=True, capture_output=True)

            git("init")
            git("add", ".gitattributes", path)
            target.unlink()
            git("checkout-index", "--force", "--", path)
            self.assertEqual(original, target.read_bytes())
            self.assertEqual(5, len(refs._parse(target.read_bytes())["records"]))

            # Reproduce the original Windows failure without changing user Git
            # configuration or accepting normalized bytes at the trust check.
            (root / ".gitattributes").write_bytes(attributes.replace(rule, b""))
            target.unlink()
            git("checkout-index", "--force", "--", path)
            changed = target.read_bytes()
            self.assertIn(b"\r\n", changed)
            self.assertNotEqual(original, changed)
            with self.assertRaisesRegex(ValueError, "differ from reviewed source"):
                refs._parse(changed)

    def test_reference_catalog_cannot_attach_to_modified_records_or_scope(self):
        from deploom_mcp import knowledge_references as refs
        records = json.loads((Path(__file__).parent / "fixtures" / "stage_b_knowledge.json").read_text())["records"]
        original = records[-1]
        first = refs.references_for(original)
        self.assertIsNotNone(first)
        expected = copy.deepcopy(first)
        first["reports"].clear()
        first["jointMigration"]["packages"][0]["to"] = "999.0.0"
        self.assertEqual(expected, refs.references_for(original))
        for key, value in (("actions", ["A different repair."]), ("summary", "A changed explanation.")):
            modified = copy.deepcopy(original)
            modified[key] = value
            self.assertIsNone(refs.references_for(modified))
        modified = copy.deepcopy(original)
        modified["evidenceScope"]["retainedInputSha256"] = "f" * 64
        self.assertIsNone(refs.references_for(modified))
        with self.assertRaises(ValueError):
            refs._parse(refs.CATALOG.read_bytes() + b" ")

    def test_real_stage_b_user_path_separates_joint_repairs_and_unknown_archives(self):
        data = json.loads((Path(__file__).parent / "fixtures" / "stage_b_knowledge.json").read_text())
        self.publish_scoped_pair(data["records"])
        requests = [query(row["package"], row["verifiedTransitions"][0]["from"], row["verifiedTransitions"][0]["to"])
                    for row in data["records"]]
        response = batch.lookup_batch(self.fx.root, requests)
        self.assertEqual(5, len(response["results"]))
        self.assertEqual(3, response["snapshotSchema"])
        recommendations = []
        for row in response["results"]:
            self.assertEqual(1, row["matchingCount"])
            card = row["knowledge"][0]
            self.assertEqual("fixture-behavior", card["evidenceScope"]["level"])
            self.assertEqual("UNKNOWN", card["applicability"]["status"])
            detail = evidence.lookup_evidence(self.fx.root, **row["evidenceRequest"], record_id=card["id"])
            self.assertEqual(response["snapshotSha256"], detail["snapshotSha256"])
            full = detail["knowledge"][0]
            self.assertEqual("DIGEST_ONLY", full["evidenceAvailability"]["retainedInputs"]["status"])
            self.assertFalse(full["evidenceAvailability"]["retainedInputs"]["manifestAvailable"])
            self.assertEqual("UNKNOWN", full["evidenceAvailability"]["archives"]["reviewedStatus"])
            self.assertEqual(full["verification"][0], full["nextProjectCheck"])
            self.assertEqual("REFERENCE_ONLY", full["evidenceAvailability"]["reports"]["status"])
            self.assertFalse(full["referenceCatalog"]["signedRecord"])
            self.assertFalse(full["referenceCatalog"]["referencedBytesAvailable"])
            self.assertEqual("b03d1549373db4fb9353bafbd66cda0f7af793ca", full["referenceCatalog"]["sourceCommit"])
            recommendations.append(full)
        node_ref, route = recommendations[-2:]
        self.assertEqual("rec-e7fb24110d022a43df5e481d36e92aa1612cb133c78b369c3350da890b210086", node_ref["recommendationId"])
        self.assertEqual("rec-b5a9b6a58ce3afc60b65a8bc377ada2d096cbfe16448935d3b3098afc1f9f96f", route["recommendationId"])
        self.assertNotEqual(node_ref["recommendationId"], route["recommendationId"])
        self.assertIn("nodeRef", " ".join(node_ref["actions"]))
        self.assertIn("../reports", " ".join(route["actions"]))
        self.assertEqual(node_ref["evidence"]["source"], route["evidence"]["source"])
        self.assertEqual(node_ref["jointMigration"]["packages"], route["jointMigration"]["packages"])
        self.assertEqual(4, len(node_ref["jointMigration"]["packages"]))
        held = next(row for row in node_ref["jointMigration"]["packages"] if row["package"] == "react-transition-group")
        self.assertEqual({"package": "react-transition-group", "from": "4.4.5", "to": "4.4.5", "held": True}, held)
        for record in data["records"]:
            for manager in ("npm", "yarn", "pnpm"):
                requested = query(record["package"], record["verifiedTransitions"][0]["from"], record["verifiedTransitions"][0]["to"], manager)
                row = self.lookup(requested)["results"][0]
                self.assertEqual(bool(row["knowledge"]), manager in record["packageManagers"])
                # Fifteen identical manager/transition requests through each
                # current v2, current v3 and grouped consumer: 45 checks.
                for reader in (batch.signed, scoped):
                    direct = reader.lookup(self.fx.root, requested["package"], requested["from_version"],
                                           requested["to_version"], manager=manager)
                    self.assertEqual(bool(direct["knowledge"]), manager in record["packageManagers"])
                    if direct["knowledge"]:
                        expected = "UNKNOWN" if reader is batch.signed else "fixture-behavior"
                        self.assertEqual(expected, direct["knowledge"][0]["evidenceScope"]["level"])


if __name__ == "__main__":
    unittest.main()
