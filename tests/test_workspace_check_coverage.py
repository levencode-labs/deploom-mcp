"""Check lint file and test identity coverage with explicit report inputs."""
import argparse
import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from deploom_mcp.workspace_check_coverage import compare_coverage


def row(root, path, *messages):
    return {"filePath": str(root / path), "messages": list(messages), "fatalErrorCount": 0,
            "errorCount": sum(m["severity"] == 2 for m in messages),
            "warningCount": sum(m["severity"] == 1 for m in messages)}


_ERROR = {"ruleId": "no-undef", "severity": 2, "message": "'sample' is not defined.", "line": 1}
_IGNORE = {"ruleId": None, "severity": 1, "message": "File ignored because of a matching ignore pattern."}


def stylelint_row(root, path, *warnings, ignored=False):
    return {"source": str(root / path), "deprecations": [], "invalidOptionWarnings": [],
            "parseErrors": [], "errored": any(item["severity"] == "error" for item in warnings),
            "warnings": list(warnings), **({"ignored": True} if ignored else {})}


def vitest_file(root, path, *tests, failed=False, parents=()):
    return {"name": str(root / path), "status": "failed" if failed else "passed", "message": "",
            "assertionResults": [
                {"fullName": " ".join([*parents, title]), "ancestorTitles": list(parents), "title": title, "status": status,
                 **({"duration": 2.5} if status in {"passed", "failed"} else {})}
                for title, status in tests
            ]}


def vitest_report(rows, *, passed, failed=0, failed_suites=0, skipped=0, todo=0):
    return {"testResults": list(rows), "numTotalTestSuites": len(rows),
            "numPassedTestSuites": len(rows) - failed_suites, "numFailedTestSuites": failed_suites,
            "numPendingTestSuites": 0, "numTotalTests": passed + failed + skipped + todo,
            "numPassedTests": passed, "numFailedTests": failed, "numPendingTests": skipped,
            "numTodoTests": todo, "success": not failed}


class WorkspaceCheckCoverageTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.base, self.candidate = self.root / "base", self.root / "candidate"
        for root in (self.base, self.candidate):
            (root / "nested").mkdir(parents=True)
            (root / "ok.js").write_text("Math.PI", encoding="utf-8")
            (root / "nested" / "canary.js").write_text("sample()", encoding="utf-8")
        self.before = [row(self.base, "ok.js"), row(self.base, "nested/canary.js", _ERROR)]
        self.after = [row(self.candidate, "ok.js")]
        self.args = argparse.Namespace(
            project=self.candidate, baseline_project=self.base, baseline_source_key="a" * 32,
            expected_source_key="b" * 32, allow_missing=[], expect_diagnostic=[],
            baseline_report=self.root / "before.json", candidate_report=self.root / "after.json",
            baseline_exit_code=1, candidate_exit_code=0,
        )
        self.keys = {self.base: "a" * 32, self.candidate: "b" * 32}
        self.calls = []

    def source_key(self, path, *, remaining_budget):
        self.assertGreater(remaining_budget(), 0)
        self.calls.append(path)
        return self.keys[path]

    def write_reports(self):
        for lane, rows in (("baseline", self.before), ("candidate", self.after)):
            raw = json.dumps(rows).encode("utf-8")
            getattr(self.args, lane + "_report").write_bytes(raw)
            setattr(self.args, lane + "_report_sha256", hashlib.sha256(raw).hexdigest())

    def check(self, status, *, prepare=True):
        if prepare:
            self.write_reports()
        result = compare_coverage(self.args, self.source_key)
        self.assertEqual(result["status"], status, result)
        self.assertFalse(result["applyAuthorized"])
        return result

    def test_detects_omitted_file_and_explicit_ignore(self):
        for ignored in ([], [row(self.candidate, "nested/canary.js", _IGNORE)]):
            with self.subTest(ignored=ignored):
                self.after = self.after[:1] + ignored
                result = self.check("COVERAGE_REGRESSION")
                self.assertEqual(result["missingFiles"], ["nested/canary.js"])
                self.assertEqual(result["candidateFiles"], 1)

    def test_approval_matches_exact_path(self):
        self.args.allow_missing = ["other/canary.js"]
        self.check("COVERAGE_UNPROVEN")
        self.args.allow_missing = ["nested/canary.js"]
        result = self.check("COVERAGE_PRESERVED")
        self.assertEqual(result["allowedMissingFiles"], ["nested/canary.js"])

    def test_detects_disabled_rule_within_still_checked_file(self):
        self.after.append(row(self.candidate, "nested/canary.js"))
        self.args.expect_diagnostic = [["nested/canary.js", "no-undef", "1"]]
        result = self.check("COVERAGE_REGRESSION")
        self.assertEqual(result["missingFiles"], [])
        self.assertEqual(result["missingDiagnostics"], [{"path": "nested/canary.js", "ruleId": "no-undef", "line": 1}])
        self.after[-1] = row(self.candidate, "nested/canary.js", _ERROR)
        self.args.candidate_exit_code = 1
        self.check("COVERAGE_PRESERVED")
        self.assertEqual(self.calls[-4:], [self.base, self.candidate, self.base, self.candidate])

    def test_cannot_exclude_or_skip_the_control(self):
        for control, exclusions in ((["nested/canary.js", "no-undef", "2"], []),
                                    (["nested/canary.js", "no-undef", "1"], ["nested/canary.js"])):
            self.args.expect_diagnostic, self.args.allow_missing = [control], exclusions
            self.check("COVERAGE_UNPROVEN")

    def test_fails_closed_on_no_trusted_lint_observations(self):
        fatal_row = row(self.candidate, "ok.js")
        fatal_row["fatalErrorCount"] = 1
        for items in ([], {}, [row(self.candidate, "ok.js", _IGNORE)], [row(self.base, "ok.js")],
                      [row(self.candidate, "ok.js")] * 2, [fatal_row], [row(self.candidate, "ok.js", _ERROR)]):
            with self.subTest(items=items):
                self.after = items
                self.check("COVERAGE_UNPROVEN")

    def test_rejects_non_json_constants_even_in_an_unused_field(self):
        self.after[0]["metric"] = float("nan")
        self.check("COVERAGE_UNPROVEN")

    def test_stale_source_or_report_is_rejected(self):
        self.keys[self.candidate] = "c" * 32
        self.assertEqual(self.check("COVERAGE_UNPROVEN")["reason"], "COVERAGE_STALE_SOURCE")
        self.keys[self.candidate] = "b" * 32
        self.args.candidate_report.write_bytes(self.args.candidate_report.read_bytes() + b"\n")
        self.assertEqual(self.check("COVERAGE_UNPROVEN", prepare=False)["reason"], "COVERAGE_REPORT_DIGEST_MISMATCH")

    def stylelint_inputs(self):
        self.args.format = "stylelint"
        self.args.baseline_exit_code = self.args.candidate_exit_code = 2
        self.args.expect_diagnostic = [["nested/canary.js", "color-no-invalid-hex", "1"]]
        warning = {"line": 1, "column": 8, "rule": "color-no-invalid-hex", "severity": "error",
                   "text": 'Unexpected invalid hex color "#xyz" (color-no-invalid-hex)'}
        self.before = [stylelint_row(self.base, "ok.js"), stylelint_row(self.base, "nested/canary.js", warning)]
        self.after = [stylelint_row(self.candidate, "ok.js"), stylelint_row(self.candidate, "nested/canary.js", warning)]
        return warning

    def test_stylelint_explicit_ignore_and_severity_downgrade(self):
        warning = self.stylelint_inputs()
        self.check("COVERAGE_PRESERVED")
        self.args.candidate_exit_code = 0
        self.after[1] = stylelint_row(self.candidate, "nested/canary.js", ignored=True)
        result = self.check("COVERAGE_REGRESSION")
        self.assertEqual(result["missingFiles"], ["nested/canary.js"])
        self.after[1] = stylelint_row(self.candidate, "nested/canary.js", warning | {"severity": "warning"})
        result = self.check("COVERAGE_REGRESSION")
        self.assertEqual(result["missingFiles"], [])
        self.assertEqual(result["missingDiagnostics"], [
            {"path": "nested/canary.js", "ruleId": "color-no-invalid-hex", "line": 1}
        ])

    def test_stylelint_rejects_configuration_parse_and_exit_failures(self):
        warning = self.stylelint_inputs()
        for field in ("invalidOptionWarnings", "parseErrors"):
            with self.subTest(field=field):
                self.after[1] = stylelint_row(self.candidate, "nested/canary.js", warning) | {field: [{}]}
                self.assertEqual(self.check("COVERAGE_UNPROVEN")["reason"], "COVERAGE_FATAL_DIAGNOSTIC")
        for diagnostic in (warning | {"rule": "CssSyntaxError"}, warning | {"text": "Unknown rule color-no-invalid-hex."}):
            self.after[1] = stylelint_row(self.candidate, "nested/canary.js", diagnostic)
            self.assertEqual(self.check("COVERAGE_UNPROVEN")["reason"], "COVERAGE_FATAL_DIAGNOSTIC")
        self.after[1] = stylelint_row(self.candidate, "nested/canary.js", warning)
        self.args.candidate_exit_code = 1
        self.assertEqual(self.check("COVERAGE_UNPROVEN")["reason"], "COVERAGE_EXIT_MISMATCH")
        self.args.candidate_exit_code = 2
        self.after[1]["ignored"] = True
        self.assertEqual(self.check("COVERAGE_UNPROVEN")["reason"], "COVERAGE_MALFORMED_REPORT")

    def vitest_inputs(self):
        self.args.format = "vitest"
        self.args.baseline_exit_code = self.args.candidate_exit_code = 0
        self.before = vitest_report([
            vitest_file(self.base, "ok.js", ("covers normal case", "passed"), ("covers empty case", "passed")),
            vitest_file(self.base, "nested/canary.js", ("covers normal case", "passed")),
        ], passed=3)

    def test_vitest_execution_coverage_is_independent_of_assertion_failure(self):
        self.vitest_inputs()
        self.args.candidate_exit_code = 1
        self.after = vitest_report([
            vitest_file(self.candidate, "ok.js", ("covers normal case", "failed"), ("covers empty case", "passed"), failed=True),
            vitest_file(self.candidate, "nested/canary.js", ("covers normal case", "passed")),
        ], passed=2, failed=1, failed_suites=1)
        result = self.check("COVERAGE_PRESERVED")
        self.assertEqual(result["candidateTests"], 3)
        self.assertEqual(result["missingTestCount"], 0)
        self.args.candidate_exit_code = 0
        self.assertEqual(self.check("COVERAGE_UNPROVEN")["reason"], "COVERAGE_EXIT_MISMATCH")

    def test_vitest_detects_replacement_at_equal_totals(self):
        self.vitest_inputs()
        self.after = vitest_report([
            vitest_file(self.candidate, "ok.js", ("covers normal case", "passed"), ("replaces empty case", "passed")),
            vitest_file(self.candidate, "nested/canary.js", ("covers normal case", "passed")),
        ], passed=3)
        result = self.check("COVERAGE_REGRESSION")
        self.assertEqual(result["candidateTests"], result["baselineTests"])
        self.assertEqual(result["missingFiles"], [])
        self.assertEqual(result["missingTests"], [{"path": "ok.js", "fullName": "covers empty case"}])

    def test_vitest_file_with_sibling_suites_keeps_their_full_names(self):
        self.vitest_inputs()
        for field, root in (("before", self.base), ("after", self.candidate)):
            file = vitest_file(root, "ok.js", ("renders", "passed"), parents=("Home",))
            other = vitest_file(root, "ok.js", ("renders", "passed"), parents=("About",))
            file["assertionResults"].extend(other["assertionResults"])
            report = vitest_report([file], passed=2)
            report.update(numTotalTestSuites=3, numPassedTestSuites=3)
            setattr(self, field, report)
        self.check("COVERAGE_PRESERVED")
        self.after["testResults"][0]["assertionResults"][1]["status"] = "skipped"
        self.after.update(numPassedTests=1, numPendingTests=1)
        result = self.check("COVERAGE_REGRESSION")
        self.assertEqual(result["missingTests"], [{"path": "ok.js", "fullName": "About renders"}])

    def test_vitest_distinguishes_suite_and_title_with_equal_display_names(self):
        self.vitest_inputs()
        for field, root, suite, title in (("before", self.base, "A B", "C"), ("after", self.candidate, "A", "B C")):
            report = vitest_report([vitest_file(root, "ok.js", (title, "passed"), parents=(suite,))], passed=1)
            report.update(numTotalTestSuites=2, numPassedTestSuites=2)
            setattr(self, field, report)
        result = self.check("COVERAGE_REGRESSION")
        self.assertEqual(result["missingTests"], [{"path": "ok.js", "fullName": "A B C"}])

    def test_vitest_skip_todo_and_approved_whole_file_exclusion(self):
        self.vitest_inputs()
        self.after = vitest_report([
            vitest_file(self.candidate, "ok.js", ("covers normal case", "passed"), ("covers empty case", "skipped")),
            vitest_file(self.candidate, "nested/canary.js", ("covers normal case", "todo")),
        ], passed=1, skipped=1, todo=1)
        result = self.check("COVERAGE_REGRESSION")
        self.assertEqual(result["missingFiles"], ["nested/canary.js"])
        self.assertEqual(result["missingTestCount"], 2)
        self.args.allow_missing = ["nested/canary.js", "ok.js"]
        result = self.check("COVERAGE_REGRESSION")
        self.assertEqual(result["allowedMissingFiles"], ["nested/canary.js"])
        self.assertEqual(result["missingTests"], [{"path": "ok.js", "fullName": "covers empty case"}])
        self.after["testResults"][0] = vitest_file(self.candidate, "ok.js", ("covers normal case", "passed"),
                                                   ("covers empty case", "passed"))
        self.after.update(numPendingTests=0, numPassedTests=2)
        self.check("COVERAGE_PRESERVED")

    def test_vitest_rejects_pending_suite_totals_with_only_passed_tests(self):
        self.vitest_inputs()
        self.after = vitest_report([vitest_file(self.candidate, "ok.js", ("covers normal case", "passed"),
                                               parents=("Home",))], passed=1)
        self.after.update(numTotalTestSuites=2, numPassedTestSuites=0, numPendingTestSuites=2)
        self.assertEqual(self.check("COVERAGE_UNPROVEN")["reason"], "COVERAGE_INCOMPLETE_TEST_REPORT")

    def test_vitest_rejects_incomplete_ambiguous_and_nonexecuted_baseline(self):
        self.vitest_inputs()
        for assertion_change, reason in (
            ({"status": "pending"}, "COVERAGE_INCOMPLETE_TEST_REPORT"),
            ({"fullName": "incorrect name"}, "COVERAGE_MALFORMED_REPORT"),
            ({"duration": None}, "COVERAGE_INCOMPLETE_TEST_REPORT"),
            ({"fullName": "covers normal case", "title": "covers normal case"}, "COVERAGE_DUPLICATE_TEST"),
        ):
            with self.subTest(assertion_change=assertion_change):
                self.after = vitest_report([vitest_file(self.candidate, "ok.js", ("covers normal case", "passed"),
                                                       ("covers empty case", "passed"))], passed=2)
                self.after["testResults"][0]["assertionResults"][1].update(assertion_change)
                self.assertEqual(self.check("COVERAGE_UNPROVEN")["reason"], reason)
        self.after = vitest_report([vitest_file(self.candidate, "ok.js", ("covers normal case", "passed"))], passed=2)
        self.assertEqual(self.check("COVERAGE_UNPROVEN")["reason"], "COVERAGE_INCOMPLETE_TEST_REPORT")
        self.after = vitest_report([vitest_file(self.candidate, "ok.js", ("covers normal case", "skipped"))], passed=0, skipped=1)
        self.assertEqual(self.check("COVERAGE_REGRESSION")["candidateTests"], 0)
        self.before = vitest_report([vitest_file(self.base, "ok.js", ("covers normal case", "skipped"))], passed=0, skipped=1)
        self.assertEqual(self.check("COVERAGE_UNPROVEN")["reason"], "COVERAGE_NO_EXECUTED_BASELINE_TESTS")

    def test_approved_snapshots_still_need_identical_lint_source_bytes(self):
        (self.candidate / "nested" / "canary.js").write_text("renamed()", encoding="utf-8")
        self.assertEqual(self.check("COVERAGE_UNPROVEN")["reason"], "COVERAGE_SOURCE_BYTES_DIFFER")
