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
8. With an explicit `project_path`, observe manager applicability locally;
   natural-language conditions remain unknown until independently checked.
9. Inspect `get_installed_state` when source/runtime readiness is unclear.
   It reads local state; `deploom diagnose --json` is the CLI counterpart when
   installed. Neither performs refresh or installation by default.
10. Follow `nextProjectCheck` and the complete verification list. All knowledge
    stays ADVISORY_ONLY; no record changes solver or authorization outcomes.

Batch responses are limited to 32 queries, eight representative cards each and
65,536 canonical JSON bytes. Evidence pages hold one to eight source records
within the same byte cap. Inline related IDs are bounded; source paging keeps
all records inspectable. These bounds never imply exhaustive project coverage.
