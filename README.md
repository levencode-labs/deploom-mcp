<div align="center">

<img src="assets/product-hero.jpg" width="1200" alt="Levencode Labs Deploom MCP — explainable upgrade tools and Blueprints for coding agents" />

# Deploom MCP

**Explainable dependency upgrades for coding agents.**

[Levencode Labs](https://github.com/levencode-labs) · [Русский](README.ru.md) · [User guide](USERGUIDE.md) · [Documentation](docs/INDEX.md) · [Releases](https://github.com/levencode-labs/deploom-mcp/releases)

</div>

Deploom MCP connects a headless dependency-planning engine to MCP-compatible coding agents. It helps make upgrade scope, version choices, compatibility constraints, and missing evidence explicit, so an agent can act on a structured plan instead of guessing what an update means.

The published wheel bundles the **exact pinned [Deploom Core](https://github.com/levencode-labs/deploom-core)**, schemas, the canonical `deploom-upgrade` Skill, and a pinned TypeScript parser for read-only JS/TS analysis. A trusted Node.js executable is required for syntax analysis. Electron/Desktop and a separate Core checkout are not required to use the wheel.

## Quick start

1. [Install the MCP server and Skill together](https://github.com/levencode-labs/deploom-npm#quick-start), or [install the wheel](USERGUIDE.md#1-install-the-release) and [connect your MCP client](USERGUIDE.md#3-connect-an-mcp-client).
2. Restart the client and open a branch of an npm project with Vite and a `package-lock.json`.

> Use the deploom-upgrade skill. Plan an upgrade of vite to the latest compatible patch in its current minor line. Show the exact versions, files and checks. Keep the project unchanged while planning.

When the scope is right, ask the agent to apply the agreed blueprint in your branch, verify the installation and peer dependencies, and run the project's usual checks. Review the manifest and lockfile diff, the installed version and the check results. Optionally ask for a vulnerability audit with unknown coverage called out.

For a blocked React upgrade, [review the peer constraints](docs/WORKSPACE_GOAL_REQUEST.md#read-only-react-peer-review) before approving more packages. The local host can [replay npm lock changes](docs/LOCK_DRIFT.md) and [compare ESLint, Stylelint or Vitest coverage](docs/CHECK_COVERAGE.md). These diagnostics never grant permission to apply an update.

With explicit `inspectPackages`, JSX sites can include paths through local named re-exports and simple wrappers. A direct public Pages knowledge read can retry one HTTP 503 within its original budget.

MCP 0.2.54 bundles Core 0.1.27 at revision `acae4bf33827` and Skill 2.0.51. See [upgrade failure diagnosis](docs/FAILURE_DIAGNOSIS.md) for troubleshooting, [typed applicability](docs/typed-knowledge.md) for the optional v4 knowledge edition and [diagnostics](docs/diagnostics.md) for local checks. Download the [published wheel and release manifest](https://github.com/levencode-labs/deploom-mcp/releases/tag/v0.2.54).

The 0.2.55 candidate includes Skill 2.0.52 and distinguishes root lock selectors from nested copies and workspace members. See [local checks](docs/typed-knowledge.md) for the limits of these hints.

## What you get

- **Route discovery:** `get_project_capabilities` reads local project inputs and reports supported routes and missing host settings without network or command execution. It grants no execution authority.
- **Goal-based workspace planning:** `get_upgrade_plan` accepts a concise v3 scope and exact target, binds inventory and selects bounded candidates. Explicit v2 remains available. See [the contract](docs/WORKSPACE_GOAL_REQUEST.md).
- **Planning:** `get_upgrade_plan` returns an inspectable Upgrade Blueprint with authorized scope, target authority, proposed choices, conflicts, and remaining unknowns.
- **Explanation:** `evaluate_assignment` and `explain_conflict` inspect an existing decision and its evidence; they do not silently re-solve or execute an alternative migration.
- **Workspace visibility:** dedicated inventory and bounded joint-planning paths have their own coverage and authority limits. An observed workspace is not automatically an executable workspace migration.
- **Optional Skill:** `deploom-upgrade` describes a disciplined agent workflow: preflight, plan, optional isolated changes, project checks, and evidence report.
- **Separate execution route:** explicitly authorized standalone npm goals can use isolated verification and final checkpoints subject to the [documented support matrix](docs/GOAL_EXECUTION_SUPPORT.md). Imported plans do not confer execution authority.

**`PLANNING_ONLY` is not a successful upgrade.** An npm exit code, lockfile-only result, installed dependency tree, project tests, runtime checks, and final policy audit provide different kinds of evidence.

## Disable shared cache updates

Set `DEPLOOM_MCP_LOCAL_CACHE_ONLY=1` in the MCP server's environment and restart the client. DepLoom reads its verified local records or the bundled examples and skips GitHub cache updates, including manual refresh in a CLI with the same environment. Offline OSV coverage depends on the local edition and its expiry. Package installation and registry operations requested by a planning tool have separate network requirements.

If the OSV snapshot has a coverage gap, the planner can send a package name and exact version to npm's Bulk Advisory endpoint only after verifying the version against anonymous public npm metadata. A completed zero-finding assessment needs no second query. Set `DEPLOOM_MCP_PUBLIC_ADVISORY_FALLBACK=0` to disable those public advisory requests.

For private dependencies, configure `DEPLOOM_MCP_PRIVATE_SCOPES` and the approved corporate registry as described in the [user guide](USERGUIDE.md#6-network-and-security). `DEPLOOM_MCP_DISABLE_EXTERNAL_EVIDENCE=1` selects restricted evidence sources; without `DEPLOOM_MCP_RECORDS_MIRROR_ONLY=1`, it also disables shared-knowledge reads. None of these flags is a system-wide network sandbox for npm, installation scripts, or project commands.

## Transport

For HTTP/container use, see [Streamable HTTP deployment](docs/HTTP_DEPLOYMENT.md). The default local transport is **stdio**. **Remote HTTP has no built-in user authentication or per-user project isolation**; do not expose it without an authenticated gateway and least-privilege isolation.

## Develop from source

Python **`>=3.12,<3.15`** is declared; **Python 3.12** is the recommended first-test interpreter. Native Windows and Linux use platform-specific wheels for some dependencies.

```bash
git clone https://github.com/levencode-labs/deploom-mcp.git
cd deploom-mcp
git submodule update --init --recursive
python -m venv .venv
# Activate the venv or invoke its Python explicitly:
python -m pip install -e .
python -m deploom_mcp
```

For a local wheel with the same parser as the release, run `python typescript_bundle.py` before `python -m build`. Pass `--tarball` with the pinned npm artifact for an offline build. The release sdist already includes the parser, package metadata and license notices.

The last command starts the stdio protocol server. For reproducible installed-wheel trials, follow the [user guide](USERGUIDE.md), not an editable source install. The Core gitlink is pinned and must not be rewritten as part of a cosmetic/docs change.

## Explore

| Area | Where to start |
| :-- | :-- |
| Installation and first request | [User guide](USERGUIDE.md) · [Руководство](USERGUIDE.ru.md) |
| Technical contracts | [Documentation index](docs/INDEX.md) |
| Agent workflow | [Canonical Skill](skills/deploom-upgrade/SKILL.md) |
| Execution/evidence limitations | [Goal support matrix](docs/GOAL_EXECUTION_SUPPORT.md) |
| Remote transport and security | [HTTP deployment](docs/HTTP_DEPLOYMENT.md) |
| Sharing an installation | [Colleague guide](docs/SHARING_WITH_COLLEAGUES.md) |

DepLoom MCP, its first-party schemas and the deploom-upgrade Skill are licensed under the [Apache License 2.0](LICENSE).

Download MCP and the matching checksums from [GitHub Releases](https://github.com/levencode-labs/deploom-mcp/releases/latest). For supported npm upgrades, [request a snapshot-bound patch and migration card](docs/WORKSPACE_GOAL_REQUEST.md#manifest-edits-and-migration-cards), then verify the resulting project.

## Distinct migration advice and evidence (Stage C source)

The local knowledge tools expose deterministic recommendation groups, source counts, explicit truncation, and snapshot-bound evidence pages. Exact transition matching, reviewed evidence level and recipient applicability stay separate. An optional explicit project path observes the local package manager; semantic conditions still require project verification. Use `get_installed_state` for read-only runtime/data diagnostics. See [the knowledge guide](docs/stage-c-knowledge.md). These changes belong to the separate Stage C source PR; they do not imply a new published package.

## Installed-state diagnostics (Stage C)

Use MCP `get_installed_state` or CLI `deploom diagnose --json` with a Stage C runtime. The diagnostic reports the actual runtime and Core pin, verifies local OSV/v1/v2/v3 separately, and distinguishes a failed refresh from a still-usable verified cache. If active versions differ, select a profile with `--client codex|claude|opencode`. It does not refresh data or change the environment. [Contract and limits](docs/STAGE_C_INSTALLED_STATE.md).
