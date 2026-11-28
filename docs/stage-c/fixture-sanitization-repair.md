# Stage C diagnostic fixture: public-sanitization repair

## Original mandatory-CI failure

PR [#51](https://github.com/levencode-labs/deploom-mcp/pull/51),
head `717a7e3ffe3b6b8536e1bfc9f100ce2e7196ecbb`,
[workflow run 46172235309](https://github.com/levencode-labs/deploom-mcp/actions/runs/46172235309),
[Ubuntu / Python 3.13 job 141062998998](https://github.com/levencode-labs/deploom-mcp/actions/runs/46172235309/job/141062998998).
The job used GitHub's PR merge checkout against main
`0c990137e3b713f944cd7a053f04d0e8470af337`.

The original decoded job log was inspected. Its decisive lines are:

```text
2026-11-28T17:48:22.5507890Z Ran 1258 tests in 109.496s
2026-11-28T17:48:22.5508073Z OK (skipped=105)
2026-11-28T17:48:23.5960781Z PUBLIC SANITIZATION FAILED
2026-11-28T17:48:23.5961233Z  - url-credentials: tests/test_installed_diagnostics.py
2026-11-28T17:48:23.6030456Z ##[error]Process completed with exit code 1.
```

The same failure was independently reproduced locally before editing:

```text
$ python scripts/check-public-sanitization.py
PUBLIC SANITIZATION FAILED
 - url-credentials: tests/test_installed_diagnostics.py
(exit 1)
```

## Cause and repair

The diagnostic test distribution helper held a deliberately synthetic credential-
bearing URL as one complete literal. The unchanged public-release scanner
correctly rejected its credential-shaped source text. The dummy value is used
only in mocked distribution metadata for redaction tests; it is not a credential
or remote request.

The test now assembles the same synthetic URL from its scheme and authority at
runtime, following existing test-fixture conventions in this repository. No
scanner rule, allowlist, CI matrix, gate, runtime behavior, or redaction assertion
was relaxed. Additional `urlsplit` assertions prove the test still supplies a
username, dummy password, reserved invalid hostname, and query parameter.
The result must still omit the dummy password and raw URL, and must classify the
untrusted origin as `UNKNOWN`.

## Verification after repair

At working base `39c85f6245b64761b0353b80d5bef0a7657540ac`, with the test-only
repair applied:

```sh
python scripts/check-public-sanitization.py
PYTHONPATH=src:tests /workspace/scratch/c1f6dbcb3b53/.venv-release-a-313/bin/python -B -m unittest \
  test_installed_diagnostics test_cache_status test_cache_refresh_cli \
  test_project_capabilities \
  test_audit_stdio.AuditStdioTests.test_extended_server_exposes_both_tools_and_rejects_invalid_audit
git diff --check
```

Observed results:

```text
Public sanitization OK: no known private identifiers/secrets; reviewed binaries unchanged.
(exit 0)

Ran 34 tests in 1.204s
OK
(exit 0)

git diff --check: no findings
```

The focused suite uses CPython 3.13.5 and the retained hash-locked dependency
environment. It is a local source-test result. Mandatory cross-platform CI must
run on the follow-up PR head; this report does not promote that pending CI run to
a passing result.

Input hashes after repair:

| Input | SHA-256 |
| --- | --- |
| `tests/test_installed_diagnostics.py` | `9e02a71345f52566efc7cc223eb06d362bb0f69b8974daff6d8f625925f50afe` |
| Unchanged `scripts/check-public-sanitization.py` | `34a4dc35f2453c117b89a11d22ec15b0d84dbebbce261361d8f37625639ddaaa` |

