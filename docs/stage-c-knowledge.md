# Stage C: distinct recommendations and local evidence

This source change is separate from release A. A successful source test or a locally built candidate wheel does not qualify the published MCP 0.2.34 artifact.

## Query and grouping

`get_shared_migration_knowledge_batch` keeps the existing `transitions` argument (1–32 exact package/version/manager queries). `project_path` is optional. Its default reads only verified local knowledge; the explicit path reuses read-only project capability discovery to observe the actual package manager and bind that observation to `inputDigest`. It does not install, execute, refresh or send project facts to a service.

Records group by `recommendation-identity.v1`: package, kind, exact tested transitions, supported manager set, exact condition strings, ordered actions and ordered verification steps. Conditions retain any coupled graph verbatim. Conditions/managers are sorted sets; action/check order is retained. Canonical JSON uses sorted keys, ASCII escapes, no whitespace or final newline. `recommendationId` is `rec-` followed by the full SHA-256. Titles, summaries and source locations do not define equivalence. A different tested transition, condition, action, check order or supported manager set stays distinct. The grouping does not interpret natural language.

The Stage B `nodeRef` repair and relative `../reports` route repair have different recommendation IDs even though both cite the same coupled React/DOM/Router fixture. The prepared 1,530-record corpus has 1,530 distinct identities under this conservative definition. Grouping is useful for equivalent future/provenance records; counts do not claim the existing corpus contains duplicates.

Ranking is deterministic. The match order is exact transition, same-major candidate, then crossed intermediate candidate. Within each match, locally applicable records come first. The evidence order is fixture behavior, typecheck, module load, source inspection, pinned metadata, then unknown level. Target version, tested pair, kind, recommendation ID and source-record ID break ties. `rankingPolicy` reports this order. Evidence strength never upgrades project applicability.

| Field | Meaning |
| --- | --- |
| `matchingRecordCount` | All matching signed source records before grouping. |
| `matchingCount` | Distinct recommendations before the response limit. Kept for compatibility. |
| `deduplicatedCount` | Source records combined into other representatives. |
| `displayedRecommendationCount` | Recommendations actually returned. |
| `omittedCount` | Distinct recommendations not returned because of card/byte limits. |
| `omittedSourceRecordCount` | Source records belonging to omitted recommendation groups. |
| `relatedRecordCount` | Additional source records for this representative. |
| `relatedRecordIdsOmitted` | Related IDs not included in the compact inline list. |
| `sourceCount` | Distinct source URL/fixture-hash pairs within the group. |

The original `truncation.omittedRecords` field is retained as an alias for omitted **recommendations**; the explicit `omittedRecommendations` field removes the old ambiguity. A response remains at most 65,536 canonical JSON bytes, with at most eight compact cards per query. No source is silently discarded: use the evidence pages to inspect all matching records.

## Applicability remains a separate question

`matchStrength` describes retrieval against the tested version pair. `evidenceScope.level` describes reviewed evidence. `applicability` describes observations about the recipient. `verified-exact-transition` plus `fixture-behavior` can still have `applicability.status = UNKNOWN`.

Every natural-language condition remains in `unknownConditions` by its zero-based index into `conditions`; the client does not infer that a project satisfies arbitrary prose. With explicit `project_path`, the observed local manager can be in `confirmedConditions` or `contradictedConditions`. A conflicting query manager is also disclosed. The observed input digest is retained; capability discovery's two reads are not an execution binding. Even with a confirmed manager, semantic/runtime/browser conditions need project checks. An unavailable capability read remains unknown. Unsupported query managers are excluded by the existing matcher.

`nextProjectCheck` comes from the record's first verification step; all remaining steps stay in `verification`. Results remain `ADVISORY_ONLY` and `requiresProjectVerification = true`.

## Inspect the same signed edition

Copy the row's `evidenceRequest` into `get_shared_migration_evidence`. This includes package, requested transition, manager, snapshot schema, revision and index SHA-256. For private snapshots, the pin is the private corpus digest with no public revision.

- Add `record_id` to inspect one card's full retained fields.
- Add `recommendation_id` to enumerate all source records in an equivalent group. Omit `record_id` when requesting the whole group.
- Omit both selectors and page the original query to inspect recommendations omitted from the compact response.
- Start with `offset: 0`, optionally `limit: 1..8`. Continue using the returned `evidenceRequest` and `pagination.nextOffset` until it is `null`.

Selectors and nonzero offsets require the full snapshot pin. If the cache has moved to another edition, the viewer returns `snapshot-changed` with no knowledge. If the pinned edition is absent or invalid, it returns `snapshot-unavailable`; it never substitutes another schema, a bundled seed or the latest revision. Immutable SQLite reads avoid sidecar writes. Journal/WAL state and pre/post file-identity changes reject tentative reads; the index signature and inspected shard hashes bind every returned record. The original three-argument evidence call remains supported and may use a read-only v1/bundled fallback when no v2/v3 edition is available. A valid legacy response exceeding the byte cap returns an explicit bounded error and omitted count; it is never silently truncated or reopened through a rejected v2/v3 database.

The detail includes card/source IDs, exact transition, supported managers, full conditions/actions/checks/negative controls, source commit, fixture digest, reviewed scope and the snapshot pin. It distinguishes locally verified signed record bytes from a referenced source file. `retainedInputSha256` gives `DIGEST_ONLY`, not possession of a full manifest, input source tree or dependency archives. The current signed contract does not carry structured baseline/broken/repaired execution reports, report/CI links or a typed joint package graph. For the five retained B records, a separate bundled reference catalog binds exact raw-record/source/fixture/input-review hashes to report and manifest links at immutable npm commit `b03d1549373db4fb9353bafbd66cda0f7af793ca`, the original CI run and the typed fixture cohort extracted from those reports. Those links are `REFERENCE_ONLY`, labeled as bundled reviewed metadata rather than part of the signed record; referenced bytes remain unavailable locally. A changed record or input-review hash disables the attachment. The fixture cohort adds no new requirement to the recipient project. Other records honestly retain `NOT_IN_SIGNED_RECORD`/`NOT_STRUCTURED`. Available narrative and controls remain accessible. No reference URL is followed automatically.

## Read installed state

Use `get_installed_state` when the runtime or source readiness is unclear; its result is read-only. `SOURCE_CHECKOUT` and `EDITABLE_CHECKOUT` are not installed-wheel acceptance. `NOT_CHECKED` publication is not published-current. A failed last refresh and an intact verified local snapshot are separate facts. OSV remains separate from migration knowledge. See the installed-state guide for CLI `deploom diagnose --json`.

## Reproduce qualification

Run the existing batch/selection/contract tests plus `test_knowledge_quality.py`. Its pinned Stage B records come from npm publisher commit `b03d1549373db4fb9353bafbd66cda0f7af793ca`, retaining the corpus/ledger SHA-256 in `tests/fixtures/stage_b_knowledge.json`. The suite preserves manager exclusions, private policy, signature/revision rejection and byte limits. It adds the complete recommendation → same-edition evidence → remaining project-check path for both joint browser repairs, while C3 supplies installed-state diagnostics.

`benchmarks/measure_knowledge_quality.py` compares the same fixed input bytes under a baseline and candidate import. Its local timing does not measure model quality or project compatibility. `scripts/check_knowledge_user_path.py` runs the installed candidate outside a checkout using an ephemeral test signer; it verifies imports come from an installed non-editable wheel and performs actual MCP stdio initialize/list/call requests, plus a separate default-production-anchor startup with empty cache. It is a C candidate test, never a production data signature or release-A acceptance claim.
