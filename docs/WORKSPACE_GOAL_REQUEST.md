# Workspace goal requests

`get_upgrade_plan` accepts `project_path` and `workspace_request` only at the
outer level for this route. v3 handles supported npm lock-v3 workspaces.
The existing explicit v2 request remains unchanged.

```json
{
  "schemaVersion": 3,
  "goalKind": "TARGETED_UPGRADE",
  "registry": "https://registry.npmjs.org",
  "scope": [
    {"selector": {"name": "react", "owner": "packages/app"}, "approvedLines": [19], "exactTarget": "19.0.0"},
    {"selector": {"name": "react-dom", "owner": "packages/app"}, "approvedLines": [18, 19]}
  ],
  "candidateLimit": 8,
  "environment": {"node": "24.18.0", "npm": "11.16.0"}
}
```

### Read-only React peer review

For an exact root pin on a reviewed public npm React group, call get_upgrade_plan
with the following workspace_request and a separately supplied project_path.

```json
{
  "schemaVersion": 3, "goalKind": "TARGETED_UPGRADE",
  "responseMode": "EDITS", "editsStrategy": "NATIVE_INTENT",
  "registry": "https://registry.npmjs.org", "environment": {"node": "24.18.0"},
  "scope": [{"selector": {"owner": ".", "section": "dependencies", "name": "react"},
             "approvedLines": [19], "exactTarget": "19.0.0"}],
  "peerReview": {"blockedVersions": {}}
}
```

The blocked request still returns ok=false and the peerReview field.
Review never writes a patch. Supply exact exclusions such as
`{"blockedVersions":{"react-dom":["19.0.0"]}}` when applicable.
The model compares aligned releases, fixes unapproved direct declarations,
checks provider holds, Node engines, peer ranges and reviewed dependency edges.
It replays expanding scope and deferring the goal. Exact exclusions apply to
every option. No security lookup, install, browser or project checks run here.
Missing facts, unreviewed consumers, multiple instances and UNKNOWN are stops.
Empty options cover only these attempted changes.

The optional root consumers are @testing-library/react 16.0.1 → 16.3.2 and
react-router-dom 6.26.2 → 6.30.3 with react-router and @remix-run/router
(1.19.2 → 1.23.2). These are reviewed archive facts, not a registry search.
For React 19 the original Testing Library requires React 18. The router already
accepts 19. Its provider is held until the owner authorizes that selector.
When its range also admits the next patch number or the reviewed newer release,
the review checks a pin to the observed router version against the expanded
model, including exclusions. The adjacent number only tests the range.
This preserves the router version and changes the declaration. Explain that
tradeoff before requesting approval. An already exact pin cannot be reauthorized
by a no-op. No claim is made about unmodeled dependencies or runtime behavior.

Read consumers[].currentAcceptsTarget as a React/DOM range check only.
For groups, use additionalSelectors, versions and repinned. The singular
additionalSelector is null for multiple additions. Never put transitiveVersions
in direct scope. Check those lock entries and fixedProviders separately.

Supported archive pairs are 18.2.0, 18.3.1, 19.0.0, 19.1.0, 19.2.0, 19.3.0
and 19.3.1. Both baseline tarballs must match the pinned public SHA-512.
Before adding a release, verify both public tarballs, identities, engine and
peer fields and the absence of additional platform and peer conditions.
Only reviewed exact versions are admitted. The range is taken from the
consumer manifest and may accept a provider that remains held by scope.

DEFER_GOAL preserves the original state and leaves the request unresolved.
REQUEST_SCOPE_APPROVAL requires explicit permission for the additional
selectors and versions. After approval, send a fresh request with all exact
scope rows, no peerReview and reviewInventoryDigest equal to the earlier
inventoryDigest. This guards against workspace drift only. Recheck current
policy and exclusions independently. Match every targetIntegrity value against
the resolved lock before accepting the installation and project checks.
Never carry this advice across registry, environment or policy changes.
Legacy requests without either field follow the original route.

The registry must already be authorized by host configuration and agree with
supported project configuration. A URL in a request grants no network authority.
Environment values describe planning assumptions, not verified runtime facts.
Missing engine evidence remains UNKNOWN. Omitting preflight performs planning;
existing opt-in preflight and host gates are unchanged. Discovery grants no
execution permission; installation, checks, runtime and acceptance remain NOT_RUN.

Each scope row selects exactly one non-peer declaration. Name alone is accepted
only when unique; owner and section narrow it. AMBIGUOUS_SCOPE returns up to 16
valid selectors and the full match count. Duplicate selectors are rejected.
Unselected declarations and their resolved versions are held. Inventory is
observed internally and checked again in the owning worker; drift is rejected.
Caller packuments and proposed topology are unavailable through v3. Use explicit
v2 when supplying a finite metadata snapshot or proposed modeled layout.

TARGETED_UPGRADE requires at least one exactTarget advancing a resolved baseline.
An already satisfied target returns WORKSPACE_TARGET_ALREADY_SATISFIED before
metadata or preflight; it is not a completed upgrade. Companions without an exact
target may remain at baseline because the objective minimizes changes before
version rank. MONOREPO_TO_POLICY requires the existing policy object; an empty
scope inspects the held baseline, not a completed migration.

Core selects at most K stable, non-downgrade versions per mutable declaration
inside approvedLines. K defaults to 8 and is bounded to 2..32. Descending latest
versions are selected, retaining an admitted baseline within K. Exact targets
are never truncated or replaced. Unknown evidence for a selected version is
reported separately and cannot be selected as a proven witness.

The response remains compact blueprint v2. intent.targets reports the concrete
selected versions, or null when selection could not be established.
intent.candidateSelection reports the versioned rule, limit, truncation and
proofScope. domain.selection=SERVER_BOUNDED and candidateSetDigest bind the
selected model. COMPLETE coverage and UNSAT refer only to that selected domain;
they say nothing about versions outside K. UNKNOWN alternatives prevent false
UNSAT. A static SAT is not proof of package-manager placement or runtime health.

One prepared evidence/model snapshot is reused for native attempts. A failed
complete assignment is excluded only within that request; npm error text never
becomes a new hard dependency constraint. Core candidate/model digests and the
MCP request/candidate identifiers support inspection of this distinction.

## Manifest edits and migration cards

Use `responseMode: "EDITS"` and `compactEdits: true` for a compact
workspace response. For an authorized exact-pin npm lock-v3 upgrade, also
set `editsStrategy: "NATIVE_INTENT"` and give the full owner, section,
name and version for each target. `operation: "ADD"` adds an explicitly
authorized exact companion in an existing dependency section in the same
patch as an upgrade. Leave the operation unset on ordinary upgrade rows.

`MANIFEST_INTENT_ONLY` gives a manifest patch bound to the inventory
digest and patch SHA-256. The client applies it with `deploom-workspace apply`
on a shared filesystem, then resolves the lock and verifies peers, held
dependencies and project checks using npm. A stale inventory rejects the patch.

### Held npm inputs and peer changes

A standalone root without workspaces can leave an exact `npm:name@1.2.3`
alias or `file:.` self-link untouched in native manifest intent. The lock must
identify the same package and version or the root itself. Other file targets
remain unsupported. No external path is opened. `heldInputs` shows up to 16
names and kinds. Do not select these as upgrade targets. Unrelated root
overrides with plain package selectors, nested rules and unambiguous root
references may stay in place. Inspect `overrideReview` for unsupported or
intersecting rules. A disjoint selector does not prove resolution.

For a standalone exact upgrade, inspect `heldRootPeers` and `peerAssessment`.
The latter includes nested consumers of a changed root provider, even if
there are no direct holds. A range repinned to its existing locked version
keeps its peer requirements. A previously reviewed replan can still need
binding approval. Additions that would disturb existing bindings cannot
use this exception.
A consumer under a replaced parent may disappear on resolution. Inspect the
new tree before drawing conclusions about its compatibility. For incompatible,
unknown or incomplete assessments there is no consent route. Diagnostics can
be truncated. Never infer approval from a missing row.

When `peerConsentRequest` is present, show **all** listed bindings to the
user. Each names a locked consumer, the required provider range and the
old and proposed versions. After explicit approval, repeat the identical
request with the entire returned object in `workspace_request.peerConsent`.
Do not supply a boolean, approve a subset or retry automatically. The server
recomputes the inventory, request and bindings. The host is responsible for
obtaining approval. A changed input requires fresh review. This exception is
limited to standalone upgrades without additions. The separate React
`peerReview` route cannot take consent.

A successful retry only proposes a manifest edit. Resolve with the authorized
npm settings in a verification copy, review the lock and held graph, and run
the clean install, peer and project checks. Existing lock validation and
policy checks still apply. Consent never waives a failed check.

#### Inspect a prospective lock when a parent and its peer provider change together

An old nested consumer may disappear, move, or be replaced. The optional
`offlineReview` hint points to a host CLI. Planning via MCP never starts npm.
Save the exact standalone npm v3 NATIVE_INTENT request as request.json without
additions, consent, peer review or migration options. Run from a trusted host
outside the project with a separate local temporary directory and a dedicated
trusted writable cache containing the approved registry's metadata.

```text
deploom-workspace trial-lock PROJECT request.json --cache ABSOLUTE_CACHE_DIR
deploom-workspace trial-lock PROJECT request.json --candidate-lock HISTORICAL_LOCK
```

For a historical replay only, add `--before YYYY-MM-DDTHH:MM:SSZ` to the
cache command with a timestamp obtained from the relevant commit. The
OFFLINE_NPM_AS_OF report records this explicit npm cutoff. Like supplied
locks, dated results can reach REVIEW_ONLY at most. A cutoff limits version
selection and does not restore missing registry metadata or prove that
today's resolution works. Never retry a failed current trial with a silent cutoff.

The first command requires npm 11.16.0 or newer within major 11 for its
source restrictions. Git, remote tarballs and local files are disabled.
Directories are disabled except for a verified root self-link.
The command stages all pins in a disposable directory and runs offline
npm install --package-lock-only with strict peers and engines, no scripts,
audit or funding, and empty npm configs. Use a disposable cache copy. This
is a lock calculation only. The second command reads an existing lock as
untrusted evidence and never invokes npm. No mode issues a patch, returns
consent or changes the application. Neither route proves a build or policy.

Standalone trials accept only registry and supported save settings in a root
.npmrc. An empty save-prefix requires save-exact=true. Only registry artifacts
with SHA-512 integrity qualify. A missing cache entry, unsupported source,
stale snapshot or incomplete result yields UNPROVEN. The report distinguishes
missing old slots from the new peer check and Core's separate held-graph
check. A removed slot may have moved. Follow nextAction and inspect any HOLD,
including held providers whose new version fits a declared range. A supplied
lock can at most reach REVIEW_ONLY. Only NEXT_NATIVE_CHECKS exits zero.
Reproduce the candidate in the approved verification copy, compare its
canonical lock digest, check npm ls --all --package-lock-only, then use the
ordinary approval, installation and project validation workflow.

### Compare exact alternatives before installation

```text
deploom-workspace replan PROJECT REQUEST --cache ABSOLUTE_CACHE --option react=19.1.1 --option react-dom=19.1.1 --budget 4
deploom-workspace migration-help PROJECT PAIRS.json --diagnostics logs/types.txt --phase typecheck
```

Use a standalone v3 NATIVE_INTENT targeted upgrade with explicit root owners,
sections and exact stable versions. The first attempt keeps the request.
Use --exclude REQUEST_SHA256 to omit that exact request on a retry. The
budget is 1–8 trials, default 4. Supply at most 32 extra versions across up
to 12 declared packages. An existing target stays within approvedLines.
An additional package is optional and requires permission to expand scope.
No discovery, installation, OSV audit or build is performed by replan.

Z3 prioritizes fewer known or unknown baseline peer problems, then fewer
revised and added targets and major changes. Changed consumers need fresh
checks. Each attempted request goes through offline npm trial checks when
its inputs qualify. Among reviewable outcomes preference goes to preserving
the request, fewer additions, major changes and changed lock slots. A budget
limit can hide better choices. Review the returned request, save it separately
and repeat verify-trial with --review-lock-drift and the same patch review
option if applicable. Never treat a preferred digest as install permission.

With --review-patch-bindings, an unchanged consumer can be reviewed for
a compatible ordinary dependency on a direct stable patch update within
one nonzero major and minor, alongside reviewed peers. Inspect all
ordinaryPatchBindings. No approval carries over to another review digest.

For migration-help use a JSON array such as
`[{"package":"react-dom","from_version":"18.3.1","to_version":"19.0.0","owner":"."}]`.
Supply up to eight transitions. These are proposed versions, not observed
installations. The React 18→19 and Vite 6→7 checks use local evidence.
A partial scan cannot establish absence. Diagnostics are optional. Supply
a project-relative path together with install, lint, build, typecheck or
test as the phase. Compare the same baseline first. Review any suggested
migration manually. The helper does not run guides, codemods or log text.

### Inspect incomplete locks and related changes

Run `deploom-workspace artifact-gaps PROJECT` and pass each nextOffset
to `--offset` until null. Compare lockSha256 across pages. This local v3
inventory lists up to 64 missing-field rows per page, including workspace
dependencies. It does not validate present fields or acquire archives.

For a standalone verify-trial or replan only, supply absolute
`--artifact-snapshot FILE --artifact-sha256 HEX` with a dedicated offline
npm cache. Use an independently verified digest from your operator.
Keep this file outside the project and cache. The operator must bind the
registry and original lock bytes, verify package identity and obtain
dist.integrity from the authorized registry independently of the cache.
The exact format is shown below with placeholder digests.

```json
{"schemaVersion":1,"registry":"https://registry.npmjs.org/","lockSha256":"<64 lowercase hex>","artifacts":{"https://registry.npmjs.org/pkg/-/pkg-1.0.0.tgz":"sha512-<base64>"}}
```

Include precisely the missing artifacts. The verifier checks the SHA-512
of each local archive, including on approval. Partial conflicts, missing
alias identities and unsupported sources stop recovery. Limits are 8 MiB
for the snapshot, 64 MiB per archive and 1 GiB total. Only disposable npm
inputs can receive restored fields. Check advisory and metadata drift
separately. Never promote a recovered lock to a trusted project change.

For a standalone offline verify-trial, two optional reviews may be combined.

- `--review-overrides` checks one unchanged direct parent consuming a
  direct peer via `{"parent":{"peer":"$peer"}}`. Review the original pin,
  candidate pin and peer range. npm receives the original rule.
- `--review-related-lock` checks up to 256 changed positions and 128
  retained bindings. Review every relatedLock entry. Exact nested copies
  can collapse into the same root artifact. An unchanged consumer can
  accept a compatible stable increase of a transitive provider at the
  same position. Direct target peers can cross majors. Core's HOLD stays
  visible. This separate review only allows an isolated installation
  after the exact reviewDigest is approved. No override or link is edited.

For `replan --discover-related` keep an isolated offline npm cache with
registry metadata. Check each original and suggested goal separately.
Missing or capped cache entries limit discovery. A suggested combination
still needs its own verify-trial and explicit approval.

### Read a failed standalone npm trial

On ERESOLVE, inspect `conflictChain` on the trial or each replan attempt.
Read `requirements` from the exact root owner to the range rejecting
`found`. An optional `peerConflict` continues that path through a different
provider considered by npm and shows the incompatible requested peer.
For PROVIDER_VERSION_UNKNOWN, npm printed an undefined version. Compare
providerRequirements and requirements, then check provider metadata.
This does not prove a range mismatch. The npm candidate was considered only. Ordinary dependencies may coexist
at different locations. This one reported path cannot establish that the
whole graph is unsatisfiable. Unsupported or ambiguous output may give
only a reason code. On an offline metadata miss, `cacheMiss.name` can
identify the package. Check the registry and the cached response variant.

With `--discover-related`, if the original search yields no reviewable
option, DepLoom can extend it within the same budget. A compound
dependency and peer conflict on the original goal can suggest a newer
direct provider in its current major. The original owner edge must match
the lock, every subsequent edge must match cached registry metadata,
and the conflicting peer must be an original target.
Look for `NPM_CONFLICT_PROVIDER` and compare additionalTargets. The
diagnosis grants no permissions. Every trial runs offline with scripts
disabled. Only a separate, explicitly approved verification can install.

When npm rejects a target through a direct parent and one transitive
adapter, inspect `discovery.parentSearches`. Discovery checks the exact
root declaration, both lock bindings and cached records, including
artifact identity. It scans up to 128 newer stable parent releases in
ascending order. `retainedPin` counts versions still requiring the same
adapter. `incompatible` counts rejected peer ranges. Ranges for a
replacement adapter and ambiguous metadata count as `unknown`.
A retained pin also counts as unknown if the parent's own binding to
the peer changes. npm may install a second provider under that parent.
`NO_CACHED_PIN_REPAIR` covers only adapter pins on this cached path.
It says nothing about alternative placements or runtime compatibility.
`INCOMPLETE` or a limit means the scan cannot rule out other options.
Missing proof of the original path is reported in discovery.issues.

`NPM_CONFLICT_PARENT` suggests up to two parent upgrades that drop
the adapter or pin a different version without a known rejection of
the requested peer. Check `replacementPin` (null for removal), including
major versions. A new trial retains the failing request's original
goals and companions and can expose the next parent. Compare actual
attempts with the suggested versions. Exclusions and the shared budget
can prevent a trial. Prefer fewer changed goals, fewer additional roots,
fewer major upgrades and then fewer changed lock slots among reviewable
attempts. These are proxies for disruption. Inspect affected source code
before accepting an upgrade.

### Continue source discovery and check Less edits

Use `migration-help PROJECT TRANSITIONS --continuation TOKEN` with
projectImpact.coverage.files.continuation, the same source and local state
within 15 minutes. A literal prefilter prioritizes candidates for up to 96
syntax analyses per page. Check omitted files, deferred candidates and
limits on every page. Dynamic imports and indirect references may escape
detection. Start again if the token is stale.

Use `verify-less-edits --before OLD --after NEW --path src/a.less` with
one --path per file. Configure trusted absolute DEPLOOM_MCP_LESS_NODE
and DEPLOOM_MCP_LESS_BUNDLE outside both snapshots. The compiler bundle
must match Less 4.9.1 SHA-256
`950efe0275207b146aaa805eb4c5bb66373b774f1c6adbb8b549ab8c8211b340`.
Only supported isolated declarations are compared. Exit 0 means matching
supported values, 1 means a difference and 2 means insufficient evidence.
Review other edits and test rendering separately.

### npm workspace trials

Use the same v3 request with exact selectors for each declaring member
and one shared root lock. Review affectedOwners, target slots, virtual
peer evidence and workspaceStages. For supported inputs, verify-trial
offers a separate approval for offline npm tree checks and a clean install.
Workspace verification covers native checks only. Missing integrity or
unsupported links can stop the trial even when npm alone can install.

For a separate diagnostic replay, use trial-lock with --cache and a JSON
request like the following on an npm workspace without existing overrides.

```json
{"schemaVersion":1,"goalKind":"SCOPED_NPM_OVERRIDES","registry":"https://registry.npmjs.org","overrides":{"parent":{"child":"1.2.3"}}}
```

The scope allows one shared child across up to 32 parents. The replay can
retry a mismatched pin with a targeted lock update. It always stays on HOLD,
including after all requested bindings match. Inspect every stage for
unrelated changes and remaining peer errors. A legacy replay is diagnostic
only and never approves an installation.

### Verify a freshly resolved trial (local host only)

Use a trusted Node/npm installation and an isolated runner with egress disabled.
This runs trusted tools, including JS from lint configurations and plugins.
Node permissions and the offline preload are additional controls, not a sandbox
for hostile packages. Do not pipe a proposal into automatic approval.

```text
deploom-workspace verify-trial PROJECT REQUEST --cache ABSOLUTE_CACHE --tsconfig src/tsconfig.json --lint eslint
deploom-workspace verify-trial PROJECT REQUEST --cache ABSOLUTE_CACHE --tsconfig src/tsconfig.json --lint eslint --install --approved-review REVIEW_DIGEST
```

The first invocation resolves offline without installing. Review the exact
changes, cache, source snapshot, retained bindings, flags and requested checks
before independently authorizing the second invocation. The digest binds the
canonical cache location, not the cache contents. Tool hashes cover Node and
the npm launcher, not the entire npm distribution. The digest confirms the
proposal, not the identity of the approver. Repeating an unchanged proposal
is possible. Both invocations require a current resolution, never a supplied
lock or a historical cutoff. A peer HOLD can qualify only for this trial when
all listed consumers remain unique, in place and compatible, and removing
only those peer edges from diagnostic copies clears the remaining delta.
The original Core verdict stays in the report. An unchanged root peer can
be reviewed when the provider is also the explicitly selected devDependency.
Its empty consumer slot denotes the root manifest. The installed provider
must still be present. For an otherwise unsupported peer union with a bare
tag alternative, a complete stable comparator branch can establish a match
only with unchanged declaration, consumer and provider evidence. No tag
is resolved and no unrelated provider changes are authorized.

With neither optional check, the approved run checks the candidate via
offline npm ls (lock only), ci without lifecycle scripts and npm ls (installed).
It compares actual package directories, identities and dependency metadata
with the hidden lock and reviewed slots. Only optional packages explicitly
excluded by Node OS/CPU or used solely by such absent packages may be absent.
Propagation requires every incoming consumer to be excluded. A live consumer,
orphan or cycle stops indirect exclusion. Targets and reviewed bindings
must always be installed.
The two tree digests cover installed lock rows after these exclusions, not
every byte of unpacked code. No application edits are made.

For optional paired compiler evidence use `--compare-typescript src/tsconfig.json`
instead of `--tsconfig` on verify-trial. This changes the review digest. Inspect
both clean installs and the two compiler invocations before approving. Review
only trusted packages. The compiler runs first on the candidate and then the
original in separate disposable trees. Both must emit successfully. A failure
still stops acceptance. The report can contain relative paths, lines and
columns for up to six examples per group. No raw compiler messages are returned.

To compare versions, start with `replan` using the same flag, explicit allowed
options and offline cache. Save each attempted request outside the project.
Run verify-trial separately with matching flags, review each digest and after
authorization save its full JSON result, including a stopped compile. Repeat
replan with `--typecheck-result FILE` for each output. All reviewable attempts
in this bounded search need matching reviews and a common baseline before the
preference changes. Until then follow nextReview, not an assumed zero cost.
The order minimizes remaining diagnostics, then added occurrences, affected
files and groups, with the original scope/lock order breaking ties. This proxy
does not measure hours or prove equal coverage. Caller-supplied results are
unsigned advisory inputs. Check the original goal, scope and security separately.
No ranking permits installation or application. For external captures see
[paired logs](FAILURE_DIAGNOSIS.md).

Optional `--tsconfig` requests a separate TypeScript emit to a temporary
directory with noEmitOnError enabled and composite and incremental builds
disabled. This is not a project build.
Optional `--lint eslint` or `--lint stylelint` also installs the baseline in a
separate copy. The shared time budget for a paired lint run is 15 minutes.
The reviewed order runs the candidate first. An invalid
baseline stops verification with COVERAGE_UNPROVEN even when the candidate
installed and linted successfully. The phase identifies where comparison
stopped. Each completed lint report includes a checked file count and a digest
of sorted project-relative paths. Never infer coverage from equal counts.
ESLint checks the project directory, Stylelint checks CSS,
SCSS and Less. Require a clean candidate exit and no previously checked
file lost, even when total counts match. File coverage alone does not establish rule strength.

An approved npm trial with `--lint eslint` uses the project's ESLint API
(`loadESLint`, tested on 8.57 and 9.39) to lint and read the effective
configuration for each file in one instance. The observer hash and profile are
part of the review. Missing, invalid or oversized evidence cannot pass.
Compare `baselineRules`, `candidateRules` and `ruleComparison` separately
from file coverage. A disabled or lowered rule on a shared path stops the
trial. Changed options need review, even for an intentional migration.
Each category shows up to 16 examples and counts for the top 32 rules.
Rule totals count file/rule pairs. Both ESLint exits must be clean. Diagnostic
counts include duplicates. A moved or reworded finding may disappear and
reappear. Disappearance is not proof of repair. Raw arguments and diagnostic
text are excluded. Inline suppression, processors and plugin semantics can
still change behavior. Check representative violations separately.
A broken baseline leaves comparison unproven, even with a clean candidate.

Only REQUESTED_CHECKS_PASSED exits zero. AWAITING_APPROVAL, BLOCKED,
UNPROVEN and STOPPED are not success. No status authorizes apply, certifies
security or replaces full project acceptance.

### Inspect a blocked trial

If npm rejects the original lock after the candidate passes, `phase` identifies
the failed side. Inspect `baselineIssue` and `nextAction`. Repeat
`npm ls --package-lock-only --all` in a trusted disposable copy with the
same npm flags. Preserve the original and request a new review after repair.
A valid candidate alone cannot establish equal coverage.

For `LOCK_UNRELATED_NODE_DELTA`, add `--review-lock-drift` to both preview and
approved verification. This resolves the original manifest twice offline.
Inspect the control digest, the slots shared with the control, candidate-only
changes and any remaining blockers. An explicit review may cover up to 64
license additions on otherwise identical rows and removal of the dev marker
on unchanged optional rows when independently reproduced in both controls.
The latter may affect production installs. The original Core verdict is
retained. A separate comparison must still clear all other changes or show
only reviewable peer bindings. No artifact removal, license replacement,
unresolved consumer or unrelated version change is waived. Inspect the
complete new digest before approving a disposable installation.

### Check one transitive advisory on this platform

```text
deploom-workspace verify-trial PROJECT REQUEST --cache CACHE --package NAME --advisory ID --osv-dir TRUSTED_OSV
deploom-workspace compare-advisory INSTALLED_BASE INSTALLED_CANDIDATE --package NAME --advisory ID --osv-dir TRUSTED_OSV
```

Use the actual npm package name and the exact advisory identifier in a
trusted, current local DepLoom OSV edition. Keep the edition outside project
directories. Its digest and publication time are bound to review. The host
must establish cache provenance separately. No remote lookup is made.

For a trial, review both clean installations before supplying the same
arguments with `--install --approved-review REVIEW_DIGEST`. A changed edition
or review requires a new preview. Each physical tree is checked against npm's
hidden lock, visible directories and installed manifests. Missing required
packages, incomplete paths, stale data and unsupported ranges prevent proof.

For separate installed npm v3 snapshots, compare one baseline with one to
four candidates, supplied as positional paths. Use stable, trusted copies
with matching member names and locations for npm workspaces. Only direct
npm links to discovered members are supported. Membership, manifest edges,
member-local installations and both locks must agree. Nested workspaces,
shadow directories and workspace targets are unsupported. An unversioned
workspace can be a consumer. The comparison runs no install or application command. Workspace comparisons
return null for directChanges and never propose a minimum.
The zero-based index for the fewest direct changes covers only supplied
candidates that removed the finding, retained the same set of declarations
and changed only direct owners of affected paths. A verified lock-only
update with unchanged declarations counts as zero direct edits. This ranking cannot establish global minimality.

`REMOVED` requires a previously affected physical instance and none remaining.
`REMAINING`, `NOT_OBSERVED` and `UNPROVEN` do not satisfy removal. Check the
assessment of every candidate. Exit zero requires removal for all candidates.
Compare parent routes by slot, including aliases and hoisting. A change of
slot may produce both a removed path and a new one. The result covers the
selected identifier and the current platform only. It does not attest package
contents, compatibility, other vulnerabilities, or permission to apply.

### Review a lint configuration migration

`deploom-workspace review-lint-config PROJECT --recipe perfectionist --repair-config eslint/perfectionist.js`
reads a hypothetical migration. It uses the pinned TypeScript parser and an external Node with permissions.
It does not load project modules, establish versions or authorize writes. Keep the output local.
Inspect each UTF-8 byte offset, before/after text and reason, including changes in grouping and spacing.

For an offline npm trial, add `--lint eslint --recipe perfectionist --repair-config eslint/perfectionist.js`
to `verify-trial`. Review the complete new digest before supplying `--install --approved-review DIGEST`.
Only the disposable candidate gets the reviewed edit. The baseline uses the original config. Both lint runs
select the entry explicitly. Although install scripts are disabled, lint executes project configuration and
plugins. Only approve trusted inputs. A failed baseline leaves coverage unproven. Even identical file lists
do not establish rule activation or equivalence (`configRuleEffect: UNPROVEN`). Test representative violations
before adopting changes. No command here writes the project or grants approval to merge.

Supported literal shapes are deliberately narrow. The trial requires exact root lock versions and a matching target.

* `perfectionist` supports eslint-plugin-perfectionist 2.10.0 to 5.14.0 with known line-length options.
  A named fragment must be directly imported and last in the exported array in eslint.config.js.
  Review spread partitions and import groups manually.
* `eslint` supports ESLint 8.57.0 to 9.39.5. Replacing an enabled no-new-symbol rule also checks BigInt.
* `stylelint` with `--lint stylelint` supports Stylelint 13.13.1 to 14.16.1 with the reviewed preset chain,
  postcss-scss and stylelint-scss. It scopes syntax and function checks to SCSS. Existing overrides, a legacy
  stylelint-a11y plugin or missing SCSS coverage require separate investigation. No adapter is generated.

For a blocked replacement, optionally set `"inspectPackages": ["editor", "@demo/picker"]`
in v3 targeted EDITS, including NATIVE_INTENT. Use one to three distinct npm
names. The equivalent offline replan option is repeatable `--inspect-package editor`.
Omit by default. Only enable with permission to read local project sources and
return relative paths and identifiers to the caller. The local scan has a
25-second budget and samples JS/TS files. It does not execute project code.
`replacementImpact` accompanies plans, held-provider conflicts, missing baseline artifact proof or evaluated
replan attempts. It never grants consent or changes the requested targets.
For three inspected packages the site list can include additional syntax forms.

| Package | Form | What to verify |
| --- | --- | --- |
| @tanstack/react-query | `POSITIONAL_ARRAY_KEY` | Check positional useQuery or fetchQuery calls before moving to v5. Keep the query key, function and options together. |
| axios | `REPLACE_REQUEST_HEADERS` | Inspect an interceptor that assigns an object literal to headers. Check caller headers on both versions and the Axios 1 typecheck. |
| @playwright/test | `PAGE_ACCESSIBILITY_SNAPSHOT` | Before moving to 1.57, identify which roles and names the assertion needs. A scoped ARIA snapshot cannot replace a full accessibility audit. |

These observations carry no version, failure or applicability verdict. They cover
direct imports and a few stable local bindings. Dynamic forms, indirect aliases
and uninspected files can hide uses. Detected tsconfig aliases suppress these
site forms. Check the owning lock and run the relevant assertions.

Read component sites and explicit JSX prop names as lower bounds. No prop
values or source bodies are included. A JSX site can include a `via` list
of up to four local hops, from package to caller, with relative
path, line and kind. Only sampled files and unambiguous relative names are
considered. No tsconfig resolution, module loading or runtime use is inferred.
Direct observations retain priority. After the ordinary 16 observations
per package fill up, up to four additional indirect sites per package can
fit within the existing 3,000-character site list. Check omissions at both
the parser and display levels. The scanner omits unresolved paths,
cycles and star-only exports. A `REEXPORT` hop follows a named re-export.
A `WRAPPER` hop follows a named exported function or constant arrow whose
only return is a single imported JSX element. The caller lists only explicit
same-name props followed through every wrapper. Computed or renamed values
do not establish forwarding. A caller spread clears the indirect prop list.
Check complex wrappers, spreads, package defaults
and indirect consumers separately, even with zero matches. UNKNOWN can include
useful partial observations. Review coverage and omissions before estimating effort.

Set `migrationCard: true` for local project observations and suggested checks
under `migrationCard.projectImpact`. This includes a local signed-cache lookup.
For exact npm transitions, check `transitions[].repairReview` if present.
`REVIEW_REQUIRED` reports a possible repair with source locations, original
hashes, rationale and a suggested check. Review the current files and lock
before acting. `UNKNOWN` covers incomplete evidence, including stale input.
`NOT_OBSERVED_IN_SCOPE` only describes this narrow check. None of these
statuses proves a build result, authorizes a codemod or changes a plan.
Older servers omit this field. No rule is added to the signed knowledge format.

- react-dom 18.3.1 to 19.0.0 checks direct imported render calls in the
  declaring workspace. This is lexical evidence only. Confirm client mounting,
  root lifetime, callbacks and hydration separately.
- TypeScript 5.8.3 to 5.9.2 checks a root single-file DOM case. A host may
  supply `DEPLOOM_MCP_TS59_LIB`, an absolute directory outside the project
  containing the official 5.9.2 lib files. The helper verifies the pinned
  digest of the 58 required declarations. No compiler is loaded from there.
  Use the pinned 6.0.3 parser and checker with the target declarations as a
  screening step. Rerun the real target compiler to verify a repair.
  The supported tsconfig.json has only `files` (one relative .ts path)
  and `compilerOptions` exactly as below. Files with imports, suppressed
  diagnostics or other errors are outside this check. Declared or locked
  @typescript/lib-* replacements disable this advice. The check assumes a
  clean install from the lock. Review whether a copy
  of the visible bytes may replace live sharing before changing code.

```json
{"target":"ES2022","module":"ESNext","strict":true,"noEmit":true,
 "lib":["ES2022","DOM"],"types":[],"skipLibCheck":false}
```

Set `migrationEvidenceMode: "ON_DEMAND"` only for authorized public-source
retrieval. See [Official migration evidence](OFFICIAL_MIGRATION_EVIDENCE.md)
for the bundled parser, source policy and budgets. For the ESLint 8.57.1 to 9.0.0
transition, a host may opt into a donor
recipe by setting `DEPLOOM_MCP_MIGRATION_RECIPE_PATH` to the canonical absolute
path of a file outside the project and `DEPLOOM_MCP_MIGRATION_RECIPE_SHA256` to its exact
digest. A missing or mismatched recipe is omitted. Check each offered
recipe part against the recipient before use and verify the final result
on the recipient. The server does not collect or publish recipes automatically.
