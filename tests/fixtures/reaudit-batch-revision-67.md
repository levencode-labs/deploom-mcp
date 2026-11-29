# Signed batch acceptance fixture

The 32 transitions are the `queries` from `mcp/main-inspection.json` in the 29 November 2026 re-audit. The original measurement script selected 31 transitions. This fixture uses the repeat inspection's complete set of 32. The JSON fixture pins the original signature, index hash and public publisher commit. CI rebuilds the edition with that commit’s generator, checks the original signature and reads exactly the signed buckets needed by these queries. The production reader validates each signature and shard before reporting a result.

| Identity | SHA-256 |
| --- | --- |
| Original signed-records-v3.sqlite | `d57c575c68b61b4b065c6294022c76868310ec3d264d9197255ba38bb82a375a` |
| Signed v3 index | `d9e8c0f3f08539005d8282d5ef6109a9e54cc27213899096444fb72058a3c972` |
| Canonical regression fixture JSON | `df7567314481c6d320a8c713a6c4bf36171b8c11122f064b22db83db2f17155a` |

Run the two “revision 67” and “32 original transitions” steps from the MCP CI workflow. To use a local reconstruction, point `DEPLOOM_BATCH_FIXTURE_V3` at its v3 directory and run `python scripts/check_recorded_batch.py -v`. The previous 62,947-byte batch gave a card to 5 of 32 matching requests. The updated lookup returned 32,757 bytes and covered all 32. The complete MCP JSON-RPC response with request ID 17 occupied 32,559 UTF-8 bytes, including both representations. Direct lookup on native Windows with CPython 3.13.17 took 37.45–43.71 ms across 11 successive calls on this host. The test compares the legacy text and structured representations, reopens pinned details, and verifies that a contradictory manager observation retains its reasons. No model ran in this measurement.
