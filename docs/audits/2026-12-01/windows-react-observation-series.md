# Bounded Windows React observation series

The first current-candidate Windows React run 46615397868 refused source
continuity with `RELEVANT_EVENT`; the diagnostic follow-up 46619694472 passed.
That passing run does not explain the earlier refusal or resolve historical MCP
issue #53. Both original receipts remain retained in the adjacent audit evidence.

The added workflow runs twelve independent full instances of the existing
`smoke_react_workspace.py` on native Windows. Each gets a new workspace and npm
cache, while all instances use one exact installed wheel. It preserves the
original independent peer conflict, joint plan, cold frozen install, workspace
links, SSR, source guards and isolated application checks. The production guard
and its admission decision are unchanged.

All twelve assignments are written as `NOT_RUN` before execution. Each runs once;
failures stay failures while later independently assigned observations continue.
Any failure, unstarted assignment, missing native receipt or changed source makes
the series fail. No retry replaces a failed observation. The installed Core's
existing guaranteed Windows process-tree supervisor owns each full instance,
attaches before execution, bounds output and enforces a three-minute deadline.
The aggregate series is bounded to fifteen minutes plus setup.

The aggregate binds source/Core commits, the built wheel SHA-256, installed
manifest, scripts and fixture SHA-256, native image identity and every retained
JSON receipt. Each failure retains the bounded watcher events collected at the
unchanged guard boundary. Raw JSONL sinks, package caches and arbitrary logs are
not uploaded. No model or API-credit calls are made.

Twelve passes would be a bounded native observation, not proof that no race exists
and not a recovery of the missing historical #53 receipt. A failure supplies
actual action/path-digest facts for a separate, evidence-based runtime fix.

## Recovery audit: capture the event that caused revalidation

The post-merge series [46629299461](https://github.com/levencode-labs/deploom-mcp/actions/runs/46629299461)
completed all twelve assignments on MCP `50138fc7ef8ea949bf9e3bc8269691500e7b212d`
and Core `1113e47d93e3129ff7cd9018b6be22573775bed2`. The downloaded artifact
`15478237980` is 57,268 bytes with SHA-256
`5f714a6504a8fa6050b19732f14347b4a19ce7a4105d748e46c93a3be4ba1c63`,
matching GitHub's upload digest. The recovery audit checked the byte size and
SHA-256 of all 36 report, verification and diagnostic members against the
aggregate. All twelve results remain PASS; the earlier failed run remains FAIL.

Every assignment reports `watcher-event-strong-revalidation`. The original hook
captured only the later retention guard, which had zero relevant events in all
twelve cases. It did not retain the earlier event that caused the live guard to
revalidate. This is a demonstrated diagnostic gap, not evidence of its cause.

The fixture now wraps the live-continuity entrypoint as well as retention. Each
call has a separate context-local frame, so the nested retention filter cannot
overwrite the earlier live-guard input. Records distinguish `LIVE_CONTINUITY`
from `RETENTION`, retain at most 16 relevant events per call, and export only the
existing fixed public path identifiers, bounded classifications and path hashes.
The original function is called exactly once with the same arguments; its return
object or exception is preserved even if the diagnostic sink fails. Observation
occurs after the verdict and cannot establish earlier filesystem state.

Three new capture/export regressions fail on the preceding instrumentation.
After the change, all 13 diagnostic tests and all three existing series-receipt
controls pass locally. The added return-identity control also covers a failed
diagnostic sink. Native qualification of this changed instrumentation is still
required. The complete existing CI matrix and twelve-assignment Windows series
remain unchanged; a failed observation must be retained, never retried into PASS.

Production Core files, watcher buffer, source policy, package versions, lock and
toolchain inputs are unchanged. The new diagnostics do not close MCP #53 or the
retained `OPEN_DIAGNOSIS_REQUIRED` observation from run 46615397868. Event facts
from the next independently assigned series must be classified before proposing
any product repair.
