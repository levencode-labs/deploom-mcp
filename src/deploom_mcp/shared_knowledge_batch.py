"""Bounded, read-only batch retrieval of signed v2 migration knowledge.

This tool is entirely local: it never calls refresh() or performs HTTP.
Every result remains ADVISORY_ONLY and cannot alter a Core verdict, held
dependency, permission, registry, or verification requirement.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import closing
from pathlib import Path

from deploom_mcp.host_evidence_policy import cached_knowledge_disabled, private_package as _private_package

from . import knowledge_freshness
from . import private_knowledge_snapshot as private
from . import shared_records_v2 as signed
from . import shared_records_v3 as scoped
from .knowledge_contract_v2 import MANAGERS, PKG, SOURCE, VERSION, projection, query_match
from .knowledge_recommendations import EVIDENCE_ORDER, MATCH_ORDER, applicability, project_observation, rank, recommendation_id

MAX_QUERIES = 32
MAX_INPUT_BYTES = 12_288
MAX_OUTPUT_BYTES = 65_536
MAX_CARDS_PER_QUERY = 8
REQUIRED = frozenset({"package", "from_version", "to_version", "package_manager"})


def _wire_size(value):
    return len(json.dumps(value, sort_keys=True, ensure_ascii=True, separators=(",", ":")).encode("utf-8"))


def _error(reason):
    return {
        "ok": False, "authority": "ADVISORY_ONLY", "status": "invalid-request",
        "error": {"code": "INVALID_KNOWLEDGE_BATCH", "reason": reason},
    }


def _validate(requests):
    if not isinstance(requests, list) or not 1 <= len(requests) <= MAX_QUERIES:
        raise ValueError("Expected 1..32 exact transitions")
    if _wire_size(requests) > MAX_INPUT_BYTES:
        raise ValueError("Input exceeds 12 KiB")
    for row in requests:
        if not isinstance(row, dict) or set(row) != REQUIRED:
            raise ValueError("Each query needs package, from_version, to_version, package_manager only")
        p, start, target, manager = (row[k] for k in
                                      ("package", "from_version", "to_version", "package_manager"))
        if (not isinstance(p, str) or len(p) > 180 or not PKG.fullmatch(p)
                or not isinstance(start, str) or len(start) > 70 or not VERSION.fullmatch(start)
                or not isinstance(target, str) or len(target) > 70 or not VERSION.fullmatch(target)
                or start == target or not isinstance(manager, str) or manager not in MANAGERS):
            raise ValueError("Invalid npm identity, exact version, or package manager")
    return requests


def _status_only(requests, status, source="none"):
    rows = []
    seen = {}
    for i, query in enumerate(requests):
        identity = tuple(query[k] for k in ("package", "from_version", "to_version", "package_manager"))
        row = {"index": i, **query, "status": status, "matchingCount": 0,
               "knowledge": [], "omittedCount": 0, "matchingRecordCount": 0,
               "deduplicatedCount": 0, "displayedRecommendationCount": 0, "omittedSourceRecordCount": 0}
        if identity in seen:
            row["status"] = "duplicate-query"
            row["duplicateOf"] = seen[identity]
        else:
            seen[identity] = i
            if _private_package(query["package"]):
                row["status"] = "skipped-private-scope"
        rows.append(row)
    return {
        "ok": True, "authority": "ADVISORY_ONLY", "status": status,
        "snapshotSource": source, "snapshotSchema": None, "queryCount": len(requests),
        "results": rows,
        "truncation": {"truncated": False, "omittedRecords": 0, "maxBytes": MAX_OUTPUT_BYTES},
        "requiresProjectVerification": True,
        "groupingIdentity": "recommendation-identity.v1",
        "rankingPolicy": {"queryMatchOrder": list(MATCH_ORDER), "evidenceLevelOrder": list(EVIDENCE_ORDER),
                          "tieBreak": ["tested-target", "tested-transition", "kind", "recommendation-id", "record-id"]},
    }


def _bounded(response):
    # Reserve the final byte counter before trimming so a full response never
    # turns into an opaque error merely because the accounting field is added.
    response["truncation"]["bytes"] = MAX_OUTPUT_BYTES
    while True:
        for row in response["results"]:
            row["displayedRecommendationCount"] = len(row["knowledge"])
            row["omittedCount"] = row["matchingCount"] - len(row["knowledge"])
            row["omittedSourceRecordCount"] = max(0, row["matchingRecordCount"] - sum(
                1 + card["relatedRecordCount"] for card in row["knowledge"]))
        omitted = sum(row["omittedCount"] for row in response["results"])
        response["truncation"].update(omittedRecords=omitted, omittedRecommendations=omitted,
                                     truncated=bool(omitted))
        if _wire_size(response) <= MAX_OUTPUT_BYTES:
            break
        for row in reversed(response["results"]):
            if row["knowledge"]:
                row["knowledge"].pop()
                break
        else:
            return {"ok": False, "authority": "ADVISORY_ONLY", "status": "response-too-large",
                    "error": {"code": "KNOWLEDGE_RESPONSE_TOO_LARGE"}}
    # The field is self-describing; converge its digit count without removing
    # another card or underreporting the serialized bytes.
    for _ in range(3):
        response["truncation"]["bytes"] = _wire_size(response)
    return response


def _findings(row, records, source_pattern):
    findings = []
    for record in records:
        strength = query_match(record, row["package"], row["from_version"],
                               row["to_version"], row["package_manager"])
        if strength:
            card = projection(record, strength)
            card.update(recordId=record["id"], recommendationId=recommendation_id(record),
                        packageManagers=sorted(record["packageManagers"]),
                        sourceCommit=source_pattern.fullmatch(card["evidence"]["source"]).group(1))
            findings.append(card)
    return sorted(findings, key=rank)


def _set_findings(row, records, source_pattern, snapshot=None, observation=None):
    findings = _findings(row, records, source_pattern)
    groups = {}
    for card in findings:
        groups.setdefault(card["recommendationId"], []).append(card)
    distinct = []
    for cards in groups.values():
        card = cards[0]
        card["relatedRecordCount"] = len(cards) - 1
        card["relatedRecordIds"] = [other["recordId"] for other in cards[1:9]]
        card["relatedRecordIdsOmitted"] = max(0, len(cards) - 9)
        card["sourceCount"] = len({(other["evidence"]["source"], other["evidence"]["fixtureSha256"])
                                   for other in cards})
        card["applicability"] = applicability(card, row, observation or {"status": "NOT_REQUESTED"})
        card["evidenceRef"] = {"record_id": card["recordId"], "recommendation_id": card["recommendationId"]}
        distinct.append(card)
    row.update(status="found" if findings else "no-matching-record", matchingRecordCount=len(findings),
               matchingCount=len(distinct), deduplicatedCount=len(findings) - len(distinct),
               knowledge=distinct[:MAX_CARDS_PER_QUERY], omittedCount=max(0, len(distinct) - MAX_CARDS_PER_QUERY))
    if snapshot:
        row["evidenceRequest"] = {
            "package": row["package"], "from_version": row["from_version"], "to_version": row["to_version"],
            "package_manager": row["package_manager"], "snapshot_schema": snapshot["schema"],
            "snapshot_revision": snapshot["revision"], "snapshot_sha256": snapshot["sha256"],
        }
        row["evidencePagination"] = {"tool": "get_shared_migration_evidence", "offset": 0,
                                     "limit": 4, "unit": "source-records"}


def _attach_private(response, observation):
    rows = [row for row in response["results"] if row["status"] == "skipped-private-scope"]
    if not rows:
        return
    try:
        snapshot = private.load_snapshot(_private_package)
    except private.SNAPSHOT_ERRORS:
        for row in rows:
            row["status"] = "private-snapshot-unavailable"
        return
    if snapshot is None:
        return
    records, source_pattern, digest = snapshot
    if response["status"] == "snapshot-unavailable":
        response.update(status="ready", snapshotSource=private.SOURCE, snapshotSchema=2)
    for row in rows:
        row.update(snapshotSource=private.SOURCE, snapshotSchema=2, snapshotSha256=digest)
        _set_findings(row, records.get(row["package"], ()), source_pattern,
                      {"schema": 2, "revision": None, "sha256": digest}, observation)


def lookup_batch(root, requests, *, project_path=None):
    """Read the configured signed editions once per batch."""
    try:
        requests = _validate(requests)
    except (ValueError, TypeError, OverflowError) as exc:
        return _error(str(exc))

    if cached_knowledge_disabled():
        return _bounded(_status_only(requests, "disabled-by-policy"))

    # Offline/local-only mode does NOT disable trusted already-downloaded data.
    # It only prohibits refresh; this reader performs no network calls.
    observation = project_observation(project_path)
    response = (_lookup_public(Path(root), requests, observation) if root is not None
                else _status_only(requests, "snapshot-unavailable"))
    _attach_private(response, observation)
    response["projectObservation"] = observation
    return _bounded(response)


def _lookup_public(root, requests, observation=None):
    scoped_result = _lookup_edition(root, requests, scoped, observation)
    if knowledge_freshness.is_bound(scoped_result):
        return scoped_result
    signed_result = _lookup_edition(root, requests, signed, observation)
    if scoped_result["status"] == "ready" and not knowledge_freshness.is_bound(signed_result):
        return scoped_result
    return signed_result


def _stable_file(path):
    # Plain mode=ro can still create WAL shared-memory files. Refuse an active
    # writer/recovery state and use immutable SQLite reads with continuity.
    if any(Path(str(path) + suffix).exists() for suffix in ("-wal", "-journal")):
        raise ValueError("Local snapshot has active writer/recovery state")
    stat = path.stat()
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns


def read_edition(root, packages, reader):
    """Read verified index and complete requested buckets in one SQLite snapshot.

    Immutable mode never creates SQLite sidecars. Existing journal/WAL state
    or file identity changes reject the tentative read. The signature and each
    shard hash are verified before any result is released.
    """
    path = Path(root) / reader.DB
    before = _stable_file(path)
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
        db.execute("BEGIN")
        trusted = reader._read(db)
        if trusted is None:
            raise ValueError("Unverified edition")
        index = trusted[0]
        reader.read_freshness(db, index, trusted[1][0])
        snapshot = {"schema": reader.SCHEMA, "revision": index["revision"],
                    "sha256": hashlib.sha256(trusted[1][0]).hexdigest(),
                    "sourceSha256": index["sourceSha256"]}
        buckets = {hashlib.sha256(package.encode("ascii")).hexdigest()[:2] for package in packages}
        records, seen = [], set()
        for bucket in sorted(buckets):
            for descriptor in index["buckets"].get(bucket, []):
                fragment = db.execute("SELECT data FROM shard WHERE path=?", (descriptor["path"],)).fetchone()
                if fragment is None:
                    raise ValueError("Local signed shard missing")
                for record in reader.verified_shard(fragment[0], descriptor, bucket):
                    if record["id"] in seen:
                        raise ValueError("Duplicate IDs in local shard")
                    seen.add(record["id"])
                    records.append(record)
        snapshot.update(reader.read_freshness(db, index, trusted[1][0]))
        if _stable_file(path) != before:
            raise ValueError("Local snapshot changed during read")
        return snapshot, records


def _lookup_edition(root, requests, reader, observation=None):
    if not (root / reader.DB).is_file():
        return _status_only(requests, "snapshot-unavailable")
    response = _status_only(requests, "ready", source="verified-pages")
    response["snapshotSchema"] = reader.SCHEMA
    try:
        packages = {row["package"] for row in response["results"]
                    if row["status"] not in {"skipped-private-scope", "duplicate-query"}}
        snapshot, records = read_edition(root, packages, reader)
        response.update(snapshotRevision=snapshot["revision"], snapshotSha256=snapshot["sha256"],
                        sourceSha256=snapshot["sourceSha256"], freshness=snapshot["freshness"])
        if "issuedAt" in snapshot:
            response.update(issuedAt=snapshot["issuedAt"], expiresAt=snapshot["expiresAt"])
        by_package = {}
        for record in records:
            by_package.setdefault(record["package"], []).append(record)
        for row in response["results"]:
            if row["status"] in {"skipped-private-scope", "duplicate-query"}:
                continue
            _set_findings(row, by_package.get(row["package"], ()), SOURCE, snapshot, observation)
    except knowledge_freshness.FreshnessError as exc:
        return {**_status_only(requests, "snapshot-unavailable"), **exc.details()}
    except (OSError, sqlite3.Error, ValueError, TypeError, KeyError, UnicodeError, IndexError):
        return _status_only(requests, "snapshot-unavailable")
    return response
