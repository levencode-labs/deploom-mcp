# Execution policy

Apply changes only in `EXECUTE` mode and the authorized working copy. Reuse a
supplied isolated checkout; otherwise prefer isolation and prove source identity.
Never discard unrelated changes or publish/delete the work without authority.

## Decide before applying

Read source/policy identity, workspace coverage, conflicts, unknowns and recovery
actions, even when all dependency rows fit in compact output. Reconcile shared
assignments across root and children; a root proposal cannot overrule a known
child constraint. Incomplete workspace coverage is not a whole-project verdict.

For each affected package, distinguish:

| Kind | Treatment |
|---|---|
| Hard constraint | Preserve proven peer/engine constraints; resolve or re-plan a contradiction. User approval does not prove compatibility. |
| User requirement | Preserve exclusions, explicit targets, version lines, scope and behavior. Ask only for a necessary new decision. |
| Planner recommendation | In pinned mode keep the agreed target; in advisory mode justify an alternative inside authority. |
| Search/evidence limitation | Retain UNKNOWN, missing coverage and candidate caps. Expand the relevant search or make a separately attributed proposal. |

Write a decision record: package and declaration scope, original verdict,
planner target, selected target, `targetOrigin`, reason, evidence references,
authority reference and required verification. `needsReview=true` does not
automatically require another question when the user already authorized this
kind of change. Breaking-change notes are evidence for necessary adaptations,
not new permission rules by themselves.

## Pinned, advisory and manual fallback

- **Pinned:** apply agreed targets exactly. A stale/contradictory target requires
  re-planning or an explicit revised user decision; never obey it blindly or
  silently pick a different version. Record the superseded plan and new target.
- **Advisory:** choose a justified target inside approved lines/scope using
  current configured-registry evidence and relevant compatibility checks.
  Record deviations from the planner. Do not claim Core validated the choice.
- For a targetless/UNKNOWN/capped row, preserve the planner status. Check stable
  candidates, peers/engines, known security evidence and API/support notes.
  A same-line fallback may use existing authority; otherwise prepare a concrete
  proposal before asking. Broad peers do not prove runtime compatibility.
- Do not infer latest from `POLICY_SATISFIED`, or incompatibility from a candidate
  cap. Do not infer mandatory family synchronization from the peers of a new
  companion when deciding whether the old companion must change. Ordinary
  dependencies can have separate nested copies; a direct-version mismatch alone
  is not proof of a peer-resolution failure.
- Source/policy mismatch, unavailable MCP, exclusions and unresolved hard
  constraints are not bypassed by fallback. Independent decisions may continue
  only when their own graph and authorization are established.

## Security patches outside a parent's declared range

A vulnerable transitive dependency can be a candidate for a narrowly scoped
`overrides`/`resolutions` substitution when an upstream update is unavailable or
more disruptive. Treat it as a compatibility hypothesis, not a proven safe fix.
Do not infer permission from a Yellow/Green target alone: use existing delegated
authority for transitive range exceptions or obtain a concrete decision first.
Never use this procedure to bypass peer/engine constraints. User-frozen
requirements remain fixed unless the user explicitly revises them. Package-manager
override success does not establish compatibility or upstream support.

1. Identify the actual vulnerable instance, every affected consumer and its
   declared range, not just the root package name. Retain the original failing
   state. Select the smallest suitable non-vulnerable stable patch in the same
   major from the configured registry; check all relevant advisories and mark
   missing evidence UNKNOWN. A larger version or `fixAvailable` is not proof.
   Prefer an in-range repair when it satisfies the same task with less risk.
2. Compare integrity-bound published package contents, exports, engines and
   dependencies. Inspect the APIs actually used by consumers and their reachable
   implementation, loading/code generation and protocol boundaries. Static
   similarity or an apparently unchanged function cannot prove runtime
   equivalence: dynamic uses and changed transitives remain uncertainty.
3. Before applying, record the exact consumer/instance scope, old and selected
   versions, the declared constraint being superseded, authority, patch evidence,
   expected security behavior changes, tests and rollback identity. Keep this
   authorized exception separate from an assignment satisfying the original
   constraints; never claim an unchanged Core verdict. Prefer a consumer-scoped
   override; do not replace unaffected instances or silently widen the exception.
4. Test the actual consumers and loaded package paths/versions in isolation.
   Compare baseline and candidate behavior on representative normal, error and
   boundary inputs, including serialization/wire behavior when relevant. Add
   security regression cases where practical. A security fix may intentionally
   reject previously accepted malicious input; explain that difference rather
   than requiring byte-for-byte behavior for every input. Import/constructor
   smoke and static analysis alone do not establish the required behavior.
5. Use the project's package manager to author the lock and run a strict clean
   install plus physical-tree/peer/engine validation. Re-run checks affected by
   the changed dependency closure and the final security/policy audit on those
   exact inputs. Retain limitations and failures. If required evidence is
   missing or behavior regresses, do not accept the substitution: preserve the
   previous verified checkpoint and report the bounded next decision.

Report `proposed`, `tested`, and `accepted within tested scope` separately.
Even a successful local substitution is not an upstream compatibility guarantee
or proof of complete production acceptance. Keep the exception visible in the
migration report, with removal conditions such as a verified upstream repair.

## Apply and repair

1. Retain baseline identities and the selected decision set before editing.
2. Edit permitted declarations, including justified companions. Every changed
   declaration maps to a planner or authorized manual decision, not necessarily
   to a `PROPOSED` row. Count changed declarations and unique names separately.
3. Update the lockfile with the project's package manager. Confirm installed
   versions in each relevant workspace; do not treat a root copy as every copy.
4. Preserve excluded direct declarations and their resolved versions. If the
   user also froze transitive copies, audit that stronger condition separately;
   the planner's direct exclusions do not guarantee it automatically.
5. Diagnose install/compiler errors before choosing a remedy. Required source
   annotations, exports or API adapters in previously untouched files are in
   scope when the migration authorizes them. An unmodified file is not a reason
   to label an otherwise repairable migration impossible.
6. Keep at most three evidence-driven repair attempts per root cause by default.
   Retry only when evidence or inputs changed. Do not remove validation, disable
   checks, add blanket `any`, lower thresholds or invent a new scope rule for a
   passing result. If repair cannot be completed, report the actual failure and
   a concrete alternative within the user's fallback instructions.
7. After any changed target, manifest, lockfile or environment, invalidate older
   install evidence for the final state and re-run the required clean install.
   After source/config changes, refresh affected checks. Retain earlier failures.

### Yarn Classic audit loop

Use `audit_upgrade` only for a standalone Yarn Classic project targeting default
YELLOW (80% within 12 months, no Critical and at most one High package).
Provide an absolute `project_path`, the approved `registry` and only major lines
already authorized for changes in `approved_version_lines`. Omit protected packages.
Only set `allow_latest_in_approved_lines=true` when the existing intent explicitly
allows the latest compatible release within those lines. Otherwise review scope.
Use `source=live` only when authorized to transmit inventory and release metadata.
Use `source=snapshot` for explicitly host-pinned historical evidence. Preserve its
timestamp and label. Never switch endpoints or loosen host restrictions on failure.

- Read `postUpgradeAssessment.status`. On FAIL inspect `followup.directParents`,
  the exact paths and the freshness gap. Prefer an in-range lock refresh when possible.
  For `followup.sharedFindings`, use the group flow below. For individual roots,
  when `followup.action=REPLAN`, recheck the inputs and existing authority, then
  call `get_upgrade_plan` using `followup.nextCall.arguments` for those parents.
  Preserve exclusions, pins, peer and engine constraints. If the original goal
  requires an exact target or a hold, do not replace it with a broader objective.
- For a shared finding, call `plan_parent_group` with its exact package name as
  `finding`, the source project, registry, audit source, actual `node_version`
  and approved major lines for the parents and permitted companions. Never
  translate a hold or exact intent into permission for a whole major line.
  Only supply `approved_dev_removals` and exact `dev_additions` with explicit
  authority. Preserve the behavior of any replaced plugins and their licenses.
  Missing planning cache evidence requires a permitted `get_upgrade_plan` refresh
  for the same registry and declarations, including proposed additions in a copy.
  Never relax host policy. Report BLOCKED or UNKNOWN when unresolved.
- For a PROPOSED group, check all gates including STOP_BEFORE_INSTALL. Review
  the exact edits. When authorized, resolve them together in an isolated copy
  with the approved Yarn Classic CLI and scripts disabled. Use
  `verification.arguments` unchanged plus the copy's `candidate_project_path`
  with `verify_parent_group`. Preserve the source digest. Inspect `targetStatus`,
  `newViaParent`, `newOrEscalatedHighCritical`, `remainingFindings` and
  `candidate.status`. If PLAN_REMAINING_GAPS, start from that trial's evidence
  after reviewing the migration and checking its behavior. Stop on repeated
  locks or failed group attempts. Group clearance alone cannot establish YELLOW.
- Before crediting a single parent update for a transitive High/Critical finding, check
  the plan and all installation gates, including STOP_BEFORE_INSTALL. When
  authorized, prepare a separate copy of the original manifest, lock and matching
  configuration. Pin one permitted parent to the exact proposed stable version.
  Refresh only that copy with the approved Yarn Classic resolver and scripts
  disabled. Keep other declarations and resolutions fixed. Never hand-edit the lock.
- Call `verify_parent_upgrade` with the original `project_path`, isolated
  `candidate_project_path`, `parent`, `target_version`, `registry` and `source`.
  Live sends both inventories. Snapshot requires separate host-pinned evidence.
  Check `findings`, `newViaParent`, `newOrEscalatedHighCritical` and `candidate.status`.
  Discard an ineffective proposal as a fix for that finding. If other parents
  remain, plan those paths together. For UNKNOWN obtain better evidence. Even
  TARGET_FINDINGS_CLEARED covers only the observed locks. It cannot authorize edits.
- Inspect the new plan and its full evidence. Respect STOP_BEFORE_INSTALL. After an
  authorized edit, regenerate the lock and audit again. A parent move alone proves
  no transitive fix. If the same lock or blockers recur, stop retrying and explain
  the needed migration or authorization. Never widen approved major lines.
- On UNKNOWN or incomplete coverage, obtain fresh evidence. On PASS verify the
  install and project checks separately. A historical snapshot cannot certify a
  current release. The tool does not edit the project or install packages.

For a Yarn Classic transitive advisory, use `lockfileRootAttribution` from
`audit_dependencies` to identify the exact version and direct declarations
that reach it. Partial attribution leaves other paths unknown. Preserve the
whole-tree audit scope even when a path starts at a dev dependency.

- Prefer an in-range lock refresh when every held selector accepts the
  replacement. Resolve changed child requirements in an isolated copy and
  compare the lock delta. Keep unrelated selectors, versions and artifact
  integrity unchanged.
- If no audited replacement fits the actual selectors, re-plan the nearest
  parent or a coupled tool group within the existing authority. A framework or
  builder replacement needs its own workflow check. Apply an out-of-range
  resolution only with authority and evidence for the affected consumers.
- Bind the final audit to the new lock and verify the package-manager install.
  A lower direct advisory count cannot substitute for the final tree audit.

Re-plan when meaningful planner inputs/constraints change, when the selected
assignment conflicts across workspaces, or when a pinned decision is no longer
applicable. Do not re-plan after each expected edit in an accepted transaction;
finish its bounded application, audit the resulting state, then re-plan if the
remaining decision set is no longer valid. Increasing a timeout without changing
a candidate cap is not a recovery for truncated candidate search.
