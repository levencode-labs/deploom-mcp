# Installed Stage C candidate: MCP user path

Final candidate status: **PASS**. This qualifies the local, unreleased combined
C candidate after the Windows, test-lifetime and Skill corrections.
It does not qualify release A, npm registry installation or production-signed
public knowledge. The temporary signature envelope contains the five retained
B records; project migrations were not replayed by the evidence viewer.

The final receipt is [final-installed-c-qualification.json](final-installed-c-qualification.json)
with the complete [final installed response](final-installed-c-user-path.json).
The earlier qualification and response remain unchanged as historical evidence;
they are identified separately below.

## Exact inputs

| Input | Identity |
| --- | --- |
| Local combined C source | `ece1561c1d82627af291081713be8118b714e724` |
| Local source tree | `550b2e050200a9e6675f6cef27e0ecdd7b66a8fb` |
| Accepted A source base | `0c990137e3b713f944cd7a053f04d0e8470af337` |
| Core pin | `8c65fc7311062169d1b1e058c5463a39efaed3d9` / `0.1.22` |
| Candidate wheel | `deploom_mcp-0.2.34-py3-none-any.whl` |
| Candidate wheel SHA-256 | `ba7bbc9d49e3ebb42994915ec9ae328ba7000c0b9a258704121c2f1dda96b2bd` |
| Skill bundle SHA-256 | `b0b7736e705ce670728e7c1718f961d56f53b4750a420bc5132c4681df10b250` |
| B record input SHA-256 | `d35e709779ad7600621ffd17126c7b46e00beed0a26c3c2f25dd498e12227645` |
| Python | `3.13.5`, Linux x64 |
| MCP protocol dependency | `mcp 2.3.0` |
| Cryptography / CVSS | `50.0.2` / `3.6` |

The test candidate retains the A version metadata solely for development. It
must not be published as an alternative artifact for release A. The detailed
qualification JSON records all installed distribution versions, the existing
hash-pinned POSIX dependency lock, source-file digests, the harness digest and
the runtime report digest. Thirteen critical installed source/resource files
were compared byte-for-byte with the exact local source checkpoint. All 293
installed package members were also compared with their wheel members, and
installer metadata named the same wheel archive hash. All 158 bundled Core
files matched the release inventory. All 13 canonical Skill files matched
their contract and exact source; the contract digest and bundle digest matched
the installed release manifest. The embedded production public key remained
unchanged. All 39 non-MCP dependency versions matched the existing lock.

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
  --output /output/final-installed-c-user-path.json
```

The script rejects editable/source imports. The receipt describes the exact
local build checkpoint; remote CI must additionally report its own exact PR
HEAD. Adding these evidence files does not change the recorded build identity.

## Historical first combined candidate

The [first qualification](installed-c-qualification.json) and
[first installed response](installed-c-user-path.json) are retained without
modifying their original bytes. They qualified source
`6ec9ec3181556597e100cd9fd7e5b9595a1457d1`, tree
`7fdb1afcdd997012bbe64c4c446717dee8539980`, and wheel SHA-256
`44b533aa8b3ae28d92ac684e688bc48a774ee2870b336e126cbcdb5856c2fef8`.
The final receipt above supersedes that earlier result for the final candidate;
neither receipt is a production release or registry-installation acceptance.
