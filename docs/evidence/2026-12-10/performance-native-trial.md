# One final native comparison of the unchanged second candidate

The original target, three profiles, three modes, five repetitions and regression
allowances in `performance-plan.md` remain fixed. Both local trials are retained.
Candidate 1 is rejected: generic deep-copy cost regressed cold workspace and
batch actions. Candidate 2 replaces generic copying with a copy of the validated
JSON containers; it has the same exact-byte trust boundary and bounded budget.
Its local target improved by 55% / 10.48 ms, but its cold batch median exceeded
the preset allowance. `candidate-2-local-decision.json` therefore says REJECTED;
the warm result alone is not acceptance.

The local candidate-2 cold batch repetitions were 53.26, 59.87, 50.01, 81.77 and
64.49 ms. The shared execution host also refuses native process-tree ownership
(`PROCESS_TREE_OWNERSHIP_UNAVAILABLE`), preventing the ordinary native parser
acceptance paths from running there. One normal GitHub Linux job will compare
the same candidate 2 against its functional baseline, resolving that concrete
environment limitation. It is not a third candidate or a new metric. No sample
is dropped. A failed native gate rejects the production optimization; there is
no further tuning or measurement attempt in this task.

The native no-memo baseline is commit
`9c596412fe35712f3bab2f358396cb53b854da66`. It adds P2 correctness fixes after the
original profile was frozen: compact legacy responses keep their prior budget,
typed unknown reasons are deduplicated, the new API_CALL observation is included
in exact parser assertions, and unresolved aliases have separate unknown and
positive recipe controls. The original source and raw profile remain retained.
These functional changes occur on both sides of the final comparison, so the
performance candidate cannot obtain a benefit by changing response semantics.

Both sides execute the byte-identical frozen benchmark script against the same
prepared public corpus, actual small/workspace project input files and shared
toolchain in one job. Each action rereads the database and recipient inputs.
Response SHA-256 parity is mandatory. The target must still improve by at least
25% and 5 ms, and its measured gain must exceed the native baseline's full
observed range. All other medians retain the original regression allowance.
All raw results and the exact fixture are uploaded even when the gate fails.

Memory figures are separately measured Python allocation peaks for one action;
they do not represent whole-process RSS or retained-cache size. The memo has
both a 128-entry limit and a 4 MiB raw-input budget. No AST improvement, cold disk
measurement, p95/p99 estimate or complete migration speedup is asserted.
