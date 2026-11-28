"""The wheel-smoke dependency bridge must not activate editable/source inputs."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from smoke_wheel import dependency_directories, write_dependency_bridge


class WheelDependencyBridgeTests(unittest.TestCase):
    def test_nested_dependency_paths_work_without_parent_pth_or_source_contamination(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            parent, child, source = (root / name for name in ('parent-site', 'child-site', 'checkout'))
            for path in (parent / 'win32/lib', parent / 'pywin32_system32', child, source):
                path.mkdir(parents=True)
            # Match the relevant installed pywin32 layout without requiring a
            # Windows DLL on the host running this platform-independent test.
            (parent / 'win32/_bridge_sysloader.py').write_text('VALUE = "installed dependency"\n')
            (parent / 'win32/lib/_bridge_types.py').write_text(
                'from _bridge_sysloader import VALUE\nimport pywin32_system32\n')
            (source / '_source_checkout_only.py').write_text('VALUE = "must not import"\n')
            marker = root / 'parent-pth-executed'
            (parent / 'untrusted_editable.pth').write_text(
                str(source) + '\nimport pathlib; pathlib.Path(' + repr(str(marker)) + ').touch()\n')
            for location, origin in ((parent, 'parent'), (child, 'installed-wheel')):
                package = location / 'deploom_mcp'
                package.mkdir()
                (package / '__init__.py').write_text('ORIGIN = ' + repr(origin) + '\n')
            program = '''
import importlib.util, json, pathlib, site, sys
site.addsitedir(sys.argv[1])
import _bridge_types, deploom_mcp
assert _bridge_types.VALUE == "installed dependency"
assert deploom_mcp.ORIGIN == "installed-wheel"
assert importlib.util.find_spec("_source_checkout_only") is None
assert not pathlib.Path(sys.argv[2]).exists()
print(json.dumps({"dependency": _bridge_types.__file__, "runtime": deploom_mcp.__file__}))
'''
            args = [sys.executable, '-I', '-S', '-B', '-c', program, str(child), str(marker)]
            # The old root-only bridge reproduces the original missing nested
            # module, independent of the host's actual pywin32 installation.
            (child / 'smoke_runtime_dependencies.pth').write_text(str(parent) + '\n')
            original = subprocess.run(args, cwd=root, capture_output=True, text=True, timeout=15)
            self.assertNotEqual(original.returncode, 0)
            self.assertIn("No module named '_bridge_types'", original.stderr)
            paths = write_dependency_bridge(child, [str(parent), str(parent)],
                [str(source), '', str(parent), str(parent / 'win32'), str(parent / 'win32/lib')])
            self.assertEqual(paths, [parent, parent / 'win32', parent / 'win32/lib'])
            result = subprocess.run(args, cwd=root, capture_output=True, text=True, timeout=15)
            self.assertEqual(result.returncode, 0, result.stderr)
            observed = json.loads(result.stdout)
            self.assertEqual(Path(observed['dependency']), parent / 'win32/lib/_bridge_types.py')
            self.assertEqual(Path(observed['runtime']), child / 'deploom_mcp/__init__.py')
            self.assertFalse(marker.exists())
            self.assertEqual((child / 'smoke_runtime_dependencies.pth').read_text().splitlines(), list(map(str, paths)))

    def test_bridge_rejects_escaping_links_lookalikes_archives_and_path_hooks(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            library, outside, lookalike = (root / name for name in ('site-packages', 'checkout', 'site-packages-other'))
            for path in (library, outside, lookalike):
                path.mkdir()
            linked = library / 'editable-link'
            try:
                linked.symlink_to(outside, target_is_directory=True)
            except OSError as exc:
                if os.name != 'nt' or getattr(exc, 'winerror', None) != 1314:
                    raise
                subprocess.run(['cmd.exe', '/d', '/c', 'mklink', '/J', str(linked), str(outside)],
                               check=True, capture_output=True)
            archive = library / 'dependency.zip'
            archive.write_bytes(b'not an import directory')
            candidates = [str(outside), str(lookalike), str(linked), str(archive), str(library / 'missing'),
                          '__editable__.deploom.__path_hook__', '', '.',
                          str(library) + '\nimport contamination', ' ' + str(library)]
            self.assertEqual(dependency_directories([str(library)], candidates), [library])


if __name__ == '__main__':
    unittest.main()
