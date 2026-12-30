# Deploom MCP — User guide

[Русский](USERGUIDE.ru.md) · [Product overview](README.md) · [Documentation](docs/INDEX.md) · [Latest release](https://github.com/levencode-labs/deploom-mcp/releases/latest)

This guide describes a **local MCP client + released wheel** workflow. It does not require Deploom Desktop, a source checkout, or a separate Core installation. First use a public/synthetic project; decide separately whether your private project and its dependency inventory may contact the configured services.

> **Release pinned in examples:** Deploom MCP **0.2.54**, including canonical Skill contract **2.0.51**. For newer releases, use the exact files and checksums from [GitHub Releases](https://github.com/levencode-labs/deploom-mcp/releases/latest) rather than mixing versions. Use these commands after the 0.2.54 wheel and its checksum manifest appear on the Releases page.

CLI 0.2.31 installs on Windows x64, Linux glibc x64/arm64 and macOS arm64. Host Python installation follows the wheel requirements below. Planning, lockfile review, installed-tree checks and project execution have separate evidence. The final-apply receipts cover specific native Windows standalone npm fixtures. Donor repair evidence requires checks on the recipient. Recovery covers owned preimages; external effects of package scripts require separate recovery.

## 1. Install the release

**Requirements:** Python `>=3.12,<3.15` is declared; **CPython 3.12 x86-64** is a practical starting point on Windows/Linux. Package dependencies (including native wheels) must be available from an approved Python index or offline wheelhouse. You also need the appropriate Node/npm toolchain to verify a JavaScript project later.

### Windows (PowerShell)

```powershell
$deploomHome = Join-Path $env:LOCALAPPDATA 'Deploom'
python -m venv "$deploomHome\venv"  # Use a Python 3.12 interpreter
$py = Join-Path $deploomHome 'venv\Scripts\python.exe'
$wheel = 'deploom_mcp-0.2.54-py3-none-any.whl'
$base = 'https://github.com/levencode-labs/deploom-mcp/releases/download/v0.2.54'
New-Item -ItemType Directory -Force "$deploomHome\downloads" | Out-Null
Invoke-WebRequest "$base/$wheel" -OutFile "$deploomHome\downloads\$wheel"
Invoke-WebRequest "$base/SHA256SUMS.txt" -OutFile "$deploomHome\downloads\SHA256SUMS.txt"
$entry = Get-Content "$deploomHome\downloads\SHA256SUMS.txt" | Where-Object { $_ -match ([regex]::Escape($wheel) + '$') }
if (-not $entry -or @($entry).Count -ne 1) { throw 'Missing/ambiguous wheel checksum' }
$expected = ($entry -split '\s+')[0].ToLowerInvariant()
$actual = (Get-FileHash "$deploomHome\downloads\$wheel" -Algorithm SHA256).Hash.ToLowerInvariant()
if ($actual -ne $expected) { throw 'Release checksum mismatch' }
& $py -m pip install "$deploomHome\downloads\$wheel"
if ($LASTEXITCODE -ne 0) { throw 'Installation failed' }
& $py -m pip check
& $py -c "import importlib.metadata as m; print(m.version('deploom-mcp'))"
```

If `python` is not the intended version, invoke your installed Python 3.12 binary explicitly. The release checksum verifies agreement with the publisher's `SHA256SUMS.txt`; it is **not** an independent signature. For Python dependencies, follow your approved index, certificates, and proxy rules.

### Linux (Python 3.12)

```bash
python3.12 -m venv "$HOME/.local/share/deploom/venv"
PY="$HOME/.local/share/deploom/venv/bin/python"
"$PY" -m pip install 'https://github.com/levencode-labs/deploom-mcp/releases/download/v0.2.54/deploom_mcp-0.2.54-py3-none-any.whl'
"$PY" -m pip check
"$PY" -c 'import importlib.metadata as m; print(m.version("deploom-mcp"))'
```

For a checksum-verified offline distribution to colleagues, see [Sharing with colleagues](docs/SHARING_WITH_COLLEAGUES.md). Published wheels bundle Core; editable source clones are for developers, not required for a first trial.

## 2. Install the optional Skill

The same versioned **`deploom-upgrade`** Skill supports different coding clients. The installer does **not** register MCP or alter a client's existing configuration.

```powershell
# Windows example, continuing from step 1
& "$deploomHome\venv\Scripts\deploom-install-skill.exe" --client codex --scope user --dry-run
& "$deploomHome\venv\Scripts\deploom-install-skill.exe" --client codex --scope user --verify
```

Choose `--client opencode` or `--client claude-code` instead when appropriate; use `--scope project --project /absolute/project/path` for a project-level installation. On Linux, invoke `$HOME/.local/share/deploom/venv/bin/deploom-install-skill` instead of the Windows `.exe`.

If an older installed Skill differs, back it up, inspect `--dry-run`, and use a documented explicit replacement flow (`--force --verify`) only after reviewing it. Avoid editing the installed hash-bound Skill files in place. Restart or start a new coding-client session and verify that the client loaded the intended Skill content.

## 3. Connect an MCP client

### Codex

Use the **absolute interpreter path** from the wheel environment, not an arbitrary system Python:

```powershell
codex mcp add deploom -- "$deploomHome\venv\Scripts\python.exe" -m deploom_mcp
```

Alternatively configure your existing `~/.codex/config.toml` according to your Codex version (preserving other entries):

```toml
[mcp_servers.deploom]
command = "C:/path/to/Deploom/venv/Scripts/python.exe"
args = ["-m", "deploom_mcp"]
```

See the [Codex integration notes](integrations/codex/README.md) and check `codex mcp --help` on your installed CLI. Do not disable the sandbox or broaden project trust just to make a test pass.

### OpenCode V2

Merge the following server entry into your **existing** OpenCode configuration; replace the path and keep all unrelated configuration:

```jsonc
{
  "mcp": {
    "servers": {
      "deploom": {
        "type": "local",
        "command": [
          "C:/Users/YOUR_USER/AppData/Local/Deploom/venv/Scripts/python.exe",
          "-m", "deploom_mcp"
        ],
        "environment": {
          "DEPLOOM_MCP_STATE_DIR": "C:/Users/YOUR_USER/AppData/Local/Deploom/state"
        },
        "disabled": false
      }
    }
  }
}
```

For Linux use the equivalent absolute `venv/bin/python`. Verify the configuration format for **your installed OpenCode version**; V1 and V2 differ. See [OpenCode integration](integrations/opencode/README.md).

### Other MCP-compatible clients

Configure a **stdio** server with command `/absolute/path/to/venv/python` and arguments `-m deploom_mcp`. Restart the client, inspect the actual MCP tools catalog and confirm there is no startup error. A terminal running `python -m deploom_mcp` expects protocol input; it is not a chat interface or website.

## 4. First request: plan only

Use a public/synthetic project first. Example agent request:

> Load `deploom-upgrade` and use the installed Deploom MCP. PLAN_ONLY, target Yellow. Do not change project files, install packages, commit, push or publish. Inventory workspaces; state actual plan coverage and selected mutable scope. Call `get_upgrade_plan` rather than only describing it. Report the real Blueprint path, proposal status, blockers and UNKNOWN evidence. Do not infer runtime success from planning.

A minimal direct request to `get_upgrade_plan`:

```json
{
  "project_path": "C:/projects/example-app",
  "target_level": "yellow",
  "min_lag_ok_pct": 80,
  "target_mode": "advisory",
  "objective": "minimum-change-to-policy",
  "deadline_seconds": 120
}
```

Use only the project-approved registry; the `registry` parameter takes a URL **without credentials**. Read the complete Blueprint, not only an agent summary. A proposal may have partial coverage, unresolved peers, candidate caps, incomplete evidence, or stale input identity.

### How to interpret the result

| Result or observation | What it proves |
| :-- | :-- |
| `PLANNING_ONLY` / `NOT_VERIFIED` | A plan was computed; no installation or project acceptance is established. |
| Feasible modeled assignment | Satisfies the represented constraints, **not** necessarily the real npm tree. |
| Lockfile-only success | The lock representation passed its declared checks; physical providers and runtime remain unobserved. |
| `npm ci`, `npm ls`, actual owner/provider checks | Evidence about a specific installed dependency tree, not a general application proof. |
| Build/tests/runtime gates | Only the checks actually executed, on the exact candidate and platform. |
| `UNKNOWN`, `PARTIAL`, `NOT_RUN` | Missing work or evidence must remain visible; never convert them to PASS. |

For npm workspaces, inventory and joint plans have different scopes. A held dependency, peer provider, or other owner's declaration cannot be changed just to make an independent plan look green. Use the [current execution support matrix](docs/GOAL_EXECUTION_SUPPORT.md) before requesting the host-authorized goal route.

### Pre-install checks in the source checkout

When npm rejects an upgrade, open `conflictChain` on the corresponding `deploom-workspace replan` attempt. Follow `requirements` to the owner and `peerConflict` to the alternative considered by npm. For `PROVIDER_VERSION_UNKNOWN` check the provider version first. Add `--discover-related` to search a dedicated local cache for related upgrades. Verify each proposal separately. [Trial limitations](docs/WORKSPACE_GOAL_REQUEST.md#read-a-failed-standalone-npm-trial).

The source checkout includes Skill **2.0.51**. The published wheel above still uses its own bundled Skill. With a scoped flat plan, compare `evaluatedTargetDeclarationCount` with `targetDeclarationCount` in `workspaceCoverage`. A root manifest can cover zero of many declarations. Reconcile all owners and peer providers before applying. If discovery is incomplete, inspect missing manifests locally.

`MALICIOUS_PACKAGE` takes precedence even with unknown severity. Follow `STOP_BEFORE_INSTALL`, verify the package identity and inspect its dependency path without running scripts. Remove or replace the affected version within the agreed scope and recheck the resolved tree.

In a compact flat plan, `targetAssessment.dependencyScope=DIRECT_DECLARATIONS` and `wholeTreeAudit=NOT_PERFORMED` describe the projection. Transitive packages can still have findings when `postPlanGoal=feasible`. Before reporting Yellow or Green, audit the final lockfile and check freshness against the requested policy. Distinguish locked versions from manifest minimums for ranges.

## 5. Authorize an upgrade separately

After reviewing the plan, give an explicit scope and authorization. Example:

> Apply only the agreed dependency changes in an isolated worktree. Preserve all unrelated manifests, lockfile relationships and source. Run a fresh install, verify actual dependency ownership/peer providers, execute the required project tests and runtime checks, and perform an independent final audit. Show changed files, results and missing evidence. Do not commit, push or release.

The agent-managed edit workflow and the explicit host-authorized MCP goal route are **not interchangeable**. `get_goal_plan`, `verify_goal_candidate`, and `apply_goal_candidate` have separate capabilities and evidence requirements; imported plans or agent prose do not grant write authority. See [Goal execution support](docs/GOAL_EXECUTION_SUPPORT.md).

## 6. Network and security

**Local stdio is not the same as offline operation.** The planner may contact npm registry endpoints and OSV (`api.osv.dev` by default), and optional reference sources. Sending a registry URL does not reroute OSV queries. A registry-backed advisory path may send package names and versions in requests. Check data policy before using private dependencies, and retain `UNKNOWN` if approved evidence sources are unavailable.

### Reading current-version vulnerability coverage

For a flat `get_upgrade_plan`, `summary.currentSecurityCoverage` counts direct declaration rows across the full plan. `assessedBySource` counts rows assessed by the npm OSV snapshot or the approved registry. `unknownByReason` groups the remaining diagnosed rows. `unreportedRows` counts rows without this evidence, including rows from older planners. A dependency's `evidence.currentSecurityEvidence` identifies the source and finding count when assessed. A count of zero is meaningful for that exact version and source. For a lockfile comparison, join both reports by package name **and exact version**.

Set `DEPLOOM_MCP_OSV_DIR` on the MCP host to use a local snapshot. `DEPLOOM_MCP_PUBLIC_NAMES` is a comma-separated list of independently confirmed public npm names. `DEPLOOM_MCP_PRIVATE_SCOPES` lists private scopes such as `@internal`. A private scope takes precedence. For a registry dependency in a private scope, enable restricted mode and set the approved corporate metadata URL before starting the plan. Metadata access and advisory fallback have separate permissions. A ready snapshot can lack evidence for a particular package, version or severity.

For a project that uses the public npm registry, the planner can confirm an exact package name and version from the anonymous metadata it already obtained from `https://registry.npmjs.org`. A fresh local OSV snapshot with no entries for that package can then report zero known findings. The row records `publicIdentitySource: NPM_PUBLIC_PACKUMENT`. This works with existing OSV snapshots and requires no Nexus configuration or manually maintained public names. If the metadata cannot establish the public version, the row keeps `PUBLIC_PACKAGE_UNCONFIRMED`. If the published version exists but the lockfile cannot be matched to its artifact, the row reports `LOCKED_PUBLIC_ARTIFACT_UNCONFIRMED`. These checks establish advisory coverage for the public package version. Verifying the installed files is a separate operation.

To allow the corporate registry to receive unresolved names, including private ones, configure the MCP host as shown below. All three URLs refer to the same operator-approved HTTPS registry base. DepLoom uses its npm bulk advisory endpoint only for unresolved exact pairs. A missing package key, failed request or unusable advisory leaves the pair unknown.

```text
DEPLOOM_MCP_DISABLE_EXTERNAL_EVIDENCE=1
DEPLOOM_MCP_ALLOWED_PROJECT_REGISTRY=https://nexus.example.invalid/repository/npm-group
DEPLOOM_MCP_REGISTRY_ADVISORY_SOURCE=https://nexus.example.invalid/repository/npm-group
DEPLOOM_MCP_CORPORATE_ADVISORY_SOURCE=https://nexus.example.invalid/repository/npm-group
```

From the Python environment containing the MCP wheel, run `python -m deploom_mcp.coverage_diagnosis <path-to-result.json>` to inspect a saved flat Draft. Keep its original `plan.json` beside it. The report checks the plan SHA-256 and returns aggregate reasons without listing package names. Use `--focus <name>` to inspect one declaration. To replay an earlier unknown, provide `--snapshot-dir <directory>` with the same installed edition and the original `DEPLOOM_MCP_PRIVATE_SCOPES` and `DEPLOOM_MCP_PUBLIC_NAMES` values. Replay reasons are reported separately from recorded evidence. `--inventory <canonical-yarn-inventory.json>` counts the intersection of distinct name/version pairs. Inventory membership alone does not establish an advisory response.


**Remote Streamable HTTP** is documented in [HTTP deployment](docs/HTTP_DEPLOYMENT.md). It has no built-in user authentication or per-user project-path isolation. For remote access, require a TLS/authenticated gateway, least-privilege mounts, separated instances for untrusted users, and appropriate resource/process controls. The `project_path` refers to the server's filesystem, not the client's machine.

For proxy and registry problems, see [System proxy](docs/SYSTEM_PROXY.md) and the project's current data-policy documentation. Never silently fall back to an unapproved public registry or advisory endpoint.

## Troubleshooting

- **MCP not visible:** inspect the exact Python path, installed package version, client config and stderr, then restart the client.
- **Skill not loaded:** install/verify the Skill *and* connect MCP; these are separate steps.
- **Registry / certificate / proxy failure:** keep incomplete evidence `UNKNOWN`, fix the approved route, and retry with a bounded deadline.
- **Monorepo partially covered:** report which owners/workspaces were not planned; do not assert full-tree acceptance.
- **Planner returns a proposal:** verify the actual candidate with fresh package-manager and project checks before accepting Yellow/Green.

[Documentation index](docs/INDEX.md) · [Current release](https://github.com/levencode-labs/deploom-mcp/releases/latest)

## Follow a recommendation to its evidence

Call `get_shared_migration_knowledge_batch` with exact package/from/to/manager tuples. Read `matchingRecordCount`, `matchingCount`, `deduplicatedCount` and `omittedCount` together. Different actions or tested transitions stay distinct; matching words do not establish equivalence. Copy a result row's `evidenceRequest` into `get_shared_migration_evidence`, then add either `record_id` or `recommendation_id`. With neither selector, page the whole query using `pagination.nextOffset`, including omitted recommendations. A changed local edition returns `snapshot-changed` instead of silently switching the evidence.

`project_path` is optional on both tools and reuses local capability discovery. Confirmed or contradicted manager observations carry their input digest; unverified semantic conditions remain unknown. `fixture-behavior` and exact matches remain advisory. Follow `nextProjectCheck` and the full `verification` list before accepting a project. A retained-input digest is not a locally available archive, source tree or full manifest. Read [the complete contract and limits](docs/stage-c-knowledge.md), and use `get_installed_state` when runtime or data readiness is unclear.

## Read-only runtime and cache diagnostics (Stage C)

Call MCP `get_installed_state` with no arguments, or run `python -I -B -m deploom_mcp.installed_diagnostics --json` with the installed interpreter. For npm installations use `deploom diagnose --client codex --json` (`claude` and `opencode` are also supported). These additions require a Stage C runtime; older runtimes report unsupported diagnostics explicitly. Check versions/Core pin and `INSTALLED_WHEEL` origin, then selected knowledge revision/signature, and OSV freshness separately. A failed `lastRefresh` does not invalidate a reverified local snapshot. `published: NOT_CHECKED` does not establish live publication. After reading recommendations and evidence, check their conditions and run the recipient project's normal checks. [Full contract](docs/STAGE_C_INSTALLED_STATE.md).
