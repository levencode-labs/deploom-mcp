# P3-A frozen comparison before implementation

Baseline source: `e2303bb412aa232fb07c3a0176c7d8d9f2f865c9`, tree
`86a77a6c4bce3f21e5d4747320783e36120e0fdc` (local equivalent
`f0e26cfff47f09855985f9e9170c3bac81488740`). The raw baseline is
`performance-before.json`; the script identity is included in that report.

The immutable public corpus is `levencode-labs/deploom-npm` commit
`72f51c1c1fa3b28dc4881fa2f6044c632f58b4de`, `knowledge/v2/records.json`.
It is reshaped into verified local shards using a fixed synthetic test signer,
with a separately signed publication lifetime. This is a cache experiment,
not evidence that the benchmark signer is trusted in production.

Three ordinary `lookup_batch` actions are fixed: one exact transition with an
explicit small npm project path, eight transitions with an actual two-package
workspace manifest/lock, and a 32-transition batch. The project input files are
synthetic reproducible performance fixtures, not receiving-project migration
evidence. The full public corpus contains 1,541 records. Project capabilities
and locks are inspected by the ordinary tool. These records have no typed AST
predicates, so the profile makes no AST or end-to-end migration speed claim.

Five repetitions are retained for each profile and each separate mode:
fresh interpreter/first action, same interpreter with the verification cache
cleared, and warm repeated action. OS page-cache state is uncontrolled; no
measurement is described as cold-disk I/O. Timings are the user action itself;
the separately reported process lifetime includes the separate memory probe
and must not be interpreted as a startup timing. Memory is measured separately.
No p95/p99 estimate is made.

The bottleneck is repeated decoding and record validation of unchanged shards.
The eight-query workspace repeatedly validates 127 records in eight shards.
Its frozen warm median is **19.045918 ms**; full observed range is
**4.182484 ms**. Before changing production code, the acceptance threshold is
**at least 25% and at least 5 ms reduction** in that same user action. Both
conditions must hold. Five milliseconds exceeds the observed baseline range.
Other profile/mode medians must not regress by more than the larger of their
baseline full range and 15%. Functional response hashes must match exactly.

Candidate 1 will memoize decoded/validated immutable index and shard objects
under a process-local bounded byte budget. Keys bind exact raw bytes, signature
and public key where relevant, signature domain, schema, descriptor, bucket,
scope mode and active parsing/record limits. Every lookup still opens the
selected local DB, reads the current bytes, checks writer/race protection and
current publication freshness. No mtime/size shortcut is allowed. Callers must
receive independent copies, so mutation cannot poison a later result. Failed
verification must never be cached.

Acceptance includes corruption, same-size byte changes, expiry, stricter byte
budgets, signing key/domain/schema changes, scope changes, different registry
policy/private context, returned-object mutation and actual project input
changes. If this candidate fails its preset target, it is rejected; at most
one other justified candidate will be attempted.
