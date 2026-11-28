# Stage C installed-user-path CI evidence

Each directory below is bound to one source HEAD and the actual GitHub Actions PR merge that was tested. Their Git trees were compared through the GitHub Git-data API and the merge checkout was confirmed in an original job log. Reports from different HEADs are never combined into a result for the four matrix legs (two operating systems × two Python versions).

| Source HEAD | CI run | Installed user-path receipts | Outcome |
| --- | --- | --- | --- |
| `d34c0ffa3735bf37688b0ecbe1ddde1a160b4b97` | [46173671029](https://github.com/levencode-labs/deploom-mcp/actions/runs/46173671029) | Ubuntu Python 3.12 and 3.13 only | Both Windows legs passed 1,260 unit tests, then failed because the isolated dependency bridge omitted pywin32's activated subdirectories. |
| `4478f9c9fc065cb73fa506c3532e758f95f4907a` | [46175051018](https://github.com/levencode-labs/deploom-mcp/actions/runs/46175051018) | Ubuntu Python 3.12 and 3.13 only | Both Windows legs passed 1,262 unit tests and loaded the SDK, then the fixture guard blocked Python's event-loop self-pipe setup. |
| `b6a79998a372ba4dc9715e340861789f1eae53cd` | [46176537082](https://github.com/levencode-labs/deploom-mcp/actions/runs/46176537082) | **All four matrix legs** | **PASS:** 1,263 tests per leg, all 13 required jobs, actual installed MCP stdio/user path and native Windows Proactor loop. See [final qualification](b6a79998-final/README.md). |

The partial directories preserve exact successful JSON receipts, per-file hashes, verified transport ZIP digests, artifact IDs, complete workflow/check summaries, and timestamped excerpts from the original failed jobs. These failures were investigated before any repair; no platform or required test was removed.

Artifact ZIP bytes were checked against GitHub's recorded SHA-256 and size before extracting the single expected JSON report. JSON receipts are retained without reformatting. Signed download URLs and ZIP binaries are excluded from this collection; only stable GitHub run/job/artifact identities and verified archive digests remain.

These are checks of an installed, CI-built Stage C candidate using an ephemeral TEST signing key. The reports keep `productionReleaseAcceptance: false` and `productionSignatureAcceptance: false`. They do not prove release-A publication, production-signature acceptance, OSV freshness, or an ordinary installation from a package registry.

[Cross-repository qualification, exact CI heads and release-A blocker](QUALIFICATION.md) are recorded separately from the immutable per-run receipts.
