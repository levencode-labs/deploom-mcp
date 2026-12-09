"""Exercise signed publication lifetimes through online refresh and offline readers."""
from contextlib import closing
from hashlib import sha256
import json
import sqlite3
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

from deploom_mcp import cache_status, knowledge_freshness as life
from deploom_mcp import shared_knowledge_batch, shared_knowledge_evidence, shared_records, shared_records_v2 as v2
import test_shared_records_v2 as fixtures
import test_shared_records_v3 as scoped_fixtures


NOW = 1_795_000_000
POSITIONAL = ("react-dom", "18.2.0", "18.3.1")
QUERY = dict(zip(("package", "from_version", "to_version"), POSITIONAL), package_manager="npm")


def publish(resources, base, key, *, issue=NOW, lifetime=life.AGE, domain=life.DOMAIN, **override):
    raw = resources[base + "index.json"]
    index = json.loads(raw)
    payload = fixtures.encode({"schema": 1, "editionSchema": index["schema"], "revision": index["revision"],
                               "indexSha256": sha256(raw).hexdigest(), "issuedAt": issue,
                               "expiresAt": issue + lifetime, **override})
    resources[base + "freshness.json"] = payload
    resources[base + "freshness.sig"] = key.sign(domain + sha256(payload).digest())


class FreshnessTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.SharedKnowledgeV2Tests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.root = self.fixture.root
        self.clock = self.enterContext(patch("deploom_mcp.shared_records_v2.time.time", return_value=NOW))
        self.fetch = self.fixture.fetch

    def edition(self, revision):
        self.fixture.index["revision"] = revision
        self.fixture._update()

    def publish(self, **overrides):
        publish(self.fixture.resources, v2.BASE, self.fixture.key, **overrides)

    def test_legacy_is_time_unbounded_but_floor_requires_both_files(self):
        self.edition(70)
        self.assertTrue(v2.refresh(self.root, self.fetch))
        self.assertEqual("NOT_TIME_BOUNDED", cache_status.knowledge_status(self.root)["freshness"])
        self.edition(71)
        self.assertFalse(v2.refresh(self.root, self.fetch))
        self.publish()
        self.fixture.resources.pop(v2.BASE + "freshness.sig")
        self.assertFalse(v2.refresh(self.root, self.fetch))
        self.assertEqual(70, cache_status.knowledge_status(self.root)["revision"])
        self.publish()
        self.assertTrue(v2.refresh(self.root, self.fetch))
        self.assertEqual("FRESH", cache_status.knowledge_status(self.root)["freshness"])

    def test_expiry_during_sqlite_activation_rolls_back_complete_edition(self):
        self.edition(70)
        self.assertTrue(v2.refresh(self.root, self.fetch))
        self.edition(71)
        self.publish()
        connect = sqlite3.connect
        writes = []

        def expires_during_write(*args, **kwargs):
            db = connect(*args, **kwargs)
            def notice(statement):
                if statement.startswith("INSERT INTO shard"):
                    writes.append(statement)
                    self.clock.return_value = NOW + life.AGE
            db.set_trace_callback(notice)
            return db

        with patch.object(v2.sqlite3, "connect", side_effect=expires_during_write):
            self.assertFalse(v2.refresh(self.root, self.fetch))
        self.assertEqual(len(writes), 1)
        self.assertEqual(cache_status.knowledge_status(self.root)["revision"], 70)

    def test_expiry_waiting_for_reader_leaves_older_edition_usable(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Event

        self.edition(70)
        self.assertTrue(v2.refresh(self.root, self.fetch))
        self.edition(71)
        self.publish()
        trying_write = Event()
        connect = sqlite3.connect

        def watched_connection(*args, **kwargs):
            db = connect(*args, **kwargs)
            def trace(statement):
                if statement in ("BEGIN EXCLUSIVE", "COMMIT"):
                    trying_write.set()
            db.set_trace_callback(trace)
            return db

        with closing(connect(self.root / v2.DB)) as reader, ThreadPoolExecutor(max_workers=1) as pool:
            reader.execute("BEGIN")
            reader.execute("SELECT COUNT(*) FROM shard").fetchone()
            with patch.object(v2.sqlite3, "connect", side_effect=watched_connection):
                future = pool.submit(v2.refresh, self.root, self.fetch)
                try:
                    self.assertTrue(trying_write.wait(5))
                    self.clock.return_value = NOW + life.AGE
                finally:
                    reader.rollback()
                self.assertFalse(future.result(timeout=8))
        self.assertEqual(cache_status.knowledge_status(self.root)["revision"], 70)

    def test_network_failure_cannot_make_a_window_unbounded(self):
        def offline_fetch(url, limit):
            if url.endswith("freshness.json"):
                raise HTTPError(url, 503, "Service unavailable", {}, None)
            return self.fetch(url, limit)

        self.assertFalse(v2.refresh(self.root, offline_fetch))
        self.assertIsNone(v2.lookup(self.root, *POSITIONAL))
        self.edition(71)
        self.publish()
        self.assertTrue(v2.refresh(self.root, self.fetch))
        self.clock.return_value = NOW + life.AGE
        self.assertFalse(v2.refresh(self.root, offline_fetch))
        self.assertEqual(life.EXPIRED, v2.lookup(self.root, *POSITIONAL)["reason"])

    def test_offline_lookup_and_diagnostics_refuse_at_exact_expiry(self):
        self.edition(71)
        self.publish()
        self.assertTrue(v2.refresh(self.root, self.fetch))
        with patch.dict("os.environ", {"DEPLOOM_MCP_LOCAL_CACHE_ONLY": "1"}):
            self.clock.return_value = NOW + life.AGE - 1
            self.assertEqual("found", v2.lookup(self.root, *POSITIONAL)["status"])
            pin = shared_knowledge_batch.lookup_batch(self.root, [QUERY])["results"][0]["evidenceRequest"]
            self.assertEqual("FRESH", shared_knowledge_evidence.lookup_evidence(self.root, **pin)["freshness"])
            self.clock.return_value = NOW + life.AGE
            status = cache_status.knowledge_status(self.root)
            self.assertEqual(("UNKNOWN", life.EXPIRED, "EXPIRED", NOW, NOW + life.AGE),
                             tuple(status[k] for k in ("status", "reason", "freshness", "issuedAt", "expiresAt")))
            self.assertEqual(life.EXPIRED, shared_records.lookup(self.root, *POSITIONAL)["reason"])
            batch = shared_knowledge_batch.lookup_batch(self.root, [QUERY])
            self.assertEqual(life.EXPIRED, batch["reason"])
            self.assertEqual([], batch["results"][0]["knowledge"])
            for request in (QUERY, pin):
                evidence = shared_knowledge_evidence.lookup_evidence(self.root, **request)
                self.assertEqual(life.EXPIRED, evidence["reason"])
                self.assertEqual([], evidence["knowledge"])
                self.assertEqual([], evidence["recipes"])

    def test_renewal_changes_time_without_equal_revision_index_substitution(self):
        self.edition(71)
        self.publish(issue=NOW + 1)
        self.assertFalse(v2.refresh(self.root, self.fetch))
        self.clock.return_value = NOW + 1
        self.assertTrue(v2.refresh(self.root, self.fetch))
        self.clock.return_value = NOW
        self.assertEqual(life.FUTURE, v2.lookup(self.root, *POSITIONAL)["reason"])
        self.clock.return_value = NOW + life.AGE + 1
        self.assertEqual(life.EXPIRED, v2.lookup(self.root, *POSITIONAL)["reason"])
        self.publish(issue=NOW + life.AGE)
        self.assertTrue(v2.refresh(self.root, self.fetch, if_due=True))
        self.assertEqual(NOW + life.AGE, cache_status.knowledge_status(self.root)["issuedAt"])
        self.publish(issue=NOW + life.AGE - 10)
        self.assertFalse(v2.refresh(self.root, self.fetch))
        self.fixture.index["sourceSha256"] = "d" * 64
        self.fixture._update()
        self.publish(issue=NOW + life.AGE + 1)
        self.assertFalse(v2.refresh(self.root, self.fetch))

    def test_legacy_writes_do_not_reset_authenticated_window_history(self):
        self.edition(71)
        self.publish()
        self.assertTrue(v2.refresh(self.root, self.fetch))

        self.edition(72)
        with closing(sqlite3.connect(self.root / v2.DB)) as db, db:
            db.execute("UPDATE edition SET raw=?,sig=?,checked=?", (self.fixture.raw, self.fixture.signature, NOW))
        self.assertEqual(life.INVALID, cache_status.knowledge_status(self.root)["reason"])
        self.clock.return_value = NOW + 1
        self.publish(issue=NOW - 1)
        self.assertFalse(v2.refresh(self.root, self.fetch))
        self.publish(issue=NOW + 1)
        self.assertTrue(v2.refresh(self.root, self.fetch, if_due=True))
        self.assertEqual(72, cache_status.knowledge_status(self.root)["revision"])

    def test_wrong_binding_signature_duplicate_and_invalid_windows_are_refused(self):
        self.edition(71)
        for invalid in (dict(editionSchema=3), dict(indexSha256="0" * 64), dict(revision=70),
                        dict(lifetime=life.AGE + 1), dict(lifetime=0), dict(issuedAt=True),
                        dict(domain=v2.DOMAIN)):
            with self.subTest(invalid=invalid):
                self.publish(**invalid)
                self.assertFalse(v2.refresh(self.root, self.fetch))
        self.publish()
        url = v2.BASE + "freshness.json"
        self.fixture.resources[url] = b'{"schema":1,' + self.fixture.resources[url][1:]
        self.fixture.resources[v2.BASE + "freshness.sig"] = self.fixture.key.sign(
            life.DOMAIN + sha256(self.fixture.resources[url]).digest())
        self.assertFalse(v2.refresh(self.root, self.fetch))

    def test_v2_freshness_rejects_untrusted_signer_and_keeps_prior_edition(self):
        self.edition(71)
        self.publish()
        self.assertTrue(v2.refresh(self.root, self.fetch))
        self.edition(72)
        untrusted = fixtures.Ed25519PrivateKey.generate()
        publish(self.fixture.resources, v2.BASE, untrusted)
        payload = self.fixture.resources[v2.BASE + "freshness.json"]
        untrusted.public_key().verify(self.fixture.resources[v2.BASE + "freshness.sig"],
                                      life.DOMAIN + sha256(payload).digest())
        self.assertFalse(v2.refresh(self.root, self.fetch))
        old = v2.lookup(self.root, *POSITIONAL)
        self.assertEqual("found", old["status"])
        self.assertEqual(71, cache_status.knowledge_status(self.root)["revision"])

        self.publish()
        self.assertEqual(payload, self.fixture.resources[v2.BASE + "freshness.json"])
        self.assertTrue(v2.refresh(self.root, self.fetch))
        current = v2.lookup(self.root, *POSITIONAL)
        self.assertEqual("found", current["status"])
        self.assertEqual(72, cache_status.knowledge_status(self.root)["revision"])

    def test_v3_freshness_rejects_untrusted_signer_and_keeps_prior_edition(self):
        scoped = scoped_fixtures.SignedKnowledgeV3Tests()
        scoped.setUp()
        self.addCleanup(scoped.doCleanups)
        root = scoped.fixture.root
        scoped._edition(71)
        publish(scoped.resources, scoped.v3.BASE, scoped.fixture.key)
        self.assertTrue(scoped.v3.refresh(root, scoped.fetch))
        scoped._edition(72)
        untrusted = fixtures.Ed25519PrivateKey.generate()
        publish(scoped.resources, scoped.v3.BASE, untrusted)
        payload = scoped.resources[scoped.v3.BASE + "freshness.json"]
        untrusted.public_key().verify(scoped.resources[scoped.v3.BASE + "freshness.sig"],
                                      life.DOMAIN + sha256(payload).digest())
        self.assertFalse(scoped.v3.refresh(root, scoped.fetch))
        old = scoped.v3.lookup(root, *POSITIONAL)
        self.assertEqual("found", old["status"])
        self.assertEqual(71, cache_status.knowledge_status(root, scoped=True)["revision"])

        publish(scoped.resources, scoped.v3.BASE, scoped.fixture.key)
        self.assertEqual(payload, scoped.resources[scoped.v3.BASE + "freshness.json"])
        self.assertTrue(scoped.v3.refresh(root, scoped.fetch))
        current = scoped.v3.lookup(root, *POSITIONAL)
        self.assertEqual("found", current["status"])
        self.assertEqual(72, cache_status.knowledge_status(root, scoped=True)["revision"])

    def test_pre_floor_acceptance_remembers_required_window(self):
        self.edition(69)
        self.publish()
        self.assertTrue(v2.refresh(self.root, self.fetch))
        self.fixture._update()
        self.assertFalse(v2.refresh(self.root, self.fetch))
        self.edition(70)
        self.assertFalse(v2.refresh(self.root, self.fetch))
        self.assertEqual("FRESH", cache_status.knowledge_status(self.root)["freshness"])
        with closing(sqlite3.connect(self.root / v2.DB)) as db, db:
            db.execute("DELETE FROM freshness")
        self.assertEqual(life.MISSING, cache_status.knowledge_status(self.root)["reason"])

    def test_cached_timeless_v3_does_not_shadow_accepted_bounded_v2(self):
        scoped = scoped_fixtures.SignedKnowledgeV3Tests()
        scoped.setUp()
        self.addCleanup(scoped.doCleanups)
        root = scoped.fixture.root
        self.assertTrue(scoped.v3.refresh(root, scoped.fetch))
        scoped.fixture.index["revision"] = 71
        scoped.fixture._update()
        publish(scoped.fixture.resources, v2.BASE, scoped.fixture.key)
        self.assertTrue(v2.refresh(root, scoped.fetch))
        self.assertEqual(2, cache_status.status_all(root / "osv", root)["preferredKnowledgeSchema"])
        self.assertEqual(2, shared_knowledge_batch.lookup_batch(root, [QUERY])["snapshotSchema"])
        self.assertEqual(2, shared_records.lookup(root, *POSITIONAL)["snapshotSchema"])
        self.assertEqual(2, shared_knowledge_evidence.lookup_evidence(root, **QUERY)["snapshotSchema"])
        self.clock.return_value = NOW + life.AGE
        self.assertEqual(life.EXPIRED, shared_records.lookup(root, *POSITIONAL)["reason"])

    def test_old_v2_to_bounded_v3_and_no_expired_v3_downgrade(self):
        scoped = scoped_fixtures.SignedKnowledgeV3Tests()
        scoped.setUp()
        self.addCleanup(scoped.doCleanups)
        root = scoped.fixture.root
        self.assertEqual("NOT_TIME_BOUNDED", shared_knowledge_batch.lookup_batch(root, [QUERY])["freshness"])
        scoped._edition(71)
        publish(scoped.resources, scoped.v3.BASE, scoped.fixture.key)
        self.assertTrue(scoped.v3.refresh(root, scoped.fetch))
        self.assertEqual(3, shared_knowledge_batch.lookup_batch(root, [QUERY])["snapshotSchema"])
        self.clock.return_value = NOW + life.AGE
        self.assertEqual(life.EXPIRED, shared_knowledge_batch.lookup_batch(root, [QUERY])["reason"])
        self.assertEqual(life.EXPIRED, shared_records.lookup(root, *POSITIONAL)["reason"])

    def test_explicit_timeless_pin_cannot_bypass_bounded_sibling(self):
        scoped = scoped_fixtures.SignedKnowledgeV3Tests()
        scoped.setUp()
        self.addCleanup(scoped.doCleanups)
        root = scoped.fixture.root
        old_pin = shared_knowledge_batch.lookup_batch(root, [QUERY])["results"][0]["evidenceRequest"]
        self.assertEqual("NOT_TIME_BOUNDED", shared_knowledge_evidence.lookup_evidence(root, **old_pin)["freshness"])

        scoped._edition(71)
        publish(scoped.resources, scoped.v3.BASE, scoped.fixture.key)
        self.assertTrue(scoped.v3.refresh(root, scoped.fetch))
        active_pin = shared_knowledge_batch.lookup_batch(root, [QUERY])["results"][0]["evidenceRequest"]
        self.assertEqual("found", shared_knowledge_evidence.lookup_evidence(root, **active_pin)["status"])
        with self.subTest(phase="current"):
            reply = shared_knowledge_evidence.lookup_evidence(root, **old_pin)
            self.assertEqual("snapshot-changed", reply["status"])
            self.assertEqual(3, reply["actualSnapshot"]["schema"])
            self.assertEqual([], reply["knowledge"])
        self.clock.return_value = NOW + life.AGE
        with self.subTest(phase="expired"):
            reply = shared_knowledge_evidence.lookup_evidence(root, **old_pin)
            self.assertEqual(life.EXPIRED, reply.get("reason"))
            self.assertEqual([], reply["knowledge"])

    def test_expired_scoped_proof_refuses_timeless_fallback_with_a_shard_missing(self):
        scoped = scoped_fixtures.SignedKnowledgeV3Tests()
        scoped.setUp()
        self.addCleanup(scoped.doCleanups)
        root = scoped.fixture.root
        scoped._edition(71)
        publish(scoped.resources, scoped.v3.BASE, scoped.fixture.key)
        self.assertTrue(scoped.v3.refresh(root, scoped.fetch))
        self.clock.return_value = NOW + life.AGE
        with closing(sqlite3.connect(root / scoped.v3.DB)) as db, db:
            db.execute("DELETE FROM shard WHERE path=?", (scoped.path,))
        with self.subTest(path="single"):
            self.assertEqual(life.EXPIRED, shared_records.lookup(root, *POSITIONAL).get("reason"))
        with self.subTest(path="batch"):
            reply = shared_knowledge_batch.lookup_batch(root, [QUERY])
            self.assertEqual(life.EXPIRED, reply.get("reason"))
            self.assertEqual([], reply["results"][0]["knowledge"])
        with self.subTest(path="diagnostics"):
            diagnostic = cache_status.status_all(root / "osv", root)
            self.assertEqual(life.EXPIRED, diagnostic["sources"]["knowledgeV3"].get("reason"))
            self.assertEqual("VERIFIED_SIGNED_WINDOW", diagnostic["sources"]["knowledgeV3"]["publicationFreshness"])
            self.assertIsNone(diagnostic["preferredKnowledgeSchema"])

    def test_bounded_shard_failure_cannot_return_a_timeless_evidence_pin(self):
        scoped = scoped_fixtures.SignedKnowledgeV3Tests()
        scoped.setUp()
        self.addCleanup(scoped.doCleanups)
        root = scoped.fixture.root
        old_pin = shared_knowledge_batch.lookup_batch(root, [QUERY])["results"][0]["evidenceRequest"]
        self.assertEqual("found", shared_knowledge_evidence.lookup_evidence(root, **old_pin)["status"])
        scoped._edition(71)
        publish(scoped.resources, scoped.v3.BASE, scoped.fixture.key)
        self.assertTrue(scoped.v3.refresh(root, scoped.fetch))
        fresh_pin = shared_knowledge_batch.lookup_batch(root, [QUERY])["results"][0]["evidenceRequest"]

        for damage, sql, params in (
                ("missing", "DELETE FROM shard WHERE path=?", (scoped.path,)),
                ("corrupt", "UPDATE shard SET data=? WHERE path=?", (b"{}", scoped.path)),
                ("unreadable", "DROP TABLE shard", ())):
            with self.subTest(damage=damage):
                self.assertTrue(scoped.v3.refresh(root, scoped.fetch))
                good = shared_knowledge_evidence.lookup_evidence(root, **fresh_pin)
                self.assertEqual(("found", "FRESH", 3), (good["status"], good["freshness"], good["snapshotSchema"]))
                with closing(sqlite3.connect(root / scoped.v3.DB)) as db, db:
                    db.execute(sql, params)
                reason = "KNOWLEDGE_BOUNDED_SHARD_UNAVAILABLE"
                group = shared_knowledge_batch.lookup_batch(root, [QUERY])
                self.assertNotIn("evidenceRequest", group["results"][0])
                self.assertEqual([], group["results"][0]["knowledge"])
                self.assertEqual(("snapshot-unavailable", reason, "FRESH"),
                                 (group["status"], group.get("reason"), group["freshness"]))
                compact = shared_knowledge_batch.compact_tool_payload(group, lambda result: "detailLevel" in result)
                self.assertEqual(reason, compact.get("reason"))
                single = shared_records.lookup(root, *POSITIONAL)
                self.assertEqual(reason, single.get("reason"))
                self.assertEqual([], single["knowledge"])
                for request in (QUERY, fresh_pin, old_pin):
                    detail = shared_knowledge_evidence.lookup_evidence(root, **request)
                    self.assertEqual(reason, detail.get("reason"))
                    self.assertEqual([], detail["knowledge"])
                status = cache_status.status_all(root / "osv", root)
                self.assertEqual(reason, status["sources"]["knowledgeV3"].get("reason"))
                self.assertIsNone(status["preferredKnowledgeSchema"])

        self.assertTrue(scoped.v3.refresh(root, scoped.fetch))
        self.assertEqual("found", shared_knowledge_evidence.lookup_evidence(root, **fresh_pin)["status"])

    def test_writer_state_cannot_downgrade_a_bounded_scoped_snapshot(self):
        from pathlib import Path

        scoped = scoped_fixtures.SignedKnowledgeV3Tests()
        scoped.setUp()
        self.addCleanup(scoped.doCleanups)
        root = scoped.fixture.root
        old_pin = shared_knowledge_batch.lookup_batch(root, [QUERY])["results"][0]["evidenceRequest"]
        scoped._edition(71)
        publish(scoped.resources, scoped.v3.BASE, scoped.fixture.key)
        self.assertTrue(scoped.v3.refresh(root, scoped.fetch))
        active_pin = shared_knowledge_batch.lookup_batch(root, [QUERY])["results"][0]["evidenceRequest"]
        for now in (NOW, NOW + life.AGE):
            self.clock.return_value = now
            for suffix in ("-wal", "-journal"):
                with self.subTest(now=now, suffix=suffix):
                    marker = Path(str(root / scoped.v3.DB) + suffix)
                    marker.write_bytes(b"writer-state")
                    before = {p.name: p.read_bytes() for p in root.iterdir() if p.is_file()}
                    try:
                        group = shared_knowledge_batch.lookup_batch(root, [QUERY])
                        self.assertEqual("snapshot-unavailable", group["status"])
                        self.assertEqual("KNOWLEDGE_SNAPSHOT_BUSY", group.get("reason"))
                        self.assertEqual([], group["results"][0]["knowledge"])
                        self.assertNotIn("evidenceRequest", group["results"][0])
                        for request in (QUERY, active_pin, old_pin):
                            detail = shared_knowledge_evidence.lookup_evidence(root, **request)
                            self.assertEqual("KNOWLEDGE_SNAPSHOT_BUSY", detail.get("reason"))
                            self.assertEqual([], detail["knowledge"])
                        single = shared_records.lookup(root, *POSITIONAL)
                        self.assertEqual("KNOWLEDGE_SNAPSHOT_BUSY", single.get("reason"))
                        self.assertEqual([], single["knowledge"])
                        status = cache_status.status_all(root / "osv", root)
                        self.assertEqual("KNOWLEDGE_SNAPSHOT_BUSY", status["sources"]["knowledgeV3"].get("reason"))
                        self.assertIsNone(status["preferredKnowledgeSchema"])
                        self.assertEqual(before, {p.name: p.read_bytes() for p in root.iterdir() if p.is_file()})
                    finally:
                        marker.unlink()
        self.assertEqual(life.EXPIRED, shared_knowledge_batch.lookup_batch(root, [QUERY]).get("reason"))

    def test_changed_scoped_snapshot_cannot_return_a_timeless_evidence_pin(self):
        scoped = scoped_fixtures.SignedKnowledgeV3Tests()
        scoped.setUp()
        self.addCleanup(scoped.doCleanups)
        root = scoped.fixture.root
        old_pin = shared_knowledge_batch.lookup_batch(root, [QUERY])["results"][0]["evidenceRequest"]
        scoped._edition(71)
        publish(scoped.resources, scoped.v3.BASE, scoped.fixture.key)
        self.assertTrue(scoped.v3.refresh(root, scoped.fetch))
        original = shared_knowledge_batch._stable_file
        calls = 0

        def changed(path):
            nonlocal calls
            identity = original(path)
            if path.name != scoped.v3.DB:
                return identity
            calls += 1
            return identity if calls % 2 else (*identity[:-1], identity[-1] + 1)

        with patch.object(shared_knowledge_batch, "_stable_file", side_effect=changed):
            group = shared_knowledge_batch.lookup_batch(root, [QUERY])
            self.assertEqual("snapshot-unavailable", group["status"])
            self.assertEqual("KNOWLEDGE_SNAPSHOT_BUSY", group.get("reason"))
            for request in (QUERY, old_pin):
                detail = shared_knowledge_evidence.lookup_evidence(root, **request)
                self.assertEqual("KNOWLEDGE_SNAPSHOT_BUSY", detail.get("reason"))
                self.assertEqual([], detail["knowledge"])

    def test_writer_appearing_during_a_failed_read_prevents_timeless_fallback(self):
        from pathlib import Path

        scoped = scoped_fixtures.SignedKnowledgeV3Tests()
        scoped.setUp()
        self.addCleanup(scoped.doCleanups)
        root = scoped.fixture.root
        old_pin = shared_knowledge_batch.lookup_batch(root, [QUERY])["results"][0]["evidenceRequest"]
        scoped._edition(71)
        publish(scoped.resources, scoped.v3.BASE, scoped.fixture.key)
        self.assertTrue(scoped.v3.refresh(root, scoped.fetch))
        marker = Path(str(root / scoped.v3.DB) + "-journal")
        original = v2._read
        for failure in ("missing", "invalid"):
            def interrupted(db, **options):
                if options.get("schema", 2) != 3:
                    return original(db, **options)
                marker.write_bytes(b"writer-state")
                if failure == "invalid":
                    raise sqlite3.DatabaseError("Concurrent snapshot is incomplete")
                return None

            readers = (
                lambda: shared_knowledge_batch.lookup_batch(root, [QUERY]),
                lambda: shared_knowledge_evidence.lookup_evidence(root, **QUERY),
                lambda: shared_knowledge_evidence.lookup_evidence(root, **old_pin),
                lambda: shared_records.lookup(root, *POSITIONAL),
            )
            for i, reader in enumerate(readers):
                with self.subTest(failure=failure, reader=i), patch.object(v2, "_read", side_effect=interrupted):
                    try:
                        result = reader()
                        self.assertEqual("snapshot-unavailable", result["status"])
                        self.assertEqual("KNOWLEDGE_SNAPSHOT_BUSY", result.get("reason"))
                    finally:
                        marker.unlink(missing_ok=True)

        def invalid_index(*args, **kwargs):
            marker.write_bytes(b"writer-state")
            raise ValueError("Concurrent snapshot is incomplete")

        with patch.object(scoped.v3, "verified_index", side_effect=invalid_index):
            try:
                status = cache_status.status_all(root / "osv", root)
                self.assertEqual("KNOWLEDGE_SNAPSHOT_BUSY", status["sources"]["knowledgeV3"].get("reason"))
                self.assertIsNone(status["preferredKnowledgeSchema"])
            finally:
                marker.unlink(missing_ok=True)

    def test_symlinked_snapshot_checks_resolved_target_writer_state(self):
        from pathlib import Path

        scoped = scoped_fixtures.SignedKnowledgeV3Tests()
        scoped.setUp()
        self.addCleanup(scoped.doCleanups)
        root = scoped.fixture.root
        scoped._edition(71)
        publish(scoped.resources, scoped.v3.BASE, scoped.fixture.key)
        self.assertTrue(scoped.v3.refresh(root, scoped.fetch))
        path = root / scoped.v3.DB
        target = root / "actual-scoped.sqlite"
        path.rename(target)
        try:
            path.symlink_to(target)
        except OSError:
            target.rename(path)
            self.skipTest("File symlinks are unavailable on this host")
        self.assertEqual(3, shared_knowledge_batch.lookup_batch(root, [QUERY])["snapshotSchema"])
        marker = Path(str(target) + "-wal")
        marker.write_bytes(b"writer-state")
        before = {p.name: p.read_bytes() for p in root.iterdir() if p.is_file()}
        group = shared_knowledge_batch.lookup_batch(root, [QUERY])
        self.assertEqual("KNOWLEDGE_SNAPSHOT_BUSY", group.get("reason"))
        self.assertEqual("KNOWLEDGE_SNAPSHOT_BUSY", shared_records.lookup(root, *POSITIONAL).get("reason"))
        detail = shared_knowledge_evidence.lookup_evidence(root, **QUERY)
        self.assertEqual("KNOWLEDGE_SNAPSHOT_BUSY", detail.get("reason"))
        status = cache_status.status_all(root / "osv", root)
        self.assertEqual("KNOWLEDGE_SNAPSHOT_BUSY", status["sources"]["knowledgeV3"].get("reason"))
        self.assertIsNone(status["preferredKnowledgeSchema"])
        self.assertEqual(before, {p.name: p.read_bytes() for p in root.iterdir() if p.is_file()})

    def test_authenticated_history_pins_equal_revision_when_current_index_is_lost(self):
        self.edition(71)
        self.publish()
        self.assertTrue(v2.refresh(self.root, self.fetch))
        original = self.fixture.raw
        with closing(sqlite3.connect(self.root / v2.DB)) as db, db:
            db.execute("DELETE FROM edition")
        self.clock.return_value = NOW + 1
        self.fixture.index["sourceSha256"] = "d" * 64
        self.fixture._update()
        self.publish(issue=NOW + 1)
        self.assertFalse(v2.refresh(self.root, self.fetch))
        self.fixture.index = json.loads(original)
        self.fixture._update()
        self.publish(issue=NOW + 1)
        self.assertTrue(v2.refresh(self.root, self.fetch))
        self.assertEqual(NOW + 1, cache_status.knowledge_status(self.root)["issuedAt"])

    def test_retained_scoped_lifetime_survives_index_loss_in_all_readers(self):
        scoped = scoped_fixtures.SignedKnowledgeV3Tests()
        scoped.setUp()
        self.addCleanup(scoped.doCleanups)
        root = scoped.fixture.root
        old_pin = shared_knowledge_batch.lookup_batch(root, [QUERY])["results"][0]["evidenceRequest"]
        scoped._edition(71)
        publish(scoped.resources, scoped.v3.BASE, scoped.fixture.key)

        for damage, sql, params in (
                ("missing", "DELETE FROM edition", ()),
                ("corrupt", "UPDATE edition SET raw=?", (b"{}",)),
                ("bad-signature", "UPDATE edition SET sig=?", (b"x" * 64,)),
                ("missing-table", "DROP TABLE edition", ())):
            self.clock.return_value = NOW
            self.assertTrue(scoped.v3.refresh(root, scoped.fetch))
            fresh_pin = shared_knowledge_batch.lookup_batch(root, [QUERY])["results"][0]["evidenceRequest"]
            with closing(sqlite3.connect(root / scoped.v3.DB)) as db, db:
                db.execute(sql, params)
            before = {p.name: p.read_bytes() for p in root.iterdir() if p.is_file()}
            for now, reason in ((NOW, "KNOWLEDGE_BOUNDED_INDEX_UNAVAILABLE"),
                                (NOW + life.AGE, life.EXPIRED)):
                self.clock.return_value = now
                with self.subTest(damage=damage, now=now):
                    batch = shared_knowledge_batch.lookup_batch(root, [QUERY])
                    self.assertEqual(reason, batch.get("reason"))
                    self.assertEqual("snapshot-unavailable", batch["status"])
                    self.assertEqual([], batch["results"][0]["knowledge"])
                    self.assertNotIn("evidenceRequest", batch["results"][0])
                    for request in (QUERY, old_pin, fresh_pin):
                        detail = shared_knowledge_evidence.lookup_evidence(root, **request)
                        self.assertEqual(reason, detail.get("reason"))
                        self.assertEqual([], detail["knowledge"])
                    for reader in (scoped.v3.lookup, shared_records.lookup):
                        single = reader(root, *POSITIONAL)
                        self.assertIsNotNone(single)
                        self.assertEqual(reason, single.get("reason"))
                        self.assertEqual([], single["knowledge"])
                    diagnostic = cache_status.status_all(root / "osv", root)
                    self.assertEqual(reason, diagnostic["sources"]["knowledgeV3"].get("reason"))
                    self.assertIsNone(diagnostic["preferredKnowledgeSchema"])
                    self.assertEqual(before, {p.name: p.read_bytes() for p in root.iterdir() if p.is_file()})

        self.clock.return_value = NOW + 1
        publish(scoped.resources, scoped.v3.BASE, scoped.fixture.key, issue=NOW + 1)
        self.assertTrue(scoped.v3.refresh(root, scoped.fetch))
        self.assertEqual("found", shared_knowledge_evidence.lookup_evidence(root, **fresh_pin)["status"])

    def test_unusable_v2_index_does_not_hide_invalid_retained_lifetime(self):
        self.edition(71)
        for damage, sql, params, reason in (
                ("empty", "DELETE FROM freshness", (), life.MISSING),
                ("corrupt", "UPDATE freshness SET raw=?", (b"{}",), life.INVALID)):
            self.publish()
            self.assertTrue(v2.refresh(self.root, self.fetch))
            with closing(sqlite3.connect(self.root / v2.DB)) as db, db:
                db.execute("DELETE FROM edition")
                db.execute(sql, params)
            with self.subTest(damage=damage):
                batch = shared_knowledge_batch.lookup_batch(self.root, [QUERY])
                self.assertEqual(reason, batch.get("reason"))
                detail = shared_knowledge_evidence.lookup_evidence(self.root, **QUERY)
                self.assertEqual(reason, detail.get("reason"))
                self.assertEqual([], detail["recipes"])
                self.assertEqual(reason, shared_records.lookup(self.root, *POSITIONAL).get("reason"))
                self.assertEqual(reason, cache_status.knowledge_status(self.root).get("reason"))
            # Use a clean fixture for each malformed history: such a history
            # cannot authorize same-revision replacement during refresh.
            (self.root / v2.DB).unlink()

    def test_unreadable_lifetime_table_cannot_authorize_timeless_fallback(self):
        scoped = scoped_fixtures.SignedKnowledgeV3Tests()
        scoped.setUp()
        self.addCleanup(scoped.doCleanups)
        root = scoped.fixture.root
        scoped._edition(71)
        publish(scoped.resources, scoped.v3.BASE, scoped.fixture.key)
        self.assertTrue(scoped.v3.refresh(root, scoped.fetch))
        with closing(sqlite3.connect(root / scoped.v3.DB)) as db, db:
            db.execute("ALTER TABLE freshness RENAME COLUMN sig TO damaged")
        for keep_index in (True, False):
            if not keep_index:
                with closing(sqlite3.connect(root / scoped.v3.DB)) as db, db:
                    db.execute("DELETE FROM edition")
            with self.subTest(keep_index=keep_index):
                self.assertEqual(life.INVALID, shared_knowledge_batch.lookup_batch(root, [QUERY]).get("reason"))
                self.assertEqual(life.INVALID, shared_knowledge_evidence.lookup_evidence(root, **QUERY).get("reason"))
                self.assertEqual(life.INVALID, shared_records.lookup(root, *POSITIONAL).get("reason"))
                diagnostic = cache_status.status_all(root / "osv", root)
                self.assertEqual(life.INVALID, diagnostic["sources"]["knowledgeV3"].get("reason"))
                self.assertIsNone(diagnostic["preferredKnowledgeSchema"])

    def test_lifetime_view_is_invalid_without_executing_it(self):
        connect = sqlite3.connect
        view_reads = []

        def guarded_connection(*args, **kwargs):
            db = connect(*args, **kwargs)
            def authorize(action, name, *rest):
                if action == sqlite3.SQLITE_READ and name.lower() == "freshness":
                    view_reads.append(name)
                    return sqlite3.SQLITE_DENY
                return sqlite3.SQLITE_OK
            db.set_authorizer(authorize)
            return db

        for name in ("freshness", "FRESHNESS"):
            scoped = scoped_fixtures.SignedKnowledgeV3Tests()
            scoped.setUp()
            self.addCleanup(scoped.doCleanups)
            root = scoped.fixture.root
            self.clock.return_value = NOW
            old_pin = shared_knowledge_batch.lookup_batch(root, [QUERY])["results"][0]["evidenceRequest"]
            scoped._edition(71)
            publish(scoped.resources, scoped.v3.BASE, scoped.fixture.key)
            self.assertTrue(scoped.v3.refresh(root, scoped.fetch))
            with closing(connect(root / scoped.v3.DB)) as db, db:
                db.execute("ALTER TABLE freshness RENAME TO retained_freshness")
                db.execute(f"CREATE VIEW {name} AS SELECT id,raw,sig FROM retained_freshness")
            self.clock.return_value = NOW + life.AGE
            for keep_index in (True, False):
                if not keep_index:
                    with closing(connect(root / scoped.v3.DB)) as db, db:
                        db.execute("DELETE FROM edition")
                before = {p.name: p.read_bytes() for p in root.iterdir() if p.is_file()}
                with self.subTest(name=name, keep_index=keep_index), patch.object(sqlite3, "connect", side_effect=guarded_connection):
                    self.assertEqual(life.INVALID, shared_knowledge_batch.lookup_batch(root, [QUERY]).get("reason"))
                    for request in (QUERY, old_pin):
                        detail = shared_knowledge_evidence.lookup_evidence(root, **request)
                        self.assertEqual(life.INVALID, detail.get("reason"))
                        self.assertEqual([], detail["knowledge"])
                    self.assertEqual(life.INVALID, shared_records.lookup(root, *POSITIONAL).get("reason"))
                    diagnostic = cache_status.status_all(root / "osv", root)
                    self.assertEqual(life.INVALID, diagnostic["sources"]["knowledgeV3"].get("reason"))
                    self.assertIsNone(diagnostic["preferredKnowledgeSchema"])
                    self.assertEqual([], view_reads)
                    self.assertEqual(before, {p.name: p.read_bytes() for p in root.iterdir() if p.is_file()})

    def test_lifetime_name_uses_sqlite_case_insensitivity_without_breaking_legacy(self):
        self.assertTrue(v2.refresh(self.root, self.fetch))
        legacy = shared_knowledge_batch.lookup_batch(self.root, [QUERY])
        self.assertEqual(("ready", "NOT_TIME_BOUNDED"), (legacy["status"], legacy["freshness"]))
        self.edition(71)
        self.publish()
        self.assertTrue(v2.refresh(self.root, self.fetch))
        with closing(sqlite3.connect(self.root / v2.DB)) as db, db:
            db.execute("ALTER TABLE freshness RENAME TO temporary_freshness")
            db.execute("ALTER TABLE temporary_freshness RENAME TO FRESHNESS")
        self.assertEqual("FRESH", shared_knowledge_batch.lookup_batch(self.root, [QUERY])["freshness"])
        self.clock.return_value = NOW + life.AGE
        for keep_index in (True, False):
            if not keep_index:
                with closing(sqlite3.connect(self.root / v2.DB)) as db, db:
                    db.execute("DELETE FROM edition")
            with self.subTest(keep_index=keep_index):
                self.assertEqual(life.EXPIRED, shared_knowledge_batch.lookup_batch(self.root, [QUERY]).get("reason"))
                self.assertEqual(life.EXPIRED, shared_records.lookup(self.root, *POSITIONAL).get("reason"))
                self.assertEqual(life.EXPIRED, cache_status.knowledge_status(self.root).get("reason"))


if __name__ == "__main__":
    unittest.main()
