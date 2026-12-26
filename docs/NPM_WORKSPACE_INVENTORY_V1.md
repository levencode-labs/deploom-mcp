# Read-only npm workspace inventory v1

`observe_workspace_inventory_v1` observes an explicitly selected npm root with a
root package-lock v3. It never installs dependencies or runs project commands.
The existing goal, repair, apply and checkpoint routes still reject workspaces.
This inventory is not monorepo execution support.

The bounded contract supports relative literal workspace paths and single-segment
`*` patterns. Globstar, braces, negation, alternate lock owners, local links to
non-members, unsafe filesystem links and ambiguous package names are rejected.
Caps and timeouts produce PARTIAL; unreadable input produces UNKNOWN. No truncated
inventory is promoted to a complete proposal. The tool runs in a caller-owned
subprocess with a 5–30 second deadline. Directory, file, owner and output limits
are independent of that deadline.

Each declaration has an `owner` (root is `.`), `section`, `name` and
`declaredSpec`. The same package in two owners or two sections remains separate.
Internal workspace names and root-lock link targets are reconciled without
reading physical node_modules links. Root overrides and peer metadata remain
hash-bound inputs; inventory does not evaluate their semantic effects.

Worker startup uses Python isolated mode, an explicit trusted package path and
UTF-8 mode. Input files are opened through checked handles. On Windows, directory
handles use GENERIC_READ and deny write/delete sharing while their namespace is
used; metadata-only handles would not prevent directory replacement. On POSIX,
opening and enumeration use no-follow descriptors relative to the held directory.
Handle identity and final Windows path are checked before reading. Busy or
unreadable inputs fail closed. This observation still does not authorize execution.

Only plain version/range/tag text is disclosed in declaration specs. URL, path,
alias/protocol or credential-bearing specs are rejected without echoing them.
Proposal targets receive this validation before constructing worker arguments.

The returned `inventoryDigest` binds the bytes of the root manifest, root lock,
member manifests, observed root and member `.npmrc` hashes, membership and
supported pattern list. It does not return the contents of npm configuration. Inputs and discovery
are read twice to reject observed changes. This is a dependency-input observation,
not an atomic full-source snapshot or an execution continuity proof. No toolchain,
registry availability, solver optimality, placement, installation, health or
runtime checks have been performed.

An optional proposal requires `expected_inventory_digest` and `targets` entries:

```json
{
  "owner": "apps/b",
  "section": "devDependencies",
  "name": "is-number",
  "fromSpec": "6.0.0",
  "toVersion": "7.0.0"
}
```

The tool reobserves current inputs, rejects a stale digest or declaration, and
returns intent plus hashes/counts of held declarations by owner. It does not
convert held declarations into globally immutable installed instances. Internal
workspace package targets need a later dedicated version/link contract and are
currently rejected. A proposal grants no permission to edit any declaration.

Every successful result retains `executionReady=false`, `NOT_VERIFIED` and
`jointAssignment=NOT_COMPUTED`. Full workspace solving and execution still require
owner-qualified constraints, authorized lock/source changes, safe materialization,
physical dependency verification and independent checkpoint/current/resume checks.

## Targeted workspace plans through the main API

Call `get_upgrade_plan(project_path=..., workspace_request=...)` in Python or pass the same fields to the MCP tool. The workspace envelope uses `schemaVersion: 2` and `goalKind: TARGETED_UPGRADE`. The existing flat-project parameters retain their defaults when the workspace envelope is present.

1. Call `observe_workspace_inventory_v1` on the npm lockfile owner and reuse its `inventoryDigest`.
2. Supply `targets` with one exact `selector: {owner, section, name}` per declaration. The root owner is `.`. Each target has `approvedLines`, an ordered finite list of stable `versions` in those major lines, and an `exactTarget` from that list or `null`.
3. Supply `packuments` for a frozen caller snapshot. To collect metadata from an authorized project registry, omit `packuments` and supply its exact HTTPS URL as `registry`. The host online registry must match the project and request. This route performs no OSV queries and adds no policy authority. Supply `environment` with the modeled Node and npm versions and `topology` in both cases. Use `null` to model the observed layout when it can be proven. An explicit layout uses `instanceGroups` and `providers`, with owner-qualified declaration triples.
4. For a pure plan, omit `preflight`. For host-authorized lock-only validation, set `preflight: {reauthor: null}`. The host must configure its isolated offline npm cache and artifact directory. Native npm uses the HTTPS registry declared in the root `.npmrc`, or the host's `DEPLOOM_WORKSPACE_NPM_REGISTRY` if the project does not declare one. If both exist, they must match. When the project requires a different npm version, the host can set `DEPLOOM_WORKSPACE_NPM_ENTRYPOINT` to the absolute path of its installed `npm-cli.js`. This uses Node from the host PATH and applies to npm resolution and Arborist together. The request cannot select a binary and DepLoom does not install toolchains. Optional `immutableInstances` pins exact lock paths and `candidateLimit` sets a maximum from one to three within the shared 60-second budget.

Call `get_workspace_plan_details` with the issued `details.planId`, `requestId`, nullable
`candidateId` and `details.snapshotSha256`, mapped to the snake-case tool parameters.
Choose an owner and section from the selected targets, then follow `page.nextOffset`.
Details are available in the originating server or Python process for up to 15 minutes
and may be evicted after 16 plans. The ID is a read capability. External rule
endpoints are redacted. The response includes shared native status and command
digests, without exposing raw logs or reading a path supplied by the client.

The [workspace response schema](../contracts/workspace-upgrade-blueprint.schema.json) separates the modeled assignment, native npm validation, installation, checks, runtime, acceptance and policy. The response is planning-only. A matching candidate lock can be reviewed for an authorized isolated trial.

A supported root `.npmrc` may contain a credential-free HTTPS `registry`,
boolean `save-exact`, and the explicit flags already enforced by the resolver:
`engine-strict=true`, `strict-peer-deps=true`, `legacy-peer-deps=false`,
and `force=false`. The native preflight passes the validated registry to npm
and writes exact candidate versions itself. It uses isolated npm config files
and rejects unsupported settings or a member `.npmrc` rather than silently
dropping them. The npm cache must already have the evidence needed to resolve
against that registry.

For an observed lock layout with root overrides, Core asks npm Arborist for
effective peer ranges in a private copy of the bound manifests and lockfile.
The solver uses those ranges for held consumers when the observed slot, version,
peer and original range match. Evidence from the current lock does not describe
a changed consumer or a proposed layout. If the override evidence cannot be bound
or an override references a mutable root declaration, planning stays unknown.
A plan still requires independent strict npm resolution and project verification.

Existing root npm overrides with registry specs or references to root dependencies
are preserved during preflight. In this case the same npm distribution checks
the effective virtual peer edges, including overrides. Declaration versions,
held lock artifacts and the permitted lock delta are still checked separately.
This evidence covers lock resolution. Installation and runtime require their
own checks.

## Whole-workspace policy planning

Use `goalKind: MONOREPO_TO_POLICY` with `policy: {targetLevel: "yellow"}` or
`policy: {targetLevel: "green"}`. Omit `packuments`. Core uses the host's HTTPS
`DEPLOOM_WORKSPACE_POLICY_REGISTRY` and only sends exact names in
`DEPLOOM_WORKSPACE_POLICY_OSV_PACKAGES` (a comma-separated operator allowlist)
to OSV. Authorize the inventory for the selected registry before enabling it.
For private workspaces, set `policy.securityEvidenceMode` to `REGISTRY_ONLY`.
The host must approve the same exact HTTPS registry in both
`DEPLOOM_WORKSPACE_POLICY_REGISTRY` and `DEPLOOM_MCP_REGISTRY_ADVISORY_SOURCE`.
Set the advisory source only after confirming that omitted package keys
represent no reported findings for the submitted versions. This mode refuses
redirects and sends no requests to OSV. Root scope overrides and member npmrc
files remain unsupported by this profile. Unknown findings and exhausted
budgets stay unknown. Run a separate audit of the final lockfile before claiming
Yellow or Green. `DEPLOOM_MCP_DISABLE_EXTERNAL_EVIDENCE=1` also suppresses
workspace OSV calls when registry-only mode is omitted.
The opt-in
`DEPLOOM_WORKSPACE_POLICY_SYSTEM_PROXY=1` uses the existing system proxy.
If the project declares a registry, it must match the host's online registry.
Native preflight, if requested, also requires that same registry identity.
An optional `workspace_request.registry` HTTPS URL asserts the expected
registry for policy collection or native npm preflight. It must match the
registry already permitted for each selected stage. A URL supplied by the
caller does not grant permission to query a new host. The workspace envelope
described here is for npm lockfile v3 projects. Yarn Classic `.yarnrc` and
Yarn Berry `.yarnrc.yml` are handled by the Yarn audit path, not the npm
workspace resolver.

Targets control mutable declarations. An empty target list holds every
declaration. Held external declarations still count toward the lag denominator.
Workspace links are classified separately and remain in the compatibility
model. Green requires 100 percent confirmed lag and zero Critical/High.
The default M/L rule for Green is the existing combined cap of 20. Explicit
per-severity caps use the corresponding configured values. The response
identifies the modeled scope, evidence coverage and policy limits. Final
audit, install and runtime have separate gates.

## Audit the exact resolver candidate

After materializing the candidate manifests and lock into the authorized
isolated project, the host can run:

```text
python -m deploom_mcp.workspace_acceptance audit-candidate <project>
  --baseline-lock <original-package-lock>
  --resolver-dir <owned-resolver-artifact>
  --expected-lock-sha256 <candidate-lock-sha256>
  --expected-resolver-identity-sha256 <resolver-identity-sha256>
  --registry <the-resolver-registry>
  --output-dir <separate-local-evidence-directory>
```

Join the lines as one command or use the shell's line continuation. The host
supplies the identities from the previously approved resolver result. The
command checks the artifact, root lock and each member manifest, captures
that exact input for npm audit, and rechecks it afterward. It uses the
explicit registry and isolated npm config. The registry receives dependency
inventory only when the host authorizes that destination. The saved audit
report contains the lock, registry and resolver identity hashes.

`BOUND_SECURITY_AUDIT_COMPLETE` describes collection of known-advisory
evidence. The findings verdict may still be `FINDINGS`.

Add `--policy-json <approved-policy.json>` to assess Yellow or Green on the
same candidate. The policy file uses the options above, such as
`{"targetLevel":"yellow","minLagOkPct":80,"lagPolicyMonths":12}`.
The audit resolves each declaration from its owner in the exact lock and
collects fresh publication metadata from the same registry. The report includes
the normalized policy hash, counts and per-owner lag evidence. Missing facts
can yield `UNKNOWN`. With a policy file, exit zero requires a policy pass.
Physical installation, project checks and runtime require separate evidence.

For a `REGISTRY_ONLY` policy, the audit host must restrict the npm subprocess
to the approved registry or enforcing proxy. Configure the trusted endpoint
to reject redirects for audit and metadata requests. Then set the host-only
`DEPLOOM_WORKSPACE_NPM_AUDIT_EGRESS_REGISTRY` to the exact HTTPS resolver
registry URL. The audit refuses to start without this matching configuration.
The receipt records the host declaration. Setting the variable alone does
not configure or verify a network control. Validate the host rules using a
synthetic redirect canary before sending private dependency inventory.

A resolver receipt can bind a root `.npmrc` containing the literal
`save-exact=true`. Preflight, frozen install, candidate audit and policy
delivery bind its exact bytes, including the line ending. The policy delivery
baseline must carry the same configuration. This route supports the root
setting only. It does not authorize scoped registries, authentication
directives or member configuration files during frozen installation.

### Run an approved cohort campaign

Use the installed [workspace campaign command](NPM_WORKSPACE_CAMPAIGN.md) for an ordered sequence of exact owner-scoped changes, full-profile checkpoints, and pause/resume.

### Observe an approved local trial

The host-only `workspace_acceptance verify` command takes the approved
source fingerprint, lock SHA-256 and resolver identity SHA-256. Supply those
as `--expected-source-key`, `--expected-lock-sha256` and
`--expected-resolver-identity-sha256` along with the owned trial, baseline
lock, resolver directory, cache and required `--check` commands in order.
The default observes an already installed tree. Explicit `--install` with
the same resolver registry permits one offline scripts-off install in a
clean trial.

Choose a new `--output` outside the trial. Its sibling `<output>.attempt`
holds a single-use admission and terminal record. Use
`workspace_acceptance verify-status <output>` to read it after restarting
the caller. A nonterminal record leaves process liveness unobserved and
reserves the attempt against re-execution. The terminal record binds the
exact receipt. This local evidence carries no authority to apply changes or
publish a final migration checkpoint.

Use `workspace_acceptance finalize` to recheck a completed local attempt.
Provide the same project and approved source, lock and resolver identities,
the baseline lock and resolver directory, every approved `--check` in
order, `--attempt-receipt`, and the canonical `--expected-receipt-sha256`
reported by `verify-status`. Use `--require-fresh-install` when that was
part of the approved profile. Finalization re-observes the source, lock,
toolchain and physical tree without replaying project commands. A changed
input, a different attempt, or a reduced profile fails the gate. The result
is evidence for this trial and profile only. It neither evaluates final
health policy nor applies changes to the source checkout.

### Deliver a verified targeted change

Run `workspace_acceptance deliver-targeted` with the same approved inputs
as `finalize`, plus `--baseline-project`, `--expected-baseline-source-key`
and a new `--destination` outside both projects. The verification attempt
must include a fresh strict offline install with scripts off. The baseline
manifests and lock must match the resolver's preimages. Each additional
source modification needs an entry in `--source-repairs-json` with `path`,
`beforeSha256` and `afterSha256`. The first delivery profile handles
changes to existing files. Unapproved files or path changes fail before
publication.

Delivery saves a sealed source snapshot and a terminal receipt in the new
directory. Use the receipt to identify the exact delta and source snapshot.
Both input projects stay read-only during delivery. The snapshot is source
only. Treat policy assessment and approval to change a live checkout as
separate steps.

For a Yellow/Green goal, use `workspace_acceptance deliver-policy` with the
same approval inputs plus `--policy-json`, `--audit-report` and
`--expected-audit-sha256` from `audit-candidate`. The report must cover the
same resolver, registry, owner manifests and lock, and the normalized policy
must pass. A missing or incomplete audit, a different policy or candidate,
or a failed policy leaves the destination untouched. The receipt retains
both the approved policy and audit digests. `deliver-targeted` is for a
separately approved targeted goal and records no final policy result.


### Inspect a local upgrade outcome

Add `--outcome` to `verify --install` and to the subsequent `finalize` or
`deliver-targeted` / `deliver-policy` invocation. Use the same host environment
and ordered checks. Each invocation writes one JSON object with an
`upgradeOutcome` field to stderr alongside any existing diagnostics. Read the
JSON line separately. Stdout, exit codes and the delivery receipt retain their
existing meanings. An exit code of zero alone does not establish the outcome.

The opt-in verification receipt also records `outcomeRuntime` with the stable npm
version from the selected CLI's package manifest and Core's fingerprint of the
host environment. Use the actual receipt digest from `verify-status`. An older
receipt, an unrecognized runtime or a resolver without a matching identity-bound
`npmVersion` leaves the outcome incomplete. Use a Core that records this field
and run preflight again after updating. Switching off
the view requires no cleanup or replay of the underlying records.

The scope is a single npm lockfile v3 workspace root with supported members.
The resolver identity covers the assignment, mutable scope, owner manifests,
registry, tool binaries and install policy. The model stage describes this
approved resolution only. It makes no claim about solver optimality. Compare
the original lock and source against their own preimages and the trial against
its approved postimages. The profile binds the checks in order. A repair needs
a fresh attempt for its new source key. A policy goal additionally requires the
approved audit for the exact candidate and normalized policy.

Only a current delivery can return `PROFILE_SATISFIED`. This is a result for the
specified profile at the observed boundaries. It grants no apply permission,
payload attestation or general acceptance. A targeted result carries no health
verdict. Trial checks and finalization alone remain `INCOMPLETE`. On policy
rejection prior operation results can appear as historical evidence only.
`evaluatedAt` dates the assessment in UTC. Operation durations come from the
host. Physical identities are projected from the plan only after Core has
checked the exact slot set and package identities. If this fails, inspect the
local tree and rerun. Null observations alone never prove removal.

Share only `prSummary`. Keep the full view local because it contains package
names, relative slots and fingerprints. No MCP tool consumes this view, accepts
execution logs as proof or starts commands through it.

### Reproduce the public React workspace check

Use Node 24.18.0 and npm 11.16.0. Install the built MCP wheel into your
test environment, then run from the MCP checkout:

```sh
python scripts/smoke_react_workspace.py --out <new-scratch-directory>
```

The fixture has one root and three members. It uses the public npm registry
and pinned tarball integrity. A mirror may supply the same bytes through
`--registry`. The script uses a new cache and isolated npm configuration.
It records the independent peer conflict, joint model, native lock, strict
scripts-off install, physical workspace links, npm ls and both SSR checks.
The report distinguishes this check from browser and policy acceptance.

### Apply a separately approved delivery

Use `workspace_acceptance apply-delivery <baseline-project>` with
`--delivery`, the raw `--expected-delivery-sha256` of its receipt, the
approved `--expected-profile-sha256`, `--goal targeted|policy` and a new
`--destination`. A policy goal also requires `--expected-policy-sha256`.

Application rechecks the approved baseline, sealed candidate, exact source
preimages and postimages, required profile, and Node/npm binaries. It
applies the authorized bytes to an isolated copy, then checks its complete
source manifest before publishing `project/` and `terminal.json`. Require
an `APPLIED` terminal record before consuming that project. A conflicting
or interrupted attempt cannot overwrite a prior output. The baseline
checkout is read-only and the new copy contains source only. Installation
and checks in that copy require separate execution.
