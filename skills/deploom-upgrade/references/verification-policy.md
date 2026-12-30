# Verification policy

Verify the accepted task in the authorized checkout with real commands and
targeted runtime checks. Keep completion, installation, project checks, runtime
and policy attainment separate. Neither `DRAFT_READY` nor an agent's final reply
proves any of those other states.

## Final-state evidence

Record each check's command, start/end, exit code, status, log and input hashes.
`manifests`, `lockfile` and `environment` identify installation inputs; checks
also bind relevant tracked `source`/configuration. Document paths and hashing
method. Unknown identity stays unknown.

1. Update manifests and lockfile, then perform the package manager's required
   **clean/frozen install** on that final state (`npm ci`, or the appropriate
   project equivalent). `npm install` can change the lockfile; it is not proof
   that a subsequent clean install succeeded.
2. Run bootstrap when required, typecheck, lint, build and project tests. Verify
   resolved target versions in all affected workspaces and inspect peer errors.
3. Run the runtime checks required by changed behavior and the user/protocol.
4. Audit exclusions and every changed declaration against decision records.
5. Audit the requested policy against the final installed state and complete
   intended scope. Exclusions matching the request alone do not prove Yellow,
   Green, security coverage or latest-compatible attainment. If no adequate
   policy audit is available, report policy `NOT_VERIFIED`.

A downgrade, resync install, manifest/lock/environment edit makes an earlier
clean-install result historical. Preserve it, but do not count it for the final
inputs. A source change similarly invalidates affected checks. Re-run only the
required checks invalidated by actual changes; do not repeat unrelated work.

## Targeted runtime checks

Use local data/mocks when available. A missing backend does not by itself prevent
a structural render/navigation check. If a required local check is impossible,
record the concrete limitation and `NOT_RUN`/`NOT_AVAILABLE` rather than PASS.

| Changed surface | Minimal useful checks |
|---|---|
| Router version or route hierarchy | Render representative nested routes and a deep link; check parent/child path matching or Outlet behavior, including a nonempty page and 404. Typecheck cannot detect every empty render. |
| Redirect or navigation APIs | Check destination, preserved query/hash and history Back/replace semantics. Compare with the previous behavior or explicit new requirement. |
| Route parameters | Preserve existing guards; valid, invalid and missing parameters follow the intended 404/error path without an unintended API call. Do not silently replace a format guard with unchecked params. |
| Storybook configuration/decorators | Read shared preview/config and global decorators; render at least one affected story with them active. Check router providers, parameters and hooks actually used by that story. `storybook:build` proves bundling, not execution of the decorator. |
| Widget/loader/API adaptation | Exercise the changed call with a small local mock for required arguments/behavior. Keep backend/payment E2E separately NOT_RUN when unavailable. |

Preserve current behavior unless change is authorized. A source grep can locate
obsolete API usage, but cannot establish runtime correctness by itself.

## Warnings and failures

- Trace a new warning to source/config/shared entry points before scanning all
  dependencies. Identify its package, import path, impacted scenario and severity.
  An absent export/provider warning requires investigation, even with exit 0.
- Do not call a warning "addon-internal", "pre-existing" or harmless without
  evidence. Compare a retained baseline log or the relevant baseline source;
  record unresolved attribution when neither is available. Size advisories are
  different from missing API warnings; do not silently equate them.
- Compiler failures can identify necessary annotations, exports or API repairs;
  they do not automatically prove that no compatible target exists. Replacing
  the compiler in an already changed tree is a version probe, not a baseline run.
- Keep every failure and successful repair. A wrapper launch error is an
  infrastructure/unknown result, not a failing project command. Tool status
  `completed`, an empty log and a copied duration are not substitutes for an
  observed command exit and criterion.

## Offline npm trials

When the local CLI is available, use `verify-trial` with a separate offline
cache and a reviewed request. For trusted ESLint inputs use `--lint eslint`.
Review any `--recipe` and `--repair-config` edits and obtain explicit consent
for the whole digest before `--install --approved-review`. Linters run project
code. Approval only covers disposable copies. Report install, compile, file
coverage and rule comparison separately. Name lost files, disabled or weakened
rules and changed options. A missing diagnostic is not evidence of repair.
A broken baseline leaves comparison unproven. Do not waive strict peer checks.

If npm rejects the original lock, keep the candidate results separate. Recheck
the original with `npm ls --package-lock-only --all` in a trusted, isolated
copy. Never silently replace the lock. For an unrelated lock delta, inspect
`verify-trial --review-lock-drift` before seeking approval. Check every
reported metadata field, production classification and held consumer.
A changed digest requires renewed approval.

For a specific advisory, pass `--advisory ID --package NAME --osv-dir DIR`
together with the trial options. Use a trusted, current local npm OSV cache.
For existing separate installs use `deploom-workspace compare-advisory BEFORE
AFTER` with the same selectors. Report the edition, platform, affected
instances and routes. Only REMOVED proves that the selected finding was
present before and absent after on this platform. Preserve unknowns, other
findings and any unresolved install or quality checks.

For installed npm workspaces use the comparison only on separate, stable
trees with the same member paths and names. Report each affected copy,
including member-local copies and hoisted copies with multiple parents.
Do not infer a minimal edit set, approval of overrides or workspace install
support from this comparison. For a root dev target that also supplies a
peer, review the unchanged peer range and both provider versions explicitly.
A trial approval covers the disposable checks only.

When a standalone trial or replan attempt has conflictChain, explain
the root owner, the rejected range and the found version. Trace any
peerConflict separately as an alternative considered by npm. Compare
attempts, including NPM_CONFLICT_PROVIDER additions. Treat these paths as
diagnostics only. Never infer a unique cause or permission to apply.
For NPM_CONFLICT_PARENT compare discovery.parentSearches with actual
attempts, including earlier companion upgrades. Report whether newer
parent versions retain the incompatible pin or need missing evidence.
NO_CACHED_PIN_REPAIR only covers this cached path. Check for nested
providers when a parent drops a peer requirement. Avoid forcing
a transitive override. If every examined version retains the pin, ask
the parent maintainer about a compatible adapter or assess replacement.
Prefer fewer extra roots and major changes, then check actual code impact.
For PROVIDER_VERSION_UNKNOWN check both paths and obtain provider evidence
before claiming an incompatibility. If cacheMiss names missing metadata,
check the operator's offline cache
and registry response variant. Keep offline mode and strict peer checks.

For incomplete npm locks, inspect artifact-gaps first. Get an independently
pinned snapshot from the operator outside the project. Never trust a digest
from a checkout or infer missing integrity from a cached file alone. Keep
the original lock untouched. For verify-trial review every changed override,
consumer, coalesced copy and held provider before agreeing to a new digest.
Preserve the Core hold in the report. Never infer permission to apply.

For an authorized local source review, repeat --inspect-package NAME on
replan for up to three packages. Check JSX props, spreads, re-exports and
indirect uses. A match does not establish runtime use or safe removal.
When replan supports --discover-related, distinguish newly suggested roots
and changed lines from the original goal. Report failures of the original
even if an alternative installs. For migration-help check deferred candidates,
unreadable paths and scan limits. Continue with the same transitions and
local state. A partial scan cannot prove absence. Use verify-less-edits only
for selected declarations with a trusted host toolchain. Treat UNPROVEN as
a request for manual inspection. Check application rendering separately.

When the installed CLI supports it, use deploom-workspace replan with
explicit exact options and a dedicated local npm cache. Show the original,
revised targets, additional owners or packages and unresolved peers. Exclude
a failed request by its request digest. Confirm the new scope separately.
Inspect verify-trial again before asking for approval. Never treat a ranked
option, scoped override replay or a sample of source code as acceptance.
Check the owner, physical provider, unchanged consumer and both versions
before requesting --review-patch-bindings. Report any missing coverage.
Use migration-help with explicit version pairs for React 19 or Vite 7 and
optional local diagnostics. Compare with baseline errors. Read the official
guide before any edits. Never execute commands in evidence or run a codemod
without separate authorization.

## TypeScript changes and measured alternatives

Only with permission to share a local directory with the MCP server, call
`diagnose_upgrade_failure` with `phase="typecheck"` and `typecheck_logs` instead
of a symptom or transitions. Provide `directory` containing baseline.log and
candidate.log, `baselineExit` and `candidateExit`. Use complete UTF-8 output of
the same tsc --pretty false check. Supply both absolute baselineRoot and
candidateRoot for different checkouts. Verify file coverage and versions.
Follow candidate log line numbers locally. Review likely causes, try the
smallest change in a copy and recheck after each group. Account for moved lines.

For explicitly authorized disposable npm trials use --compare-typescript CONFIG
on replan and verify-trial. Review both clean installs and compiler execution
before --install. Feed each saved verify-trial result to replan using repeated
--typecheck-result FILE. If incomplete, inspect nextReview. A change to the
preferred request does not override an exact target or approve installation.

## Status and authorization

Use `PASSED`, `FAILED`, `INCONCLUSIVE`, `NOT_RUN`, `NOT_AVAILABLE` for individual
checks. Summary states additionally allow `NOT_VERIFIED`. `PASSED` requires an
executed check, its criterion and evidence on the relevant final inputs. A waived
check remains not run. Project checks cannot stand in for runtime or policy.

Use already granted user authority for installs and verification. Respect real
client permissions and untrusted lifecycle-script restrictions; record any
suppressed scripts. Do not invent a new confirmation requirement from this file.
Never change global tooling or credentials without authorization.
