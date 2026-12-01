# Retained Windows React refusal before Codex trials

## Native observation

The initial head of [MCP PR #82](https://github.com/levencode-labs/deploom-mcp/pull/82),
`08e418df58306b95c14ed58bd3691995f1c7e492`, pins Core
`1113e47d93e3129ff7cd9018b6be22573775bed2`. Its
[Windows React job](https://github.com/levencode-labs/deploom-mcp/actions/runs/46615397868/job/142531062007)
failed with `CURRENT_WORKSPACE_INPUT_CHANGED`. The original failure is retained;
this document does not turn it into a pass.

The [downloaded native artifact](https://github.com/levencode-labs/deploom-mcp/actions/runs/46615397868/artifacts/15470116547)
has SHA-256 `f5d30051b76398efc8455b3fed1fd4deb625f54d64672c0e680a82d38a1c8de3`,
matching GitHub's upload digest. The exact two JSON documents and their byte
hashes are retained in [the evidence record](windows-react-46615397868.json).

The receipt shows one completed `strict-frozen-install`: return code 0,
`guaranteed-tree`, zero remaining descendants, no timeout and no cancellation.
Source continuity then reports `watcher-event-strong-revalidation`, followed by
`watcher-retention-refused` / `RELEVANT_EVENT` and
`workspace.input-rejected` / `SOURCE_CONTINUITY`. No project check or successful
workspace acceptance is established by that failed receipt.

The source watchers report the existing 65,536-byte buffer. The retained failure
reason is **not overflow**. The pre-change diagnostic does not identify which
relative path notification was considered relevant. It therefore cannot decide
whether the event represented a real source change, a directory notification, a
short-name alias or another condition. Those alternatives remain hypotheses.

This is a new, recoverable observation. The original failed Windows React
receipt in [MCP #53](https://github.com/levencode-labs/deploom-mcp/issues/53) is
still absent; this new run does not establish that historical failure's cause.

## Diagnostic change

Only the public fixture's installed-wheel entrypoint adds instrumentation. The
production `_retain_live_source_watcher` and `_content_relevant_events` functions
are each called once with the same arguments; their result object or exception
is preserved. A context-local observer saves up to 16 entries from the exact
filtered event list used by the retention guard. It does not drain, clear,
restart or accept a watcher, change the buffer, alter exclusions or modify a
release-acceptance condition.

After the original verdict, it emits a bounded diagnostic with each event's
action code, relative-path hash, observed filesystem kind and, when resolvable
inside the watched root, canonical-relative-path hash. Fixed identifiers and a
digest catalog cover only paths already present in the public React fixture.
Other path names are never exported. Unsafe relative paths are hashed without
filesystem access. Private paths, raw command output and arbitrary exception
messages are not part of this retained diagnostic.

Filesystem kind and canonical path are observations made **after** the guard's
decision. They are diagnostic clues, not proof of what existed when the earlier
notification was delivered. A passing run of this diagnostic head alone cannot
establish a functional repair. If a failure recurs, its new event facts must be
classified before changing production behavior.

## Local verification and remaining gate

Nine focused tests pass. They check unchanged return values and exceptions,
unchanged CLI arguments and nonzero exit, exact guard-input capture despite a
later event, output bounds without event mutation, fixed public identifiers,
private-name omission, unsafe-path refusal and diagnostic-emitter failure.
`git diff --check` passes. These controls do not replace the required native
Windows and complete MCP CI runs on the diagnostic commit.

The user-facing result remains **diagnosis required** until a native observation
identifies the condition and any demonstrated product defect has its own failing
regression and qualified correction. No paid Codex or model API run is involved.
