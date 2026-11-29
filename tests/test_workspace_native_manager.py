from pathlib import Path
import json
import os
import shutil
import subprocess
from tempfile import TemporaryDirectory
import unittest

from deploom_mcp.goal_contract import GoalContractError
from deploom_mcp.goal_delta_trial import _core
from deploom_mcp.workspace_campaign import _Budget
from deploom_mcp.workspace_manager_contract import held_graph, inspect_source, verify_graph
from deploom_mcp.workspace_manager_runtime import GRAPH_PROBE, OFFLINE_PRELOAD
from deploom_mcp.workspace_native_manager import _copy, _publish_directory


class NativeManagerBoundaries(unittest.TestCase):
    def test_foreign_case_configuration_fails_before_parsing(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            (root / ".NPMRC").write_text("audit=false\n", encoding="utf-8")
            with self.assertRaisesRegex(GoalContractError, "NATIVE_FOREIGN_MANAGER_CONFIG_OR_OUTPUT"):
                inspect_source(root, "pnpm")

    def test_held_graph_binds_lock_artifact_integrity(self):
        fixture = {"nodes": {
            "workspace:.": {"version": "1.0.0", "name": "source", "manifestSha256": "a" * 64,
                            "edges": [("dependencies", "test-pkg", "1.0.0", "store:package", False)]},
            "store:package": {"version": "1.0.0", "name": "test-pkg", "manifestSha256": "b" * 64, "edges": []},
        }}
        a, b = [{k: dict(v) for k, v in fixture["nodes"].items()} for _ in range(2)]
        for nodes, integrity in ((a, "identity-a"), (b, "identity-b")):
            verify_graph({"nodes": nodes}, ["."], {}, {"test-pkg@1.0.0": integrity}, "win32-x64")
        self.assertNotEqual(held_graph(a, ["."]), held_graph(b, ["."]))
        with self.assertRaisesRegex(GoalContractError, "NATIVE_PHYSICAL_ARTIFACT_UNPROVEN"):
            verify_graph({"nodes": a}, ["."], {}, {}, "win32-x64")

    def test_optional_peer_hidden_manifest_is_still_physical(self):
        node = shutil.which("node")
        self.assertIsNotNone(node, "Native manager checks require the qualified Node executable")
        with TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            modules = root / "node_modules"
            pkg = modules / ".pnpm" / "test-pkg@1.0.0" / "node_modules" / "test-pkg"
            pkg.mkdir(parents=True)
            (pkg / "package.json").write_text(json.dumps({
                "name": "test-pkg", "version": "1.0.0", "exports": {".": "./index.cjs"}}), encoding="utf-8")
            (root / "package.json").write_text(json.dumps({
                "name": "recipient", "version": "1.0.0", "peerDependencies": {"test-pkg": "^2.0.0"},
                "peerDependenciesMeta": {"test-pkg": {"optional": True}}}), encoding="utf-8")
            subprocess.run([node, "-e", "require('node:fs').symlinkSync(process.argv[1], process.argv[2], 'junction')",
                            str(pkg), str(modules / "test-pkg")], check=True, timeout=10)
            probe = root / "probe.cjs"
            probe.write_text(GRAPH_PROBE, encoding="utf-8")
            graph = subprocess.check_output([node, str(probe), "pnpm", str(root), '["."]'],
                                            cwd=root, encoding="utf-8", timeout=10)
            with self.assertRaisesRegex(GoalContractError, "NATIVE_PHYSICAL_PEER_MISMATCH"):
                verify_graph(json.loads(graph), ["."], {}, {"test-pkg@1.0.0": "artifact"}, "win32-x64")

    def test_trusted_manager_child_records_guarded_call_with_output_suppressed(self):
        node = shutil.which("node")
        self.assertIsNotNone(node)
        with TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            preload, status = root / "network.cjs", root / "network.txt"
            preload.write_text(OFFLINE_PRELOAD, encoding="utf-8")
            env = {**os.environ, "NODE_OPTIONS": "--require=" + json.dumps(preload.as_posix()),
                   "DEPLOOM_NATIVE_MANAGER_NETWORK_STATUS": str(status)}
            manager = (
                "const p=require('node:child_process').spawnSync(process.execPath,["
                "'-e',\"require('node:net').connect(9,'127.0.0.1')\"],{stdio:'ignore'});"
                "require('node:assert/strict').equal(p.status,1)"
            )
            subprocess.run([node, "-e", manager], env=env, check=True, timeout=10)
            self.assertEqual(status.read_text(encoding="utf-8").splitlines(), ["ready", "ready", "denied"])

    def test_approval_mismatch_and_competing_destination_leave_files_untouched(self):
        _core()
        from source_snapshot_storage import prefer_snapshot_parent

        with TemporaryDirectory() as temp, prefer_snapshot_parent(Path(temp) / "storage"):
            root = Path(temp).resolve()
            source, output, staged = [root / name for name in ("input", "output", "staged")]
            source.mkdir()
            (source / "app.cjs").write_text("changed\n", encoding="utf-8")
            with self.assertRaisesRegex(GoalContractError, "NATIVE_SOURCE_PREIMAGE_CHANGED"):
                _copy(source, output, "0" * 32, _Budget(20))
            self.assertFalse(output.exists())
            output.mkdir()
            staged.mkdir()
            (staged / "app.cjs").write_text("prepared\n", encoding="utf-8")
            with self.assertRaises(FileExistsError):
                _publish_directory(staged, output)
            self.assertEqual(list(output.iterdir()), [])
            self.assertTrue((staged / "app.cjs").is_file())


if __name__ == "__main__":
    unittest.main()
