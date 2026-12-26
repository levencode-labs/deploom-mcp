# Evidence for an upgrade

Use the narrowest statement justified by the observed result. This table describes existing outputs and the acceptance cases for a future combined report. It grants no execution capability.

On a Windows npm v3 workspace the host can supply `--platform-archive-dir` to
`verify`, `finalize` and both delivery commands. Use the same absolute directory
outside the project on each invocation. Supply the original npm archives as
`<lowercase SHA-512 hex>.tgz` for held optional leaves targeting other platforms.
The verifier checks integrity and package metadata locally and runs no archive code.
Keep the archives until delivery completes. Without independent evidence the
missing slot still fails verification. An omitted slot has `observed: null`
and `absence: VERIFIED_PLATFORM_INAPPLICABLE`. It remains in the lock count.

| Observed evidence | Claim supported | Still required |
| --- | --- | --- |
| A request for an exact npm v3 pin returned `MANIFEST_INTENT_ONLY` with `executionReady=false`. | A patch is bound to the observed manifest and lock. | Joint compatibility, native resolution, installation, checks and goal verification remain open. `environmentEvidence.status=NOT_EVALUATED` means even correctly named input versions did not validate engines. |
| A held peer or disallowed registry stops planning. | The specific operation is blocked in its allowed scope. | Report the peer and owner or the registry mismatch. A broader scope or different registry requires approval. |
| Four of five active declarations meet the age limit. The fifth age is unknown. All security evidence is known and clear. | YELLOW at 80% is feasible in this model. GREEN remains unknown. | Keep the unknown count visible and run a final audit on the actual graph. |
| Required security evidence is missing. | `UNKNOWN` when admissibility depends on it. | Identify the missing source or version. Do not claim zero findings. |
| Hard requirements contradict each other even under optimistic assumptions. | `UNSAT_IN_MODELED_DOMAIN` for the named policy and finite candidate set. | Record exact scope, pins and domain. A deadline, IR limit or incomplete query proves no such contradiction. |
| Native resolution or a digest check passed. | The observed lock or patch passed that particular check. | Reconcile held instances, install and run the project's required checks. |
| Clean installation and tree validation passed but a consumer imports a removed export. | Installation succeeded and the consumer failed. | Keep the failure visible until the consumer works on the same candidate and all required checks pass. |
| An input binding changed, a required check is missing, or a previous result is only `CLIENT_REPORTED`. | The affected evidence is stale, incomplete or unverified. | Rebind and repeat affected checks. Retain independent observations. A historical checkpoint cannot authorize current execution. |

## Acceptance examples

The Core test `test_policy_evidence_table_does_not_claim_a_final_audit` checks five active declarations, a YELLOW threshold of 80%, zero Critical, at most one High for YELLOW, and a combined Moderate and Low limit of zero. One High permits YELLOW and blocks GREEN. One Critical blocks both. Complete clean evidence permits both in the model. All cases retain `finalAudit=NOT_RUN`.

Count lag across active declarations, including held declarations. Count security findings by unique package name per severity. Preserve physical versions and affected paths separately when available. The standalone Yarn Classic audit has its own fixed policy. Never reuse that verdict for another scope or for an npm workspace.

For each claim link its owner, section, source and target versions, policy, evidence time and source, environment and input binding. Use the actual candidate lock for post-install evidence. Keep the original lock digest for detecting drift before applying a proposal. A change to a policy invalidates its verdict without erasing independently observed installation results.

The local [installed-state report](STAGE_C_INSTALLED_STATE.md) diagnoses tool and data readiness. It never certifies the receiving project. An expired signed window, a failed refresh, a failed mirror readback and a missing project check are separate observations.
