# Compare and verify npm transitive repairs

Run this host command from an installed DepLoom MCP wheel. The qualified
profile runs Node 24.18.0 and npm 11.16.0 on Windows or Linux, with lockfile
v3, ordinary npm workspaces and exact packages from https://registry.npmjs.org.
Provide a warmed npm cache outside the workspace and the evidence directory.
The resolver and frozen install use the cache offline with lifecycle scripts disabled.

```text
python -m deploom_mcp.workspace_transitive compare PROJECT STATE PLAN --cache CACHE --expected-plan-sha256 PLAN_SHA
python -m deploom_mcp.workspace_transitive verify STATE --kind parent --cache CACHE --expected-plan-sha256 PLAN_SHA --approve CANDIDATE_SHA
python -m deploom_mcp.workspace_transitive recover STATE RECOVERED --kind parent --expected-plan-sha256 PLAN_SHA
```

Use canonical absolute paths. STATE starts absent. RECOVERED must be an absent
sibling of STATE. PLAN_SHA is the SHA-256 of the exact approved JSON plan.
For `verify`, use the `approvalSha256` of the selected admissible row from
`comparison.json`. The host is responsible for approving the plan's app
commands and reviewing their scope before running them.

The plan is a JSON object with the following fields.

- `schemaVersion` is 1 and `registry` is `https://registry.npmjs.org`.
- `sourceSnapshotKey` comes from Core's `source_snapshot_fingerprint`, and
  `inventoryDigest` from MCP's `observe_npm_workspace`.
  `rootManifestSha256` and `lockSha256` hash the exact preimage root files.
- `toolchain` holds `nodeSha256` and `npmCliSha256` from MCP's
  `workspace_toolchain`, covering the node binary and npm JavaScript entrypoint.
- `checks` lists the exact project commands, in order. `heldOwners` lists
  workspace owner paths whose dependency closures must remain identical.
  Use `.` to hold the root.
- `advisory` supplies `dependency`, the affected lock location `affectedPath`,
  and a list of npm semver `ranges`. Evidence covers this supplied finding.
- `alternatives.parent` has one exact declaration edit. `alternatives.cohort`
  has two to eight edits, including an installed direct consumer of the affected
  instance. Each edit holds `owner`, `section`, `name`, `fromSpec` and `toVersion`.
  `alternatives.override` supplies the exact leaf `version` and the policy
  `IN_RANGE_ONLY` or `ALLOW_OUT_OF_RANGE`.

Compare records changed owners, package and edge counts, the effective repaired
binding, and conflicts. A direct parent upgrade changes its declared version.
A cohort can satisfy peer ranges together and expands what the application must
test. A scoped override preserves direct declarations and adds a root rule
that can pin the selected parent version. `ALLOW_OUT_OF_RANGE` permits
lock comparison for an out-of-range rule. The supported installed profile
requires the installed leaf to satisfy the parent's declared range, so
`verificationEligibility` reports `TRANSITIVE_OVERRIDE_OUT_OF_RANGE_PROFILE_UNSUPPORTED`
for that row. Where npm reports success
but retains the exact original lock, the override route can reauthor the matching
leaf with npm and repeat npm normalization. Its separate proof requires the same
slot, unchanged unrelated bindings and unchanged effective peers.

A successful comparison has `LOCK_ADMISSIBLE` rows with `runtime=NOT_RUN`.
Verification performs the frozen install and supplied project checks on a
materialized candidate, and stores the journal and receipt in STATE. Use a new
STATE for a retry. A failing install or app check produces an unproven profile.
Recovery copies the exact captured source and lock into RECOVERED. Subsequent
edits in the original workspace remain in place. The operator can inspect the
recovered files and the persisted attempt status before deciding what to do next.

The installed-wheel qualification is in `scripts/smoke_workspace_transitive.py`.
