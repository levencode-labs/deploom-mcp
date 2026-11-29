# Review a proposed update with local experience

Use an operator-owned empty directory on a fixed local volume, outside both the original workspace and the campaign. After a cohort is accepted, retain its verified checkpoint identities with the installed CLI.

```text
deploom-workspace experience remember CAMPAIGN --campaign-id ID --plan-digest DIGEST --expect-checkpoint SHA256 --catalog LOCAL_DIRECTORY --expires-days 30
deploom-workspace experience report PROJECT REQUEST.json --catalog LOCAL_DIRECTORY
```

The first command verifies the current accepted checkpoint, its predecessor, the running Node and npm toolchain, the stored verification receipt, and the delivered source. The observation binds the inventory to the checkpoint's sealed manifest bytes and records exact source, lock, transition, repair, dependency policy and check identities. It omits source bodies, environment values and app command text. A stored entry expires in 1–90 days. The catalog uses a persistent local writer lock to serialize its 256-entry limit.

The report request contains `inventoryDigest` and `targets` in the [owner-qualified target format](NPM_WORKSPACE_INVENTORY_V1.md). The report checks the observed npm inventory, declarations, source, lock and toolchain. `HISTORICAL_CANDIDATE` means the complete proposed cohort matches a recorded cohort and the recorded predecessor matches the current inputs. A partial or different cohort returns `UNKNOWN` with `RECIPIENT_COHORT_DIFFERS`. Expiry is checked after the final receiving-source read and private knowledge lookup. Run the receiving application's complete checks before acting on a candidate.

When a proposed private dependency uses an exact version, the report can include advisories from the existing operator-pinned private knowledge reader. Its configured trust and network policy applies. Local observations stay in the supplied catalog. Use its digest, campaign checkpoint and verification receipt for traceability. This report has advisory authority.
