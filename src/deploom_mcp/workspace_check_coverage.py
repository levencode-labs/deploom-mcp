"""Compare coverage in two host-approved lint or test JSON observations."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
import time

from deploom_mcp.goal_contract import GoalContractError
from deploom_mcp.workspace_input_io import bound_directory, open_bound_file
from deploom_mcp.workspace_inventory import _pairs

_MAX_BYTES = 16 * 1024 * 1024
_MAX_FILES = 5000
_RULE = re.compile(r"[A-Za-z0-9@_./-]{1,128}")
_IGNORED_MESSAGES = (
    "File ignored by default.",
    "File ignored by default because",
    "File ignored because of a matching ignore pattern.",
    "File ignored because no matching configuration was supplied.",
)


def add_coverage_parser(modes):
    parser = modes.add_parser("check-coverage", help="Compare two approved lint or test JSON reports")
    parser.add_argument("--format", choices=("eslint", "stylelint", "vitest"), default="eslint")
    parser.add_argument("project", type=Path)
    parser.add_argument("--baseline-project", required=True, type=Path)
    for lane in ("baseline", "candidate"):
        parser.add_argument(f"--{lane}-report", required=True, type=Path)
        parser.add_argument(f"--{lane}-report-sha256", required=True)
        parser.add_argument(f"--{lane}-exit-code", required=True, type=int, choices=(0, 1, 2))
    parser.add_argument("--baseline-source-key", required=True)
    parser.add_argument("--expected-source-key", required=True)
    parser.add_argument("--allow-missing", action="append", default=[], metavar="PATH")
    parser.add_argument("--expect-diagnostic", action="append", nargs=3, default=[],
                        metavar=("PATH", "RULE", "LINE"))


def _plain_absolute(path):
    if (not path.is_absolute() or path.drive.startswith("\\")
            or ".." in path.parts or path != path.resolve(strict=True)):
        raise GoalContractError("COVERAGE_UNSAFE_PATH")
    return path


def _relative(value):
    path = PurePosixPath(value)
    if (not value or len(value) > 1024 or any(ord(char) < 32 for char in value)
            or any(char in value for char in ("\\", ":")) or path.is_absolute()
            or ".." in path.parts or path.as_posix() != value or not path.parts
            or any(part.casefold() in {".git", "node_modules"} for part in path.parts)):
        raise GoalContractError("COVERAGE_UNSAFE_RELATIVE_PATH")
    return path.as_posix()


def _read(path):
    # Use the same handle-bound reads as workspace inventory.
    _plain_absolute(path)
    with bound_directory(Path(path.anchor), path.parent) as parent:
        if not stat.S_ISREG(path.lstat().st_mode):
            raise GoalContractError("COVERAGE_FILE_REQUIRED")
        with open_bound_file(path, parent) as stream:
            before = os.fstat(stream.fileno())
            if not stat.S_ISREG(before.st_mode) or before.st_size > _MAX_BYTES:
                raise GoalContractError("COVERAGE_FILE_LIMIT")
            raw = stream.read(_MAX_BYTES + 1)
            after = os.fstat(stream.fileno())
            if (len(raw) != before.st_size or before.st_size != after.st_size
                    or before.st_mtime_ns != after.st_mtime_ns or before.st_ctime_ns != after.st_ctime_ns):
                raise GoalContractError("COVERAGE_FILE_CHANGED")
    return raw


def _count(row, key):
    value = row.get(key)
    if type(value) is not int or value < 0:
        raise GoalContractError("COVERAGE_MALFORMED_REPORT")
    return value


def _report_path(row, field, root, seen):
    if not isinstance(row, dict) or not isinstance(row.get(field), str):
        raise GoalContractError("COVERAGE_MALFORMED_REPORT")
    path = Path(row[field])
    if not path.is_absolute() or not path.is_relative_to(root):
        raise GoalContractError("COVERAGE_FOREIGN_REPORT_PATH")
    relative = _relative(path.relative_to(root).as_posix())
    identity = os.path.normcase(relative)
    if identity in seen:
        raise GoalContractError("COVERAGE_DUPLICATE_FILE")
    seen.add(identity)
    return relative


def _eslint_rows(rows, root, exit_code, control_paths):
    if not isinstance(rows, list) or not 1 <= len(rows) <= _MAX_FILES:
        raise GoalContractError("COVERAGE_EMPTY_OR_OVERSIZED_REPORT")
    files, seen, errors = {}, set(), 0
    for row in rows:
        relative = _report_path(row, "filePath", root, seen)
        messages = row.get("messages")
        if not isinstance(messages, list):
            raise GoalContractError("COVERAGE_MALFORMED_REPORT")
        if _count(row, "fatalErrorCount"):
            raise GoalContractError("COVERAGE_FATAL_DIAGNOSTIC")
        warnings, row_errors, ignored, diagnostics = 0, 0, False, set()
        for message in messages:
            if (not isinstance(message, dict) or type(message.get("severity")) is not int
                    or message["severity"] not in (1, 2) or not isinstance(message.get("message"), str)
                    or "ruleId" not in message or message.get("fatal")):
                raise GoalContractError("COVERAGE_MALFORMED_DIAGNOSTIC")
            severity, rule, line = message["severity"], message["ruleId"], message.get("line")
            warnings += severity == 1
            row_errors += severity == 2
            if (severity == 1 and rule is None and line is None
                    and message["message"].startswith(_IGNORED_MESSAGES)):
                ignored = True
            elif not isinstance(rule, str) or not _RULE.fullmatch(rule):
                raise GoalContractError("COVERAGE_UNSUPPORTED_DIAGNOSTIC")
            elif relative in control_paths and type(line) is int and line > 0 and severity == 2:
                diagnostics.add((rule, line))
        if (row_errors != _count(row, "errorCount") or warnings != _count(row, "warningCount")
                or (ignored and len(messages) != 1)):
            raise GoalContractError("COVERAGE_MALFORMED_REPORT")
        if not ignored:
            files[relative] = diagnostics
        errors += row_errors
    if not files:
        raise GoalContractError("COVERAGE_NO_CHECKED_FILES")
    if int(bool(errors)) != exit_code:
        raise GoalContractError("COVERAGE_EXIT_MISMATCH")
    return files


def _stylelint_rows(rows, root, exit_code, control_paths):
    if not isinstance(rows, list) or not 1 <= len(rows) <= _MAX_FILES:
        raise GoalContractError("COVERAGE_EMPTY_OR_OVERSIZED_REPORT")
    files, seen, errors = {}, set(), False
    for row in rows:
        relative = _report_path(row, "source", root, seen)
        ignored, errored, warnings = row.get("ignored", False), row.get("errored"), row.get("warnings")
        if (type(ignored) is not bool or type(errored) is not bool or not isinstance(warnings, list)
                or (ignored and (errored or warnings))):
            raise GoalContractError("COVERAGE_MALFORMED_REPORT")
        for field in ("invalidOptionWarnings", "parseErrors"):
            if not isinstance(row.get(field), list):
                raise GoalContractError("COVERAGE_MALFORMED_REPORT")
            if row[field]:
                raise GoalContractError("COVERAGE_FATAL_DIAGNOSTIC")
        diagnostics, row_errors = set(), False
        for warning in warnings:
            if not isinstance(warning, dict):
                raise GoalContractError("COVERAGE_MALFORMED_DIAGNOSTIC")
            rule, severity, line, text = (warning.get(key) for key in ("rule", "severity", "line", "text"))
            if (not isinstance(rule, str) or not _RULE.fullmatch(rule)
                    or severity not in ("warning", "error") or not isinstance(text, str)
                    or (line is not None and (type(line) is not int or line <= 0))):
                raise GoalContractError("COVERAGE_MALFORMED_DIAGNOSTIC")
            if rule in {"CssSyntaxError", "postcss-syntax-error"} or text.startswith("Unknown rule "):
                raise GoalContractError("COVERAGE_FATAL_DIAGNOSTIC")
            if severity == "error":
                row_errors = True
                if relative in control_paths and type(line) is int and line > 0:
                    diagnostics.add((rule, line))
        if row_errors != errored:
            raise GoalContractError("COVERAGE_MALFORMED_REPORT")
        if not ignored:
            files[relative] = diagnostics
        errors |= errored
    if not files:
        raise GoalContractError("COVERAGE_NO_CHECKED_FILES")
    if exit_code != (2 if errors else 0):
        raise GoalContractError("COVERAGE_EXIT_MISMATCH")
    return files


def _vitest_rows(report, root, exit_code, _control_paths):
    rows = report.get("testResults") if isinstance(report, dict) else None
    if not isinstance(rows, list) or not 1 <= len(rows) <= _MAX_FILES:
        raise GoalContractError("COVERAGE_EMPTY_OR_OVERSIZED_REPORT")
    files, seen = {}, set()
    statuses = {"passed": "numPassedTests", "failed": "numFailedTests", "skipped": "numPendingTests", "todo": "numTodoTests"}
    counts = dict.fromkeys(statuses, 0)
    observed_suites, failed_suites = 0, 0
    for row in rows:
        relative = _report_path(row, "name", root, seen)
        assertions = row.get("assertionResults")
        if not isinstance(assertions, list) or row.get("message") != "":
            raise GoalContractError("COVERAGE_INCOMPLETE_TEST_REPORT")
        # Vitest counts the file as a suite but excludes it from ancestorTitles.
        suites, failures, names, executed = {()}, set(), set(), set()
        for assertion in assertions:
            if not isinstance(assertion, dict):
                raise GoalContractError("COVERAGE_MALFORMED_REPORT")
            parents, title, name, status = (assertion.get(key) for key in ("ancestorTitles", "title", "fullName", "status"))
            if (not isinstance(parents, list) or len(parents) > 64
                    or not all(isinstance(part, str) for part in parents) or not isinstance(title, str)
                    or not isinstance(name, str) or not name.strip() or len(name) > 4096
                    or name != " ".join([*parents, title] if title else parents)):
                raise GoalContractError("COVERAGE_MALFORMED_REPORT")
            if not isinstance(status, str) or status not in statuses:
                raise GoalContractError("COVERAGE_INCOMPLETE_TEST_REPORT")
            if name in names:
                raise GoalContractError("COVERAGE_DUPLICATE_TEST")
            names.add(name)
            counts[status] += 1
            ancestors = {tuple(parents[:depth]) for depth in range(len(parents) + 1)}
            suites.update(ancestors)
            if status in {"passed", "failed"}:
                duration = assertion.get("duration")
                if type(duration) not in (int, float) or not 0 <= duration < float("inf"):
                    raise GoalContractError("COVERAGE_INCOMPLETE_TEST_REPORT")
                executed.add((tuple(parents), title, name))
                if status == "failed":
                    failures.update(ancestors)
        expected_status = "failed" if failures else "passed"
        if row.get("status") != expected_status:
            raise GoalContractError("COVERAGE_INCOMPLETE_TEST_REPORT")
        observed_suites += len(suites)
        failed_suites += len(failures)
        files[relative] = executed
    if (any(_count(report, field) != counts[status] for status, field in statuses.items())
            or _count(report, "numTotalTests") != sum(counts.values())
            or _count(report, "numTotalTestSuites") != observed_suites
            or _count(report, "numFailedTestSuites") != failed_suites
            or _count(report, "numPendingTestSuites") != 0
            or _count(report, "numPassedTestSuites") + failed_suites != observed_suites):
        raise GoalContractError("COVERAGE_INCOMPLETE_TEST_REPORT")
    success = not failed_suites
    if report.get("success") is not success or exit_code != int(not success):
        raise GoalContractError("COVERAGE_EXIT_MISMATCH")
    return files


def _reject_json_constant(_):
    raise GoalContractError("COVERAGE_MALFORMED_REPORT")


def _report(path, expected, root, exit_code, control_paths, parse_rows):
    raw = _read(path)
    if not re.fullmatch(r"[a-f0-9]{64}", expected) or hashlib.sha256(raw).hexdigest() != expected:
        raise GoalContractError("COVERAGE_REPORT_DIGEST_MISMATCH")
    rows = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_pairs, parse_constant=_reject_json_constant)
    return parse_rows(rows, root, exit_code, control_paths)


def _file_digests(root, paths, remaining):
    digests = {}
    total = 0
    for path in sorted(paths):
        remaining()
        raw = _read(root / path)
        total += len(raw)
        if total > 128 * 1024 * 1024:
            raise GoalContractError("COVERAGE_SOURCE_LIMIT")
        digests[path] = hashlib.sha256(raw).hexdigest()
    return digests


def _compare(args, source_key):
    format_name = getattr(args, "format", "eslint")
    parse_rows = {"eslint": _eslint_rows, "stylelint": _stylelint_rows, "vitest": _vitest_rows}.get(format_name)
    if parse_rows is None or (format_name == "vitest" and args.expect_diagnostic):
        raise GoalContractError("COVERAGE_UNSUPPORTED_FORMAT_OR_CONTROL")
    baseline, candidate = _plain_absolute(args.baseline_project), _plain_absolute(args.project)
    before, after = _plain_absolute(args.baseline_report), _plain_absolute(args.candidate_report)
    if (baseline == candidate or baseline.is_relative_to(candidate) or candidate.is_relative_to(baseline)
            or before.samefile(after)
            or any(p.is_relative_to(r) for p in (before, after) for r in (baseline, candidate))):
        raise GoalContractError("COVERAGE_SEPARATE_INPUTS_REQUIRED")

    if len(args.allow_missing) > 128 or len(args.expect_diagnostic) > 128:
        raise GoalContractError("COVERAGE_SCOPE_LIMIT")
    allowed = {_relative(name) for name in args.allow_missing}
    controls = set()
    for path, rule, line in args.expect_diagnostic:
        if not _RULE.fullmatch(rule) or not re.fullmatch(r"[1-9][0-9]{0,8}", line):
            raise GoalContractError("COVERAGE_INVALID_CONTROL")
        controls.add((_relative(path), rule, int(line)))
    control_paths = {path for path, _, _ in controls}
    if allowed & control_paths:
        raise GoalContractError("COVERAGE_CONTROL_IS_EXCLUDED")

    deadline = time.monotonic() + 60

    def remaining():
        seconds = deadline - time.monotonic()
        if seconds <= 0:
            raise GoalContractError("COVERAGE_DEADLINE")
        return seconds

    expected = ((baseline, args.baseline_source_key), (candidate, args.expected_source_key))

    def verify_sources():
        for project, approved in expected:
            if (not re.fullmatch(r"[a-f0-9]{32}", approved)
                    or source_key(project, remaining_budget=remaining) != approved):
                raise GoalContractError("COVERAGE_STALE_SOURCE")

    verify_sources()
    old = _report(before, args.baseline_report_sha256, baseline, args.baseline_exit_code, control_paths, parse_rows)
    new = _report(after, args.candidate_report_sha256, candidate, args.candidate_exit_code, control_paths, parse_rows)
    old_paths, new_paths = old.keys(), new.keys()
    if format_name == "vitest":
        old_paths = {path for path, names in old.items() if names}
        new_paths = {path for path, names in new.items() if names}
        if not old_paths:
            raise GoalContractError("COVERAGE_NO_EXECUTED_BASELINE_TESTS")
    if not allowed <= old_paths or any((rule, line) not in old.get(path, ()) for path, rule, line in controls):
        raise GoalContractError("COVERAGE_BASELINE_EXPECTATION_UNPROVEN")

    # Compare identical subjects even if the candidate omits or skips them.
    shared_subject = old.keys() | new.keys()
    if _file_digests(baseline, shared_subject, remaining) != _file_digests(candidate, shared_subject, remaining):
        raise GoalContractError("COVERAGE_SOURCE_BYTES_DIFFER")
    verify_sources()

    lost = old_paths - new_paths
    missing = sorted(lost - allowed)
    missing_controls = sorted((path, rule, line) for path, rule, line in controls
                              if (rule, line) not in new.get(path, ()))
    test_metrics = {}
    if format_name == "vitest":
        missing_tests = sorted((path, name) for path in old_paths - (lost & allowed)
                               for _, _, name in old[path] - new.get(path, set()))
        test_metrics = {
            "baselineTests": sum(map(len, old.values())), "candidateTests": sum(map(len, new.values())),
            "missingTests": [{"path": path, "fullName": name} for path, name in missing_tests[:32]],
            "missingTestCount": len(missing_tests),
        }
    return {
        "status": ("COVERAGE_REGRESSION" if missing or missing_controls or test_metrics.get("missingTestCount")
                   else "COVERAGE_PRESERVED"),
        "binding": {
            "baselineSourceKey": args.baseline_source_key, "candidateSourceKey": args.expected_source_key,
            "baselineReportSha256": args.baseline_report_sha256, "candidateReportSha256": args.candidate_report_sha256,
        },
        "baselineFiles": len(old_paths), "candidateFiles": len(new_paths),
        "missingFiles": missing[:32], "missingFileCount": len(missing),
        "allowedMissingFiles": sorted(lost & allowed),
        "missingDiagnostics": [{"path": p, "ruleId": r, "line": line} for p, r, line in missing_controls[:32]],
        "missingDiagnosticCount": len(missing_controls),
        **test_metrics,
    }


def compare_coverage(args, source_key):
    try:
        result = _compare(args, source_key)
    except GoalContractError as exc:
        result = {"status": "COVERAGE_UNPROVEN", "reason": exc.code}
    except (OSError, RuntimeError, TypeError, ValueError):
        result = {"status": "COVERAGE_UNPROVEN", "reason": "COVERAGE_INPUT_UNAVAILABLE"}
    return {"schemaVersion": 1, "authority": "HOST_APPROVED_REPORT_COMPARISON", "applyAuthorized": False, **result}
