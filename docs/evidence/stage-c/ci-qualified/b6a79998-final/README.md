# Stage C installed-user-path CI qualification

**PASS: all four required workflows, all 13 jobs, and all four installed-user-path receipts.** The matrix remains Ubuntu/Windows × Python 3.12/3.13. Each unit-test leg ran 1,263 tests; the existing platform-specific skip counts are 105 on Ubuntu and 17 on Windows.

## Exact source and tested checkout

| Identity | Value |
| --- | --- |
| PR | [deploom-mcp #51](https://github.com/levencode-labs/deploom-mcp/pull/51) |
| Source HEAD | `b6a79998a372ba4dc9715e340861789f1eae53cd` |
| Actual tested PR merge | `85fd181e64841ddbfd7d303f957c0d23608abf3c` |
| Source HEAD tree | `71ac38f1eb44f23674b27c0ba5df3a4680c13fda` |
| Tested merge tree | `71ac38f1eb44f23674b27c0ba5df3a4680c13fda` |
| Accepted A base | `0c990137e3b713f944cd7a053f04d0e8470af337` |

The Git-data API confirms identical source and tested trees and the merge's two parents. Original checkout lines are retained in the per-leg CI excerpts. [manifest.json](manifest.json) records stable GitHub API URLs, all workflow/job identities and conclusions, artifact metadata, exact file hashes, and the scope of the checks.

## Required workflows

| Workflow | Original run | Result |
| --- | --- | --- |
| ci | [46176537082](https://github.com/levencode-labs/deploom-mcp/actions/runs/46176537082) | SUCCESS — 8 jobs |
| audit-native | [46176537035](https://github.com/levencode-labs/deploom-mcp/actions/runs/46176537035) | SUCCESS — 2 jobs |
| d1-pilot-no-agent-preflight | [46176537037](https://github.com/levencode-labs/deploom-mcp/actions/runs/46176537037) | SUCCESS — 2 jobs |
| proxy-osv-live | [46176537077](https://github.com/levencode-labs/deploom-mcp/actions/runs/46176537077) | SUCCESS — 1 job |

## Exact installed-user-path reports

Each JSON file is the unchanged `stage-c-installed-user-path.json` entry from its GitHub artifact. The original ZIP size and SHA-256 were checked before extraction. The JSON hash, ZIP digest, artifact ID, run/job URLs and source identity are retained in the corresponding `.meta.json` and the manifest.

| Matrix leg | Exact JSON | Artifact ID | JSON SHA-256 |
| --- | --- | --- | --- |
| Ubuntu / Python 3.12 | [ubuntu-py3.12.json](ubuntu-py3.12.json) | [15275771941](https://github.com/levencode-labs/deploom-mcp/actions/runs/46176537082/artifacts/15275771941) | `402eb0068c13f506ae0dfd24712a1ad8952c0e606c2bd316b5b93d92993d3559` |
| Ubuntu / Python 3.13 | [ubuntu-py3.13.json](ubuntu-py3.13.json) | [15275314972](https://github.com/levencode-labs/deploom-mcp/actions/runs/46176537082/artifacts/15275314972) | `9fcc34044aa28e2065de01ec470e92aba53c94f45be654ef8bce7d66feced9be` |
| Windows / Python 3.12 | [windows-py3.12.json](windows-py3.12.json) | [15276151701](https://github.com/levencode-labs/deploom-mcp/actions/runs/46176537082/artifacts/15276151701) | `a2883ca1b0084377a8a1245c5e81920671fd4ea6f5fbfc9974d2c226c332a8b2` |
| Windows / Python 3.13 | [windows-py3.13.json](windows-py3.13.json) | [15275662687](https://github.com/levencode-labs/deploom-mcp/actions/runs/46176537082/artifacts/15275662687) | `b8199714f4d9fa8d54127845cdcdee3dfdcefa4b96bafaa934f16a1e9f107493` |

All four reports cover a real installed MCP stdio session: five retained B transitions, distinct nodeRef/relative-route recommendations, exact-transition match separated from fixture evidence and unknown project applicability, evidence in the same verified revision, read-only installed diagnostics, and the remaining project check. A separate startup uses the installed module's unmodified production trust anchor with an empty cache. The product/cache file snapshot remains unchanged.

## Native event loop and network-guard scope

The Windows receipts identify the actual `ProactorEventLoop`; Ubuntu identifies `_UnixSelectorEventLoop`. Each records that the standard library prepared its loop and self-pipe before product imports, that AnyIO consumed that loop once, and that the normal factory was restored. DNS, `create_connection` and `socket.connect` guards were active before DepLoom imports and remained active through the tested product path. The address-exception list is empty; no general localhost allowance was introduced.

This is an entry-point guard for the product path. It is not a claim of zero network-related system calls from the first instruction: native standard-library self-pipe setup happens before the guard. The actual loop-consumption receipt makes that boundary explicit.

## Fixture byte provenance

The raw retained fixture has LF bytes on Ubuntu and CRLF checkout bytes on Windows. Their exact input digests remain separate in the reports and manifest; the LF-to-CRLF transformation was independently reproduced. The parsed five records, canonical record-list hash `e527effe973130ed1f6e49b1578bc5ed81897598935a513d5a5053c144b38d63`, and verified test index hash `2392cf62e7f8a9caba6bf07f8f458b9766b898e6d22090a8b33b06b817d807e9` are identical in all four legs. The ephemeral fixture revision is `100`.

## Qualification boundaries

These receipts check an installed, CI-built Stage C candidate with an ephemeral TEST signing key. Every report preserves `productionReleaseAcceptance: false` and `productionSignatureAcceptance: false`. The collection does not establish release-A publication, an ordinary registry installation, production snapshot contents, or live OSV freshness. Full 1,530-record/45-query parity is retained in separate qualification evidence; this user-path matrix contains the five B control records.

Earlier failures remain separately retained under [d34c0ffa-partial](../d34c0ffa-partial/README.md) and [4478f9c9-partial](../4478f9c9-partial/README.md). Their reports are not included in this successful matrix. ZIP binaries and signed download URLs are excluded from the evidence collection.

To recheck retained file bytes from this directory:

```sh
sha256sum -c SHA256SUMS
```
