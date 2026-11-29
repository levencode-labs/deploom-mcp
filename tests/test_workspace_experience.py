import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from deploom_mcp.goal_contract import GoalContractError
from deploom_mcp.workspace_experience import _catalog, _entry, _observe_entry, _publish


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
                name = _publish(binding, row) + ".json"
                self.assertEqual(_entry(binding, name), row)
                self.assertEqual(_publish(binding, row) + ".json", name)
            self.assertEqual([path.name for path in catalog.iterdir()], [name])
            (catalog / name).write_bytes(b"{}")
            with _catalog(catalog, project) as binding:
                with self.assertRaisesRegex(GoalContractError, "EXPERIENCE_ENTRY_CHANGED"):
                    _entry(binding, name)


if __name__ == "__main__":
    unittest.main()
