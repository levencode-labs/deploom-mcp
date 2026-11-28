# Installed Stage C candidate: MCP user path

Status: **PASS**. This qualifies the local, unreleased combined C candidate.
It does not qualify release A, npm registry installation or production-signed
public knowledge. The temporary signature envelope contains the five retained
B records; project migrations were not replayed by the evidence viewer.

## Exact inputs

| Input | Identity |
| --- | --- |
| Local combined C source | `6ec9ec3181556597e100cd9fd7e5b9595a1457d1` |
| Local source tree | `7fdb1afcdd997012bbe64c4c446717dee8539980` |
| Accepted A source base | `0c990137e3b713f944cd7a053f04d0e8470af337` |
| Core pin | `8c65fc7311062169d1b1e058c5463a39efaed3d9` / `0.1.22` |
| Candidate wheel | `deploom_mcp-0.2.34-py3-none-any.whl` |
| Candidate wheel SHA-256 | `44b533aa8b3ae28d92ac684e688bc48a774ee2870b336e126cbcdb5856c2fef8` |
| B record input SHA-256 | `d35e709779ad7600621ffd17126c7b46e00beed0a26c3c2f25dd498e12227645` |
| Python | `3.13.5`, Linux x64 |
| MCP protocol dependency | `mcp 2.3.0` |
| Cryptography / CVSS | `50.0.2` / `3.6` |

The test candidate retains the A version metadata solely for development. It
must not be published as an alternative artifact for release A. The detailed
qualification JSON records all installed distribution versions, the existing
hash-pinned POSIX dependency lock, source-file digests, the harness digest and
the runtime report digest. Thirteen critical installed source/resource files
were compared byte-for-byte with the exact local source checkpoint. Every
installed package member was also compared with its wheel member. The embedded
production public key remained unchanged.

## Observed user path

A real `ClientSession` initialized the installed stdio server, listed its tools,
queried all five B transitions, opened each representative with its exact
schema/revision/index-digest pin and called `get_installed_state`.

- All five distinct recommendations were returned. The nodeRef repair and
  relative-route repair retained separate IDs and the same typed four-package
  test cohort, including held `react-transition-group 4.4.5`.
- Every evidence view retained the same verified local edition and exposed
  report/manifest/CI references as reference-only bundled metadata. A retained
  input digest remained digest-only; full reports or archives were not claimed
  as locally available.
- All recipient applicability verdicts remained UNKNOWN. Each result included
  its next concrete project check and preserved ADVISORY_ONLY.
- Runtime provenance was INSTALLED_WHEEL / READY; the bundled Core files matched
  the release inventory and exact Core pin.
- The temporary signed v2/v3 snapshots were independently READY. Missing OSV
  was independently UNKNOWN. Publisher currency stayed NOT_CHECKED.
- A separate ordinary `python -I -B -m deploom_mcp` process initialized and
  returned diagnostics with the default production trust anchor and an empty
  cache. Its runtime remained READY while all missing data sources stayed UNKNOWN.
- Cache files were unchanged. Fixture-process networking was explicitly blocked.
  No installed files, credentials, global configuration or project files changed.

The fixture process assigned an ephemeral test public-key path only in child
memory before invoking the installed package entrypoint. No production key,
signature gate or installed file was replaced. This tests the C behavior and
MCP transport; it cannot establish acceptance of published production signatures.

## Reproduce

Install the candidate wheel into an isolated environment with the existing
hash-verified dependencies. From a directory outside every source checkout,
remove `PYTHONPATH` and `PYTHONHOME`, then run the installed interpreter with
`-I -B` and the absolute path to `scripts/check_knowledge_user_path.py`:

```bash
/path/to/installed-c/bin/python -I -B /source/scripts/check_knowledge_user_path.py \
  --records /source/tests/fixtures/stage_b_knowledge.json \
  --output /output/installed-c-user-path.json
```

The script rejects editable/source imports. The receipt describes this local
checkpoint; remote CI must additionally report its own exact PR HEAD. See
`installed-c-user-path.json` for the complete observed response and
`installed-c-qualification.json` for input/output hashes and qualification scope.
