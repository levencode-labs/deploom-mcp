import copy
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from deploom_mcp.goal_contract import GoalContractError
from deploom_mcp.goal_delta_trial import _core
from deploom_mcp.workspace_campaign import _Budget
from deploom_mcp.workspace_transitive import _candidate_source_key, _held_and_target


class TransitiveSourceAndClosureTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        _core()

    def test_changed_owner_still_resolves_affected_leaf_after_parent_split(self):
        owners = {".", "apps/app", "apps/held"}
        plan = {"heldOwners": ["apps/held"], "advisory": {
            "dependency": "leaf", "affectedPath": "node_modules/leaf", "ranges": ["<2.0.0"]}}
        before = {
            "": {"dependencies": {"parent": "1.0.0"}, "workspaces": ["apps/*"]},
            "apps/app": {"dependencies": {"parent": "1.0.0"}, "version": "1.0.0"},
            "apps/held": {"version": "1.0.0"},
            "node_modules/app": {"link": True, "resolved": "apps/app"},
            "node_modules/held": {"link": True, "resolved": "apps/held"},
            "node_modules/parent": {"version": "1.0.0", "dependencies": {"leaf": "1.0.0"}},
            "node_modules/leaf": {"version": "1.0.0"},
        }
        after = copy.deepcopy(before)
        after[""]["dependencies"]["parent"] = "2.0.0"
        after["apps/app"]["dependencies"]["parent"] = "3.0.0"
        after["node_modules/parent"] = {"version": "2.0.0", "dependencies": {"leaf": "2.0.0"}}
        after["node_modules/leaf"] = {"version": "2.0.0"}
        after["apps/app/node_modules/parent"] = {"version": "3.0.0", "dependencies": {"leaf": "1.0.0"}}
        after["apps/app/node_modules/leaf"] = {"version": "1.0.0"}
        with self.assertRaisesRegex(GoalContractError, "TRANSITIVE_OWNER_AFFECTED_VERSION_REMAINS"):
            _held_and_target(before, after, plan, owners)
        after["apps/app/node_modules/parent"]["dependencies"]["leaf"] = "2.0.0"
        after["apps/app/node_modules/leaf"]["version"] = "2.0.0"
        proof = _held_and_target(before, after, plan, owners)
        self.assertEqual({(binding["owner"], binding["version"]) for binding in proof["bindings"]
                          if "owner" in binding}, {(".", "2.0.0"), ("apps/app", "2.0.0")})

    def test_changed_wrapper_does_not_keep_affected_leaf_on_relocated_branch(self):
        plan = {"heldOwners": ["apps/held"], "advisory": {
            "dependency": "leaf", "affectedPath": "node_modules/leaf", "ranges": ["<2.0.0"]}}
        before = {
            "": {"dependencies": {"parent": "1.0.0", "wrapper": "1.0.0"}},
            "apps/held": {"version": "1.0.0"},
            "node_modules/parent": {"version": "1.0.0", "dependencies": {"leaf": "1.0.0"}},
            "node_modules/wrapper": {"version": "1.0.0", "dependencies": {"parent": "1.0.0"}},
            "node_modules/leaf": {"version": "1.0.0"},
        }
        after = copy.deepcopy(before)
        after[""]["dependencies"] = {"parent": "2.0.0", "wrapper": "2.0.0"}
        after["node_modules/parent"] = {"version": "2.0.0", "dependencies": {"leaf": "2.0.0"}}
        after["node_modules/wrapper"] = {"version": "2.0.0", "dependencies": {"parent": "1.0.0"}}
        after["node_modules/leaf"] = {"version": "2.0.0"}
        nested = "node_modules/wrapper/node_modules/parent"
        after[nested] = {"version": "1.0.0", "dependencies": {"leaf": "1.0.0"}}
        after["node_modules/wrapper/node_modules/leaf"] = {"version": "1.0.0"}
        with self.assertRaisesRegex(GoalContractError, "TRANSITIVE_OWNER_AFFECTED_VERSION_REMAINS"):
            _held_and_target(before, after, plan, {".", "apps/held"})
        after[nested]["dependencies"]["leaf"] = "2.0.0"
        after["node_modules/wrapper/node_modules/leaf"]["version"] = "2.0.0"
        proof = _held_and_target(before, after, plan, {".", "apps/held"})
        self.assertEqual({binding["consumer"] for binding in proof["bindings"] if "owner" in binding},
                         {"node_modules/parent", nested})

    def test_source_approval_binds_exact_permitted_changes_and_no_other_files(self):
        from source_snapshot import capture_source_snapshot, source_snapshot_fingerprint
        from source_snapshot_storage import prefer_snapshot_parent

        with TemporaryDirectory(prefix="deploom-transitive-delta-") as name, prefer_snapshot_parent(Path(name) / "storage"):
            root = Path(name).resolve()
            previous = b'{"name":"recipient","version":"1.0.0"}\n'
            permitted = b'{"name":"recipient","version":"1.0.1"}\n'
            lock = b'{"name":"recipient","lockfileVersion":3,"packages":{}}\n'
            app = b'console.log("original")\n'
            for directory in ("baseline", "trial"):
                tree = root / directory
                tree.mkdir()
                (tree / "package.json").write_bytes(previous)
                (tree / "package-lock.json").write_bytes(lock)
                (tree / "app.js").write_bytes(app)
            snapshot = capture_source_snapshot(root / "baseline", timeout_seconds=20)
            trial = root / "trial"
            original = (None, None, None, {".": previous}, lock)
            candidate = (None, None, None, {".": permitted}, lock)
            (trial / "package.json").write_bytes(permitted)
            self.assertEqual(_candidate_source_key(trial, snapshot, original, candidate, _Budget(20)),
                             source_snapshot_fingerprint(trial))
            (trial / "app.js").write_bytes(b'console.log("foreign")\n')
            with self.assertRaisesRegex(GoalContractError, "TRANSITIVE_FOREIGN_SOURCE_CHANGED"):
                _candidate_source_key(trial, snapshot, original, candidate, _Budget(20))
            (trial / "app.js").write_bytes(app)
            (trial / "package.json").write_bytes(previous)
            with self.assertRaisesRegex(GoalContractError, "TRANSITIVE_SOURCE_EDIT_MISMATCH"):
                _candidate_source_key(trial, snapshot, original, candidate, _Budget(20))


if __name__ == "__main__":
    unittest.main()
