# Run an npm workspace upgrade campaign

Use the installed `deploom-workspace campaign` command for an explicitly approved npm lockfile v3 workspace. It keeps the source checkout read-only and stores accepted source snapshots in a separate campaign directory. Each accepted stage includes a fresh frozen offline npm install and every command in the original profile.

The project must be the workspace and source root. Use an existing npm cache seeded from the approved HTTPS registry. Keep the cache and campaign directory outside the project and disjoint from each other. npm lifecycle scripts are disabled during installation. Supply only project commands you are authorized to run.

Use the [workspace path planner](NPM_WORKSPACE_PATH.md) to evaluate bounded intermediate versions before approving a campaign.

## Approve the plan

Prepare a JSON file with the following fields.

| Field | Value |
| --- | --- |
| `schemaVersion` | `1` |
| `goal` | `TARGETED_UPGRADE` or `MONOREPO_TO_POLICY` |
| `sourceSnapshotKey` | Read with `python -m deploom_mcp.workspace_acceptance source-key PROJECT` |
| `baselineLockSha256` | SHA-256 of the original root `package-lock.json` |
| `toolchain` | SHA-256 of the resolved Node binary as `nodeSha256` and of npm's `npm-cli.js` as `npmCliSha256` |
| `registry` | Exact approved HTTPS npm registry |
| `checks` | Ordered, nonempty project commands. The same list runs at the baseline and all accepted cohorts |
| `heldOwners` | Relative workspace owner paths whose source, manifests, and declared bindings must stay held. Use `.` for the root |
| `immutableInstances` | Optional exact lock paths protected in every stage |
| `cohorts` | Ordered objects with a unique `id` and `changes`. Each change has `owner`, `section`, `name`, `fromSpec`, and exact `toVersion`. Put coupled changes in the same cohort |
| `policy` | Required only for `MONOREPO_TO_POLICY`. Uses the [workspace health policy](WORKSPACE_GOAL_REQUEST.md) |

A cohort can also specify `sourceRepairs` with `path`, `beforeSha256`, and `afterSha256` for existing files. Supply exact postimage files in a separate directory with `prepare --repairs-dir`. Other source files and dependency declarations remain held. A planner may propose the sequence or alternatives. The operator approves the file and the exact prepared stage before execution.

## Execute and inspect

```text
deploom-workspace campaign begin PROJECT STATE PLAN.json --expected-plan-sha256 PLAN_FILE_SHA
deploom-workspace campaign status STATE

deploom-workspace campaign prepare STATE --campaign-id ID --plan-digest DIGEST --expect-checkpoint CHECKPOINT --cohort baseline --cache CACHE
deploom-workspace campaign advance STATE --campaign-id ID --plan-digest DIGEST --expect-checkpoint CHECKPOINT --cache CACHE --approve PREPARATION_SHA
```

Use the reported `campaignId`, `planDigest`, and `checkpointIdentity` for subsequent commands. The initial checkpoint identity is `initial`. The baseline must pass before the first cohort can run. Use `nextCohort` for each subsequent `prepare`. Review the new lock, resolver identity and source key before supplying `prepared.sha256` to `advance`. A policy goal also requires `--audit-report` and `--audit-sha256` for the final prepared candidate. The existing [candidate audit route](NPM_WORKSPACE_INVENTORY_V1.md) binds the report to that resolver, lock and policy.

The response shows the current accepted checkpoint, cohort count, phase and stop reason. A complete campaign delivers source snapshots. A checkpoint records the full required profile in its own isolated trial. The snapshot is source-only and can be located using `activeCheckpoint.relativeSource`.

## Pause and recover

```text
deploom-workspace campaign pause STATE --campaign-id ID --plan-digest DIGEST --expect-checkpoint CHECKPOINT
deploom-workspace campaign resume STATE --campaign-id ID --plan-digest DIGEST --expect-checkpoint CHECKPOINT
```

Pause between commands. During a running operation, interrupt that invocation and then run `status`. Only one writer can move a campaign at a time. A failed or interrupted stage preserves the last accepted checkpoint. Resume reopens that exact source and lock, validates the toolchain, and leaves the failed attempt available for review. Run `prepare` again to start a separate attempt. A changed cohort sequence requires a newly approved plan and can start from an accepted source snapshot.

Changes made by the operator to the original checkout after baseline capture stay there. The checked campaign continues from its own captured source. To reproduce the physical checks, use the installed wheel and run `python scripts/smoke_workspace_campaign.py --out NEW_DIRECTORY --cache PINNED_CACHE_DIRECTORY`.
