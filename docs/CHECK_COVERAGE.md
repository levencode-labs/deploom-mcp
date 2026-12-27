# Preserve lint and test coverage through a migration

Use `check-coverage` to compare two local runs before accepting a change to tool
configuration or dependencies. `--format` accepts `eslint` (the default),
`stylelint`, and `vitest`.

1. Prepare separate baseline and candidate copies with identical files under
   check. Run the existing target selection with each copy's tool and capture
   its built-in JSON report and exit code. Disable lint caching and autofixes.
   Store reports outside both project trees.
2. Record source keys before the runs and verify they remain unchanged after
   the runs. Use `python -m deploom_mcp.workspace_acceptance source-key PROJECT`
   and pass the same candidate key as in the workspace verification attempt.
   Compute SHA-256 from the exact bytes of each captured report.
3. Run the comparison with absolute local paths. Declare each separately
   approved whole-file exclusion and required diagnostic control by exact
   relative path. Join the example onto one command line or use shell-native
   line continuation.

~~~text
python -m deploom_mcp.workspace_acceptance check-coverage CANDIDATE
    --format stylelint --baseline-project BASE
    --baseline-source-key BASE_KEY --expected-source-key CANDIDATE_KEY
    --baseline-report BASE_JSON --baseline-report-sha256 BASE_SHA256 --baseline-exit-code 2
    --candidate-report CANDIDATE_JSON --candidate-report-sha256 CANDIDATE_SHA256 --candidate-exit-code 2
    --expect-diagnostic nested/check-canary.css color-no-invalid-hex 1
~~~

## ESLint and Stylelint

Use `eslint --format json` or `stylelint --formatter json` on the existing lint
selection. To capture the raw Stylelint JSON, use `--output-file` with a path
outside the project trees, or capture the version's report stream. The CLI
writes JSON to stdout in Stylelint 15.10.1 and to stderr in 16.2.0.

Exit 0 must correspond to zero lint errors. ESLint uses exit 1 and Stylelint
uses exit 2 for lint errors. Use a separate check for warning thresholds.
The comparison excludes ignored files and rejects parse failures, fatal
diagnostics, and invalid Stylelint rule options.

Use `--expect-diagnostic RELATIVE_PATH RULE LINE` for a deliberate error that
must appear in both reports. A missing baseline diagnostic stops the
comparison. A disabled rule or a downgrade to warning loses the control even
when the file remains checked. Keep canaries in isolated copies and run the
standard lint check on the actual candidate.

## Vitest

Use `vitest run --reporter=json --outputFile=REPORT` with the existing test
selection and a path outside both project trees. Pass `--format vitest` and
the observed exit codes (0 for a passing run and 1 for reported test failures).
The built-in JSON reporter in Vitest 2.1.2 is verified with this format.

The comparison tracks terminal passed and failed tests with a recorded duration
by file, suite titles, and test title. Results display the reporter's `fullName`.
A skipped or todo test gives no execution evidence. Pending test results or
pending suite totals make the report unproven. Matching aggregate counts alone
cannot preserve a missing identity. The comparison checks the test and suite
counts against the reported rows and rejects duplicate file or test identities,
collection errors, and reports whose suite hierarchy cannot be reconciled with
the assertions. Reports with empty nested suites or multiple projects reporting
the same file may require separate observations. `missingTests` lists lost
identities, and `baselineTests` and `candidateTests` count executed tests.

Use `--allow-missing RELATIVE_PATH` for an approved whole-file exclusion. For
Vitest it waives test identities only when the file has no execution in the
candidate. Diagnostic controls are available for lint formats and take
precedence over file exclusions.

## Results

The source keys cover configurations and lockfiles. The command separately
compares the bytes of files reported in either run, including files the
candidate stopped checking. Empty reports, stale inputs, ambiguous results
and differing source bytes block proof.

- `COVERAGE_PRESERVED` exits 0 when all required file, diagnostic, and test
  identities remain covered. Run the ordinary lint or test acceptance separately.
- `COVERAGE_REGRESSION` exits 1 and identifies the missing coverage.
- `COVERAGE_UNPROVEN` exits 1 and records why the comparison lacks usable evidence.

The command reads approved inputs and returns `applyAuthorized: false`. The
host owns the tool invocations, source snapshots, execution environment and
expected hashes. The comparison checks coverage in those reports. Attach
its exit status as an additional host check alongside the actual run outcomes.
