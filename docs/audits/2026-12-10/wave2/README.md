# MCP 0.2.36 candidate checks on 10 December 2026

This is local qualification. No tag, publisher signature, client reload or
native acceptance follows from these files. Readback applies to the candidate
assets listed in [release-readback.json](release-readback.json) only.

The stacked change starts from MCP
`b8bf7e869ba8d92939d2c5de352f7ffcfc3c3142`. The tested source tree
`6345936ab0a6697b344531fbbbc096be24e3a2f9` is commit
`fbbff530f5c3a49a02b8a5864366613cb827e1c0`. The next commit adds only this
audit directory. The Core gitlink is
`d9f6e149994c9587fe4c375d9e801008bf93e69d`, package version 0.1.23.
Skill 2.0.34 preserves contradictions, unknowns, partial static observations,
pinned evidence and separate history of failed refreshes.

## Results

- The 287 focused tests passed with Python 3.13.18 on Linux x86-64.
  The full log retains SQLite resource warnings. Manifest and Skill checks
  passed. Node was 24.22.3 and the pinned TypeScript parser was 6.0.3.
- A partially observed package manager previously produced a false negative
  or an exception. Ordinary discovery supplies a named manager on success.
  The evaluator and aggregate now also handle missing input. The explicit
  mismatch remains negative. See [the failing and passing test](manager-regression.txt).
- [The earlier Windows failure](timeout-regression.txt) shows the 45-second
  bound failed. The Windows clock value was not logged. A deterministic
  local clock at 467.007 reproduced both timeouts rounding above 45. The
  cap preserves the original shared deadline and single retry.
- The Python 3.13.5 sdist build and wheel installation passed. Readback
  compared 319 installed package files to the wheel, 164 Core files to both
  archives and 14 Skill files including the contract to the installation.
  The separate clean stdio and [installed user path](user-path.json) checks
  passed. The latter uses an ephemeral signer. The early invocation without
  the required records argument is retained in [the log](local-verification.txt).
- **Full wheel smoke remains blocked on this host.** The new identity,
  Skill and transport checks passed before syntax inspection. The host
  returned `PROCESS_TREE_OWNERSHIP_UNAVAILABLE`. All [attempts](wheel-smoke-failures.txt)
  retain the failure. Native runners must pass the unchanged parser,
  planning and installation requirements.
- [Publisher parity](publisher-review.txt) used an ephemeral signer and
  a separate 0.2.33 source reader at
  `73e4bcc04ec2a2c3aa85008a94b3a6958a03012d`. A concurrent change of the
  working corpus during the 1,541 to 1,551 record transition was rejected by
  the source digest check. The repeat used the isolated npm integration
  checkout `145bb978c1c91a09ddeb2af15e61b939a46d9d09` plus the seven
  reviewed inputs identified by hash in the log. Python 3.12.16 source and
  Python 3.13.5 installed MCP produced identical v2/v3/v4 indices and corpus
  digests for 1,551 records, 17 bindings and 10 receiving queries. The
  publisher must still verify an actual release before activation.

## Reproduction

Use three separate virtual environments in a directory outside the checkout.
Set `ROOT` to the absolute checkout, `AUDIT` to this directory, `BUILD` and
`TEST` to the build and source-test interpreters, and `RUN` to the clean
installation interpreter. Set `OUT` to an empty directory outside the tree.
The runtime dependency lock retains all 39 entries of the POSIX lock from npm
`72f51c1c1fa3b28dc4881fa2f6044c632f58b4de` except the released MCP wheel
itself. Only a local candidate is installed here.

```bash
set -eu
cd "$ROOT"
git submodule update --init --recursive
"$BUILD" -m pip install --only-binary=:all: --require-hashes -r "$AUDIT/build.lock"
"$TEST" -m pip install --only-binary=:all: --require-hashes -r "$AUDIT/requirements.posix.lock"
"$TEST" typescript_bundle.py
"$TEST" scripts/check_skill.py
"$TEST" scripts/update_release_manifest.py --check
DEPLOOM_MCP_TYPESCRIPT_PATH="$PWD/vendor/typescript/lib/typescript.js" \
DEPLOOM_MCP_TYPESCRIPT_SHA256=569177652966bd528c319171c7dd22860dbf72bde116cbc4f644f1d02bb12e39 \
PYTHONPATH=src:tests "$TEST" -m unittest -v $(cat "$AUDIT/modules")
"$BUILD" -m build --no-isolation
cd "$OUT"
unset PYTHONPATH
wheel="$ROOT/dist/deploom_mcp-0.2.36-py3-none-any.whl"
cp "$AUDIT/requirements.posix.lock" candidate.lock
"$RUN" -c 'import hashlib,pathlib,sys
p=pathlib.Path(sys.argv[1])
print("deploom-mcp @", p.as_uri(), "--hash=sha256:"+hashlib.sha256(p.read_bytes()).hexdigest())' "$wheel" >> candidate.lock
"$RUN" -m pip install --only-binary=:all: --require-hashes -r candidate.lock
"$RUN" -m pip check
"$(dirname "$RUN")/deploom-install-skill" --target "$OUT/skill" --verify
"$RUN" -I "$AUDIT/readback.py" "$ROOT" "$OUT/skill"
"$RUN" -I "$ROOT/scripts/smoke_stdio.py"
"$RUN" -I "$ROOT/scripts/check_knowledge_user_path.py" \
    --records "$ROOT/tests/fixtures/stage_b_knowledge.json" --output "$OUT/user-path.json"
cd "$ROOT"
"$TEST" scripts/smoke_wheel.py
```

The local Python 3.13.5 virtual environments used an external pip with
`--python` because the system interpreter lacks ensurepip. The 3.13.18 test
environment provides ensurepip for the standard nested wheel smoke. The
[manifest](evidence-manifest.json) covers all other files here. Logs omit
local paths, inline command bodies in tracebacks and trailing whitespace.
The evidence is tracked in Git for the lifetime of the repository history.
