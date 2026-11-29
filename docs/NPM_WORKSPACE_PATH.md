# Plan a bounded npm workspace migration path

Use the installed command to search an explicit graph of exact npm workspace versions.

```text
deploom-workspace plan-path PROJECT GRAPH.json --cache CACHE --scratch SCRATCH
```

The project is read-only. Scratch and the preseeded npm cache must be existing, separate directories outside the project. The resolver runs offline, with scripts off. It checks the exact candidate lock, effective npm peer edges, and held declarations and instances after each edge. The search does not discover versions or install packages.

## Graph request

| Field | Value |
| --- | --- |
| schemaVersion | 1 |
| campaign | The [P01 plan fields](NPM_WORKSPACE_CAMPAIGN.md) except cohorts. Include approved source and lock hashes, Node/npm toolchain hashes, registry, held owners, checks, and goal |
| selectors | Ordered owner, section, and package name tuples. Up to 16 unique non-peer declarations |
| nodes | Map of node IDs to arrays of exact versions in selector order. Up to 32 declared nodes |
| start and goal | Starting and target node IDs. The start vector must match both the observed declarations and the root lock |
| edges | Up to 64 objects with unique id, from and to node IDs, positive integer cost, and optional sourceRepairs in the P01 form |
| limits | maxStates (1–32), maxTransitions (1–128), maxNativeInvocations (0–128), and maxSeconds (1–300) |

The graph can give the same owner/package several exact versions on successive edges. Put coupled changes in one edge. For example, a graph can declare old, bridge, and goal vectors with is-number 5.0.0, 6.0.0, and 7.0.0 for one tools owner. A direct edge that requires the bridge source hash is tested and blocked when the original source has a different preimage.

A state includes the resolved lock, exact manifests, root .npmrc identity or its absence, and the sequence of authorized source hashes. A recipe edge checks its preimage before running npm. It carries the approved postimage hash forward for subsequent edges. The actual postimage files are inputs to P01. A recipe hash match does not verify application behavior.

The native invocation budget reserves two launches per probed edge for npm resolution and its peer observer. The report gives a conservative upper bound. Core checks the same monotonic deadline just before dispatching npm resolution and its peer observer. Both launches require at least one second of search budget. Expiry during final hashing or scratch cleanup also yields BUDGET_EXHAUSTED. The objective is minimum declared cost among proven edges examined within the supplied graph and limits.

## Read the result

- **PATH_PROVEN** provides the selected lock-admissible path and a P01 campaignPlan. An unknown alternative can leave optimality unproven.
- **NO_PROVEN_PATH** means the reachable admitted graph was exhausted with conclusive stops. A native failure counts only when its receipt matches the approved toolchain and the exact predecessor inputs.
- **UNKNOWN** means at least one reachable edge lacks enough evidence and no path was selected.
- **BUDGET_EXHAUSTED** names the exhausted limit. A partial search does not rule out additional paths.

The result stays PLANNING_ONLY and carries no execution authority. Review and save campaignPlan, then approve its file SHA-256 with P01 campaign begin. At each stage supply the approved source repairs, compare the P01 preparation's resolver and lock identities with the path evidence, and approve that exact preparation to run the full frozen install and required checks. Use the verified checkpoint from P01 as the execution result.
