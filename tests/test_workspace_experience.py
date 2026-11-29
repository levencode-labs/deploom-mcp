from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from threading import Barrier
from types import SimpleNamespace
from unittest.mock import patch
import tempfile
import unittest

from deploom_mcp import workspace_experience as experience
from deploom_mcp.goal_contract import GoalContractError, canonical_digest
from deploom_mcp.migration_sources import digest, encoded
from deploom_mcp.workspace_campaign import _Budget
from deploom_mcp.workspace_experience import _catalog, _entry, _observe_entry, _publish
from deploom_mcp.workspace_inventory import observe_npm_workspace


class ExperienceTests(unittest.TestCase):
    def test_expiration_and_recipient_binding(self):
        now = datetime(2026, 11, 29, tzinfo=timezone.utc)
        start = now - timedelta(days=1)
        entry = {"recordedAt": start.isoformat(), "expiresAt": (now + timedelta(days=2)).isoformat(),
                 "fromSourceKey": "source", "fromLockSha256": "lock", "toolchain": {"pin": "tool"}}
        def check(*, source="source", lock="lock", pin="tool", at=now):
            return _observe_entry(entry, source=source, lock=lock, toolchain={"pin": pin}, now=at)
        self.assertEqual(check()["status"], "HISTORICAL_CANDIDATE")
        self.assertEqual(check(source="other", pin="other")["differingPredicates"], ["source", "toolchain"])
        self.assertEqual(check(lock="other")["status"], "UNKNOWN")
        self.assertEqual(check(at=start - timedelta(seconds=1))["reason"], "HOST_LOCAL_OBSERVATION_STALE")
        self.assertEqual(check(at=now + timedelta(days=2))["reason"], "HOST_LOCAL_OBSERVATION_STALE")

    def test_store_rejects_project_overlap_and_modified_digest(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            project = root / "project"
            project.mkdir()
            with self.assertRaises(GoalContractError):
                with _catalog(project, project):
                    self.fail("project must not be a catalog")
            self.assertEqual(list(project.iterdir()), [])
            catalog = root / "catalog"
            catalog.mkdir()
            row = {"schemaVersion": 1, "authority": "HOST_LOCAL_ADVISORY_ONLY", "targets": []}
            with _catalog(catalog, project, writes=True) as binding:
                name = _publish(binding, row, _Budget(5)) + ".json"
                self.assertEqual(_entry(binding, name), row)
                self.assertEqual(_publish(binding, row, _Budget(5)) + ".json", name)
            self.assertEqual(sorted(path.name for path in catalog.iterdir()), [".experience-writer.lock", name])
            (catalog / name).write_bytes(b"{}")
            with _catalog(catalog, project) as binding:
                with self.assertRaisesRegex(GoalContractError, "EXPERIENCE_ENTRY_CHANGED"):
                    _entry(binding, name)


    def test_parallel_distinct_entries_do_not_overfill_catalog(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(experience, "_LIMIT", 1):
            catalog = Path(temp).resolve()
            start = Barrier(2)

            def publish(identifier):
                data = {"schemaVersion": 1, "authority": "HOST_LOCAL_ADVISORY_ONLY", "id": identifier}
                with _catalog(catalog, writes=True) as binding:
                    start.wait(timeout=5)
                    try:
                        return _publish(binding, data, _Budget(5))
                    except GoalContractError as exc:
                        return exc.code

            with ThreadPoolExecutor(max_workers=2) as pool:
                results = list(pool.map(publish, (1, 2)))
            names = list(catalog.glob("*.json"))
            self.assertEqual(len(names), 1)
            self.assertCountEqual(results, [names[0].stem, "EXPERIENCE_CATALOG_LIMIT"])

    def test_remember_rejects_inventory_read_from_changed_checkpoint(self):
        import source_snapshot

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            project, campaign, catalog = [root / name for name in ("checkout", "campaign", "catalog")]
            for path in (project, campaign, catalog):
                path.mkdir()
            targets = fixture(project)
            config = project / ".npmrc"
            config.write_bytes(b"audit=false\n")
            lock_sha = digest((project / "package-lock.json").read_bytes())
            entries = [{"path": p.relative_to(project).as_posix(), "sha256": digest(p.read_bytes())}
                       for p in project.rglob("*") if p.is_file()]
            for changed in (None, b"audit=true\n"):
                with self.subTest(changed=changed):
                    config.unlink(missing_ok=True)
                    if changed is not None:
                        config.write_bytes(changed)
                    self.assertEqual(observe_npm_workspace(project)["status"], "DECLARATIONS_OBSERVED")
                    verification = {"status": "CURRENT_WORKSPACE_PROFILE_OBSERVED"}
                    checkpoint = {"checkpointId": "after", "attemptId": "a", "sourceSnapshotKey": "after-source",
                                  "lockSha256": lock_sha, "verificationReceiptSha256": canonical_digest(verification),
                                  "profileSha256": "check", "deliverySha256": "delivery"}
                    previous = {**checkpoint, "checkpointId": "before", "sourceSnapshotKey": "before-source"}
                    state = {"campaignId": "id", "planDigest": "plan", "projectPath": str(project),
                             "plan": {"cohorts": [{"changes": targets}], "registry": "registry",
                                      "heldOwners": [], "toolchain": {"pin": "tool"}},
                             "checkpoints": [previous, checkpoint]}
                    args = SimpleNamespace(campaign=campaign, catalog=catalog, expect_checkpoint="after",
                                           campaign_id="id", plan_digest="plan", expires_days=1)

                    def source(*_args, as_snapshot=False):
                        return SimpleNamespace(root=project) if as_snapshot else project

                    with (patch.object(experience.campaign, "_load", return_value=state),
                          patch.object(experience.campaign, "_source", side_effect=source),
                          patch.object(experience.campaign, "_read", return_value=encoded(verification)),
                          patch.object(source_snapshot, "sealed_source_manifest_entries", return_value=entries)):
                        with self.assertRaisesRegex(GoalContractError, "EXPERIENCE_CHECKPOINT_INVENTORY_CHANGED"):
                            experience.remember(args, _Budget(5))
                    self.assertEqual(list(catalog.iterdir()), [])

    def test_report_deadline_and_scope_use_complete_current_cohort(self):
        import source_snapshot

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            project, catalog, request = root / "project", root / "catalog", root / "request.json"
            project.mkdir()
            catalog.mkdir()
            targets = fixture(project)
            pin = {"pin": "tool"}
            start = datetime(2026, 11, 29, tzinfo=timezone.utc)
            expires = start + timedelta(days=1)
            clock = [start]
            row = {"schemaVersion": 1, "authority": "HOST_LOCAL_ADVISORY_ONLY", "targets": targets,
                   "fromSourceKey": "source", "fromLockSha256": digest((project / "package-lock.json").read_bytes()),
                   "recordedAt": start.isoformat(), "expiresAt": expires.isoformat(), "toolchain": pin,
                   "checkpointId": "checkpoint", "checkProfileSha256": "profile", "recipeSha256": "recipe",
                   "deliverySha256": "delivery"}
            raw = encoded(row)
            (catalog / (digest(raw) + ".json")).write_bytes(raw)
            inventory = observe_npm_workspace(project)["inventoryDigest"]

            class Clock(datetime):
                @classmethod
                def now(cls, tz=None):
                    return clock[0]

            def report(targets):
                request.write_bytes(encoded({"inventoryDigest": inventory, "targets": targets}))
                return experience.report(SimpleNamespace(project=project, catalog=catalog, request=request),
                                         _Budget(5))["results"]

            def expire(*_args, **_kwargs):
                clock[0] = expires
                return {"status": "synthetic-local-only"}

            with (patch.object(experience.campaign, "workspace_toolchain", return_value=pin),
                  patch.object(source_snapshot, "source_snapshot_fingerprint", return_value="source"),
                  patch.object(experience, "datetime", Clock),
                  patch.object(experience, "private_package", return_value=True),
                  patch.object(experience, "lookup_batch", return_value=None) as private):
                exact = report(list(reversed(targets)))
                self.assertEqual([item["history"][0]["status"] for item in exact], ["HISTORICAL_CANDIDATE"] * 2)
                with self.subTest("partial cohort"):
                    subset = report(targets[:1])[0]["history"][0]
                    self.assertEqual((subset["status"], subset["reason"]),
                                     ("UNKNOWN", "RECIPIENT_COHORT_DIFFERS"))
                with self.subTest("expired while looking up private evidence"):
                    private.side_effect = expire
                    stale = report(targets)
                    self.assertEqual([item["history"][0]["reason"] for item in stale],
                                     ["HOST_LOCAL_OBSERVATION_STALE"] * 2)
                with self.subTest("expired while ranking a fully matching cohort"):
                    clock[0] = start
                    private.side_effect = None
                    original = experience._observe_entry

                    def observe(*args, **kwargs):
                        result = original(*args, **kwargs)
                        clock[0] = expires
                        return result

                    with patch.object(experience, "_observe_entry", side_effect=observe):
                        stale = report(targets)
                    self.assertEqual([item["history"][0]["reason"] for item in stale],
                                     ["HOST_LOCAL_OBSERVATION_STALE"] * 2)


def fixture(project):
    dependencies = {"package-a": "1.0.0", "package-b": "1.0.0"}
    manifest = {"name": "source", "workspaces": ["packages/*"], "dependencies": dependencies}
    member = {"name": "local-member"}
    owner = "packages/member"
    (project / owner).mkdir(parents=True)
    (project / "package.json").write_bytes(encoded(manifest))
    (project / owner / "package.json").write_bytes(encoded(member))
    (project / "package-lock.json").write_bytes(encoded({"lockfileVersion": 3, "packages": {
        "": manifest, owner: member, "node_modules/local-member": {"link": True, "resolved": owner},
    }}))
    return [{"owner": ".", "section": "dependencies", "name": name, "fromSpec": version, "toVersion": "2.0.0"}
            for name, version in dependencies.items()]


if __name__ == "__main__":
    unittest.main()
