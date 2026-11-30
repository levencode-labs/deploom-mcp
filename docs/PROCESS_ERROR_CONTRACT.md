# Process ownership diagnostics

An unavailable ownership backend and an unconfirmed cleanup return distinct
machine-readable errors through the planning, workspace, goal, audit and
optional reference boundaries. The owned-process runner continues to refuse
unsafe execution and to retain ownership during cancellation and cleanup.

| Error code | Phase | Meaning | Next action |
| --- | --- | --- | --- |
| `PROCESS_TREE_OWNERSHIP_UNAVAILABLE` | `PROCESS_ADMISSION` | The host cannot establish the required process ownership guarantee. | Use a host with the required ownership facilities enabled. |
| `PROCESS_TREE_STOP_UNCONFIRMED` | `PROCESS_CLEANUP` | Termination of the owned process tree could not be confirmed. | Confirm process cleanup before starting another operation. |

Both errors have `retryable: false`, `missingEvidence`, and `nextActions` with
stable action codes. Details contain no command arguments, environment values,
child output, paths or exception causes. A cleanup failure supplies no evidence
that the project remained unchanged. Neither error grants execution readiness,
verification, security clearance or acceptance.

Optional reference failures leave the existing planning proposal intact and
mark the affected evidence as `UNKNOWN`. An external task cancellation still
propagates after owned cleanup; it is not converted into a successful response.

Linux's isolated supervisor remains a standard-library-only script. Its fixed
receipt errors are translated by the owning parent without launching a target
when admission fails. The deterministic regression suite exercises refused
admission before `Popen`, real MCP dispatch/serialization, cleanup classification,
unknown evidence and preservation of cancellation. Native process cleanup and
Windows Job qualification remain separate platform tests.
