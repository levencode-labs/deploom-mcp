# Catalog bytes on Windows checkouts

The original PR #51 Windows matrix exposed two reference-catalog failures:
`references_for` returned no catalog and the real Stage B evidence path
reported `NOT_IN_SIGNED_RECORD` instead of the available reviewed references.
Both original timestamped tracebacks, the tested merge commit and the job URL
are retained in [the original CI excerpt](catalog-windows-original-ci.txt).
Other failures from that run are tracked separately; these two failures were
not removed from the required matrix.

The optional catalog is trusted only when its exact raw bytes have SHA-256
`c3f122c0d5e2dd0bd430e49f680652ad657bc0853bdf40ea049635e715433948`.
The repository already pinned LF for release-fingerprinted files, but the
new JSON catalog was missing from that policy. A Windows Git checkout with
`core.autocrlf=true` consequently converted its LF bytes to CRLF. The reader
correctly rejected those changed bytes, so reviewed report links and fixture
cohorts were unavailable. The underlying signed knowledge remained separate.

The repair adds one exact path to `.gitattributes`:

```gitattributes
/src/deploom_mcp/knowledge-reference-catalog.json text eol=lf
```

The catalog content, pinned digest, record/scope binding, and strict raw-byte
reader are unchanged. The new regression performs an actual temporary Git
checkout with per-command `core.autocrlf=true`. With the repository's attribute,
the checked-out catalog remains byte-identical and all five entries parse.
Removing only that attribute in the temporary repository reproduces CRLF
conversion, and the same strict parser rejects the changed bytes. It does not
alter the user's Git configuration or normalize data at the trust boundary.

All 16 knowledge-quality tests passed under Python 3.13.5, including this
positive/negative checkout control, the two original failures, related
record and scope tampering, and the real five-record Stage B user path. C4
independently reviewed the narrow attribute and regression changes. See the
[receipt](catalog-eol-regression.json) and [full targeted log](catalog-eol-regression.txt).
The next required CI run still exercises the unchanged Windows/Linux matrix;
this local result does not claim Windows CI has already completed.

Reproduce from the exact candidate checkout with its dependencies installed:

```sh
PYTHONPATH="$PWD/src:$PWD/tests" python -B -m unittest -v test_knowledge_quality
```

This command is explicitly source-test validation. It is not published-wheel
acceptance or a release-A qualification.
