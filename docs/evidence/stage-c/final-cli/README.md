# Final Stage C candidate: actual CLI diagnostic path

The unchanged, reviewed npm
[harness at commit `45229f8e0ca5fd528fcc3cbbfdc9abdaacdd2f52`](https://github.com/levencode-labs/deploom-npm/blob/45229f8e0ca5fd528fcc3cbbfdc9abdaacdd2f52/docs/stage-c/exercise-installed-cli.py)
passed its JSON and human-readable CLI checks against the freshly installed final
C candidate wheel. Node **24.18.0** was selected explicitly. Both CLI commands
returned the expected exit code **1** for intact runtime plus empty data caches.

The wheel SHA-256 is
`ba7bbc9d49e3ebb42994915ec9ae328ba7000c0b9a258704121c2f1dda96b2bd`.
All **293 package files** matched installed wheel bytes. The actual diagnostic
reported MCP **0.2.34**, Core **0.1.22**, Core pin
`8c65fc7311062169d1b1e058c5463a39efaed3d9`, verified bundled inventory,
`INSTALLED_WHEEL`, and `LOCAL_WHEEL` with the matching archive digest.

This is a manually assembled candidate runtime, **not an ordinary registry
installation or release A acceptance**. Source CLI **0.2.30** still contains the
unchanged MCP **0.2.33** lock. The separate temporary active profile
`0.0.0-stagec.fixture` therefore has no claimed package expected pins. OSV and
knowledge v1/v2/v3 are independently `UNKNOWN`; publication is `NOT_CHECKED`.
The temporary layout and all **2,835 runtime entries** had identical before/after
snapshots, no cache directory was created, and no global configuration changed.

## Inputs and reproduction

The npm worktree was clean. Its Git tree
`fca485b913c179c1accce6d4665c1f646f6052e8` exactly matched the pinned public commit
above (the local mirror commit is `581772578b1863fcf2f208b1158fc430d3e7a4a6`).
The unchanged harness SHA-256 is
`2df4b56fd418f7ca95905d7e96192ca61735d858e054df3e02c73b70cdc6075b`.

| CLI input | SHA-256 |
| --- | --- |
| `package.json` | `c353fd56e032f962326ed1fe8aa5d0b2a00a9d4acc828a5a7ab43de17bd4cc2f` |
| `bin/deploom.cjs` | `a36b5acc9056b5bac7acf521fa4862fd90d52bd5b250db227b448b817d219d19` |
| `bin/diagnose.cjs` | `d22994e2cae852bfdc594a0107a213d6654168826878c3e2db046133bf888329` |
| `bin/launch.cjs` | `5642c02f1f34b7880da560a3567b9663fa5f960e42a0d41ad747638deea9876c` |
| `bin/posix-requirements.txt` | `86fa3ef847aa5b3e4c9843f159f074447da9957d605d13959a24344319c6663b` |

From the pinned npm checkout, with the exact wheel already installed:

```sh
PATH=/home/agent/.npm/_npx/4aa47c519def57bc/node_modules/node/bin:$PATH \
  python docs/stage-c/exercise-installed-cli.py \
  --runtime ../.venv-installed-c-final \
  --wheel ../work-c-mcp/dist/deploom_mcp-0.2.34-py3-none-any.whl \
  --output-dir ../work-c-mcp/docs/evidence/stage-c/final-cli
```

## Observation limit and retained results

The known workspace restriction still rejects `strace` with
`PTRACE_TRACEME`/`PTRACE_SETOPTIONS: Operation not permitted`. The actual commands
were executed directly after recording that failure. Network syscalls are
**`NOT_OBSERVED`**, with a `null` count; this run makes no syscall-level network
silence claim. The receipt is `PASS_WITH_OBSERVATION_LIMIT`. Use the unchanged
harness's `--require-network-trace` on a runner that permits ptrace to require
that additional observation.

- [Machine-readable receipt and exact commands](installed-cli-receipt.json)
- [Actual JSON result](installed-cli-json.json)
- [Actual human-readable result](installed-cli-human.txt)
- [Original trace-permission error](installed-cli-network-trace-unavailable.txt)

Earlier installed receipts retain their original wheel hashes. These new files
validate only the final candidate digest stated above; no old receipt was edited.
