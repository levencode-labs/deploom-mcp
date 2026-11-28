# Stage A and Stage C qualification boundary

This evidence-only commit is based on MCP source HEAD
`b6a79998a372ba4dc9715e340861789f1eae53cd`. It adds retained CI reports and this
cross-repository index. It does not alter production code, locks, package
versions, tests, workflows, or the qualified source PR heads.

## Final source and CI identities

| Scope | Source HEAD | Tested PR merge | Tested tree |
| --- | --- | --- | --- |
| A publisher, [npm PR151](https://github.com/levencode-labs/deploom-npm/pull/151) | `c590aff7c46722f20252e3135ad38374811c27d0` | `c5a4b7472ab84ef60df6d0c48f6f927ce3b9aea2` | `6cdc1e3ec4ce7dfb8a022c26bfeebf6b2e367ae1` |
| C CLI and coverage, [npm PR155](https://github.com/levencode-labs/deploom-npm/pull/155) | `45229f8e0ca5fd528fcc3cbbfdc9abdaacdd2f52` | `375a0371b8659a036958510f9c05b7273338953f` | `fca485b913c179c1accce6d4665c1f646f6052e8` |
| C MCP and evidence, [MCP PR51](https://github.com/levencode-labs/deploom-mcp/pull/51) | `b6a79998a372ba4dc9715e340861789f1eae53cd` | `85fd181e64841ddbfd7d303f957c0d23608abf3c` | `71ac38f1eb44f23674b27c0ba5df3a4680c13fda` |

Each tested merge tree equals its source HEAD tree. All listed workflows
finished successfully on those exact source revisions:

| Scope | Workflows |
| --- | --- |
| A publisher, five workflows / ten jobs | [Public data PR](https://github.com/levencode-labs/deploom-npm/actions/runs/46171419672), [public data push](https://github.com/levencode-labs/deploom-npm/actions/runs/46171414865), [source scan](https://github.com/levencode-labs/deploom-npm/actions/runs/46171419629), [Linux/macOS archives](https://github.com/levencode-labs/deploom-npm/actions/runs/46171419626), [Windows archive](https://github.com/levencode-labs/deploom-npm/actions/runs/46171419622) |
| C npm, five workflows / ten jobs | [Public data PR](https://github.com/levencode-labs/deploom-npm/actions/runs/46172717599), [public data push](https://github.com/levencode-labs/deploom-npm/actions/runs/46172712537), [source scan](https://github.com/levencode-labs/deploom-npm/actions/runs/46172717626), [Linux/macOS archives](https://github.com/levencode-labs/deploom-npm/actions/runs/46172717579), [Windows archive](https://github.com/levencode-labs/deploom-npm/actions/runs/46172717580) |
| C MCP, four workflows / thirteen jobs | [CI](https://github.com/levencode-labs/deploom-mcp/actions/runs/46176537082), [native audit](https://github.com/levencode-labs/deploom-mcp/actions/runs/46176537035), [no-agent preflight and full Windows runtime](https://github.com/levencode-labs/deploom-mcp/actions/runs/46176537037), [real OSV proxy](https://github.com/levencode-labs/deploom-mcp/actions/runs/46176537077) |

The MCP final matrix ran 1,263 tests per Python/OS leg, with the existing
platform-specific skips (Ubuntu 105, Windows 17). All four installed MCP
user-path receipts are retained in [the final manifest](b6a79998-final/manifest.json).
Their artifact ZIP digests and exact extracted JSON hashes were verified.
Earlier d34/4478 failures have separate manifests and are not mixed into this
final result. No platform, signature check, source scanner, or release gate was
removed to obtain a passing result.

## Installed Stage C scope

The real installed MCP journey covers initialize/list, migration query, five
distinct B recommendations, snapshot-pinned evidence, installed-state diagnosis
and the next required project check. The default production-anchor entry point
was also started with an empty cache. Fixture data uses an ephemeral TEST signer;
the production trust anchor is unchanged. Both production-release and
production-signature acceptance flags remain false.

The fixture creates the genuine stdlib loop before product imports and before
activating its network guard, then the real Runner consumes that loop once.
The loop factory is restored. Product DNS and connect calls remain forbidden
without hostname, IP or localhost exemptions. This is not a syscall trace of
the entire interpreter; Windows needs native loop self-pipe setup.

The final local candidate wheel has SHA-256
`ba7bbc9d49e3ebb42994915ec9ae328ba7000c0b9a258704121c2f1dda96b2bd`.
It is an unreleased C candidate, not the required published release-A artifact.
The [corrected-harness qualification](../2026-11-28-loop-bootstrap/README.md)
preserves its exact installed identity and full results. All 293 installed
package members, 158 bundled Core files and 13 Skill files were checked.

- [Final full-corpus integration](../final-integration.json) and
  [raw parity](../final-full-corpus-parity.jsonl): all 1,530 rows and 45 B queries
  across actual published installed legacy MCP 0.2.33 and installed C v2/v3,
  including signature-domain, equal-revision and missing-scope negatives.
- [Final CLI validation](../final-cli/README.md): unchanged CLI from npm HEAD
  `45229f8e0ca5fd528fcc3cbbfdc9abdaacdd2f52`, Node 24.18.0, actual JSON/human
  output against the final installed C wheel. The runtime and 2,835 entries
  were unchanged. Kernel ptrace denial leaves syscall network observation
  `NOT_OBSERVED` with a null count; the retained result is
  `PASS_WITH_OBSERVATION_LIMIT`.
- [Coverage JSON](https://github.com/levencode-labs/deploom-npm/blob/45229f8e0ca5fd528fcc3cbbfdc9abdaacdd2f52/docs/coverage-map.json),
  [English map](https://github.com/levencode-labs/deploom-npm/blob/45229f8e0ca5fd528fcc3cbbfdc9abdaacdd2f52/docs/COVERAGE.md),
  [Russian map](https://github.com/levencode-labs/deploom-npm/blob/45229f8e0ca5fd528fcc3cbbfdc9abdaacdd2f52/docs/COVERAGE.ru.md):
  1,530 prepared records, 1,530 conservative distinct recommendations,
  695 packages, 1,519 exact transitions, 104 retained sources and 1,038 input
  entries. Prepared, published and locally installed observations remain
  separate; v2/v3 are not counted as independent corpora.

Historical receipts retain their original wheel hashes, source checkpoints and
then-pending CI status. This new index supplies final CI outcomes without
rewriting old evidence.

## Release A remains externally blocked

The accepted A source is still Core
`8c65fc7311062169d1b1e058c5463a39efaed3d9` (0.1.22) and MCP
`0c990137e3b713f944cd7a053f04d0e8470af337` (0.2.34). Neither required release tag
existed during the final read-only release check. The authenticated GitHub
connector supports file/commit/PR writes but has no annotated-tag creation or
workflow-dispatch operation. The Git push authorization probe returned:

```text
fatal: could not read Username for 'https://github.com': No such device or address
```

The missing action is authenticated creation/push of the correct annotated Core
tag, followed by its standard release and then the correct MCP tag and release.
The owner already authorized this sequence. No further permission request is
the remedy; the authenticated release capability is unavailable here.

See the [release-A checkpoint and reproducible resume commands](https://github.com/levencode-labs/deploom-npm/blob/c590aff7c46722f20252e3135ad38374811c27d0/ci/release-a/README.md).
The prepared strict installed-A gate rejects the retained 0.2.33 lock with
`STAGE_A_RELEASE_LOCK_NOT_READY`. Its original pinned R01/R02 scenarios require
the actual published 0.2.34 wheel and cannot be satisfied with this C wheel,
editable/source imports, or the old published runtime.

Consequently new locks/version metadata, production signed-data deployment,
published-data refresh/freshness acceptance, npm publication and a clean
ordinary registry install of A are not qualified. Existing archive CI success
uses the retained old runtime/development pins and does not change that status.
The last observed published npm version was 0.2.30, published MCP was 0.2.33,
and npm 0.2.31 was unoccupied; availability must be checked again at release.

PR151 remains draft/open pending the actual A artifact and release gates.
The two C PRs are open, ready for review and unmerged. npm C is stacked on
publisher PR151; it must remain separate from the A release. After A is
accepted, retarget/rebase it onto the accepted publisher main and rerun the
unchanged required matrix. No C package release is part of this task.
