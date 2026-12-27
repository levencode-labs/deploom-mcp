"""Configuration previews must be local, bounded and bound to the exact input."""
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from deploom_mcp import lint_config as config
from deploom_mcp.goal_contract import GoalContractError


class ConfigTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.file = self.root / "eslint.config.js"
        self.file.write_bytes("\ufeff// café 🎨\r\nmodule.exports = [{rules: {'no-new-symbol': 2}}];\r\n".encode())

    def test_external_path_and_project_node_are_rejected(self):
        for path in ("../eslint.config.js", ".npmrc", str(self.file)):
            with self.assertRaises(GoalContractError):
                config.propose(self.root, path, "eslint")
        with patch.object(config.shutil, "which", return_value=str(self.file)), patch.object(config, "run_process") as run:
            with self.assertRaises(GoalContractError) as err:
                config.propose(self.root, self.file.name, "eslint")
            self.assertEqual(err.exception.code, "LINT_CONFIG_UNTRUSTED_EXECUTABLE")
            run.assert_not_called()

    def test_wrong_version_alias_or_unrelated_plan_cannot_propose(self):
        def lock(v, **more):
            return {"packages": {"node_modules/eslint": {"version": v, **more}}}
        with patch.object(config, "_edits") as edits:
            for new, lint, name in [(lock("9.0.0"), "eslint", "eslint"),
                                    (lock("9.39.5", name="other"), "eslint", "eslint"),
                                    (lock("9.39.5"), "stylelint", "eslint"), (lock("9.39.5"), "eslint", "other")]:
                with self.assertRaises(GoalContractError):
                    config.propose(self.root, self.file.name, "eslint", original=lock("8.57.0"), proposed=new,
                                   changes=[{"name": name, "toVersion": "9.39.5"}], lint=lint)
            edits.assert_not_called()

    def parse(self, path=None, recipe="eslint"):
        if not Path(os.getenv("DEPLOOM_MCP_TYPESCRIPT_PATH", config._BUNDLED_PARSER)).is_file():
            self.skipTest("pinned TypeScript parser not installed")
        return config.propose(self.root, path or self.file.name, recipe)

    def test_candidate_only_preserves_bom_crlf_and_utf8_offsets(self):
        before = self.file.read_bytes()
        proposal = self.parse()
        config.stage_config(self.root, "baseline", proposal)
        self.assertEqual(self.file.read_bytes(), before)
        config.stage_config(self.root, "candidate", proposal)
        self.assertEqual(self.file.read_bytes(), before.replace(b"no-new-symbol", b"no-new-native-nonconstructor"))
        with self.assertRaises(GoalContractError):
            config.stage_config(self.root, "candidate", proposal)

    def test_tampered_edit_does_not_write(self):
        before = self.file.read_bytes()
        proposal = self.parse()
        proposal["edits"][0]["after"] = "other"
        with self.assertRaises(GoalContractError):
            config.stage_config(self.root, "candidate", proposal)
        self.assertEqual(self.file.read_bytes(), before)

    def test_conflict_and_nonliteral_severity(self):
        for value in ("'off'", "compute()", "2, 'no-new-symbol': 1", "2, 'no-new-native-nonconstructor': 1"):
            self.file.write_text("module.exports = {rules: {'no-new-symbol': " + value + "}}")
            with self.assertRaises(GoalContractError):
                self.parse()

    def test_perfectionist_requires_bound_last_fragment(self):
        fragment = "eslint/preset.js"
        (self.root / "eslint").mkdir()
        (self.root / fragment).write_text("""import plugin from 'eslint-plugin-perfectionist'
export const preset = {plugins:{perfectionist:plugin},rules:{'perfectionist/sort-maps':['error',{
  order:'asc',
  type:'line-length',
  'ignore-case':true,
}]}}""")
        prefix = "import {preset} from './eslint/preset.js'; export default "
        for expr in ("[]", "[preset, {rules:{'perfectionist/sort-maps':'off'}}]", "getConfig([preset])"):
            self.file.write_text(prefix + expr)
            with self.assertRaises(GoalContractError):
                self.parse(fragment, "perfectionist")
        self.file.write_text(prefix + "[preset]")
        proposal = self.parse(fragment, "perfectionist")
        self.assertIn("ignoreCase", proposal["edits"][0]["after"])
        self.file.write_text(prefix + "[]")
        with self.assertRaises(GoalContractError):
            config.stage_config(self.root, "candidate", proposal)

    def test_stylelint_only_known_presets_and_no_legacy_adapter(self):
        path = ".stylelintrc.js"
        source = """module.exports = {
  plugins: ['stylelint-scss'],
  extends: ['stylelint-config-recommended','stylelint-config-css-modules','stylelint-config-prettier'],
  rules: {}
}"""
        for changed in (source.replace("'stylelint-scss'", "'stylelint-scss','stylelint-a11y'"),
                        source.replace("extends: [", "extends: [other,"),
                        source.replace("rules: {}", "overrides: [], rules: {}")):
            (self.root / path).write_text(changed)
            with self.assertRaises(GoalContractError):
                self.parse(path, "stylelint")
        (self.root / path).write_text(source)
        proposal = self.parse(path, "stylelint")
        self.assertIn("'scss/function-no-unknown': true", proposal["edits"][0]["after"])
