import json
import re
import unittest
from pathlib import Path


class InstallationGuideTests(unittest.TestCase):
    def test_both_guides_install_the_manifest_wheel(self):
        root = Path(__file__).resolve().parents[1]
        manifest = json.loads((root / "release-manifest.json").read_bytes())
        version = manifest["mcpVersion"]
        for filename in ("USERGUIDE.md", "USERGUIDE.ru.md"):
            with self.subTest(filename=filename):
                guide = (root / filename).read_text(encoding="utf-8")
                self.assertEqual(re.findall(r"deploom_mcp-([\w.+-]+?)-py3-none-any\.whl", guide),
                                 [version, version])
                self.assertEqual(re.findall(r"releases/download/v([\w.+-]+)", guide), [version, version])
                self.assertIn(manifest["skill"]["contractVersion"], guide)
