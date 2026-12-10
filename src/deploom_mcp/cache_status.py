"""Inspect local OSV and signed knowledge independently without network or writes."""
import argparse
import hashlib
import json
import sqlite3
import time
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from cryptography.exceptions import InvalidSignature

from . import knowledge_freshness, public_cache, shared_records, shared_records_v2, shared_records_v3, shared_records_v4


def unknown(reason):
    return {"status": "UNKNOWN", "reason": reason}


def osv_status(root):
    try:
        with (root / "active.json").open("rb") as stream:
            raw = stream.read(16_385)
        if len(raw) > 16_384:
            return unknown("SNAPSHOT_INTEGRITY_INVALID")
        manifest = json.loads(raw)
        if not isinstance(manifest, dict):
            return unknown("SNAPSHOT_INTEGRITY_INVALID")
        if not public_cache.usable(root, manifest):
            return unknown("SNAPSHOT_INTEGRITY_INVALID")
        details = {"edition": manifest["tag"], "sha256": manifest["sha256"],
                   "databaseSha256": manifest["databaseSha256"],
                   "publishedAt": datetime.fromtimestamp(manifest["published"], timezone.utc).isoformat(),
                   "expiresAt": datetime.fromtimestamp(manifest["expires"], timezone.utc).isoformat(),
                   "integrity": "VERIFIED_LOCAL_DIGEST", "signatureVerified": None,
                   "signatureStatus": "NOT_PROVIDED_BY_OSV_FORMAT",
                   "completeness": "COMPLETE", "records": manifest["rows"]}
        try:
            public_cache.manifest_fields(manifest, manifest["tag"], {})
        except public_cache.CacheRefreshError as exc:
            return {**details, **unknown(exc.reason), "freshness": "expired"}
        return {**details, "status": "READY", "freshness": (
            "expiring" if manifest["expires"] - time.time() <= 2 * 86400 else "fresh")}
    except FileNotFoundError:
        return unknown("SNAPSHOT_UNAVAILABLE")
    except (OSError, ValueError, TypeError, KeyError, OverflowError):
        return unknown("SNAPSHOT_INTEGRITY_INVALID")


def _connect(path):
    # immutable avoids SQLite creating WAL/shared-memory sidecars during a read.
    # A snapshot being replaced is retried instead of reading an uncommitted DB.
    db = sqlite3.connect(path.resolve().as_uri() + "?mode=ro&immutable=1", uri=True, timeout=5)
    db.execute("PRAGMA trusted_schema=OFF")
    db.execute("PRAGMA query_only=ON")
    return db


def _stable_file(path):
    return shared_records_v2._stable_file(path)


def knowledge_status(root, *, legacy=False, scoped=False, typed=False):
    module = shared_records if legacy else shared_records_v4 if typed else shared_records_v3 if scoped else shared_records_v2
    path = root / (module.DATABASE if legacy else module.DB)
    if not path.is_file():
        return unknown("KNOWLEDGE_SNAPSHOT_UNAVAILABLE")
    details = {}
    try:
        with shared_records_v2.stable_read(path, _stable_file), closing(_connect(path)) as db:
            if legacy:
                row = db.execute("SELECT data,sig,checked FROM signed WHERE id=1 AND active=1").fetchone()
                if not row:
                    return unknown("KNOWLEDGE_SNAPSHOT_INACTIVE")
                edition = module.verified(row[0], row[1])
            else:
                try:
                    row = db.execute("SELECT raw,sig,checked FROM edition WHERE id=1").fetchone()
                    edition = module.verified_index(row[0], row[1]) if row else None
                except module.ERRORS as exc:
                    if isinstance(exc, InvalidSignature):
                        details["signatureVerified"] = False
                        details["indexFailure"] = "KNOWLEDGE_SIGNATURE_INVALID"
                    shared_records_v2.refuse_retained_lifetime(db, schema=module.SCHEMA)
                    raise
                if not row:
                    shared_records_v2.refuse_retained_lifetime(db, schema=module.SCHEMA)
                    return unknown("KNOWLEDGE_SNAPSHOT_UNAVAILABLE")
            details = {"status": "READY", "revision": edition["revision"],
                       "checkedAt": datetime.fromtimestamp(row[2], timezone.utc).isoformat(),
                       "signatureVerified": True, "authority": "ADVISORY_ONLY",
                       "sha256": hashlib.sha256(row[0]).hexdigest(),
                       "signatureDomain": module.DOMAIN.decode("ascii").rstrip("\x00"),
                       "freshness": "NOT_TIME_BOUNDED",
                       "publicationFreshness": "NOT_CHECKED"}
            if legacy:
                details["records"] = sum(len(edition[k]) for k in module.KINDS)
                details["completeness"] = "COMPLETE"
            else:
                details["sourceSha256"] = edition["sourceSha256"]
                details["expectedRecords"] = edition["recordCount"]
                details["completeness"] = "NOT_CHECKED"
                window = None
                try:
                    window = module.read_freshness(db, edition, row[0])
                    details.update(window)
                    if details["freshness"] == "FRESH":
                        details["publicationFreshness"] = "VERIFIED_SIGNED_WINDOW"
                except knowledge_freshness.FreshnessError as exc:
                    details.update(status="UNKNOWN", **exc.details())
                    window = exc.details()
                    if exc.statement is not None:
                        details["publicationFreshness"] = "VERIFIED_SIGNED_WINDOW"
                # Expiry does not assert missing bytes, and complete bytes do
                # not extend the signed window. Inspect these axes separately.
                ids, packages, managers, levels = set(), set(), set(), {}
                try:
                    for bucket, descriptors in edition["buckets"].items():
                        for desc in descriptors:
                            for record in module.read_shard(db, desc, bucket, window):
                                if record["id"] in ids:
                                    raise ValueError("Duplicate record")
                                ids.add(record["id"])
                                packages.add(record["package"])
                                managers.update(record["packageManagers"])
                                level = record.get("evidenceScope", {}).get("level", "NOT_DECLARED")
                                levels[level] = levels.get(level, 0) + 1
                    if len(ids) != edition["recordCount"]:
                        raise ValueError("Incomplete signed edition")
                    details.update(records=len(ids), completeness="COMPLETE",
                                   coverage={"packages": len(packages), "declaredManagers": sorted(managers),
                                             "evidenceLevels": levels, "recipientVerification": "REQUIRED",
                                             "nativePlatformCoverage": "NOT_INFERRED",
                                             "browserCoverage": "NOT_INFERRED"})
                except (*module.ERRORS, TypeError, KeyError) as exc:
                    details.update(status="UNKNOWN", completeness="INCOMPLETE")
                    if isinstance(exc, knowledge_freshness.FreshnessError):
                        # Keep a previously observed expiry, not a synthetic
                        # FRESH value attached to an unavailable shard.
                        details["reason"] = exc.reason
                    else:
                        details["reason"] = "KNOWLEDGE_INTEGRITY_INVALID"
            return details
    except knowledge_freshness.FreshnessError as exc:
        return {**details, **unknown(exc.reason), **exc.details(), "completeness": "NOT_CHECKED",
                "publicationFreshness": "VERIFIED_RETAINED_WINDOW" if exc.statement is not None else "NOT_VERIFIED"}
    except InvalidSignature:
        return {**details, **unknown("KNOWLEDGE_SIGNATURE_INVALID"), "signatureVerified": False}
    except (*module.ERRORS, TypeError, KeyError, OverflowError):
        return {**details, **unknown("KNOWLEDGE_INTEGRITY_INVALID")}


def preferred_knowledge_schema(sources):
    # A retained authenticated publication window also governs failure. Do not
    # report an older timeless edition as selected after expiry or corruption.
    order = tuple(n for n in (4, 3, 2) if f"knowledgeV{n}" in sources)
    for schema in order:
        if knowledge_freshness.is_bound(sources[f"knowledgeV{schema}"]):
            return schema
    return next((n for n in order if sources[f"knowledgeV{n}"]["status"] == "READY"), 2)


def knowledge_sources(records_root):
    root = Path(records_root)
    active = shared_records_v4.explicit_refresh_enabled(root)
    typed = (knowledge_status(root, typed=True) if active else
             {"status": "NOT_CONFIGURED", "reason": "TYPED_READER_NOT_ACTIVATED", "optional": True})
    return {"knowledgeV4": typed, "knowledgeV3": knowledge_status(root, scoped=True),
            "knowledgeV2": knowledge_status(root), "knowledgeV1": knowledge_status(root, legacy=True)}


def status_all(osv_root, records_root):
    sources = {"osv": osv_status(Path(osv_root)), **knowledge_sources(records_root)}
    schema = preferred_knowledge_schema(sources)
    required = (sources["osv"], sources["knowledgeV" + str(schema)])
    ready = sum(row["status"] == "READY" for row in required)
    return {"schemaVersion": 1, "status": "READY" if ready == 2 else "PARTIAL" if ready else "UNKNOWN",
            "preferredKnowledgeSchema": schema if required[1]["status"] == "READY" else None,
            "sources": sources}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("osv_directory", type=Path)
    parser.add_argument("--records-directory", type=Path)
    args = parser.parse_args()
    report = status_all(args.osv_directory, args.records_directory or args.osv_directory.parent / "records")
    print(json.dumps(report, sort_keys=True))
    return 0 if report["status"] == "READY" else 1


if __name__ == "__main__":
    raise SystemExit(main())
