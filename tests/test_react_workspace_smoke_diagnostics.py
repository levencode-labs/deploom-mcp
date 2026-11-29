"""The public fixture keeps failure diagnostics without changing verifier authority."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from smoke_react_workspace import VERIFY_WITH_OBSERVATIONS, verification_diagnostics


class ReactWorkspaceDiagnosticsTests(unittest.TestCase):
    def test_observation_entrypoint_preserves_arguments_and_nonzero_exit(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            package = root / "deploom_mcp"
            package.mkdir()
            (package / "__init__.py").write_text("")
            (package / "distribution.py").write_text(
                "from pathlib import Path\ndef resolve_core_dir(): return Path(__file__).parent.parent\n")
            (root / "verification_observability.py").write_text(
                "def configure_observability_path(path): path.write_text('configured')\n")
            (package / "workspace_acceptance.py").write_text(
                "def main(args):\n assert args == ['verify', 'fixture with spaces', '--install']\n return 17\n")
            sink = root / "observations.jsonl"
            result = subprocess.run(
                [sys.executable, "-c", VERIFY_WITH_OBSERVATIONS, str(sink),
                 "verify", "fixture with spaces", "--install"],
                cwd=root, env={**os.environ, "PYTHONPATH": str(root)},
                capture_output=True, text=True, timeout=15,
            )
            self.assertEqual(result.returncode, 17, result.stderr)
            self.assertEqual(sink.read_text(), "configured")

    def test_public_diagnostics_retain_guard_reason_and_omit_unapproved_values(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            raw = root / "verification-observations.jsonl"
            raw.write_text("\n".join([
                json.dumps({"event": "filesystem.watcher.armed", "bufferBytes": 65536,
                            "root": "private/fixture", "outcome": "passed"}),
                "{incomplete record",
                json.dumps({"event": "source.snapshot.live-continuity", "outcome": "watcher-invalidated",
                            "failureReason": "OVERFLOW", "rootIdentityMatches": True,
                            "continuityRestored": False, "rawCommand": "private command",
                            "finalManifestComparison": "private/path"}),
                json.dumps({"event": "unrelated", "secret": "private"}),
            ]), encoding="utf-8")
            result = verification_diagnostics(root)
            self.assertEqual(result["authority"], "DIAGNOSTIC_ONLY")
            self.assertEqual(len(result["events"]), 2)
            self.assertEqual(result["events"][-1]["failureReason"], "OVERFLOW")
            self.assertIs(result["events"][-1]["continuityRestored"], False)
            self.assertNotIn("private", json.dumps(result))
            self.assertEqual(json.loads((root / "verification-diagnostics.json").read_bytes()), result)

    def test_rejection_keeps_only_reviewed_reasons_and_hex_digests(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            row = {"event": "workspace.input-rejected", "failureReason": "LOCK_IDENTITY",
                   "expectedDigest": "a" * 64, "observedDigest": "private-value"}
            (root / "verification-observations.jsonl").write_text(json.dumps(row))
            diagnostic = verification_diagnostics(root)["events"][0]
            self.assertEqual(diagnostic, {"event": row["event"], "expectedDigest": row["expectedDigest"],
                                          "failureReason": row["failureReason"]})

    def test_missing_or_bursty_observations_do_not_invent_success(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.assertEqual(verification_diagnostics(root)["events"], [])
            (root / "verification-observations.jsonl").write_text("\n".join(
                json.dumps({"event": "source.snapshot.live-continuity", "deliveredEventCount": i})
                for i in range(100)), encoding="utf-8")
            result = verification_diagnostics(root)
            self.assertEqual(len(result["events"]), 64)
            self.assertEqual(result["events"][0]["deliveredEventCount"], 36)
            self.assertNotIn("status", result)


if __name__ == "__main__":
    unittest.main()
