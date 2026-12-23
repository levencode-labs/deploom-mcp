from contextlib import contextmanager
import json
import os
from pathlib import Path
import stat
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from deploom_mcp.decisions import workspace_coverage


class WorkspaceDeclarationCoverageTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()

    def manifest(self, owner, **values):
        path = self.root / owner / "package.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(values), encoding="utf-8")
        return path.parent

    def test_literal_members_do_not_walk_unrelated_trees(self):
        self.manifest(".", workspaces=["apps/unit-%s" % i for i in range(48)])
        for i in range(48):
            self.manifest("apps/unit-%s" % i, dependencies={"sample-library": "^1.2.3"})
        self.manifest("unrelated/nested/app", dependencies={"sample-library": "0.1.0"})
        child = self.root / "apps/unit-17"
        # Preserve descriptor support while checking that literal members require no scan.
        with (patch("deploom_mcp.decisions.os.scandir", side_effect=AssertionError("unexpected broad walk")) as scan,
              patch.object(os, "supports_fd", os.supports_fd | {scan})):
            root_result = workspace_coverage(self.root, max_directories=50, target_packages=["sample-library"])
            child_result = workspace_coverage(child, max_directories=50, target_packages=["sample-library"])
        for result in (root_result, child_result):
            self.assertTrue(result["discoveryComplete"], result["discoveryErrors"])
            self.assertEqual(len(result["discoveredManifests"]), 49)
            self.assertEqual(len(result["targetDeclarations"]), 48)
            self.assertEqual(result["mode"], "SINGLE_MANIFEST_PLANNING")
            self.assertEqual(result["workspaceGraphCoverage"], "PARTIAL")
            self.assertEqual(result["jointAssignment"], "NOT_COMPUTED")
            self.assertEqual(result["reconciliationRequired"], True)
        self.assertFalse(any(row["evaluated"] for row in root_result["targetDeclarations"]))
        self.assertEqual([row["owner"] for row in child_result["targetDeclarations"] if row["evaluated"]],
                         ["apps/unit-17"])

    def test_globs_negations_and_all_direct_sections(self):
        self.manifest(".", workspaces={"packages": ["literal/app", "packages/*", "groups/**/leaf",
                                                 "!packages/excluded", "!groups/hidden/**"]},
                      dependencies={"@example/core": "1.0.0"})
        self.manifest("literal/app", optionalDependencies={"@example/core": "~1.2.0"})
        child = self.manifest("packages/app", dependencies={"@example/core": "workspace:*"},
                              devDependencies={"@example/core": "2.0.0"},
                              peerDependencies={"@example/core": "^3.0.0", "other": "1"})
        self.manifest("packages/excluded", dependencies={"@example/core": "hidden"})
        self.manifest("packages/app/output/nested", dependencies={"@example/core": "nested"})
        self.manifest("groups/leaf", devDependencies={"@example/core": "4.0.0"})
        self.manifest("groups/visible/leaf", devDependencies={"@example/core": "5.0.0"})
        self.manifest("groups/hidden/leaf", devDependencies={"@example/core": "hidden"})
        result = workspace_coverage(child, target_packages=["@example/core", "unknown", "@example/core"])
        self.assertEqual(result["workspaceRoot"], str(self.root))
        self.assertTrue(result["discoveryComplete"], result["discoveryErrors"])
        self.assertEqual(len(result["discoveredManifests"]), 5)
        self.assertCountEqual(result["targetDeclarations"], [
            {"package": "@example/core", "owner": ".", "section": "dependencies",
             "spec": "1.0.0", "evaluated": False},
            {"package": "@example/core", "owner": "literal/app", "section": "optionalDependencies",
             "spec": "~1.2.0", "evaluated": False},
            {"package": "@example/core", "owner": "packages/app", "section": "dependencies",
             "spec": "workspace:*", "evaluated": True},
            {"package": "@example/core", "owner": "packages/app", "section": "devDependencies",
             "spec": "2.0.0", "evaluated": True},
            {"package": "@example/core", "owner": "packages/app", "section": "peerDependencies",
             "spec": "^3.0.0", "evaluated": True},
            {"package": "@example/core", "owner": "groups/leaf", "section": "devDependencies",
             "spec": "4.0.0", "evaluated": False},
            {"package": "@example/core", "owner": "groups/visible/leaf", "section": "devDependencies",
             "spec": "5.0.0", "evaluated": False},
        ])

    def test_failed_directory_binding_prevents_glob_enumeration(self):
        from deploom_mcp.goal_contract import GoalContractError
        from deploom_mcp.workspace_input_io import bound_directory

        self.manifest(".", workspaces=["apps/*"])
        self.manifest("apps/unbound-child", dependencies={"lib": "1"})

        @contextmanager
        def bind(root, folder):
            if folder == self.root / "apps":
                raise GoalContractError("WORKSPACE_INPUT_CHANGED")
            with bound_directory(root, folder) as binding:
                yield binding

        with (patch("deploom_mcp.workspace_input_io.bound_directory", bind),
              patch("deploom_mcp.decisions.os.scandir", side_effect=AssertionError("unbound scan")) as scan,
              patch.object(os, "supports_fd", os.supports_fd | {scan})):
            coverage = workspace_coverage(self.root, target_packages=["lib"])
        self.assertFalse(coverage["discoveryComplete"])
        self.assertIn(str(self.root / "apps"), coverage["discoveryErrors"])
        self.assertNotIn("unbound-child", json.dumps(coverage))
        self.assertEqual(coverage["targetDeclarations"], [])

    def test_partial_discovery_preserves_observed_declarations(self):
        self.manifest(".", workspaces=["apps/a", "apps/b", "apps/c"])
        self.manifest("apps/a", dependencies={"lib": "1"})
        self.manifest("apps/b", dependencies={"lib": "2"})
        self.manifest("apps/c", dependencies={"lib": "3"})
        for limits in ({"max_directories": 3}, {"max_manifests": 2}):
            with self.subTest(limits=limits):
                result = workspace_coverage(self.root, target_packages=["lib"], **limits)
                self.assertFalse(result["discoveryComplete"])
                self.assertTrue(result["reconciliationRequired"])
                self.assertEqual([r["owner"] for r in result["targetDeclarations"]], ["apps/a"])

    def test_invalid_missing_and_unsafe_manifest_inputs_remain_unknown(self):
        self.manifest(".", workspaces=["../outside", "C:/outside", r"apps\\bad", "NUL",
                                      "bad.json", "missing", "dir-manifest", "valid"])
        bad = self.root / "bad.json"
        bad.mkdir()
        (bad / "package.json").write_text("{ broken", encoding="utf-8")
        (self.root / "dir-manifest/package.json").mkdir(parents=True)
        self.manifest("valid", dependencies={"lib": "2"}, peerDependencies={"lib": 2})
        result = workspace_coverage(self.root, target_packages=["lib"])
        self.assertFalse(result["discoveryComplete"])
        self.assertTrue(result["reconciliationRequired"])
        self.assertEqual([row["owner"] for row in result["targetDeclarations"]], ["valid"])
        self.assertIn(str(bad / "package.json"), result["discoveryErrors"])
        self.assertIn(str(self.root / "missing"), result["discoveryErrors"])
        self.assertIn(str(self.root / "dir-manifest/package.json"), result["discoveryErrors"])

    def test_directory_links_are_not_workspace_owners(self):
        self.manifest(".", workspaces=["linked"])
        with tempfile.TemporaryDirectory() as external:
            outside = Path(external)
            (outside / "package.json").write_text(json.dumps({"dependencies": {"lib": "private"}}),
                                                  encoding="utf-8")
            link = self.root / "linked"
            try:
                link.symlink_to(outside, target_is_directory=True)
            except OSError as error:
                self.skipTest("directory symlinks unavailable: %s" % error)
            result = workspace_coverage(self.root, target_packages=["lib"])
        self.assertFalse(result["discoveryComplete"])
        self.assertEqual(result["targetDeclarations"], [])
        self.assertEqual(result["discoveredManifests"], [str(self.root / "package.json")])

    def test_reparse_directories_and_files_are_rejected(self):
        self.manifest(".", workspaces=["linked", "apps/*"])
        linked = self.manifest("linked", dependencies={"lib": "1"})
        glob_linked = self.manifest("apps/linked", dependencies={"lib": "1"})
        app = self.manifest("apps/app", dependencies={"lib": "2"})
        original_lstat = Path.lstat

        def reparse_lstat(path):
            result = original_lstat(path)
            if path in {linked, glob_linked, app / "package.json"}:
                return SimpleNamespace(st_mode=result.st_mode, st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT)
            return result

        with patch.object(Path, "lstat", reparse_lstat):
            result = workspace_coverage(self.root, target_packages=["lib"])
        self.assertFalse(result["discoveryComplete"])
        self.assertEqual(result["targetDeclarations"], [])
        self.assertEqual(result["discoveredManifests"], [str(self.root / "package.json")])
        self.assertIn(str(linked), result["discoveryErrors"])
        self.assertIn(str(glob_linked), result["discoveryErrors"])
        self.assertIn(str(app / "package.json"), result["discoveryErrors"])

    def test_file_symlinks_are_not_workspace_manifests(self):
        self.manifest(".", workspaces=["app"])
        with tempfile.TemporaryDirectory() as external:
            outside = Path(external)
            manifest = outside / "package.json"
            manifest.write_text(json.dumps({"dependencies": {"lib": "private"}}), encoding="utf-8")
            (self.root / "app").mkdir()
            try:
                (self.root / "app/package.json").symlink_to(manifest)
            except OSError as error:
                self.skipTest("symbolic links unavailable: %s" % error)
            result = workspace_coverage(self.root, target_packages=["lib"])
        self.assertFalse(result["discoveryComplete"])
        self.assertEqual(result["targetDeclarations"], [])
        self.assertEqual(result["discoveredManifests"], [str(self.root / "package.json")])

    def test_single_project_and_no_targets_remain_compatible(self):
        self.manifest(".", dependencies={"lib": "1"})
        result = workspace_coverage(self.root, target_packages=["lib"])
        self.assertTrue(result["discoveryComplete"])
        self.assertEqual(result["workspaceGraphCoverage"], "SINGLE_PROJECT")
        self.assertEqual(result["targetDeclarations"], [
            {"package": "lib", "owner": ".", "section": "dependencies", "spec": "1", "evaluated": True}
        ])
        self.assertNotIn("targetDeclarations", workspace_coverage(self.root))


if __name__ == "__main__":
    unittest.main()
