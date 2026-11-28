# Background refresh isolation in the transport argument test

The first PR #51 matrix ran 1,258 tests successfully but also printed an
uncaught background-thread exception. This was investigated separately from
the suite result; the original exception is retained in
[the CI excerpt](transport-thread-original-ci.txt).

## Cause and repair

`test_http_transport.TransportTests.test_default_stdio` called real
`server.main()` while replacing only `server.run()`. The stdio entry point
therefore started its real, perpetual `deploom-records` refresh thread and
returned immediately. The worker outlived the transport unit test. During the
later cache-only diagnostic test, it encountered that test's deliberate
`public_cache.build_opener` network-denial mock while fetching a v2 shard.

The original stack starts at `shared_records.start_refresh.<locals>.update`,
then calls `refresh_preferred`, `shared_records_v2.refresh`, and the HTTP
adapter. It does not start in the diagnostics path. The source transport test
was unchanged from accepted A commit
`0c990137e3b713f944cd7a053f04d0e8470af337`; its Git blob was
`5c48e5ff5dfa30ae7b1d5d3c7ea41dbbda375483`.

The transport argument test now mocks `shared_records.start_refresh` too and
asserts that it is called once. A scoped thread-constructor denial prevents
this unit test from leaking a background job. The real stdio and installed
wheel tests remain separate. No production refresh behavior, diagnostic
network guard, or matrix leg changed.

## Controlled reproduction and verification

Before editing, invoking that original test with the thread constructor
intercepted recorded exactly one daemon named `deploom-records`, target
`start_refresh.<locals>.update`, and one `start()` call. This control created
no real thread and performed no network request. Repeating after the fix
recorded zero thread constructions and zero `start()` calls; the test itself
also requires one mocked refresh-start call.

The ordered regression runs `test_http_transport` followed by
`test_installed_diagnostics`, matching the relevant CI order. All 20 tests
passed under Python 3.13.5, with zero uncaught background exceptions and zero
remaining `deploom-records` threads. Existing cache-only, offline, socket,
refresh, and subprocess denial assertions remain active. See the
[machine-readable receipt](transport-thread-regression.json) and
[test log](transport-thread-regression.txt).

The receipt retains exact test-file hashes on local base
`39c85f6245b64761b0353b80d5bef0a7657540ac`. The diagnostics-file hash includes
the concurrent synthetic-credential fixture repair described separately in
`docs/stage-c/fixture-sanitization-repair.md`; it does not alter the read-only
tests. The two-file run is a targeted lifecycle regression, not a claim that
the final full CI matrix has completed.

To reproduce from the candidate checkout with its dependencies available,
use absolute source and tests paths for this source-test run. Remove ambient
HTTP(S)/ALL proxy variables only in the test process so the existing loopback
HTTP tests use their local server. Then execute:

```python
import threading
import unittest

errors = []
original_hook = threading.excepthook
threading.excepthook = lambda args: errors.append(
    (args.thread.name, args.exc_type.__name__, str(args.exc_value)))
try:
    suite = unittest.TestSuite([
        unittest.defaultTestLoader.loadTestsFromName("test_http_transport"),
        unittest.defaultTestLoader.loadTestsFromName("test_installed_diagnostics"),
    ])
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    remaining = [t.name for t in threading.enumerate()
                 if t.name == "deploom-records"]
finally:
    threading.excepthook = original_hook
assert result.wasSuccessful(), "Targeted suite failed"
assert not errors, errors
assert not remaining, remaining
```

This hook captures exceptions for a failing assertion; it does not ignore
them. Thread construction is denied only inside the mocked transport argument
test, while the loopback protocol tests run their actual server subprocesses.
