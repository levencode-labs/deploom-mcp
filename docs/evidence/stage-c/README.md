# C1/C2 local qualification

Source commit: `deeb1fcddbc5106ea5e0a96701f68a2702455800`, based on A MCP
`0c990137e3b713f944cd7a053f04d0e8470af337`. The source-validation JSON retains
critical file digests and commands. This is implemented and locally tested
Stage C source; it is not a package publication or release-A wheel acceptance.
The initial source receipt predates installed qualification. The combined C
candidate subsequently passed the installed stdio path; see
[the installed candidate receipt](INSTALLED_C_USER_PATH.md). Historical source
receipts are retained without rewriting their earlier scope.

67 tests passed on Linux/Python 3.13.5 with the existing POSIX dependency pins
and verified archive hashes. Original private-policy and stdio negatives are
retained. The new B control set makes 45 manager/transition queries across
current v2, current v3 and grouped lookup. The publisher's separate true legacy
consumer / full 1,530-row gate remains required and is not replaced by this test.

Skill contract, release-manifest consistency, public sanitization and exact B
reference-catalog regeneration all passed. C4 independently reviewed grouping,
WAL safety and mixed public/private schema provenance; the two concrete reader
findings were fixed with explicit regressions. C3 independently confirmed those
same fixes were needed. No test matrix was reduced after a failure.

## Fixed-input hot-path comparison

Both runs use the same Stage B fixture input SHA-256
`d35e709779ad7600621ffd17126c7b46e00beed0a26c3c2f25dd498e12227645`,
five exact queries and an ephemeral test-signed snapshot. Eleven local samples
include signature/hash validation on every lookup. There were no network
requests or model sessions.

| Consumer | Canonical response bytes | Median ms | Returned recommendations |
| --- | ---: | ---: | ---: |
| A source baseline | 23,600 | 2.428677 | 5 / 5 |
| C1/C2 source | 31,707 | 2.725337 | 5 / 5 |

The added provenance, applicability and paging fields increase this response
by 8,107 bytes (about 34%) and this local median by about 0.30 ms. Both remain
within the unchanged 65,536-byte limit and retain all five different repairs.
This small local sample supports a bounded overhead statement, not a general
speed or model-quality claim. The separate large-record test proves honest
byte truncation and complete continuation; real-corpus grouping does not
pretend that different exact transitions are duplicates.

Reproduce the baseline by importing `src` from exact baseline commit above;
run `benchmarks/measure_knowledge_quality.py` from the candidate with
`--records tests/fixtures/stage_b_knowledge.json --source-revision <exact-sha>
--output <report.json>`. Set `PYTHONPATH` only for this explicitly labeled source
benchmark. The installed candidate script rejects checkout/editable imports
and must be run without `PYTHONPATH` from outside the checkout.
