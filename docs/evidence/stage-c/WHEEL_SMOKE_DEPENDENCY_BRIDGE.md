# Installed-wheel smoke: preserve nested dependency paths

## Original failure

At source HEAD `d34c0ffa3735bf37688b0ecbe1ddde1a160b4b97`, both Windows jobs in
[run 46173671029](https://github.com/levencode-labs/deploom-mcp/actions/runs/46173671029)
passed all **1,260 tests**, public sanitization, release-resource checks, and
the original Core/Skill wheel smokes. The newly required installed MCP user path
then failed while importing the SDK: `ModuleNotFoundError: No module named
'pywintypes'`. The SDK was **mcp 2.3.0**, with **pywin32 312**, in both
[Python 3.12](https://github.com/levencode-labs/deploom-mcp/actions/runs/46173671029/job/141067469076)
and [Python 3.13](https://github.com/levencode-labs/deploom-mcp/actions/runs/46173671029/job/141067468550).
[Original failure excerpts](wheel-dependency-bridge-original-ci.txt) are retained.

## Exact dependency inspection

The official [pywin32 312](https://pypi.org/pypi/pywin32/312/json) and
[MCP SDK 2.3.0](https://pypi.org/pypi/mcp/2.3.0/json) wheels were downloaded and
checked against the SHA-256 hashes in their official PyPI metadata:

| Wheel | SHA-256 |
| --- | --- |
| `pywin32-312-cp312-cp312-win_amd64.whl` | `b457f6d628a47e8a7346ce22acb7e1a46a4a78b52e1d17e1af56871bd19a93bc` |
| `pywin32-312-cp313-cp313-win_amd64.whl` | `c53e878d15a1c44788082bfe712a905433473aa38f86375b7cf8b45e3acbaaf9` |
| `mcp-2.3.0-py3-none-any.whl` | `dd0c44c089d16453e8ae31a3877a0054d7a2314caaa81f5e0541b9b1734b2377` |

Both pywin32 variants contain the same path/bootstrap source bytes. Its `.pth`
normally adds `win32`, `win32/lib`, and `pythonwin` below site-packages, then
imports a DLL bootstrap. The smoke's parent-root-only bridge did not carry those
already-active nested paths into the isolated child.

The inspected SDK imports `pywintypes` before `win32api`, `win32con`, and
`win32job`. The inspected `pywintypes.py` imports `_win32sysloader` from `win32`,
and can find its versioned DLL through the `pywin32_system32` namespace and load
that exact DLL with `ExtensionFileLoader`. Thus this SDK path needs the nested
directories, without executing a bootstrap or parent `.pth` code. C4 independently
confirmed the official wheel bytes, import order, and loader fallback.

## Minimal scaffold repair and verification

The bridge now retains only parent purelib/platlib and already-active `sys.path`
directories whose resolved paths stay inside those installed-library roots.
It excludes source checkouts, editable path hooks, archives, missing directories,
lookalike sibling paths, escaping symlinks/junctions, and control characters.
The generated `.pth` contains paths only. No parent `.pth` file is processed,
no bootstrap code is imported, and no dependency is installed or re-resolved by
the bridge. The child's wheel package retains precedence; the existing wheel
byte/origin guard and complete CI matrix remain unchanged.

Two new regression tests reproduce the old missing nested-module failure in an
isolated subprocess, then prove successful nested imports and child-wheel
precedence. A parent `.pth` containing both a source path and an executable marker
stays inactive. Symlink/junction escape and import-path contamination are checked.

```sh
PYTHONPATH=src:tests python -B -m unittest \
  test_smoke_wheel_dependencies test_d1_runtime_guard
```

All **8 tests passed** on CPython 3.13.5/Linux, including the unchanged six runtime
guard tests. See [test output](wheel-dependency-bridge-tests.txt) and
[machine-readable hashes and findings](wheel-dependency-bridge-validation.json).

The full local smoke attempt stopped before the bridge because this workspace's
Debian Python lacks `ensurepip`. Its [exact error](wheel-dependency-bridge-smoke.txt)
is retained; no global installation or fallback was applied. Actual native Windows
acceptance must come from the unchanged hosted CI matrix on the follow-up head.

Only test-scaffold code changed. Production wheel bytes remain
`ba7bbc9d49e3ebb42994915ec9ae328ba7000c0b9a258704121c2f1dda96b2bd`;
previous installed qualification remains attached to that exact digest.
