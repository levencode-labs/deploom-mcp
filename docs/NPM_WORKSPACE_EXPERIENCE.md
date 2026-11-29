# Review a proposed update with local experience

Use an operator-owned empty directory on a fixed local volume, outside both the original workspace and the campaign. After a cohort is accepted, retain its verified checkpoint identities with the installed CLI.

```text
deploom-workspace experience remember CAMPAIGN --campaign-id ID --plan-digest DIGEST --expect-checkpoint SHA256 --catalog LOCAL_DIRECTORY --expires-days 30
deploom-workspace experience report PROJECT REQUEST.json --catalog LOCAL_DIRECTORY
```

The first command verifies the current accepted checkpoint, its predecessor, the running Node and npm toolchain, the stored verification receipt, and the delivered source. The observation records exact source, lock, transition, repair, dependency policy and check identities. It omits source bodies, environment values and app command text. A stored entry expires in 1–90 days.

The report request contains `inventoryDigest` and `targets` in the [owner-qualified target format](NPM_WORKSPACE_INVENTORY_V1.md). The report checks the observed npm inventory, declarations, source, lock and toolchain. `HISTORICAL_CANDIDATE` means the recorded predecessor and current input identities match. A changed or expired basis returns `UNKNOWN`. Run the receiving application's complete checks before acting on a candidate.

When a proposed private dependency uses an exact version, the report can include advisories from the existing operator-pinned private knowledge reader. Its configured trust and network policy applies. Local observations stay in the supplied catalog. Use its digest, campaign checkpoint and verification receipt for traceability. This report has advisory authority.
