# Installed state and local source readiness

Stage C adds the read-only MCP tool `get_installed_state` and the module command:

```sh
python -I -B -m deploom_mcp.installed_diagnostics --json
```

Use the interpreter from the selected installed runtime. Omitting `--json` produces a short human-readable report. Optional `--osv-directory` and `--records-directory` select existing local caches; the command creates no directory. With no explicit OSV directory and no `DEPLOOM_MCP_OSV_DIR`, OSV is reported as `OSV_DIRECTORY_NOT_CONFIGURED`, matching the runtime's configured offline source rather than guessing a cache.

The npm CLI counterpart is `deploom diagnose [--json] [--client codex|claude|opencode]`. These additions require a runtime containing Stage C; this development change does not publish a new package. An older runtime is reported as `RUNTIME_DIAGNOSTIC_UNSUPPORTED`, without installing an upgrade.

## Contract

The JSON result has `schemaVersion: 1`, `kind: installed-state`, `authority: DIAGNOSTIC_ONLY`, and `readOnly: true`.

| Field | Meaning |
| --- | --- |
| `cli` | Version supplied by the active launcher or invoking CLI, explicitly labelled as caller context. Direct Python/MCP use can leave it unknown. |
| `runtime` | Actual interpreter, imported package location/version, matching distribution metadata, headless Core package version/pin and validated Core release-inventory hashes. |
| `runtime.installedSlot` | Version directory of this process's interpreter under `versions/<version>` or its `bin` directory. Null for other layouts. The CLI's `selection` identifies the requested profile. A running server may still use an older interpreter after a profile update. |
| `runtime.platformProfile` | Python's interpreter platform tag. A cross-compilation override yields `NOT_OBSERVED`. This field cannot establish native package compatibility. |
| `runtime.loadingSource` | `INSTALLED_WHEEL`, `INSTALLED_DISTRIBUTION`, `SOURCE_CHECKOUT`, `EDITABLE_CHECKOUT`, or an unconfirmed bundle. Source imports cannot pass installed-wheel acceptance. |
| `runtime.installOrigin` | Sanitized installer metadata: `OFFICIAL_RELEASE_URL`, `LOCAL_WHEEL`, `EDITABLE_SOURCE`, `VCS_SOURCE` or `UNKNOWN`; the observed archive digest is shown when valid. An exact official GitHub asset URL is the only URL eligible for output. Remote publication is always `NOT_CHECKED`. |
| `runtime.coreProductVersion` | The separate product/Desktop `VERSION` value. It is hash-bound but is not the headless Core package version. |
| `runtime.expectedPins` | Independent caller-supplied MCP/Core comparisons: `MATCH`, `MISMATCH`, or `NOT_SUPPLIED`. Inventory agreement alone does not establish an absent external expected pin. |
| `sources` | OSV and knowledge v1/v2/v3 plus activated v4 independently reverified from local bytes. A bad signature or OSV expiry cannot make another source disappear. |
| `selectedKnowledgeSnapshot` | Preferred usable v4, v3 or v2, with revision, signed-index SHA-256, corpus SHA-256 and signature domain. Null when absent or disabled by host policy. v1 remains visible as the legacy single-query fallback. |
| `knowledgeStates` | Prepared corpus is `NOT_OBSERVED`; live publication is `NOT_CHECKED`; local state is independently reported. |
| `knowledgePolicy` | Whether cached knowledge is enabled and mirror-only mode is active. Private snapshot configuration is reported without paths, scopes, keys or contents. |
| `sources.*.lastRefresh` | The latest recorded explicit attempt for this source, with Unix seconds in `attemptedAt` and the most recent known `lastSuccessAt` for the same cache roots. After recovery, `lastFailureAt`, `lastFailureReason` and an optional sanitized `lastFailureHttpStatus` describe the prior failure. A skipped edition retains its own attempt time. A policy denial does not count as a transport failure. History is operational and may be absent. |
| `nextActions` | Concrete actions for a missing/incompatible runtime, expiry, invalid signature, concurrent update, or failed refresh. Actions are suggestions, never executed. |

A verified local signed index establishes the identity and integrity of those cached bytes. It does not establish the publisher's current edition or a successful migration in the user's project. `INSTALLED_WHEEL` identifies the import origin and wheel metadata; it is not an independent signature of the entire interpreter or dependency closure. A locally built candidate wheel remains `LOCAL_WHEEL` even if its package version equals a release version. Credentials, query strings, arbitrary remote URLs and source wheel file paths are omitted. A manually assembled runtime without installer metadata has unknown origin; metadata alone cannot prove registry/public release availability. The release's installed-wheel gate remains necessary.

Public v2–v4 editions at revision 71 and above require a separately signed seven-day window. At the exact expiry timestamp they are expired. A retained authenticated window prevents falling back to an older timeless edition after expiry or damage. Legacy and private data can report `NOT_TIME_BOUNDED`. Neither the local `checkedAt` nor the history timestamp extends a publication window. To compare observations from the same schema use both revision and `sourceSha256`. Different revisions can contain the same reviewed data. The fixed r108 rollout baseline does not identify the current publisher. OSV has a separate seven-day expiry: the exact expiry boundary is stale. Its local database digest is checked; the OSV format does not carry the Ed25519 knowledge signature, and the report does not invent one.

## Refresh history and concurrent reads

An explicit `refresh_all` writes a bounded `last-refresh.json` receipt when its OSV cache directory exists. It stores only allowlisted statuses, stable reason codes, a timestamp, and a digest binding the selected OSV/records root pair. It stores no exception text, URLs, project names or credentials. Older/malformed receipts are untrusted operational history. A receipt for different cache roots is `NOT_APPLICABLE`.

A failed refresh can coexist with a verified usable v2/v3/v4 snapshot. An older client can omit history fields. Recheck a running MCP process separately from the CLI-selected interpreter. See [evidence boundaries](UPGRADE_EVIDENCE.md) before reporting success. Readiness always comes from fresh local signature and shard verification, never from the receipt. If a SQLite WAL/rollback journal is present, or the database changes during inspection, diagnostics returns `KNOWLEDGE_SNAPSHOT_BUSY` and asks the caller to retry after the update. Immutable read-only SQLite access creates no sidecar files.

## Read-only boundary

The diagnostic does not refresh caches, contact any URL, install dependencies, import/execute Core or project commands, recover client transactions, acquire the CLI installation lock, or change configuration. It never displays arbitrary environment variables, private scopes, direct URL credentials, refresh exception text or client configuration contents. The CLI starts only the selected installed interpreter with `-I -B` and bounded output/time. A pending activation transaction remains untouched.

The remaining project check is explicit: inspect recommendation conditions, then use the project's existing build/tests and affected user flows. `get_project_capabilities` advertises the diagnostic separately from planning/execution routes; discovery grants no execution authority. The restricted pilot tool set remains unchanged.

## Reproduction

From the MCP repository with its pinned Core and test dependencies:

```sh
python -B -m unittest discover -s tests -p test_installed_diagnostics.py
python -B -m unittest discover -s tests -p test_cache_status.py
python -B -m unittest discover -s tests -p test_cache_refresh_cli.py
python -B -m unittest discover -s tests -p test_project_capabilities.py
```

Development source-test imports are separate from release acceptance. The integrated Stage C user path must additionally be run from a built, non-editably installed wheel outside the checkout, using `-I -B` and no `PYTHONPATH`.
