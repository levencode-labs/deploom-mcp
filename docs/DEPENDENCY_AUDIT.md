# Read-only dependency audit

## YELLOW after a Yarn Classic upgrade

The standard MCP server exposes `audit_upgrade` for one standalone Yarn Classic
project. The HTTP pilot allowlist is unchanged. The fixed thresholds are no
Critical packages, at most one High package, and 80% of direct declarations
within twelve months. Use a separate route for workspaces and custom policies.

```json
{
  "project_path": "/absolute/path/to/app",
  "registry": "https://registry.example.invalid",
  "source": "live",
  "approved_version_lines": {"build-tool": [3]},
  "allow_latest_in_approved_lines": true
}
```

Use full local paths for the project and snapshot. Links, reparse points,
mapped drives and Windows short-name aliases are rejected.

Live mode uses the existing isolated audit worker. The host must opt in with
`DEPLOOM_STANDALONE_AUDIT_EGRESS_REGISTRY` set to the exact approved HTTPS
registry. This sends inventory and queries publish dates. Restricted hosts,
scoped routes without metadata authorization and missing evidence must remain
unverified. Do not change host policy to obtain a result.

For offline comparisons use `source=snapshot`. The host supplies a trusted,
read-only Core Yarn inventory audit directory in `DEPLOOM_MCP_AUDIT_SNAPSHOT_DIR`
and pins its two files with `DEPLOOM_MCP_AUDIT_SNAPSHOT_SHA256`, the lowercase
SHA-256 of the bytes of `manual-audit.json`, one NUL byte, then the bytes of
`yarn-inventory-npm-audit.json`. Obtain this pin from a trusted collection process.
The client cannot select paths. The worker matches project inputs and registry,
reconstructs lock attribution and preserves the original 24-hour age limit.
Snapshots are historical evidence. There is no network fallback.

`postUpgradeAssessment` explains the gaps. A FAIL can return a ready
`followup.nextCall` for the agent to invoke. The call restricts mutable packages
to relevant direct parents or lagging declarations intersected with explicitly
approved major lines. The opt-in above is only for latest-compatible intent.
Keep it false for holds, exact targets or unknown intent. Review the proposed
assignment, re-audit after a lock change, and stop if there is no progress.
The tool never installs or edits.
If inline details are clipped, inspect the referenced full audit first.

## Verify the effect of one direct parent before editing the project

Use `verify_parent_upgrade` on an isolated copy prepared with the approved Yarn
Classic resolver. Copy the original manifest, lock and matching configuration.
Pin just the selected declaration to a higher stable release. Refresh the lock
in the copy with scripts disabled, only when authorized. Never run this step in
the original project. Do not copy secrets into a shared output directory.

```json
{
  "project_path": "/absolute/path/to/app",
  "candidate_project_path": "/absolute/path/to/trial",
  "parent": "build-tool",
  "target_version": "3.2.1",
  "registry": "https://registry.example.invalid",
  "source": "live"
}
```

The same routing rules and per-audit deadline apply to both inputs. Live mode
queries both inventories. For offline use set the baseline variables above and
provide a second trusted Core evidence pair through
`DEPLOOM_MCP_CANDIDATE_SNAPSHOT_DIR` and `DEPLOOM_MCP_CANDIDATE_SNAPSHOT_SHA256`
using the same digest format. Both audits must match their respective inputs
and the registry. Neither input can refresh the age of the other.

The tool compares High/Critical package names, affected versions and direct
parents. It checks just one manifest change, unchanged configuration and shared
lock selectors, and consistent metadata for the same package version. Aliases as
the selected parent, unrelated lock churn and incomplete path evidence require
manual review. Results apply to the supplied locks. The server does not attest
how the resolver produced them, run scripts or modify the project.

| Finding status | Meaning |
| --- | --- |
| `STILL_VIA_PARENT` | Affected versions are still reachable through this parent. |
| `OTHER_PARENTS_REMAIN` | This parent no longer leads to the finding. Other paths remain. |
| `NOT_FOUND_IN_CANDIDATE` | No affected version of this package is reported in the candidate and the original affected versions are absent. |
| `UNKNOWN` | Evidence is insufficient or disagrees. Do not credit a fix. |

Check `newViaParent` even if global totals are unchanged. Also review
`newOrEscalatedHighCritical`, the independent YELLOW result in `candidate.status`
and both audit artifacts. `TARGET_FINDINGS_CLEARED` covers the selected parent's
transitive findings only. It grants no permission to apply or release.

## Plan and verify a shared finding

For a standalone Yarn Classic lock, `audit_upgrade` lists complete transitive
groups in `followup.sharedFindings` when the severity exceeds a YELLOW limit.
Use `plan_parent_group` with a package from that map. The following example
permits upgrades to the linter and plugin, an optional removal of obsolete
development types, and one required development addition.

```json
{
  "project_path": "/absolute/path/to/app",
  "registry": "https://registry.example.invalid",
  "source": "snapshot",
  "node_version": "22.14.0",
  "finding": "postcss",
  "approved_version_lines": {"stylelint": [14, 15], "stylelint-selector-no-empty": [1]},
  "approved_dev_removals": ["@types/stylelint"],
  "dev_additions": {"postcss": "8.5.35"}
}
```

All affected parents must move or have explicit permission for dev removal.
Other unlisted declarations stay fixed. Include permitted companion upgrades
if a held peer blocks the group. The Core Z3 solver minimizes removals, then
changes, then prefers newer stable releases within approved lines in package
name order. It checks Node engines on new versions, peers involving the group
and ordinary and optional dependencies on group providers. Requiring a common
provider is conservative. Yarn can otherwise select a nested copy. Other
existing peer conflicts and transitive placement require separate checks.

Planning uses the same host's anonymous `get_upgrade_plan` registry cache
(up to 24 hours, matching registry and transport context, no implicit fetch).
Populate it for all current declarations and proposed additions through an
authorized planning run. For additions use an isolated manifest containing
those declarations. A missing, stale or mismatched entry requires a refresh.
The solver supports up to 256 original roots, 16 names in scope and 1024
version choices in total. BLOCKED refers to the supplied scope and available
candidates. UNKNOWN is inconclusive. Neither permits widening the scope.

A PROPOSED result includes `verification.arguments`. Review the edits, then
prepare an isolated trial as above. Pass the arguments with the trial path as
`candidate_project_path` to `verify_parent_group`. The source digest detects
a changed baseline. Verification independently audits both locks using the
live or snapshot settings described above. It checks the supplied edits,
not the authenticity of a caller's claim that the solver selected them.
The planning cache never counts as audit evidence.

Read `targetStatus` for the shared finding, `findings` for other affected paths,
`newViaParent` for regressions and `candidate.status` for YELLOW. A successful
target fix can leave other High packages. `PLAN_REMAINING_GAPS` returns the
remaining High/Critical packages and their direct parents in `remainingFindings`.
Recheck the application and all existing gates before any authorized edit.

## General audit (opt-in server)

Run the audit-enabled server with the same interpreter/environment as MCP:

```sh
python -m deploom_mcp.audit_server
```

This entry point adds `audit_dependencies` to the standard MCP tools.
Keep the frozen experiment on its original commit and tool list.

## Request

```json
{
  "project_path": "/absolute/path/to/project",
  "package_manager": "auto",
  "registry": null,
  "deadline_seconds": 120,
  "include_lag": false,
  "lag_months": 12,
  "use_system_proxy": null,
  "output_dir": "/absolute/path/outside-the-workspace"
}
```

System proxy usage follows the optional `use_system_proxy` parameter or
`DEPLOOM_MCP_USE_SYSTEM_PROXY`. Explicit false overrides an env true; default
is false. The native npm/Yarn subprocess inherits proxy environment only when
enabled; explicit project proxy settings remain. See [SYSTEM_PROXY.md](SYSTEM_PROXY.md).

`package_manager` is `auto`, `npm`, `yarn-classic` or `yarn-berry`. An explicit
value must agree with the canonical inputs. pnpm, mixed npm/Yarn lockfiles,
missing locks, contradictory `packageManager` and unsafe output paths fail
closed. The operation never creates a missing project lock by installing or
resolving dependencies. Deadlines are finite, 5–600 seconds.

A member path resolves to the owning lockfile root; the response explicitly
reports the root and discovered manifests. The requested member must belong
to that workspace. This is a **root-scope audit**, not a filtered member audit.
Unsupported local dependencies, unresolved canonical Yarn edges, skipped
workspace symlinks and changed source inputs remain visible as incomplete
coverage. No joint workspace upgrade assignment is computed.

## Package-manager paths

| Project | Audit engine | What is and is not preserved |
| --- | --- | --- |
| npm | `npm audit --json --package-lock-only --ignore-scripts` | Existing npm lockfile in an isolated copy. No `node_modules` interpretation or physical install proof. |
| Yarn Classic | npm audit over Core's synthetic exact-version inventory from `yarn.lock` | No `npm install`, bridge re-resolution, or tarball download. Package/version evidence is retained; synthetic paths are not installation paths and fixes are not evaluated. |
| Yarn Berry | `yarn npm audit --all --recursive --json` | Native all-workspace/direct+transitive registry audit. Yarn 4 uses `--no-deprecations`. Prepared Yarn Berry must already be on PATH. |

Core's existing `manual_dependency_audit.py` supplies canonical Yarn inventory,
manifest interpretation and optional publication-date lag. No second solver
or independent Yellow/Green policy evaluator is introduced. The wrapper
strictly validates native JSON/NDJSON, separates units and keeps incomplete
security evidence from looking like zero findings.

## Read-only and network boundaries

A host with `DEPLOOM_MCP_DISABLE_EXTERNAL_EVIDENCE=1` rejects standalone audit
requests before launching npm or Yarn, including requests that provide a
registry URL. Use the host-only exact-candidate audit with an approved registry
and verified egress policy when private auditing is authorized. See
[NPM_WORKSPACE_INVENTORY_V1.md](NPM_WORKSPACE_INVENTORY_V1.md#audit-the-exact-resolver-candidate).

The source checkout is read only. A fresh private snapshot contains manifests,
canonical locks and a declarative subset of registry/auth/TLS configuration.
All native commands run there. The only commands allowed are npm/Yarn version
probes, native audit and optional `npm view` queries for lag. **No install,
`audit fix`, package script, project `yarnPath`, or project Yarn plugin runs.**
The wrapper checks hashes of the bundled Core inventory before invoking it.

Audit sends package names and versions to the **effective configured audit
registry**, as native npm/Yarn do. An explicit `registry` overrides it;
credentials in URLs, query strings and fragments are rejected. The wrapper
does not retry failed audits on another registry. For standalone audits with
npm scope mappings or Yarn Berry `npmScopes`, the request must supply an
explicit `registry` matching the host's
`DEPLOOM_STANDALONE_AUDIT_EGRESS_REGISTRY`. Without that match the audit stops
before launching the CLI and reports `UNKNOWN`. The complete inventory is
audited against that one host-approved endpoint. The report identifies the
selected endpoint and records `registry.auditSource=HOST_APPROVED_EXPLICIT`.

For this scoped path, the trusted native Node CLI is restricted to its audit
POST routes at the approved endpoint. Redirects and unapproved requests fail
closed. Proxy routing and `include_lag=true` are unsupported for this path.
The request guard does not replace OS-level egress controls.

For a trusted audit gateway with an explicit coverage contract, set
`DEPLOOM_AUDIT_COVERAGE_REGISTRY` to the exact audit registry URL and pass
that URL explicitly. The gateway may return
`X-DepLoom-Advisory-Coverage: complete-v1` on a successful bulk response
only after confirming coverage for every requested package and version.
Missing confirmation leaves security `UNKNOWN` even if the native command
exits zero. This is a gateway attestation. Its accuracy depends on the
gateway and its advisory source. The mode requires a direct connection.
After a successful bulk response, npm can fetch package metadata at the same
registry to calculate the impact of reported findings.
For npm exact-candidate audit, policy and delivery also require the
coverage evidence while the setting is enabled.

Project/user npm
registry credentials and declarative Yarn registry/auth settings are used
only in the disposable snapshot and removed afterward. Credentials are
redacted from retained evidence; configuration that executes code or filters
away advisory classes is not forwarded. CA/client-certificate paths may
require host configuration; missing credentials or inaccessible endpoints
remain errors, not clean audits. Native tooling itself must be trusted.

The async runner kills the entire worker/native process tree on timeout or
cancellation. Private snapshots are removed even on exceptions. Only sanitized
bounded evidence persists under a unique managed `audits/<run-id>/audit.json`,
outside the whole canonical workspace. Tool annotations are read-only to the
project and open-world because registry requests occur.

## Result semantics

`ok=true` means a structured report was obtained, not that dependencies are
safe. `status=COMPLETE|INCOMPLETE|ERROR` describes evidence collection.

- `security.verdict=FINDINGS`: known advisory evidence exists.
- `NO_KNOWN_FINDINGS`: a recognized complete response reported no findings for
  the captured lockfile inventory. This is not an exploitability/security guarantee.
- `UNKNOWN`: evidence/coverage failed or changed. Available observed findings
  are retained, but incomplete evidence is not replaced with zero counters.

`auditExitCode` and `workerExitCode` are independent. Native exit 1 with valid
findings is not a process/infrastructure failure. Empty/malformed/unknown JSON,
auth/network errors, contradictory counters and truncated native output cannot
become a successful clean scan. One narrow exception is Yarn 4's native
`--json --no-deprecations` successful *empty* output: only a verified Yarn 4+
command with exit 0, empty stdout **and** empty stderr counts as
`YARN4_NATIVE_EXIT_ZERO_NO_JSON`; the observed registry-503 negative control
must remain UNKNOWN. An empty npm response is never a clean result.

Counts separately expose unique advisories, affected package records and, when
provided by npm, reported node counts. Yarn Classic inventory entries represent
package/version pairs, **not physical nodes**. These quantities must not be
added together. Full findings remain in the artifact when the compact response
is clipped; counts and uncertainty survive, with `requiresArtifactRead=true`.

The report does **not** assert installed-tree equivalence, manifest/lock
synchronization, runtime correctness, exploitability or Yellow/Green closure.
An audit of the current lock is not verification of a proposed upgrade.

### Optional lag

`include_lag=true` uses the existing Core publication-date check. It reports
manifest-declared version semantics (including a range's version token), **not
necessarily the installed/resolved version**. Lag coverage and security
coverage are separate. No automatic policy PASS is derived from the data.

## Tests

`test_dependency_audit.py` covers parsing, malformed errors, deduplication,
manager/lock disagreement, input validation, output clipping, secret redaction
and command restrictions. `test_audit_stdio.py` exercises the actual opt-in
server and its two advertised tools.

The `audit-native` workflow provisions trusted Node/npm and Yarn 4.9.2 outside
all target projects, builds and installs the wheel outside checkout, then runs
`test_audit_native.py`: real npm, exact Classic inventory, native Berry,
positive clean controls and registry failure against a localhost HTTP fixture.
It verifies unchanged source bytes, no project install/script execution and
no dependency tarball fetch. These are engineering fixtures, not a migration
benchmark or measurements of product speedup. Core and Skill release pins stay
unchanged. Older Berry output shapes have parser fixtures; a native CLI matrix
beyond the recorded versions is not claimed.

## Upstream command documentation

- npm audit: https://docs.npmjs.com/cli/v11/commands/npm-audit/
- Yarn audit scope/options: https://yarnpkg.com/cli/npm/audit
- Yarn configuration: https://yarnpkg.com/configuration/yarnrc/
