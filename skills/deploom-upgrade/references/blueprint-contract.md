# Blueprint contract

Load when calling `get_upgrade_plan` or interpreting its evidence. The runtime
schema in `contracts/upgrade-blueprint.schema.json` is authoritative. This
reference covers additive schema version 2; older responses need their full
artifact and cannot supply missing coverage or authority evidence.

## Request and applied contract

Example with delegated version selection; use the user's actual objective and
scope rather than copying these values blindly:

```json
{
  "project_path": "/absolute/path/to/project",
  "target_level": "yellow",
  "target_mode": "advisory",
  "objective": "latest-compatible-in-approved-lines",
  "mutable_packages": ["example-utility"],
  "approved_version_lines": {"example-utility": [1]},
  "exclude": ["example-renderer"],
  "deadline_seconds": 20,
  "draft_max_candidates": 8,
  "include_prerelease": false
}
```

- `target_mode` defaults to `pinned`; `objective` defaults to
  `minimum-change-to-policy`. Send both explicitly. Advisory allows justified
  alternatives under existing authority; it never relaxes peers, engines,
  exclusions or user pins.
- `mutable_packages=null` permits planning changes to all in-scope packages;
  `[]` permits none. Frozen packages still supply constraints. An exclusion
  controls declared changes, not every nested occurrence in a dependency graph.
- `approved_version_lines` maps package names to permitted major numbers. For
  the latest-compatible objective, an omitted package stays in its current
  major; an empty list authorizes no new target line. This is a search boundary,
  not proof that all releases or source migrations were checked.
- `deadline_seconds` is a time budget; `draft_max_candidates` is a separate
  bounded candidate limit. Increasing one does not increase the other.
- Optional `registry`, `registry_metadata_ttl`, `min_lag_ok_pct`, and
  `output_dir` retain their tool meanings. Use the project's configured registry.
  MCP output/state directories must be outside the project. Planning reads the
  project at call time; it does not execute an installation.
- For a meaningful follow-up, `previous_evidence_digest` may carry the previous
  `identities.evidenceDigest`. This compares published evidence, not an entire
  registry snapshot or runtime result.

Compare the response's `policy.decisionContract` (`version`, `targetMode`,
`objective`, `mutablePackages`, `approvedVersionLines`) with the task. Also check
`policy.targetLevel`, exclusions and identity. `policy.coreContractSupport=LEGACY`
means the Core did not implement the full contract; do not assume that boundary
projection made the solver enforce it. A `policyDiscrepancy` requires resolving
the mismatch before affected execution.

## Compact decision evidence

`ok=true` means a planning response was published. `status.authority` remains
`PLANNING_ONLY`, `verificationStatus=NOT_VERIFIED`, compatibility `UNKNOWN` and
parallel execution safety `UNPROVEN`.

| Field | How to use it |
|---|---|
| `dependencies` | Read `status`, target, `reason`, `evidence`, `nextAction`, `evidenceRef`, and review flags together. |
| `decisionEvidence` | Typed `code`, `severity`, package, message, next action and artifact reference. Check `scope`/`project` on assessment-level reasons; `package=null` does not identify an offending package. `BLOCKER` is decision-critical; `REVIEW` is not automatically a hard conflict. |
| `targetAssessment` | Read `aggregate` and `projects` for the exact chosen or retained versions: `postPlanGoal`, security coverage/counters, lag shortfalls and available policy thresholds. Check its `evidenceComplete` and `needsReview` independently. |
| `summary.exactTargetPolicy` | Added only for Core-applied V2 `explicit-version-targets`. `requestedExactTargets`, selected `publishedAssignments` and `allRequestedTargetsProposed` reflect **only** published exact plan rows. `finalHealthPolicy` copies Core's target assessment (goal, lag-OK, scope, required, shortfall) and applied threshold; `blockers` preserve typed original evidence pointers, lifecycle and project scope. `totalBlockers` and `blockersClipped` prevent an omitted reason looking clean. The readable `readout` is not a second solver. |
| `decisionCompleteness` | Check `projectionComplete`, `requiresArtifactRead`, `planningComplete`, `evidenceComplete`, critical evidence counts, blocker count, workspace reconciliation and next action. |
| `workspaceCoverage` | Manifest discovery/evaluation inventory, unevaluated manifests and reconciliation requirements. `SINGLE_MANIFEST_PLANNING` plus `jointAssignment=NOT_COMPUTED` is not a joint workspace solution. |
| `artifacts.blueprint` | Full evidence when compact fields are insufficient, ambiguous or truncated. Preserve the exact JSON reference with the decision. |
| `objectiveEvidence` | `freshnessOptimality=NOT_PROVEN` and `physicalCompatibility=UNKNOWN` remain limits of planning evidence. |
| `identities` | Semantic input, policy, published-evidence and decision digests; their scopes differ from raw artifact hashes and final installation checks. |
| `runtimeProvenance` | Actual generator/MCP/source Skill identity when observed. `skill.loadedClientContent=UNVERIFIED` is not upgraded by a source hash or installation receipt. |

`truncation.truncated=false` describes display completeness, not evidence
quality or policy success. Read full evidence when `requiresArtifactRead=true`,
critical counts differ, target project summaries are clipped, a reason/ref is
missing, or a contradiction cannot be resolved. `projectionComplete` does not
prove planning or evidence completeness. Conversely, a complete compact
response can be sufficient; do not open every artifact mechanically.

For flat plans, compact `targetAssessment.dependencyScope=DIRECT_DECLARATIONS`
and `wholeTreeAudit=NOT_PERFORMED` apply even with `postPlanGoal=feasible` and
`evidenceComplete=true`. These fields describe this projection only. Older
responses and the full blueprint can omit the labels. Before reporting a
Yellow or Green result, audit the final lockfile including transitive packages
and check freshness under the requested policy. Report resolved versions and
manifest minimums separately when they differ. If whole-tree evidence is
missing, leave policy attainment NOT_VERIFIED. Preserve any measured failures.

For the V2 exact objective, always distinguish **exact target matches plan**
from **final health-policy attainment**. A `PROPOSED` `chalk@5.3.0` may carry
`TARGET_POLICY_BLOCKED` because Core's chosen final versions do not reach the
user's lag/health threshold. Inspect `summary.exactTargetPolicy` alongside
`targetAssessment` and `decisionEvidence`; do not treat either a matching
target or `postPlanGoal=feasible` as `VERIFIED`. `perPackageLagEvidence`
currently says `UNAVAILABLE_IN_PUBLISHED_BLUEPRINT`: the public Blueprint
does not publish per-row lag-minimum timestamps/boundaries. Never manufacture
those values using `latest` or an isolated test harness. Suggested alternatives
are **not** inferred or authorized by this summary; changing exact targets or
approved majors requires a separate user decision and fresh Core plan.

Check target assessment even when the current version is clean and the row is
`PROPOSED`. `TARGET_SECURITY_UNKNOWN` requires missing exact-version evidence;
never transfer current-version security coverage to a proposed target.
`TARGET_POLICY_BLOCKED` records a known violation of the applied policy;
resolve the affected assignment before execution. Evidence can be complete and
the plan blocked. Preserve both facts. `TARGET_POLICY_UNKNOWN` requires the
missing policy/lag evidence. Missing or invalid target assessment
remains unknown, including on older responses. If full evidence is also missing,
record the gap rather than inferring a clean target or repeatedly reading it.

A project/aggregate reason does not prove which package caused it. Review the
affected scope and use the referenced assessment to localize the problem before
making a package claim. A row's review flag does not by itself identify that row
as the offender. A blocked plan also does not prove that all alternatives fail.

For conflicts with `lifecycle=UNRESOLVED_LEGACY`, inspect the referenced original
constraint and final row. A legacy note can outlive the proposal it concerned;
do not call it a current blocker without applicability evidence. Likewise, do
not dismiss an explicit current child blocker because the root target exists.
Reconcile shared root/child assignments before applying affected targets. Peer
absence in one child manifest alone does not prove workspace incompatibility.

## Current-version advisory coverage

For a scoped flat plan, read `evaluatedTargetDeclarationCount` and
`targetDeclarationCount` in compact `workspaceCoverage` before using its
inline list. These count declarations in the selected manifest and across
discovered owners respectively. Inspect `targetDeclarations` in the full
artifact for each owner, section and declared range. A redacted specification
requires local inspection. Incomplete discovery gives a lower bound.

A positive `currentSecurityEvidence.malwareIds` or `evidence.targetMalwareIds`
requires `STOP_BEFORE_INSTALL`, including when the rating is unknown. A public
match with `LOCKED_PUBLIC_ARTIFACT_UNCONFIRMED` requires an identity check
before attributing the advisory to the installed artifact.

For a flat plan, report `summary.currentSecurityCoverage` when present. Its
counts cover all direct declaration rows, including those beyond the compact
display limit. For an individual row, read `evidence.currentSecurityEvidence`.
`ASSESSED` names the source and gives a finding count for that exact version.
An offline zero with `publicIdentitySource: NPM_PUBLIC_PACKUMENT` means the
planner confirmed the public npm name and version from its registry metadata
and the selected OSV edition has zero known findings for that pair.
The result describes the public package version. Installed files and
transitive dependencies require separate checks.
`UNKNOWN` includes a reason. When a corporate fallback was attempted, preserve
both `osvReason` and `registryReason`. A ready snapshot and a processed row
alone say nothing about a package's finding count. Older reports may omit
these fields. Keep unresolved rows visible and use only the host-approved
evidence sources. To compare with a lockfile audit, join on package name and
exact version and report how many pairs intersect.

## Status and authority

| Row status | Decision meaning |
|---|---|
| `PROPOSED` | A planner target to evaluate under the task contract; no runtime guarantee. |
| `POLICY_SATISFIED` / `NO_CHANGE` | No policy-driven change proposed; this does not establish the freshest compatible target. |
| `EXCLUDED` / `DEFERRED` | Respect the recorded exclusion/deferral and task scope. |
| `BLOCKED` | Inspect the constraint and applicability; resolve a proven conflict before affected execution. |
| `CANDIDATE_SEARCH_TRUNCATED` | Search was bounded; no inference that a suitable target cannot exist. |
| `UNKNOWN_METADATA` / `UNKNOWN_SECURITY` / `PEER_UNRESOLVED` / `NO_TARGET` / `NOT_ATTEMPTED` / `INTERRUPTED` / `UNKNOWN` | Preserve uncertainty and follow targeted recovery; do not manufacture a planner proposal. |

`needsReview` requires a recorded decision supported by evidence. Existing user
authority may already cover it; it does not mechanically require another
question. In advisory mode, an agent may propose or apply a qualified manual
alternative inside authorized bounds, retaining the original planner verdict,
evidence gaps and target origin. In pinned mode, a different target needs an
explicit revised-target decision. See `execution-policy.md`.

## Recovery and source identity

`recovery` reports the candidate limit, cap evidence count, previous-evidence
comparison and next action. `UNCHANGED_EVIDENCE` means no published evidence
changed; a longer deadline cannot fix a deterministic candidate cap. Change the
binding constraint or gather missing metadata before retrying. Cap widening is
useful only where permitted and plausibly addresses the recorded search limit.
Repeated unchanged requests do not increase confidence.

`DRAFT_PARTIAL` and `partial.replanRequired` must remain visible. Independent,
proven portions may proceed only when the task permits and their constraints do
not depend on unresolved scope. Source/policy mismatch, hash mismatch, global
registry failure, missing MCP and proven conflicts cannot be bypassed by a
manual-version fallback.

`source.inputFiles` identifies the files read; `source.inputHashes` contains Core
combined fingerprints keyed by project, not per-file SHA-256. Preserve it as
published. Record your own declared path/hash scheme for checkout identity and
final-state verification. Re-plan after meaningful changed constraints, scope,
registry or rejected targets; do not re-plan after each accepted edit merely
because applying the decision changes its inputs.

For `ok=false`, distinguish invalid request/path/policy from infrastructure,
artifact/schema integrity and generator errors. Correct the actual cause.
`generator-timeout` may justify a larger deadline only with time-budget evidence;
`generator-failed` is not automatically a timeout. Never call an error a valid
plan or infer MCP duration from a tool wrapper's wall time.
