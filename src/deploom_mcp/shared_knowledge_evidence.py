"""Bounded evidence inspection of one already verified, pinned local edition.

References are data. This module never downloads a reference, installs a
package, executes a fixture or changes the cache. A retained-input digest is
not proof that the client possesses that manifest or any dependency archive.
"""
from __future__ import annotations

import re
import sqlite3
from contextlib import closing
from pathlib import Path

from . import knowledge_freshness
from . import private_knowledge_snapshot as private
from . import shared_knowledge_batch as batch
from .host_evidence_policy import cached_knowledge_disabled, mirror_knowledge_only, private_package
from .knowledge_references import references_for
from .knowledge_contract_v2 import IDENT, SHA, SOURCE
from .knowledge_recommendations import applicability, project_observation
from .knowledge_observations import enrich, public_observation

MAX_DETAIL_RECORDS = 8
RECOMMENDATION = re.compile(r"rec-[a-f0-9]{64}\Z")


def _result(status, **extra):
    return {"ok": True, "authority": "ADVISORY_ONLY", "status": status,
            "knowledge": [], "observations": [], "recipes": [],
            "requiresProjectVerification": True, **extra}


def _invalid(reason):
    return {**_result("invalid-request"), "ok": False,
            "error": {"code": "INVALID_KNOWLEDGE_EVIDENCE", "reason": reason}}


def _validate_snapshot(schema, revision, sha, *, is_private):
    # A digest pin is necessary: revision alone cannot identify an edition or
    # rule out a same-revision substitution in a copied/corrupted local DB.
    if all(item is None for item in (schema, revision, sha)):
        return False
    if type(schema) is not int or schema not in (2, 3, 4) or not isinstance(sha, str) or not SHA.fullmatch(sha):
        raise ValueError("Pinned evidence requires schema and SHA-256")
    if is_private:
        if schema != 2 or revision is not None:
            raise ValueError("Private snapshots use schema 2 and a digest, without a public revision")
    elif type(revision) is not int or not 25 <= revision < 2**53:
        raise ValueError("Public evidence requires its exact revision")
    return True


def _details(card, query, observation, original_record):
    card = dict(card)
    scope = card["evidenceScope"]
    retained = scope.get("retainedInputSha256")
    card["applicability"] = applicability(card, query, observation)
    card["evidenceAvailability"] = {
        "record": {"status": "AVAILABLE", "integrity": "VERIFIED_SIGNED_LOCAL_DATA"},
        "fixtureSource": {"status": "REFERENCE_ONLY", "bytesAvailable": False,
                          "url": card["evidence"]["source"], "sha256": card["evidence"]["fixtureSha256"]},
        "retainedInputs": {"status": "DIGEST_ONLY" if retained else "NOT_PROVIDED",
                           "sha256": retained, "manifestAvailable": False},
        "archives": {"reviewedStatus": scope["archiveStatus"], "reason": scope["archiveReason"],
                     "bytesAvailable": False},
        "reports": {"status": "NOT_IN_SIGNED_RECORD", "references": []},
        "manifests": {"status": "NOT_IN_SIGNED_RECORD", "references": []},
        "ci": {"status": "NOT_IN_SIGNED_RECORD", "references": []},
    }
    card["fixtureBehavior"] = {
        "status": "SIGNED_NARRATIVE_WITHOUT_STRUCTURED_EXECUTION_REPORT",
        "descriptionField": "summary", "repairField": "actions", "controlsField": "negativeControls",
        "claim": card["evidence"]["claim"],
    }
    card["jointMigration"] = {
        "status": "NOT_STRUCTURED", "descriptionField": "conditions", "packages": None,
        "reason": "Any joint graph is preserved verbatim in conditions; no package set is inferred.",
    }
    references = references_for(original_record)
    if references:
        card["referenceCatalog"] = references["provenance"]
        for kind in ("reports", "manifests", "ci"):
            card["evidenceAvailability"][kind] = {"status": "REFERENCE_ONLY", "references": references[kind],
                                                  "bytesAvailable": False, "origin": "BUNDLED_REVIEWED_REFERENCE_CATALOG"}
        card["jointMigration"] = {**references["jointMigration"], "origin": "BUNDLED_REVIEWED_REFERENCE_CATALOG",
                                   "recipientApplicability": "UNKNOWN"}
    card["nextProjectCheck"] = card["applicability"]["nextProjectCheck"]
    return card


def _legacy_only(root, package, from_version, to_version):
    """Preserve three-argument fallback without retrying a rejected v2/v3 DB."""
    from . import shared_records as legacy
    if mirror_knowledge_only():
        return _result("snapshot-unavailable", snapshotSource="none")
    data = None
    path = Path(root) / legacy.DATABASE if root is not None else None
    if path is not None and path.is_file():
        try:
            before = batch._stable_file(path)
            with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
                row = db.execute("SELECT data,sig FROM signed WHERE id=1 AND active=1").fetchone()
                tentative = legacy.verified(*row) if row else None
                if batch._stable_file(path) != before:
                    raise ValueError("Legacy snapshot changed during read")
                data = tentative
        except (*legacy.ERRORS, TypeError, KeyError, UnicodeError, IndexError):
            pass
    response = _result("no-matching-record", snapshotSource="verified-pages" if data is not None else "bundled")
    if data is None:
        data = legacy.bundled()
    for kind in legacy.KINDS:
        for row in data[kind]:
            if (row["package"], row["from"], row["to"]) != (package, from_version, to_version):
                continue
            if kind == "knowledge":
                response["recipes"].append({"id": row["recipe"], "instruction": legacy.RECIPES[row["recipe"]], "source": row["source"]})
            else:
                response["observations"].append({key: row[key] for key in ("check", "outcome", "source")})
            response["status"] = "found"
    if batch._wire_size(response) > batch.MAX_OUTPUT_BYTES:
        count = len(response["observations"]) + len(response["recipes"])
        return {**_result("response-too-large", snapshotSource=response["snapshotSource"]), "ok": False,
                "error": {"code": "KNOWLEDGE_EVIDENCE_RESPONSE_TOO_LARGE", "reason": "LEGACY_V1_DETAILS_EXCEED_LIMIT"},
                "legacyMatchingCount": count,
                "truncation": {"truncated": True, "omittedRecords": count, "maxBytes": batch.MAX_OUTPUT_BYTES},
                "nextAction": "Use a verified v2/v3 edition for bounded, snapshot-pinned evidence pages."}
    return response


def lookup_evidence(root, package, from_version, to_version, *, package_manager="npm",
                    record_id=None, recommendation_id=None, snapshot_schema=None,
                    snapshot_revision=None, snapshot_sha256=None, offset=0, limit=4,
                    project_path=None):
    """Inspect paged source records, optionally restricted to one semantic group.

    The original three required arguments remain valid. New callers should
    copy evidenceRequest from a batch result, then add record_id for a card or
    recommendation_id for every source of a group. To inspect omitted groups,
    page the unfiltered query. Pagination always binds the exact edition.
    """
    query = {"package": package, "from_version": from_version, "to_version": to_version,
             "package_manager": package_manager}
    try:
        batch._validate([query])
        for value, pattern in ((record_id, IDENT), (recommendation_id, RECOMMENDATION)):
            if value is not None and (not isinstance(value, str) or not pattern.fullmatch(value)):
                raise ValueError("Invalid record or recommendation ID")
        if type(offset) is not int or not 0 <= offset <= 50_000 or type(limit) is not int or not 1 <= limit <= MAX_DETAIL_RECORDS:
            raise ValueError("Expected offset 0..50000 and limit 1..8")
        pinned = _validate_snapshot(snapshot_schema, snapshot_revision, snapshot_sha256,
                                    is_private=private_package(package))
        if (offset or record_id or recommendation_id) and not pinned:
            raise ValueError("Detail selection and subsequent pages require the batch snapshot pin")
    except (ValueError, TypeError, OverflowError) as exc:
        return _invalid(str(exc))

    if cached_knowledge_disabled():
        return _result("disabled-by-policy", snapshotSource="none")
    observation = project_observation(project_path)
    source_pattern, source = SOURCE, "verified-pages"
    records, snapshot = None, None
    if private_package(package):
        try:
            loaded = private.load_snapshot()
            if loaded is None:
                return _result("skipped-private-scope", snapshotSource="none")
            by_package, source_pattern, digest = loaded
            records = by_package.get(package, ())
            snapshot = {"schema": 2, "revision": None, "sha256": digest}
            source = private.SOURCE
        except private.SNAPSHOT_ERRORS:
            return _result("private-snapshot-unavailable", snapshotSource="none")
    else:
        readers = ({2: batch.signed, 3: batch.scoped, 4: batch.typed}[snapshot_schema],) if pinned else (batch.typed, batch.scoped, batch.signed)
        for reader in readers:
            if root is None or not (Path(root) / reader.DB).is_file():
                continue
            try:
                candidate, candidate_records = batch.read_edition(root, [package], reader)
            except knowledge_freshness.FreshnessError as exc:
                return _result("snapshot-unavailable", snapshotSource="none", **exc.details())
            except (*batch.signed.ERRORS, TypeError, KeyError, UnicodeError, IndexError):
                continue
            if knowledge_freshness.is_bound(candidate):
                snapshot, records = candidate, candidate_records
                break
            if snapshot is None:
                snapshot, records = candidate, candidate_records
    if snapshot is None:
        if not pinned and package_manager == "npm":
            # Preserve the existing v1/bundled fallback for the legacy call.
            # A pinned v2/v3 evidence request can never silently use this path.
            return _legacy_only(root, package, from_version, to_version)
        return _result("snapshot-unavailable", snapshotSource="none",
                       nextAction="Refresh the approved data source explicitly, then repeat the batch query.")
    if pinned:
        identity = (snapshot["schema"], snapshot["revision"], snapshot["sha256"])
        expected = (snapshot_schema, snapshot_revision, snapshot_sha256)
        if identity == expected and snapshot.get("freshness") == "NOT_TIME_BOUNDED":
            for sibling in (batch.typed, batch.scoped, batch.signed):
                if sibling.SCHEMA == snapshot_schema:
                    continue
                try:
                    sibling_snapshot, _ = batch.read_edition(root, (package,), sibling)
                except knowledge_freshness.FreshnessError as exc:
                    return _result("snapshot-unavailable", snapshotSource="none", **exc.details())
                except (*batch.signed.ERRORS, TypeError, KeyError, UnicodeError, IndexError):
                    pass
                else:
                    if knowledge_freshness.is_bound(sibling_snapshot):
                        snapshot = sibling_snapshot
                        identity = (snapshot["schema"], snapshot["revision"], snapshot["sha256"])
                        break
        if identity != expected:
            return _result("snapshot-changed", snapshotSource=source,
                           expectedSnapshot={"schema": snapshot_schema, "revision": snapshot_revision, "sha256": snapshot_sha256},
                           actualSnapshot=snapshot, nextAction="Repeat the batch query and inspect its new snapshot pin.")

    originals = {record["id"]: record for record in records}
    predicates = [{**predicate, "recipientPackage": record["package"]} for record in records if record["package"] == package
                  for predicate in record.get("applicability", {}).get("predicates", [])]
    observation = enrich(observation, project_path, predicates, packages=(package,) if snapshot["schema"] == 4 else ())
    findings = batch._findings(query, records, source_pattern)
    query_total = len(findings)
    groups = {}
    for card in findings:
        groups.setdefault(card["recommendationId"], []).append(card)
    if recommendation_id is not None:
        findings = [card for card in findings if card["recommendationId"] == recommendation_id]
    if record_id is not None:
        findings = [card for card in findings if card["recordId"] == record_id]
    response = _result("found" if findings else "no-matching-record", snapshotSource=source,
                       snapshotSchema=snapshot["schema"], snapshotRevision=snapshot["revision"],
                       snapshotSha256=snapshot["sha256"], projectObservation=public_observation(observation),
                       matchingRecordCount=len(findings), queryMatchingRecordCount=query_total,
                       queryDistinctRecommendationCount=len(groups),
                       matchingCount=len({card["recommendationId"] for card in findings}),
                       pagination={"offset": offset, "limit": limit, "returned": 0, "nextOffset": None,
                                   "totalRecords": len(findings), "unit": "source-records"},
                       truncation={"maxBytes": batch.MAX_OUTPUT_BYTES, "bytes": batch.MAX_OUTPUT_BYTES,
                                   "truncated": False, "omittedRecords": 0})
    response.update({key: snapshot[key] for key in ("freshness", "issuedAt", "expiresAt") if key in snapshot})
    response["evidenceRequest"] = {**query, "snapshot_schema": snapshot["schema"],
                                   "snapshot_revision": snapshot["revision"], "snapshot_sha256": snapshot["sha256"]}
    for key, value in (("record_id", record_id), ("recommendation_id", recommendation_id)):
        if value is not None:
            response["evidenceRequest"][key] = value
    response["knowledge"] = [_details(card, query, observation, originals[card["recordId"]]) for card in findings[offset:offset + limit]]
    missing = batch.diagnostic(query, records, observation, response["knowledge"])
    if missing:
        response["diagnostic"] = missing
    for card in response["knowledge"]:
        related = [other for other in groups[card["recommendationId"]] if other["recordId"] != card["recordId"]]
        card.update(relatedRecordCount=len(related), relatedRecordIds=[other["recordId"] for other in related[:8]],
                    relatedRecordIdsOmitted=max(0, len(related) - 8),
                    relatedEvidenceSelector={"recommendation_id": card["recommendationId"]})
    while True:
        count = len(response["knowledge"])
        remaining = max(0, len(findings) - offset - count)
        response["pagination"].update(returned=count, nextOffset=offset + count if remaining and count else None)
        response["truncation"].update(truncated=bool(remaining), omittedRecords=remaining)
        for _ in range(3):
            response["truncation"]["bytes"] = batch._wire_size(response)
        if response["truncation"]["bytes"] <= batch.MAX_OUTPUT_BYTES or not response["knowledge"]:
            break
        response["knowledge"].pop()
    if response["truncation"]["bytes"] > batch.MAX_OUTPUT_BYTES or (remaining and not count):
        return {**_result("response-too-large"), "ok": False,
                "error": {"code": "KNOWLEDGE_EVIDENCE_RESPONSE_TOO_LARGE"}}
    return response
