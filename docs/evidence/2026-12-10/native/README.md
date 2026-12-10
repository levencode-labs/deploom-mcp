# Native candidate 2: accepted

[Comparison job 149013785301](https://github.com/levencode-labs/deploom-mcp/actions/runs/48506546098/job/149013785301)
ran the frozen benchmark once on Ubuntu 24.04. Both sources use the same signed
fixture, Python environment and byte-identical benchmark. The 90 raw observations
are in `performance-before-native.json` and `performance-after-native.json`.
The five measurements per profile and mode are not a tail-latency estimate.

| Action (median ms) | Fresh process, before → after | Empty memo, before → after | Warm repeat, before → after |
| --- | ---: | ---: | ---: |
| Small npm project | 9.745 → 10.293 | 6.182 → 6.852 | 6.100 → 3.396 |
| Two-workspace npm project | 28.560 → 30.543 | 24.683 → 26.308 | 24.966 → 13.143 |
| Batch of 32 exact transitions | 61.506 → 66.957 | 59.713 → 63.373 | 59.012 → 25.891 |

The workspace warm action improved by **11.823457 ms / 47.3578%**. Its original
range on this runner was 0.609865 ms. The preset gate required both 25% and 5 ms;
all response digests matched. The small cold-memo row is slower by about 10.8%,
and every fresh-process and empty-memo median is slower. Each stays within the
preset allowance, so the tradeoff is acceptable for this repeated-action scope.
See `performance-decision-native.json` for all thresholds and measured ranges.

The warm workspace action still handled **225,016 verified input bytes** and
eight shards. JSON decodes fell from 9 to 0, record validations from 127 to 0,
and signature operations from 3 to 2. The two independent live publication-window
checks remain. Input bytes count the verifier boundary, not kernel disk I/O.
The Python action allocation probes are separate from latency and not whole
process RSS. The memo is bounded by 128 entries and 4 MiB of raw inputs.

Both local rejections are retained one directory above. The first used generic
deep copying, the second copied only validated JSON containers. This single
native comparison of that unchanged second candidate resolved the unstable
local cold-batch results. This is an improvement to repeated signed knowledge
lookups, with no claim about AST, model, installation or full migration speed.

Exact native sources: `9c596412fe35712f3bab2f358396cb53b854da66` and
`43bfcae322098044607b460acf573c904c0f40e0`. Source tree IDs, dependency pins,
Python/Node versions, raw fixture plan, requested transitions and actual project
manifests/locks are retained here. The [original full archive](https://github.com/levencode-labs/deploom-mcp/actions/runs/48506546098/artifacts/16385475859)
includes the SQLite fixture, synthetic public test key and full pip freeze;
its downloaded ZIP matched SHA-256
`b2d1d5442b6d1f83e778ab940bb8fab765e50ec0d35a5388d3a394aa4f24d214`.
`dependencies.txt` omits the editable source line already pinned above.
