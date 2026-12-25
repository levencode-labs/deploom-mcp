# Upgrade failure diagnosis

`diagnose_upgrade_failure` helps choose the next check or revise a candidate
after an upgrade fails during install, build, test, lint or typecheck.
Call it with the phase and the earliest specific diagnostic. Prefer a short
code. If a code is unavailable, supply one sanitized line of at most 240
characters. Strip paths, credentials, source text and private registry or
host names locally. Do not send logs. Treat any tool input according to the
host's retention policy.

~~~json
{
  "phase": "test",
  "symptom": "ERR_REQUIRE_ESM",
  "transitions": [
    {
      "package": "chalk",
      "from_version": "4.1.2",
      "to_version": "5.0.0",
      "package_manager": "npm"
    }
  ]
}
~~~

Transitions are optional. Supply at most eight, using exact locked source and
proposed target versions and the owning npm, Yarn or pnpm manager. Group retries
by the actual failing owner. Use separate calls for failures from different
owners or phases.

A `MATCHED` result describes a recognized diagnostic shape. For example,
`ERESOLVE` suggests investigating peer resolution, `ERR_REQUIRE_ESM` points
to the loading boundary and `ERR_OSSL_EVP_UNSUPPORTED` in a build can point
to a Webpack or loader hash. For an unknown Stylelint rule, send
`stylelint: Unknown rule <redacted>`, or the code `STYLELINT_UNKNOWN_RULE`
if the failing tool already identified that diagnostic. Prefix a Webpack
schema error with `webpack: Invalid configuration object` or send
`WEBPACK_INVALID_CONFIGURATION`. Generic or out-of-phase failures return
`UNKNOWN` and an investigation step. All results are advisory. Verify the
listed conditions and rerun the failing check in the affected environment
before using a revised plan.

With transitions, the tool uses the installed signed batch reader and its
existing trust policy. It can return up to two record references per
transition. `DIAGNOSTIC_MARKER` means a known diagnostic code was found in the
signed title or summary. `CONDITION_MARKER` identifies a condition to verify.
`CONTROL_MARKER` identifies a negative test, which cannot prove that the
recipient failed. `TRANSITION_ONLY` means the transition
led to the record. Check `matchStrength` for the difference between an exact
donor transition and a candidate, and `recipientApplicability` for the scope of
the reader's observations. A diagnostic marker or donor fixture cannot establish
the cause in the receiving project.

To inspect a reference, use its zero-based `transitionIndex` to recover the
four original transition fields. Pass them to `get_shared_migration_evidence`
with `record_id` set to the reference's `recordId` and the fields from
`snapshotPin` unchanged. The batch status distinguishes an unavailable
edition from a checked edition with no match. A duplicate row points to its
first result via `duplicateOf`.

The call reads the configured local knowledge snapshot when requested. It
creates no files, performs no network calls, runs no project checks and
changes no dependency, lockfile or plan. The response omits the input symptom
and signed prose. The agent can use the checks and pinned references to propose
a correction within the user's authorized scope.
