# Original Stage C CI after the dependency-bridge repair

This directory records source HEAD `4478f9c9fc065cb73fa506c3532e758f95f4907a`, tested through PR merge `45d4e052e2d64672a3132d58e6118321b9a52c34`. Both Git trees are `b92bf447447507ef83c8eeea0714fe12e4a6d1bb`.

The `ci` workflow failed. All four platform/Python unit-test legs ran 1,262 tests successfully. The Windows dependency bridge successfully loaded the SDK and its native dependencies; both Windows children reached the installed server. The test fixture then blocked Python's Windows event-loop self-pipe connection with its blanket `socket.connect` guard, before the MCP session initialized. The exact original traceback excerpts are retained. No Windows installed-user-path receipt was produced for this HEAD.

The two Ubuntu JSON files are exact bytes from successful GitHub Actions artifacts. ZIP digests and sizes were verified against GitHub metadata before extracting the single expected report. Metadata and `manifest.json` preserve the source identity, report and archive hashes, artifact IDs, complete workflow/check status and missing Windows reports.

This is a partial result for a CI-built Stage C candidate with an ephemeral TEST signing key. The reports preserve `productionReleaseAcceptance: false` and `productionSignatureAcceptance: false`; they do not qualify release A or an ordinary registry installation. No result from another HEAD is combined with this set. ZIP transport bytes and signed download URLs are excluded from this evidence directory.
