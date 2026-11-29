# Signed batch acceptance fixture

The 32 transitions are the `queries` from `mcp/main-inspection.json` in the 29 November 2026 re-audit. The original measurement script selected 31 transitions. This fixture uses the repeat inspection's complete set of 32. The archive contains the unchanged public revision 67 index, signature and exactly the signed buckets used by those queries. The production reader validates each signature and shard before reporting a result.

| Identity | SHA-256 |
| --- | --- |
| Original signed-records-v3.sqlite | `d57c575c68b61b4b065c6294022c76868310ec3d264d9197255ba38bb82a375a` |
| Signed v3 index | `d9e8c0f3f08539005d8282d5ef6109a9e54cc27213899096444fb72058a3c972` |
| Regression fixture ZIP | `0e093f27ef7bd6b54a7276fcc0d1001cfb0599e793f672b86117facc3e7b420e` |

Run `python -m unittest discover -s tests -p test_recorded_batch.py -v`. The previous 62,947-byte batch gave a card to 5 of 32 matching requests. The updated lookup returned 32,757 bytes and covered all 32. The complete MCP JSON-RPC response with request ID 17 occupied 29,247 UTF-8 bytes, including both representations. Direct lookup on native Windows with CPython 3.13.17 took 37.45–43.71 ms across 11 successive calls on this host. The test compares the legacy text and structured representations, reopens pinned details, and verifies that a contradictory manager observation retains its reasons. No model ran in this measurement.
