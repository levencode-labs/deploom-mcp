# Cache audit: second pass, 1 December 2026

## Scope and source identity

This checkpoint covers signed knowledge reads, OSV download recovery, and
the subsequent accepted Core integration in DepLoom MCP. It does not qualify
a new public release or supersede native CI.

- Baseline: `4acc2facddf9748f7e8e97861373f22f83ebd8f7`.
- Knowledge fix: `0c0d698` (`fix: preserve signed knowledge freshness across interrupted reads`).
- OSV transport fix and tested source: `41aeaae62fe83a3777262f47359329bd6959f233`.
- Initial tested MCP version: `0.2.35`; bundled Core: `be67725766106529a2d9fdd76cd0abad617326f9`, version `0.1.23`.

The latest public MCP release observed during this audit was
[v0.2.34](https://github.com/levencode-labs/deploom-mcp/releases/tag/v0.2.34),
source `0c990137e3b713f944cd7a053f04d0e8470af337`. Source fixes and delivery to
installed release users are separate acceptance states. The later Core
repin and its separate manifest and packaging checks are recorded below.

## Findings and changes

### P2: interrupted reads could bypass signed knowledge freshness

Reproduction used the existing signed v2/v3 fixtures: retain a timeless v2,
accept v3 revision 71 with a signed seven-day window, then advance to expiry.
Without a writer marker, lookup correctly returned
`KNOWLEDGE_FRESHNESS_EXPIRED`. Adding a v3 `-journal` or `-wal` marker made the
reader reject v3 and fall back to the older timeless v2 instead:

| Route | Baseline result with writer state |
| --- | --- |
| Batch | `ready`, schema 2, `NOT_TIME_BOUNDED` |
| Unpinned detail | `found`, schema 2, `NOT_TIME_BOUNDED` |
| Detail pinned to the earlier v2 | `found`, `NOT_TIME_BOUNDED` |
| Cache diagnostics | Preferred knowledge schema 2 |

Writer/recovery state and file-identity changes now produce
`KNOWLEDGE_SNAPSHOT_BUSY` with unknown freshness. This result prevents a
timeless v2, v1, or bundled fallback. Shared `stable_read` checks continuity
in `finally`, including missing-index returns and SQLite errors. Sidecars are
checked at the resolved database path, covering file symlinks. Direct v2/v3
lookups use immutable read-only SQLite access and do not create sidecars.

Regressions in `tests/test_knowledge_freshness.py` cover both sidecars, fresh
and expired windows, explicit old pins, file replacement, a writer appearing
inside a failed read, diagnostics, and a symlink target with a WAL marker.
The initial two regression tests produced five baseline failures. All four
final continuity tests pass, including the additional review cases.

### P2: expired GitHub asset redirects had no bounded recovery

The original Windows failure is retained in
[npm run 46515815844, job 142191539153](https://github.com/levencode-labs/deploom-npm/actions/runs/46515815844/job/142191539153).
At `2026-11-30T21:31:04Z`, downloading the OSV `manifest.json` followed a 302
and failed with `HTTP Error 618: jwt:expired`. Current MCP used the same
single-attempt transport. Non-304 HTTP error responses also lacked explicit
closure.

`public_cache.get` now closes HTTP error responses and permits one retry
only for an approved OSV release resource whose redirected asset returns
618 `jwt:expired` from `https://release-assets.githubusercontent.com`.
It requests the original publisher URL again, with `no-cache` and a numeric
timestamp nonce containing no project data. It does not reuse the expired
signed URL. Both opens share the original 45-second budget. Other failures
remain terminal; redirect allowlists, response-size checks, SHA-256 checks,
and conditional 304 behavior are unchanged.

Seven transport tests in `tests/test_public_cache.py` cover successful
recovery, second-expiry refusal, deadline exhaustion, response closure,
oversized bodies, unchanged 304 semantics, and redirect trust boundaries.
The original implementation failed the new recovery/closure cases.

A current live manifest fetch succeeded: edition
`osv-1796038397-d847d5e30c66e469`, 424 bytes, SHA-256
`ce7869b82fb38fc486432504200c1ba728104aecf0e7a78e1d4ce2ace6700018`, matching
the Pages pointer. Live 618 did not recur; its production recurrence rate
has not been measured. Recovery evidence is the original failed run plus
the controlled transport regressions.

## Verification and limitations

Local comparison used Python `3.13.5`, Node `24.22.3`, the pinned TypeScript
parser, and the hash-locked dependencies from npm source
`99325c468bc8c526ee79cb97d42031c1ea19cafc` `bin/posix-requirements.txt`.
Only its released-MCP wheel entry was replaced by the corresponding source
checkout. The remaining requirements were installed with `--require-hashes`.

| Full `unittest discover -s tests -p 'test_*.py'` | Tests | Failures | Errors | Skipped |
| --- | ---: | ---: | ---: | ---: |
| Baseline | 1392 | 76 | 95 | 108 |
| Corrected source | 1403 | 76 | 95 | 108 |

All 171 failure/error headers match between runs: no added or removed failing
case. The 11 new tests passed. This is **not a full-suite PASS**.

The local host lacks `/proc/self/task/<ownpid>/children` (`ENOENT`), although
memfd, pidfd, and subreaper setup are available. The supervisor correctly
refuses execution with `PROCESS_TREE_OWNERSHIP_UNAVAILABLE`; 109 failure
headers contain that code directly, and several others depend on refused
parser/planner starts. Two HTTP tests also encountered the host SOCKS proxy
without the optional `socksio` dependency. A separate loopback-only run with
proxy variables removed passed three of four HTTP tests; the remaining
case encountered the same ownership refusal. No production guarantee,
test matrix, or CI gate was weakened.

Successful checks:

- 88 focused tests covering freshness, knowledge readers, diagnostics, and OSV transport.
- Public sanitization, Skill contract, and release-manifest checks.
- Clean stdio initialize and tool enumeration.
- Wheel build and `git diff --check`.

The local wheel for tested source `41aeaae` has SHA-256
`c8a48ecd8d94f987fef7038000313cf0fe2fd3d0f45c0c5ad0783ed74dd906e8`.
This build is not an installed native-profile qualification or a published
release. Full repository CI remains the merge gate.

## Accepted Core integration

After [Core PR 48](https://github.com/levencode-labs/deploom-core/pull/48)
passed all nine upstream CI jobs and merged, `upstream/deploom` was repinned
to accepted main commit `00726b66c3bab12c8e3836abf450b5a7c4e61e36`.
The fetched checkout has tree `cb077286e5172b8690228e2763c6a74a835e6d6b`,
matching the reviewed upstream tree. This integrates the public-evidence
privacy policy, credential-origin handling, and required/explicit target
validation fixes from that PR.

`scripts/update_release_manifest.py` regenerated the manifest from the
staged gitlink. Only the Core revision, aggregate content hash, and hashes
of `dependency_live_roadmap_generator.py`, `migration_research.py`,
`peer_solver_transition.py`, and `registry_privacy.py` changed. The other
157 Core resources and all non-Core manifest fields are unchanged. Core
remains version `0.1.23`; MCP remains `0.2.35`.

Core inventory SHA-256:
`f3e3dc34fbfd15f5b1e5bdc8c13d2b9ba9a4b43db71f4a5c7cc1266a6668c540`.

The following focused checks ran with the same hash-locked Python 3.13
environment, after the repin:

```sh
PYTHONPATH=tests:src .venv313/bin/python -m unittest \
  test_repinned_core_diagnostics test_goal_core_integrity \
  test_private_audit_routing test_process_error_contract \
  test_shared_records_private_policy test_knowledge_freshness \
  test_knowledge_quality test_shared_records_v2 test_shared_records_v3 \
  test_shared_knowledge_batch test_cache_status test_public_cache -v

PYTHONPATH=upstream/deploom/tests:upstream/deploom .venv313/bin/python \
  -m unittest test_public_evidence_policy test_required_transition -v
```

- MCP integration and cache tests: 135 tests, `OK (skipped=1)`. The existing
  NTFS junction test skips on Linux; the native matrix is unchanged.
- Core regressions through the pinned submodule: 16 tests, `OK`.
- Public sanitization, Skill contract, generated-manifest check, clean
  stdio initialize/tool enumeration, and `git diff --check`: PASS.
- A new wheel was built. Its bundled manifest equals the checked-in
  manifest, and all 161 bundled Core resources match their manifest hashes.

The wheel built after this repin has SHA-256
`6a25493683a073653a857a662624bf07b23efdc482a8cbc3ada64706a2da3cdd`.
The earlier full-suite comparison above predates this Core repin; it is not
a full-suite result for the combined change. These focused and packaging
checks do not replace MCP native CI or installed release qualification.

## Independent review and unresolved evidence

An independent audit agent reviewed the diff and reproduced two additional
continuity gaps in the first fix: early failed reads and symlink-target
sidecars. Both received product fixes and regressions. The reviewer replayed
the failed-read scenario after correction and reported no remaining blocker
in the final diff. This is a separate agent review, not an external human
approval or a substitute for CI.

[MCP issue 53](https://github.com/levencode-labs/deploom-mcp/issues/53) remains
unresolved: the original failed Windows receipt is unavailable. A later
successful run does not establish its cause or prove a repair. This cache
change makes no claim to close that issue.
