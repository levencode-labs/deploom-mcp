"""The public fixture keeps failure diagnostics without changing verifier authority."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from smoke_react_workspace import VERIFY_WITH_OBSERVATIONS, verification_diagnostics
from react_workspace_watcher_diagnostics import MAX_EVENTS, describe_event, install, path_digest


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
            (root / "source_snapshot.py").write_text(
                "def _retain_live_source_watcher(*args): return False\n"
                "def _content_relevant_events(events): return events\n")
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

    def test_retention_hook_records_exact_guard_input_and_preserves_return(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "packages/app").mkdir(parents=True)
            (root / "packages/app/main.cjs").write_text("public fixture")
            events = [(3, "packages/app"), (3, "packages/app/main.cjs")]
            emitted, calls = [], []
            source = SimpleNamespace(DEFAULT_EXCLUDED_DIR_NAMES=("node_modules", ".dependency-roadmap"))
            original_filter = mock.Mock(side_effect=lambda rows: rows)
            source._content_relevant_events = original_filter

            def original(snapshot, candidate, live_root, live_project):
                calls.append((snapshot, candidate, live_root, live_project))
                source._content_relevant_events(list(events))
                events.append((3, "private-late-event"))
                return False
            source._retain_live_source_watcher = original
            source.emit_observability_event = lambda name, **values: emitted.append({"event": name, **values})
            restore = install(source)
            snapshot, candidate = object(), object()
            self.assertIs(source._retain_live_source_watcher(snapshot, candidate, root, root), False)
            self.assertEqual(calls, [(snapshot, candidate, root, root)])
            self.assertEqual(original_filter.call_count, 1)
            self.assertEqual(emitted[0]["relevantEventCount"], 2)
            self.assertEqual(emitted[0]["capture"], "GUARD_FILTER_INPUT")
            self.assertEqual([row["kind"] for row in emitted[1:]], ["DIRECTORY", "FILE"])
            self.assertEqual(emitted[1]["fixturePathId"], "APP_DIRECTORY")
            self.assertEqual(emitted[2]["canonicalFixturePathId"], "APP_SOURCE")
            self.assertEqual(emitted[2]["relativePathSha256"], path_digest("packages/app/main.cjs"))
            self.assertNotIn("private", json.dumps(emitted))
            restore()
            self.assertIs(source._retain_live_source_watcher, original)
            self.assertIs(source._content_relevant_events, original_filter)

    def test_hook_does_not_change_results_errors_or_filter_identity(self):
        rows = [(3, "private/hidden-file")]
        for verdict in (True, False, object()):
            source = SimpleNamespace(DEFAULT_EXCLUDED_DIR_NAMES=(),
                                     _content_relevant_events=lambda events: rows,
                                     emit_observability_event=mock.Mock(side_effect=RuntimeError("sink unavailable")))
            seen = []
            def original(*args):
                seen.append(source._content_relevant_events(rows))
                return verdict
            source._retain_live_source_watcher = original
            install(source)
            self.assertIs(source._retain_live_source_watcher(None, None, Path("."), Path(".")), verdict)
            self.assertEqual(len(seen), 1)
            self.assertIs(seen[0], rows)
        failure = RuntimeError("original refusal")
        source._retain_live_source_watcher = mock.Mock(side_effect=failure)
        install(source)
        with self.assertRaises(RuntimeError) as caught:
            source._retain_live_source_watcher(None, None, Path("."), Path("."))
        self.assertIs(caught.exception, failure)

    def test_multiple_guard_filters_keep_prior_trigger_and_forward_cursor_arguments(self):
        emitted, calls = [], []
        source = SimpleNamespace(DEFAULT_EXCLUDED_DIR_NAMES=(),
            _content_relevant_events=lambda events: events,
            emit_observability_event=lambda name, **values: emitted.append({"event": name, **values}))
        facts = {}
        def retain(snapshot, candidate, live_root, live_project, *, event_cursor=0, deadline=None, retention_facts=None):
            calls.append((event_cursor, deadline, retention_facts))
            source._content_relevant_events([(3, "packages/legacy")])
            source._content_relevant_events([])
            return True
        source._retain_live_source_watcher = retain
        install(source)
        self.assertTrue(source._retain_live_source_watcher(None, None, Path("."), Path("."),
                        event_cursor=5, deadline=123.5, retention_facts=facts))
        self.assertEqual(calls, [(5, 123.5, facts)])
        report, = (row for row in emitted if row["event"] == "ci.fixture.watcher-retention")
        self.assertEqual((report["filterCalls"], report["relevantEventCount"], report["retainedEventCount"]), (2, 0, 1))
        event, = (row for row in emitted if row["event"] == "ci.fixture.watcher-event")
        self.assertEqual((event["fixturePathId"], event["filterIndex"]), ("LEGACY_DIRECTORY", 0))

    def test_total_retained_events_stay_bounded_across_multiple_filters(self):
        emitted = []
        source = SimpleNamespace(DEFAULT_EXCLUDED_DIR_NAMES=(),
            _content_relevant_events=lambda events: events,
            emit_observability_event=lambda name, **values: emitted.append({"event": name, **values}))
        def retain(*args, **kwargs):
            for _ in range(3):
                source._content_relevant_events([(3, "packages/app")] * MAX_EVENTS)
            return False
        source._retain_live_source_watcher = retain
        install(source)
        self.assertFalse(source._retain_live_source_watcher(None, None, Path("."), Path(".")))
        report, = (row for row in emitted if row["event"] == "ci.fixture.watcher-retention")
        self.assertTrue(report["truncated"])
        self.assertEqual(report["filterCalls"], 3)
        self.assertEqual(len([row for row in emitted if row["event"] == "ci.fixture.watcher-event"]), MAX_EVENTS)

    def test_live_guard_capture_survives_nested_retention_and_later_delivery(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "packages/app").mkdir(parents=True)
            snapshot = SimpleNamespace(original_project_path=root, git_root="")
            rows = [(3, "packages/app")]
            emitted, calls = [], []
            source = SimpleNamespace(DEFAULT_EXCLUDED_DIR_NAMES=(),
                _content_relevant_events=lambda events: events,
                emit_observability_event=lambda name, **values: emitted.append({"event": name, **values}))

            def retain(*args):
                calls.append(("retain", args))
                source._content_relevant_events([])
                return True

            def continuity(actual, **kwargs):
                calls.append(("continuity", actual, kwargs))
                self.assertEqual(source._content_relevant_events(list(rows)), rows)
                self.assertTrue(source._retain_live_source_watcher(actual, None, root, root))
                rows.append((3, "private-late-event"))
                return False

            source._retain_live_source_watcher = retain
            source.source_snapshot_live_source_continuity = continuity
            restore = install(source)
            progress = object()
            self.assertIs(source.source_snapshot_live_source_continuity(
                snapshot, timeout_seconds=7, progress=progress), False)
            self.assertEqual(calls, [("continuity", snapshot, {"timeout_seconds": 7, "progress": progress}),
                                     ("retain", (snapshot, None, root, root))])
            outer = next(row for row in emitted if row["event"] == "ci.fixture.watcher-continuity")
            self.assertEqual(outer["originalResult"], "REFUSED")
            self.assertEqual((outer["filterCalls"], outer["relevantEventCount"]), (1, 1))
            observed = [row for row in emitted if row["event"] == "ci.fixture.watcher-event"]
            self.assertEqual(len(observed), 1)
            self.assertEqual(observed[0]["guardPhase"], "LIVE_CONTINUITY")
            self.assertEqual(observed[0]["fixturePathId"], "APP_DIRECTORY")
            self.assertNotIn("private", json.dumps(emitted))
            restore()
            self.assertIs(source.source_snapshot_live_source_continuity, continuity)
            self.assertIs(source._retain_live_source_watcher, retain)

    def test_live_guard_exception_is_retained_and_context_does_not_leak(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            snapshot = SimpleNamespace(original_project_path=root, git_root="")
            emitted = []
            failure = RuntimeError("private error text")
            source = SimpleNamespace(DEFAULT_EXCLUDED_DIR_NAMES=(),
                _content_relevant_events=lambda events: events,
                _retain_live_source_watcher=lambda *args: False,
                emit_observability_event=lambda name, **values: emitted.append({"event": name, **values}))

            def continuity(actual, **kwargs):
                source._content_relevant_events([(3, "private/hidden")])
                raise failure

            source.source_snapshot_live_source_continuity = continuity
            restore = install(source)
            with self.assertRaises(RuntimeError) as caught:
                source.source_snapshot_live_source_continuity(snapshot)
            self.assertIs(caught.exception, failure)
            header = next(row for row in emitted if row["event"] == "ci.fixture.watcher-continuity")
            self.assertEqual(header["originalResult"], "RAISED")
            self.assertEqual(header["relevantEventCount"], 1)
            self.assertNotIn("private", json.dumps(emitted))
            before = list(emitted)
            source._content_relevant_events([(3, "after-call")])
            self.assertEqual(emitted, before)
            restore()

    def test_live_guard_keeps_return_identity_when_diagnostic_sink_fails(self):
        snapshot = SimpleNamespace(original_project_path=Path("."), git_root="")
        for result in (True, False, object()):
            with self.subTest(result=result):
                original = mock.Mock(return_value=result)
                source = SimpleNamespace(DEFAULT_EXCLUDED_DIR_NAMES=(),
                    _content_relevant_events=lambda events: events,
                    _retain_live_source_watcher=lambda *args: False,
                    source_snapshot_live_source_continuity=original,
                    emit_observability_event=mock.Mock(side_effect=RuntimeError("sink failed")))
                restore = install(source)
                self.assertIs(source.source_snapshot_live_source_continuity(snapshot, timeout_seconds=9), result)
                original.assert_called_once_with(snapshot, timeout_seconds=9)
                restore()

    def test_public_export_keeps_live_guard_facts_and_rejects_unapproved_phase(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            rows = [
                {"event": "ci.fixture.watcher-continuity", "originalResult": "RAISED",
                 "capture": "GUARD_FILTER_INPUT", "guardPhase": "LIVE_CONTINUITY", "relevantEventCount": 1},
                {"event": "ci.fixture.watcher-event", "guardPhase": "private-value",
                 "relativePathSha256": "a" * 64, "relativePath": "private/path"},
            ]
            (root / "verification-observations.jsonl").write_text("\n".join(map(json.dumps, rows)))
            exported = verification_diagnostics(root)["events"]
            self.assertEqual(exported[0], rows[0])
            self.assertNotIn("guardPhase", exported[1])
            self.assertNotIn("private", json.dumps(exported))

    def test_hook_bounds_events_without_clearing_or_reclassifying_them(self):
        rows = [(3, "private/hidden-file") for _ in range(MAX_EVENTS + 10)]
        events = []
        source = SimpleNamespace(DEFAULT_EXCLUDED_DIR_NAMES=(), _content_relevant_events=lambda value: value,
                                 emit_observability_event=lambda name, **values: events.append({"event": name, **values}))
        def retain(*args):
            self.assertEqual(source._content_relevant_events(rows), rows)
            return False
        source._retain_live_source_watcher = retain
        install(source)
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.assertFalse(source._retain_live_source_watcher(None, None, root, root))
        self.assertEqual(len(rows), MAX_EVENTS + 10)
        self.assertEqual(len(events), MAX_EVENTS + 1)
        self.assertTrue(events[0]["truncated"])
        self.assertEqual(events[0]["relevantEventCount"], MAX_EVENTS + 10)
        self.assertNotIn("private", json.dumps(events))

    def test_unsafe_path_is_only_hashed_without_filesystem_access(self):
        for relative in ("../private", "/private", "C:/private", "C:private", "x/../private", "x//private", "x\x00private", "x/private:stream"):
            with self.subTest(relative=relative), mock.patch("react_workspace_watcher_diagnostics.os.lstat") as probe:
                result = describe_event(Path("."), 3, relative, ())
                self.assertEqual(result["kind"], "UNSAFE_RELATIVE_PATH")
                probe.assert_not_called()
                self.assertNotIn("private", json.dumps(result))

    def test_public_export_keeps_hashes_and_catalog_but_not_raw_event_paths(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            row = {"event": "ci.fixture.watcher-event", "relativePathSha256": "a" * 64,
                   "canonicalPathSha256": "private-value", "actionCode": 3, "kind": "DIRECTORY",
                   "relativePath": "private/hidden", "fixturePathId": "APP_DIRECTORY", "shortNameShape": True,
                   "canonicalFixturePathId": "PrivateCompany"}
            (root / "verification-observations.jsonl").write_text(json.dumps(row))
            result = verification_diagnostics(root)
            self.assertNotIn("private", json.dumps(result))
            self.assertEqual(result["events"][0]["relativePathSha256"], "a" * 64)
            self.assertNotIn("canonicalPathSha256", result["events"][0])
            self.assertNotIn("canonicalFixturePathId", result["events"][0])
            self.assertTrue(any(row["fixturePathId"] == "APP_DIRECTORY" for row in result["publicFixturePaths"]))


if __name__ == "__main__":
    unittest.main()
