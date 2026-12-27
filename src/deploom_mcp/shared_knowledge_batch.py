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
from . import shared_records_v4 as typed
from .knowledge_observations import enrich, public_observation
from .knowledge_recipient import compact_diagnostic, diagnostic
from .knowledge_contract_v2 import MANAGERS, PKG, SOURCE, VERSION, projection, query_match
from .knowledge_recommendations import EVIDENCE_ORDER, MATCH_ORDER, applicability, project_observation, rank, recommendation_id

MAX_QUERIES = 32
MAX_INPUT_BYTES = 12_288
MAX_OUTPUT_BYTES = 65_536
MAX_BATCH_BYTES = 32_768
MAX_CARDS_PER_QUERY = 8
REQUIRED = frozenset({"package", "from_version", "to_version", "package_manager"})
_DETAIL_FOLLOW_UP = (
    "For omitted details call get_shared_migration_evidence with the row query, "
    "recordId as record_id, the pinned snapshot schema/revision/SHA from the row or response, "
    "and the same project_path if supplied."
)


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
        "rankingPolicy": {"queryMatchOrder": list(MATCH_ORDER), "applicableFirstWithinMatch": True,
                          "evidenceLevelOrder": list(EVIDENCE_ORDER),
                          "tieBreak": ["tested-target", "tested-transition", "kind", "recommendation-id", "record-id"]},
    }


def _summary(card):
    applicability = card["applicability"]
    return {
        "detailLevel": "summary", "recordId": card["recordId"], "title": card["title"],
        "sourceCommit": card["sourceCommit"], "matchStrength": card["matchStrength"],
        "relatedRecordCount": card["relatedRecordCount"],
        "applicability": {"status": applicability["status"],
                          "contradictedConditions": applicability["contradictedConditions"],
                          "unknownConditionCount": len(applicability["unknownConditions"]),
                          **({"unknownReasons": sorted({row.get("reason", "UNSTRUCTURED_CONDITION")
                                                        for row in applicability["unknownConditions"]}),
                              "nextProjectCheck": applicability.get("nextProjectCheck")}
                             if applicability.get("predicateResults") else {})},
    }


def _preserve_actions(summary, card, fits):
    # Keep signed actions with their conditions and checks, or omit the bundle.
    if (card["matchStrength"] != "verified-exact-transition"
            or card["applicability"]["status"] != "APPLICABLE"
            or not card.get("actions") or not card.get("verification")):
        return
    fields = {key: card[key] for key in ("kind", "conditions", "actions", "verification",
              "negativeControls", "evidenceScope", "testedTransition", "requiresProjectVerification")}
    summary.update(fields)
    if not fits():
        for key in fields:
            del summary[key]


def _account(response):
    omitted = summaries = 0
    for row in response["results"]:
        cards = row["knowledge"]
        row["displayedRecommendationCount"] = len(cards)
        row["omittedCount"] = row["matchingCount"] - len(cards)
        row["omittedSourceRecordCount"] = max(0, row["matchingRecordCount"] - sum(
            1 + card["relatedRecordCount"] for card in cards))
        omitted += row["omittedCount"]
        summaries += sum(card.get("detailLevel") == "summary" for card in cards)
    response["truncation"].update(omittedRecords=omitted, omittedRecommendations=omitted,
                                  summaryOnly=summaries, truncated=bool(omitted or summaries))
    return _wire_size(response)


def _bounded(response):
    limit = MAX_BATCH_BYTES
    truncation = response["truncation"]
    truncation.update(bytes=limit, maxBytes=limit)
    if _account(response) > limit:
        response["detailFollowUp"] = _DETAIL_FOLLOW_UP
        rows = response["results"]
        ranked = [row["knowledge"] for row in rows]
        for row, cards in zip(rows, ranked):
            row["knowledge"] = [_summary(cards[0])] if cards else []
            if "evidencePagination" in row:
                response["evidencePagination"] = row.pop("evidencePagination")
        if _account(response) > limit:
            # A request may itself contain 12 KiB of package/version identities.
            # Share edition pins rather than repeating the same four query fields.
            pins = []
            for row in rows:
                request = row.pop("evidenceRequest", None)
                if request is not None:
                    pin = {k: v for k, v in request.items() if k not in REQUIRED}
                    if pin not in pins:
                        pins.append(pin)
                    row["evidencePin"] = pins.index(pin)
            response["evidencePins"] = pins
        if _account(response) > limit:
            mode = response.get("projectObservation", {}).get("managerMode")
            for row in rows:
                if "diagnostic" in row:
                    row["diagnostic"] = compact_diagnostic(row, mode)
        if _account(response) > limit:
            return {"ok": False, "authority": "ADVISORY_ONLY", "status": "response-too-large",
                    "error": {"code": "KNOWLEDGE_RESPONSE_TOO_LARGE"}}
        # Use spare bytes for the action and its checks before any full details.
        for row, cards in zip(rows, ranked):
            if cards:
                _preserve_actions(row["knowledge"][0], cards[0], lambda: _account(response) <= limit)
        for depth in range(max(map(len, ranked), default=0)):
            for row, cards in zip(rows, ranked):
                if depth >= len(cards) or len(row["knowledge"]) < depth:
                    continue
                displayed = row["knowledge"]
                previous = displayed[:]
                if depth == 0:
                    displayed[0] = cards[0]
                else:
                    displayed.append(cards[depth])
                if _account(response) > limit:
                    displayed[:] = previous
    _account(response)
    for _ in range(3):
        truncation["bytes"] = _wire_size(response)
    return response


def compact_tool_payload(response, fits):
    """Keep text and structured MCP clients within the same transport budget."""
    if fits(response):
        return response
    result = {key: response[key] for key in ("ok", "status", "authority", "snapshotSource", "snapshotSchema",
              "snapshotRevision", "snapshotSha256", "sourceSha256", "queryCount", "requiresProjectVerification",
              "projectObservation", "reason", "freshness", "issuedAt", "expiresAt") if key in response}
    result.update(results=[], evidenceTool="get_shared_migration_evidence", detailLevel="summary",
                  detailFollowUp=_DETAIL_FOLLOW_UP)
    condition_sets, unknown_sets = [], []
    for row in response["results"]:
        item = {key: row[key] for key in (*sorted(REQUIRED), "index", "status", "matchingCount", "duplicateOf",
                "snapshotSource", "snapshotSchema", "snapshotSha256") if key in row}
        if "diagnostic" in row:
            item["diagnostic"] = dict(row["diagnostic"])
        if row.get("snapshotSource") == private.SOURCE:
            item["snapshotRevision"] = None
        if row["matchingRecordCount"] != row["matchingCount"]:
            item["matchingRecordCount"] = row["matchingRecordCount"]
        item["knowledge"] = []
        for card in row["knowledge"][:1]:
            applicability = card["applicability"]
            observed = {"status": applicability["status"]}
            unknown = None
            if applicability.get("predicateResults") and applicability.get("unknownConditions"):
                unknown = {"reasons": sorted({item.get("reason", "UNSTRUCTURED_CONDITION")
                                               for item in applicability["unknownConditions"]}),
                           "nextProjectCheck": applicability.get("nextProjectCheck")}
            elif applicability.get("unknownReasons"):
                unknown = {"reasons": applicability["unknownReasons"],
                           "nextProjectCheck": applicability.get("nextProjectCheck")}
            if unknown:
                if unknown not in unknown_sets:
                    unknown_sets.append(unknown)
                observed["unknownSet"] = unknown_sets.index(unknown)
            conditions = applicability["contradictedConditions"]
            if conditions:
                if conditions not in condition_sets:
                    condition_sets.append(conditions)
                observed["contradictionSet"] = condition_sets.index(conditions)
            item["knowledge"].append({key: card[key] for key in ("recordId", "title", "sourceCommit", "matchStrength")}
                                     | {"applicability": observed})
        if item["knowledge"] and row["knowledge"][0]["relatedRecordCount"]:
            item["knowledge"][0]["relatedRecordCount"] = row["knowledge"][0]["relatedRecordCount"]
        item["omittedCount"] = row["matchingCount"] - len(item["knowledge"])
        result["results"].append(item)
    if condition_sets:
        result["contradictedConditions"] = condition_sets
    if unknown_sets:
        result["unknownConditions"] = unknown_sets
    result["truncation"] = {"truncated": True, "maxBytes": MAX_BATCH_BYTES,
                            "omittedRecommendations": sum(row["omittedCount"] for row in result["results"])}
    if not fits(result):
        # Pin a source commit once when long titles or input identities consume the budget.
        sources = []
        for row in result["results"]:
            for card in row["knowledge"]:
                source = card.pop("sourceCommit")
                if source not in sources:
                    sources.append(source)
                card["sourceIndex"] = sources.index(source)
        result["sourceCommits"] = sources
    if not fits(result):
        mode = result.get("projectObservation", {}).get("managerMode")
        for row in result["results"]:
            if "diagnostic" in row:
                row["diagnostic"] = compact_diagnostic(row, mode)
    if not fits(result):
        return {"ok": False, "authority": "ADVISORY_ONLY", "status": "response-too-large",
                "error": {"code": "KNOWLEDGE_RESPONSE_TOO_LARGE"}}
    for item, original in zip(result["results"], response["results"]):
        if item["knowledge"]:
            _preserve_actions(item["knowledge"][0], original["knowledge"][0], lambda: fits(result))

    # Keep the caller's existing copy-and-call detail request and check fields where possible.
    for item, original in zip(result["results"], response["results"]):
        if "evidenceRequest" in original:
            item["evidenceRequest"] = original["evidenceRequest"]
            if not fits(result):
                del item["evidenceRequest"]
        if item["knowledge"]:
            card = original["knowledge"][0]
            fields = {k: card[k] for k in ("id", "evidenceScope", "verification")
                      if k in card and k not in item["knowledge"][0]}
            item["knowledge"][0].update(fields)
            if not fits(result):
                for key in fields:
                    del item["knowledge"][0][key]
    # Prefer the original highest-ranked detail when it fits without displacing any summary.
    for row, original in zip(result["results"], response["results"]):
        if row["knowledge"] and original["knowledge"][0].get("detailLevel") != "summary":
            summary = row["knowledge"][0]
            row["knowledge"][0] = original["knowledge"][0]
            if not fits(result):
                row["knowledge"][0] = summary
    return result


def _findings(row, records, source_pattern, observation):
    findings = []
    for record in records:
        strength = query_match(record, row["package"], row["from_version"],
                               row["to_version"], row["package_manager"])
        if strength:
            card = projection(record, strength)
            card.update(recordId=record["id"], recommendationId=recommendation_id(record),
                        packageManagers=sorted(record["packageManagers"]),
                        sourceCommit=source_pattern.fullmatch(card["evidence"]["source"]).group(1))
            card["applicability"] = applicability(card, row, observation)
            findings.append(card)
    return sorted(findings, key=rank)


def _set_findings(row, records, source_pattern, snapshot=None, observation=None):
    findings = _findings(row, records, source_pattern, observation or {"status": "NOT_REQUESTED"})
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
        card["evidenceRef"] = {"record_id": card["recordId"], "recommendation_id": card["recommendationId"]}
        distinct.append(card)
    row.update(status="found" if findings else "no-matching-record", matchingRecordCount=len(findings),
               matchingCount=len(distinct), deduplicatedCount=len(findings) - len(distinct),
               knowledge=distinct[:MAX_CARDS_PER_QUERY], omittedCount=max(0, len(distinct) - MAX_CARDS_PER_QUERY))
    missing = diagnostic(row, records, observation or {}, findings)
    if missing:
        row["diagnostic"] = missing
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
        snapshot = private.load_snapshot()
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


def lookup_batch(root, requests, *, project_path=None, _observed_syntax=None, _selected_packages=None):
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
    observation.update(_projectPath=project_path, _observedSyntax=_observed_syntax, _selectedPackages=_selected_packages)
    response = (_lookup_public(Path(root), requests, observation) if root is not None
                else _status_only(requests, "snapshot-unavailable"))
    _attach_private(response, observation)
    response.setdefault("projectObservation", public_observation(observation))
    return _bounded(response)


def _lookup_public(root, requests, observation=None):
    preferred = None
    for reader in (typed, scoped, signed):
        candidate = _lookup_edition(root, requests, reader, observation)
        if knowledge_freshness.is_bound(candidate):
            return candidate
        if preferred is None and candidate["status"] == "ready":
            preferred = candidate
    return preferred or candidate


def _stable_file(path):
    return signed._stable_file(path)


def read_edition(root, packages, reader):
    """Read verified index and complete requested buckets in one SQLite snapshot.

    Immutable mode never creates SQLite sidecars. Existing journal/WAL state
    or file identity changes reject the tentative read. The signature and each
    shard hash are verified before any result is released.
    """
    path = Path(root) / reader.DB
    with signed.stable_read(path, _stable_file), closing(
            sqlite3.connect(path.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
        db.execute("BEGIN")
        trusted = signed.read_index(db, domain=reader.DOMAIN, schema=reader.SCHEMA)
        if trusted is None:
            raise ValueError("Unverified edition")
        index = trusted[0]
        window = reader.read_freshness(db, index, trusted[1][0])
        snapshot = {"schema": reader.SCHEMA, "revision": index["revision"],
                    "sha256": hashlib.sha256(trusted[1][0]).hexdigest(),
                    "sourceSha256": index["sourceSha256"]}
        buckets = {hashlib.sha256(package.encode("ascii")).hexdigest()[:2] for package in packages}
        records, seen = [], set()
        for bucket in sorted(buckets):
            for descriptor in index["buckets"].get(bucket, []):
                for record in reader.read_shard(db, descriptor, bucket, window):
                    if record["id"] in seen:
                        raise ValueError("Duplicate IDs in local shard")
                    seen.add(record["id"])
                    records.append(record)
        snapshot.update(reader.read_freshness(db, index, trusted[1][0]))
        return snapshot, records


def _lookup_edition(root, requests, reader, observation=None):
    if not (root / reader.DB).is_file():
        return _status_only(requests, "snapshot-unavailable")
    response = _status_only(requests, "ready", source="verified-pages")
    response["snapshotSchema"] = reader.SCHEMA
    if reader.SCHEMA == 4:
        response["groupingIdentity"] = "recommendation-identity.v2"
    try:
        packages = {row["package"] for row in response["results"]
                    if row["status"] not in {"skipped-private-scope", "duplicate-query"}}
        snapshot, records = read_edition(root, packages, reader)
        if reader.SCHEMA == typed.SCHEMA and observation and observation.get("_projectPath"):
            predicates = [{**predicate, "recipientPackage": record["package"]} for record in records
                          if record["package"] in packages
                          for predicate in record.get("applicability", {}).get("predicates", [])]
            observation = enrich(observation, observation["_projectPath"], predicates,
                                 syntax=observation.get("_observedSyntax"),
                                 selected_packages=observation.get("_selectedPackages"), packages=packages)
            response["projectObservation"] = public_observation(observation)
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
