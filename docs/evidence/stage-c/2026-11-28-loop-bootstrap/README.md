# 2026-11-28: installed harness event-loop preparation

Local corrected-harness result: **PASS** against the unchanged final C wheel
SHA-256 `ba7bbc9d49e3ebb42994915ec9ae328ba7000c0b9a258704121c2f1dda96b2bd`.
This is an unreleased C candidate test, with the same explicit exclusions for
release A, registry installation and production-signature acceptance as the
[earlier final-candidate receipt](../INSTALLED_C_USER_PATH.md).

## Original Windows failure

At PR head `4478f9c9fc065cb73fa506c3532e758f95f4907a`, both Windows matrix legs
passed all 1,262 unit tests and resource checks. The subsequent installed-user-
path child failed before completing MCP initialization: the harness's strict
`socket.socket.connect` guard intercepted Windows Proactor's own stdlib
`socketpair` wakeup channel. That is a harness setup failure, not an observed
product request to a public service. Original timestamped failures are retained
for [Python 3.12](windows-py3.12-failure.txt) and
[Python 3.13](windows-py3.13-failure.txt), with exact HEAD, tested merge and CI URLs.

## Narrow correction

The test child prepares the real default stdlib loop before importing DepLoom
and before installing its network guard. Windows may create its stdlib-owned
loopback socketpair at that point. A one-use policy factory then supplies that
same loop to the actual AnyIO / asyncio Runner and immediately restores the
previous factory. Merely setting the current loop would not make Runner use it.

The original unconditional DNS, `create_connection` and socket `connect`
prohibitions are installed before the first product import and remain active
through startup and calls. There are no permitted hostnames, IP addresses or
localhost exceptions. A callback on the actual running loop asserts its
identity, the restored factory and the active guards, and emits the loop-setup
receipt into a separate temporary control directory. The product cache
comparison remains unchanged. The literal default-production-anchor startup
function remains byte-for-byte unchanged.

This proves the specified Python entry-point guard boundary; it is not a claim
of zero network syscalls from the child's first instruction. The loop's stdlib
self-pipe preparation is explicitly outside that boundary.

## Verification and retained scope

- The new regression uses the real AnyIO Runner in an isolated child. It checks
  one-use consumption, Runner closure, restored factory, refused second
  consumption, and denial of DNS, external connect and ordinary localhost
  connect. It also verifies that a later loop constructor remains guarded.
- The complete installed stdio path passed again from outside the checkout with
  `-I -B`, no `PYTHONPATH` or `PYTHONHOME`, and the same installed wheel. Five B
  recommendations, distinct joint repairs, same-revision evidence, diagnostics,
  project checks and default-anchor startup remain covered.
- All 293 installed package members still matched the wheel. The 158 Core
  inventory files, 13 canonical Skill files and critical product source files
  also matched. No product source or wheel changed for this harness repair.
- C3 and C4 independently reviewed the correction. Local execution used Python
  3.13.5, MCP 2.3.0 and AnyIO 4.15.1. The preceding hosted Windows failure used
  AnyIO 4.16.0; the next unchanged native matrix must provide its own result.

See [qualification.json](qualification.json), the full
[installed MCP response](installed-c-user-path.json), and the
[targeted regression log](regression.txt). Earlier receipts remain unchanged.
The qualification binds the wheel's original build checkpoint separately from
the corrected harness's base commit and exact content SHA-256. Native Windows
success is not inferred from this Linux rerun.

Reproduce the focused regression from the source checkout with dependencies
available:

```sh
PYTHONPATH="$PWD/src:$PWD/tests" python -B -m unittest -v test_knowledge_user_path_bootstrap
```

Reproduce the installed path with the installed interpreter outside checkout:

```sh
env -u PYTHONPATH -u PYTHONHOME /installed/bin/python -I -B \
  /source/scripts/check_knowledge_user_path.py \
  --records /source/tests/fixtures/stage_b_knowledge.json \
  --output /output/installed-c-user-path.json
```
