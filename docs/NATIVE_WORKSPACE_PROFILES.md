# Verify an approved pnpm or Yarn PnP workspace change

The installed `deploom-workspace native-manager` command verifies two exact source
trees on a separate host-owned scratch directory. It produces a hash-bound receipt
for delivering the checked source into a new directory.

Use Node 24.18.0 on Linux x64 or Windows x64. Extract the official npm distribution
of pnpm 10.24.0 or `@yarnpkg/cli-dist` 4.12.0 into a separate manager bundle directory.
Its root must contain the published `package.json`. Supply a warmed pnpm store
(`--store-dir` root) or Yarn Zip cache, populated with both locks' registry content.

```text
deploom-workspace native-manager fingerprint BEFORE --manager pnpm --manager-bundle BUNDLE --cache CACHE
deploom-workspace native-manager fingerprint AFTER --manager pnpm --manager-bundle BUNDLE --cache CACHE
deploom-workspace native-manager verify BEFORE AFTER STATE PLAN.json --expected-plan-sha256 PLAN_SHA --manager-bundle BUNDLE --cache CACHE
deploom-workspace native-manager status STATE --expected-plan-sha256 PLAN_SHA
deploom-workspace native-manager apply STATE DELIVERED --expected-plan-sha256 PLAN_SHA --approve-receipt-sha256 RECEIPT_SHA
deploom-workspace native-manager recover STATE RECOVERED --expected-plan-sha256 PLAN_SHA
```

For Yarn use `--manager yarn` and its bundle and cache. Use disjoint absolute
directories. STATE and the final output paths start absent. Delivery and recovery
use new siblings of STATE. The original source roots stay in place.

Create a JSON plan with the fields below. Approve the SHA-256 of the exact bytes
you reviewed. The `fingerprint` command reads inputs without launching the manager.

- `schemaVersion` is 1. Copy `manager`, `registry`, `platform`, `tools` and
  `cacheSha256` from the baseline fingerprint. The candidate fingerprint must
  agree on these values. Use `https://registry.npmjs.org` artifacts.
- `before` and `after` are the two fingerprints' `source` objects. Each binds
  the whole source key, root manifest, manager config and lock bytes.
- `heldOwners` lists workspace paths whose actual dependency closures must
  remain unchanged, including each owner's manifest, resolved peer bindings and
  the lock integrity of installed registry artifacts.
  Use `.` for root.
- `checks` is an ordered list of Node argv vectors. The first item in each vector
  is a project-relative `.cjs` file. Choose and review the exact app scripts and
  literal arguments you want to execute on the host.

The pnpm profile accepts shared lock v9, the isolated virtual store, ordinary
workspace paths, npm aliases and lock-proven OS/CPU optional omissions. Its
`pnpm-workspace.yaml` declares workspace paths. The Yarn profile accepts
lockfile v8 and a root `.yarnrc.yml` containing `nodeLinker: pnp`. It generates
a fresh CommonJS PnP loader in the scratch project and preloads the exact
loader for physical graph observation and for each app check. Yarn archives
stay in the approved cache. The original trees contain clean source and locks.
Use the manager's normalized manifests so frozen install preserves their bytes.
Project-supplied PnP loaders, plugins, manager hooks, external config files,
and non-registry artifacts are outside these profiles.

Verification runs one fresh baseline install and a fresh and warm candidate
install with the lifecycle scripts disabled. It re-observes physical
workspace, dependency and peer bindings after app checks. Manager and
approved Node commands use an offline preload that records guarded network
attempts. A cache miss or a guarded network attempt leaves the attempt
unproven. The checks are approved host code. Node denies filesystem writes and
child-process permission for these checks. The parent records their guarded
calls from process output. The trusted manager and its Node subprocesses use
an inherited record even when child output is suppressed. Use an OS-isolated environment for independent
network enforcement. Process-tree supervision establishes ownership and cleanup.

Delivery verifies the staged copy against the approved source before atomically
moving it to an absent sibling. An existing sibling is never replaced. It delivers the source ready to
materialize with the same manager and cache. Recovery copies the exact
captured preimage. An interrupted attempt without a terminal receipt
cannot authorize delivery, and its status leaves process liveness unobserved.
