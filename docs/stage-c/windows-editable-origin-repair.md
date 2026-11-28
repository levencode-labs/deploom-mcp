# Stage C diagnostic origin: Windows file-URI repair

## Original mandatory-CI failure

PR [#51](https://github.com/levencode-labs/deploom-mcp/pull/51), head
`717a7e3ffe3b6b8536e1bfc9f100ce2e7196ecbb`,
[run 46172235309](https://github.com/levencode-labs/deploom-mcp/actions/runs/46172235309),
[Windows / Python 3.12 job 141062998819](https://github.com/levencode-labs/deploom-mcp/actions/runs/46172235309/job/141062998819).

The original decoded log was inspected, including setup of CPython 3.12.10 and
the complete failing assertion:

```text
2026-11-28T17:52:39.3251560Z FAIL: test_editable_metadata_must_point_to_the_imported_checkout (test_installed_diagnostics.RuntimeProvenanceTests.test_editable_metadata_must_point_to_the_imported_checkout)
2026-11-28T17:52:39.3253575Z ----------------------------------------------------------------------
2026-11-28T17:52:39.3254293Z Traceback (most recent call last):
2026-11-28T17:52:39.3255322Z   File "D:\a\deploom-mcp\deploom-mcp\tests\test_installed_diagnostics.py", line 277, in test_editable_metadata_must_point_to_the_imported_checkout
2026-11-28T17:52:39.3256558Z     self.assertEqual(diagnostic._runtime()['loadingSource'], 'EDITABLE_CHECKOUT')
2026-11-28T17:52:39.3257077Z AssertionError: 'SOURCE_CHECKOUT' != 'EDITABLE_CHECKOUT'
2026-11-28T17:52:39.3257416Z - SOURCE_CHECKOUT
2026-11-28T17:52:39.3257639Z + EDITABLE_CHECKOUT
2026-11-28T17:52:39.3257776Z 
2026-11-28T17:52:39.3257782Z
```

The original job ran all 1,258 tests and ended with three failures, 17 skipped.
This report addresses the editable-origin failure. The two knowledge-reference
failures are handled separately; the matrix has not been reduced.

## Cause

A local Windows file URI has a URL path such as `/D:/a/project%20space`.
Percent-decoding alone preserves the leading slash and does not convert the
drive to a native absolute Windows path. The previous code fed that URL path
directly to `Path(...).resolve()`, so the imported package failed the origin
containment check.

A local, platform-independent path-semantics reproduction showed:

```text
URI path: /D:/a/project%20space
old Windows drive: ('', '/D:/a/project space')
native converter: D:\a\project space
native Windows drive: ('D:', '\\a\\project space')
```

The Windows semantics above use the standard-library `ntpath` and
`nturl2path.url2pathname`; they are not a claim that Windows CI has already been
rerun.

## Repair and trust boundary

The diagnostic now uses the platform-standard `urllib.request.url2pathname`
to turn a file URI into a native path before checking imported-package
containment. Conversion does not open a URL or inspect the target filesystem.

A dedicated helper accepts only absolute local file paths. It rejects:

- remote or credential-bearing authorities;
- query strings and fragments;
- literal or percent-encoded UNC/device paths;
- backslashes in the URL path and decoded control bytes;
- relative and drive-relative paths;
- foreign Windows drive URIs on POSIX.

The containing directory must still contain the actual imported package.
A valid local URI for an unrelated checkout remains `SOURCE_CHECKOUT`.
The new test covers a native `Path.as_uri()` round trip with spaces and the
explicit local authority, plus negative paths under a fail-on-network guard.
The original native editable classification test remains in the full matrix.

## Validation

At working base `39c85f6245b64761b0353b80d5bef0a7657540ac`, with the production
URI repair and preceding synthetic-credential fixture repair applied:

```sh
PYTHONPATH=src:tests /workspace/scratch/c1f6dbcb3b53/.venv-release-a-313/bin/python -B -m unittest \
  test_installed_diagnostics test_cache_status test_cache_refresh_cli \
  test_project_capabilities \
  test_audit_stdio.AuditStdioTests.test_extended_server_exposes_both_tools_and_rejects_invalid_audit
python scripts/check-public-sanitization.py
git diff --check
```

Results: **35 focused tests passed** in 1.226 seconds on CPython 3.13.5/Linux;
the unchanged public-sanitization gate passed; diff validation was clean.
Independent review by the C4 agent found no blocker in native conversion,
local-path restrictions, containment, or redaction preservation.

Input hashes at this checkpoint:

| Input | SHA-256 |
| --- | --- |
| `src/deploom_mcp/installed_diagnostics.py` | `b917f8f8acbf445e7cb601086bbc14ed433b613c282904ceb13e9590d541b9d1` |
| `tests/test_installed_diagnostics.py` | `3bd175dbe04ce9c94446b135e08329a095dd13c06fd5fa478216fd530da9adfd` |

The follow-up commit must pass the unchanged Windows/Linux and Python 3.12/3.13
CI matrix. Because this is a production-module change, a new candidate wheel
must be built and exercised. Earlier installed-wheel/CLI receipts remain
historical evidence for their recorded wheel hash and are not promoted to
validation of the new bytes.

