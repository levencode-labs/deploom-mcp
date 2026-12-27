# Diagnose npm lock changes with an unchanged manifest

Run this host command after an unexpected lock change in an isolated npm
project. Supply three separate, resolved absolute directories. Use a trusted,
disposable cache containing the approved public npm metadata and archives.
npm can write cache entries and logs. Keep the cache exclusive to this run.

~~~text
python -m deploom_mcp.workspace_acceptance diagnose-lock-drift CANDIDATE
    --baseline-project BASELINE --cache CACHE
~~~

Join the example into one command. The tool reads the two manifests and
lockfiles and rechecks their inventory digests at the end. Use the actual
Node and npm toolchain of the attempted migration. Compare the returned
lock hashes with the original attempt. Run only on a trusted host with a
trusted npm executable, temporary directory and cache.

Three fresh directories start from the original lock. Each runs npm install
--package-lock-only offline with strict engine and peer checks and no scripts,
audit or funding calls. The original manifest runs first and last. The proposed
manifest runs between them. The two controls must agree, and the proposed run
must reproduce the supplied candidate lock as JSON. No package is installed.

For each changed packages entry, including the root key "" and metadata-only
changes, the output groups exact paths by the observed result. Counts cover
all paths. Each list shows at most 32.

| Field | Observation |
| --- | --- |
| alsoInControl | The same final record or deletion appears with either manifest |
| candidateOnly | Only the proposed manifest changed the record |
| controlOnly | Only the original manifest changed the record |
| differentResults | Both changed the same slot in different ways |

LOCK_DRIFT_OBSERVED (exit 0) means that the comparison ran. The result
describes this toolchain and cache. It cannot establish causation, safety,
installation, coverage or authority to accept any change. Never replace
the approved baseline with a control lock or remove a held dependency guard.
Reconcile an unrelated change separately before repeating approval.

LOCK_DRIFT_UNPROVEN (exit 1) returns no classification. Examples include
missing cache data causing npm failure, a different candidate, changing
controls, stale inputs or an unsupported shape. The initial scope covers
one npm v3 root with public registry tarballs, SHA-512 lock metadata and
semver dependency changes. Other registries, workspaces, links, overrides,
project .npmrc and devEngines are outside this command. The command does
not verify archive contents or run an independent security audit.
