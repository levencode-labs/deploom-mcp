# Local knowledge inspection

1. Query exact approved transitions once with `get_shared_migration_knowledge_batch`.
2. Keep match strength, evidence scope and recipient applicability separate.
3. Read `matchingRecordCount` (source rows), `matchingCount` (semantic groups),
   `deduplicatedCount` (merged source rows), `omittedCount` (hidden groups), and
   `omittedSourceRecordCount` (source rows in those hidden groups).
4. Group only exact transition, manager support, conditions, ordered action and
   verification equivalence. B nodeRef and sibling-route repairs remain distinct.
5. Copy `evidenceRequest` to `get_shared_migration_evidence`. Select `record_id`
   for one source or `recommendation_id` for all group sources. Omit selectors
   to page every query result with `offset` and `pagination.nextOffset`.
6. Keep schema/revision/SHA pins. A missing/changed edition needs a new batch
   query or an explicitly authorized refresh, not an unpinned evidence retry.
7. Interpret `DIGEST_ONLY` and `NOT_IN_SIGNED_RECORD` literally. Never invent
   missing manifests, baseline reports, CI links, archives or project outcomes.
8. With an approved `project_path`, compare the local observations against
   each signed predicate. Preserve the stated scope of each observation.
9. Inspect `get_installed_state` when source/runtime readiness is unclear.
   It reads local state; `deploom diagnose --json` is the CLI counterpart when
   installed. Neither performs refresh or installation by default.
10. Follow `nextProjectCheck` and the complete verification list. All knowledge
    stays ADVISORY_ONLY; no record changes solver or authorization outcomes.

Batch responses are limited to 32 queries, eight representative cards each and
65,536 canonical JSON bytes. Evidence pages hold one to eight source records
within the same byte cap. Inline related IDs are bounded; source paging keeps
all records inspectable. These bounds never imply exhaustive project coverage.

## Typed recommendations and diagnostics

For a signed v4 card, inspect `predicateResults` when available. A matching
import can establish a static fact while the active setup file remains
unknown. Keep `PARTIAL_NARRATIVE_COVERAGE` and check the remaining premise.
Dynamic configuration, missing files and unresolved aliases may leave a
predicate unknown. Preserve the reported uncertainty in compact answers.
Treat predicate declarations as data. Never execute project configuration
or recipe text to establish an observation.

Copy the returned schema, revision and digest together when requesting
evidence. If the local edition is expired or damaged, retain that diagnosis
instead of consulting an older edition to obtain a match. Check signature,
freshness, completeness and scope independently. Read `lastRefresh` as
history of the attempt. A transport failure can coexist with usable local
records. Refresh only when authorized.

## Coverage map

Use available verified coverage JSON and its metric definitions to explain
records, distinct recommendations, packages and exact transitions separately.
Keep prepared, published and locally installed states separate. Editions
v2, v3 and v4 can describe the same corpus. Avoid counting the same
record once per edition. Counts of records, CI runs or metadata checks never
express a percentage of proven project compatibility. Claim platform/browser
coverage only where the map records supporting evidence. Preserve the map's
revision, pinned input hashes and corpus digests; missing publication/local
observations remain unknown. With an authorized local publisher checkout,
`python cache/coverage_map.py --check` detects stale generated documentation.

Pinned metric definitions and reproduction instructions:
[English](https://github.com/levencode-labs/deploom-npm/blob/45229f8e0ca5fd528fcc3cbbfdc9abdaacdd2f52/docs/COVERAGE.md),
[Russian](https://github.com/levencode-labs/deploom-npm/blob/45229f8e0ca5fd528fcc3cbbfdc9abdaacdd2f52/docs/COVERAGE.ru.md).
Use local verified copies by default. Inspecting evidence does not authorize
automatic link fetching, map regeneration, dependency installation or refresh.
