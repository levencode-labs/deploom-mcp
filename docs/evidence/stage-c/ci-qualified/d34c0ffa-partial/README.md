# Original Stage C CI: partial installed-user-path result

This directory records the original CI run for source HEAD `d34c0ffa3735bf37688b0ecbe1ddde1a160b4b97`, tested through PR merge `c370ccfad166e96dc7464808b400e328e9afd937`. Both Git trees are `4a1c2c86e727478d6699e36795318ed4ff54a8f8`.

The `ci` workflow failed. All four platform/Python unit-test legs ran 1,260 tests successfully; both Windows legs then failed in the installed-user-path harness because the nested smoke environment could not import the already installed `pywin32` dependency's `pywintypes` module. The original timestamped excerpts and job URLs are retained. No Windows installed-user-path receipts were produced for this source HEAD.

The two Ubuntu JSON files are exact bytes from the successful GitHub Actions artifacts. Their ZIP digests and sizes were checked against GitHub artifact metadata before extracting the single expected file. Per-file metadata preserves JSON hashes, artifact IDs, and source identity. `manifest.json` records the complete workflow/check state and explicitly identifies the missing Windows reports.

These receipts exercise a CI-built installed Stage C candidate with an ephemeral TEST signing key. They preserve `productionReleaseAcceptance: false` and `productionSignatureAcceptance: false`. They do not establish release-A acceptance or an ordinary registry installation. Reports from a subsequent repair must be kept under that repair's own source identity.

Original ZIP transport bytes were verified locally and are excluded from this evidence directory. The exact JSON receipts and recorded ZIP hashes preserve the reviewed result without expanding the repository's binary surface.
