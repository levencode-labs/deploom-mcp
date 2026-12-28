from __future__ import annotations

import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from deploom_mcp.migration_semantics import compare_less_edits


class LessMigrationSemanticsTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.before = self.root / "before"
        self.after = self.root / "after"
        self.before.mkdir()
        self.after.mkdir()

    def compare(self, before, after):
        for root, content in ((self.before, before), (self.after, after)):
            (root / "style.less").write_text(content, encoding="utf-8")
        return compare_less_edits(self.before, self.after, ["style.less"])

    def test_imports_comments_and_nonlocal_font_binding_stay_outside_profile(self):
        before = (
            "@family: 'One Font';\n@import './config';\n"
            "@font-face {\n  font-family: @family;\n}\n"
            ".x {\n  /*\n    box-shadow: 0 0 rgba(0, 0, 0, 8%);\n  */\n"
            "  color: @palette;\n}\n"
        )
        after = (before.replace("@family;", "'@{family}';")
                 .replace("rgba(", "rgb(").replace("@palette;", "url('outside');"))
        with patch("deploom_mcp.migration_semantics._compile") as compile:
            report = self.compare(before, after)
        compile.assert_not_called()
        self.assertEqual(report["status"], "UNPROVEN")
        self.assertEqual(report["coverage"]["UNPROVEN"], 3)
        self.assertFalse(report["applyAuthorized"])

    def test_requires_distinct_roots_and_explicit_safe_paths(self):
        for path in ("../style.less", "Config:style.less", "con.less", "NODE_MODULES/style.less", "/style.less"):
            with self.subTest(path=path):
                row = compare_less_edits(self.before, self.after, [path])
                self.assertEqual(row["reason"], "LESS_PATHS_UNSUPPORTED")
        row = compare_less_edits(self.before, self.before, ["style.less"])
        self.assertEqual(row["reason"], "LESS_SNAPSHOT_ROOTS_OVERLAP")

    def test_host_compiler_is_not_read_from_a_snapshot(self):
        helper = self.before / "host.exe"
        helper.write_bytes(b"not an executable")
        env = {"DEPLOOM_MCP_LESS_NODE": str(helper), "DEPLOOM_MCP_LESS_BUNDLE": str(helper)}
        with patch.dict(os.environ, env), patch("deploom_mcp.migration_semantics.subprocess.run") as run:
            report = self.compare(
                ".x {\n  color: rgba(0, 0, 0, 8%);\n}\n",
                ".x {\n  color: fade(#000, 8%);\n}\n",
            )
        run.assert_not_called()
        self.assertEqual(report["status"], "UNPROVEN")
        self.assertEqual(report["edits"][0]["reason"], "LESS_COMPILER_UNAVAILABLE")

    @unittest.skipUnless(
        os.environ.get("DEPLOOM_MCP_LESS_NODE") and os.environ.get("DEPLOOM_MCP_LESS_BUNDLE"),
        "pinned host Less compiler not configured",
    )
    def test_less_491_detects_transparency_loss_and_proves_isolated_font_and_fade(self):
        before = (
            "@family: 'One Font';\n"
            "@font-face {\n  font-family: @family;\n}\n"
            ".x {\n  box-shadow: 0 0 2px rgba(0, 0, 0, 8%);\n}\n"
        )
        good = before.replace("font-family: @family;", "font-family: '@{family}';").replace(
            "rgba(0, 0, 0, 8%)", "fade(#000, 8%)"
        )
        with patch.dict(os.environ, {"NODE_OPTIONS": "--require nonexistent-local-module"}):
            equivalent = self.compare(before, good)
        self.assertEqual(equivalent["status"], "EQUIVALENT")
        self.assertEqual(equivalent["coverage"]["EQUIVALENT"], 2)
        self.assertEqual(equivalent["compiler"]["version"], "4.9.1")
        self.assertNotEqual(equivalent["files"][0]["beforeSha256"], equivalent["files"][0]["afterSha256"])
        mixed = self.compare(before, good + ".y { gap: 1px; }\n")
        self.assertEqual(mixed["status"], "UNPROVEN")
        self.assertEqual(mixed["coverage"]["UNPROVEN"], 1)
        wrong = self.compare(before, good.replace("fade(#000, 8%)", "rgb(0, 0, 0, 8%)"))
        self.assertEqual(wrong["status"], "DIFFERENT")
        shadow = wrong["edits"][1]
        self.assertEqual((shadow["beforeLine"], shadow["afterLine"], shadow["property"]), (6, 6, "box-shadow"))
        self.assertEqual((shadow["beforeAlpha"], shadow["afterAlpha"]), (0.08, 1))
        wrong_bundle = self.root / "wrong.js"
        wrong_bundle.write_text("throw new Error();", encoding="utf-8")
        with patch.dict(os.environ, {"DEPLOOM_MCP_LESS_BUNDLE": str(wrong_bundle)}):
            unproven = self.compare(before, good)
        self.assertEqual(unproven["status"], "UNPROVEN")
        self.assertIsNone(unproven["compiler"])
