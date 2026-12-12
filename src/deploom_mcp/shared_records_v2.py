"""Fail-closed read-only client for signed v2-native migration knowledge.

Neither a cache hit nor an agent-authored knowledge item may authorize an edit,
install, codemod execution or project-success verdict. Refresh fetches only fixed
publisher URLs; lookup never transmits names/versions to the network.
"""
import hashlib
import os
import re
import sqlite3
import time
from contextlib import closing, contextmanager
from concurrent.futures import Future, wait
from http.client import HTTPException
from pathlib import Path
from threading import Thread

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from . import knowledge_freshness as freshness
from . import knowledge_contract_v2 as record_contract
from . import record_contract as json_contract
from . import verified_object_cache as verified_cache
from .host_evidence_policy import mirror_knowledge_only
from .knowledge_contract_v2 import PKG, VERSION, validate_record, query_match, projection
from .public_cache import get
from .record_contract import parse
from .source_diagnostics import capture, merge_worker, record_failure

BASE = "https://levencode-labs.github.io/deploom-npm/v2/"
DOMAIN = b"DepLoom public migration records v2\x00"
DB = "signed-records-v2.sqlite"
SCHEMA = 2
INDEX_LIMIT = 2_000_000
SHARD_LIMIT = 256_000
TOTAL_LIMIT = 32_000_000
MAX_SHARDS = 2048
HEX = re.compile(r"[a-f0-9]{64}\Z")
BUCKET = re.compile(r"[a-f0-9]{2}\Z")
ERRORS = (OSError, HTTPException, InvalidSignature, ValueError, sqlite3.Error)
public_key_file = Path(__file__).with_name("records-public.hex")


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def verified_index(raw, signature, *, domain=DOMAIN, schema=SCHEMA):
    if (not isinstance(raw, bytes) or len(raw) > INDEX_LIMIT
            or not isinstance(signature, bytes) or len(signature) != 64):
        raise ValueError("Invalid v2 signed index size")
    pin = bytes.fromhex(public_key_file.read_text(encoding="ascii").strip())
    key = ("index", raw, signature, pin, domain, schema, INDEX_LIMIT, SHARD_LIMIT, TOTAL_LIMIT,
           MAX_SHARDS, json_contract.LIMIT)
    cached = verified_cache.get(key)
    if cached is not None:
        return cached
    Ed25519PublicKey.from_public_bytes(pin).verify(signature, domain + hashlib.sha256(raw).digest())
    data = parse(raw)
    if (not isinstance(data, dict)
            or set(data) != {"schema", "revision", "sourceSha256", "recordCount", "buckets"}
            or type(data["schema"]) is not int or data["schema"] != schema
            or type(data["revision"]) is not int or not 25 <= data["revision"] < 2**53
            or type(data["recordCount"]) is not int or not 1 <= data["recordCount"] <= 50_000
            or not isinstance(data["sourceSha256"], str) or not HEX.fullmatch(data["sourceSha256"])
            or not isinstance(data["buckets"], dict) or not 1 <= len(data["buckets"]) <= 256):
        raise ValueError("Invalid signed index structure")
    total, count, paths = 0, 0, set()
    for bucket, descriptors in data["buckets"].items():
        if not isinstance(bucket, str) or not BUCKET.fullmatch(bucket) or not isinstance(descriptors, list) or not descriptors:
            raise ValueError("Invalid knowledge bucket")
        for desc in descriptors:
            if not isinstance(desc, dict) or set(desc) != {"path", "sha256", "bytes", "records"}:
                raise ValueError("Invalid shard descriptor")
            sha, path = desc["sha256"], desc["path"]
            if (not isinstance(sha, str) or not HEX.fullmatch(sha)
                    or not isinstance(path, str) or path != f"shards/{bucket}/{sha}.json"
                    or path in paths
                    or type(desc["bytes"]) is not int or not 1 <= desc["bytes"] <= SHARD_LIMIT
                    or type(desc["records"]) is not int or not 1 <= desc["records"] <= 50_000):
                raise ValueError("Invalid shard filename, bytes or count")
            paths.add(path)
            total += desc["bytes"]
            count += desc["records"]
            if total > TOTAL_LIMIT or len(paths) > MAX_SHARDS:
                raise ValueError("Knowledge edition exceeds limits")
    if count != data["recordCount"]:
        raise ValueError("Knowledge record-count mismatch")
    return verified_cache.remember(key, len(raw) + len(signature) + len(pin), data)


def verified_shard(raw, desc, bucket, *, require_scope=False, typed=False):
    if not isinstance(raw, bytes) or len(raw) > SHARD_LIMIT or len(raw) != desc["bytes"] or digest(raw) != desc["sha256"]:
        raise ValueError("Knowledge shard integrity mismatch")
    key = ("shard", raw, tuple(sorted(desc.items())), bucket, require_scope, typed,
           SHARD_LIMIT, json_contract.LIMIT, record_contract.MAX_RECORD_BYTES)
    cached = verified_cache.get(key)
    if cached is not None:
        return cached
    data = parse(raw)
    if (not isinstance(data, dict) or set(data) != {"schema", "records"}
            or type(data["schema"]) is not int or data["schema"] != (3 if typed else 2)
            or not isinstance(data["records"], list) or len(data["records"]) != desc["records"]):
        raise ValueError("Invalid knowledge shard schema")
    seen = set()
    validator = validate_record
    if typed:
        from .knowledge_contract_v3 import validate_record as validator
    for record in data["records"]:
        validator(record)
        if require_scope and "evidenceScope" not in record:
            raise ValueError("Scoped knowledge requires explicit evidence scope")
        if hashlib.sha256(record["package"].encode("ascii")).hexdigest()[:2] != bucket:
            raise ValueError("Record belongs to another bucket")
        if record["id"] in seen:
            raise ValueError("Duplicate knowledge IDs within shard")
        seen.add(record["id"])
    return verified_cache.remember(key, len(raw), data["records"])


def read_shard(db, desc, bucket, window, *, require_scope=False, typed=False):
    try:
        row = db.execute("SELECT data FROM shard WHERE path=?", (desc["path"],)).fetchone()
        if row is None:
            raise ValueError("Missing signed knowledge shard")
        return verified_shard(row[0], desc, bucket, require_scope=require_scope, typed=typed)
    except ERRORS as exc:
        if freshness.is_bound(window):
            raise freshness.FreshnessError(
                freshness.SHARD_UNAVAILABLE, freshness.current(window, time.time())) from exc
        raise


def _read(db, *, domain=DOMAIN, schema=SCHEMA):
    row = db.execute("SELECT raw,sig,checked FROM edition WHERE id=1").fetchone()
    if not row:
        return None
    try:
        return verified_index(row[0], row[1], domain=domain, schema=schema), row
    except ERRORS:
        return None


def refuse_retained_lifetime(db, *, schema=SCHEMA):
    """An unusable index cannot erase a previously accepted publication window."""
    pair = freshness.stored_pair(db)
    if pair is None:
        return
    if pair == (None, None):
        raise freshness.FreshnessError(freshness.MISSING)
    statement = freshness.verified(*pair, schema, public_key_file)
    freshness.current(statement, time.time())
    raise freshness.FreshnessError(freshness.INDEX_UNAVAILABLE, statement)


def read_index(db, *, domain=DOMAIN, schema=SCHEMA):
    """Read an index without permitting timeless fallback after index damage.

    Refresh keeps using _read: it can repair the index only after validating
    the authenticated history separately in _check_successor.
    """
    try:
        trusted = _read(db, domain=domain, schema=schema)
    except ERRORS:
        refuse_retained_lifetime(db, schema=schema)
        raise
    if trusted is None:
        refuse_retained_lifetime(db, schema=schema)
    return trusted


def verified_freshness(raw, signature, index_raw, index):
    statement = freshness.verified(raw, signature, index["schema"], public_key_file)
    if statement["revision"] != index["revision"] or statement["indexSha256"] != digest(index_raw):
        raise freshness.FreshnessError(freshness.INVALID)
    return statement


def _statement(db, index, index_raw):
    pair = freshness.stored_pair(db)
    if pair is None:
        if index["revision"] >= freshness.MIN_REVISION:
            raise freshness.FreshnessError(freshness.MISSING)
        return None
    if pair == (None, None):
        raise freshness.FreshnessError(freshness.MISSING)
    return verified_freshness(*pair, index_raw, index)


def read_freshness(db, index, index_raw):
    return freshness.current(_statement(db, index, index_raw), time.time())


def _stable_file(path):
    # Never open SQLite recovery state or let a concurrent publication make
    # a bounded edition look absent, enabling a timeless fallback.
    resolved = path.resolve(strict=True)
    if any(Path(str(resolved) + suffix).exists() for suffix in ("-wal", "-journal")):
        raise freshness.FreshnessError(freshness.SNAPSHOT_BUSY)
    stat = resolved.stat()
    return str(resolved), stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns


@contextmanager
def stable_read(path, observe=None):
    observe = observe or _stable_file
    before = observe(path)
    try:
        yield
    finally:
        # Also check refused/failed reads: a writer may have appeared after
        # the initial check and made the index look missing or corrupt.
        try:
            after = observe(path)
        except OSError as exc:
            raise freshness.FreshnessError(freshness.SNAPSHOT_BUSY) from exc
        if after != before:
            raise freshness.FreshnessError(freshness.SNAPSHOT_BUSY)


def _tables(db):
    db.execute("CREATE TABLE IF NOT EXISTS edition "
               "(id INTEGER PRIMARY KEY CHECK(id=1),raw BLOB NOT NULL,sig BLOB NOT NULL,checked INTEGER NOT NULL)")
    db.execute("CREATE TABLE IF NOT EXISTS shard (path TEXT PRIMARY KEY,data BLOB NOT NULL)")


def refresh(root, fetch=get, *, if_due=False, base=BASE, database=DB, domain=DOMAIN, schema=SCHEMA, parallel=None):
    """Download a complete publisher-chosen edition or retain the last trusted one."""
    if mirror_knowledge_only() or any(os.environ.get(flag) == "1" for flag in
           ("DEPLOOM_MCP_LOCAL_CACHE_ONLY", "DEPLOOM_MCP_DISABLE_EXTERNAL_EVIDENCE",
            "DEPLOOM_MCP_MIGRATION_OFFLINE", "DEPLOOM_MCP_KNOWLEDGE_DISABLED")):
        return False
    return _refresh(root, lambda path, limit: fetch(base + path, limit)[0], if_due=if_due,
                    database=database, domain=domain, schema=schema,
                    parallel=(fetch is get) if parallel is None else parallel)


def refresh_from_mirror(root, read, *, if_due=False, database=DB, domain=DOMAIN, schema=SCHEMA, parallel=False):
    """Import signed mirror bytes. Opt in to parallel reads only with a thread-safe reader."""
    if any(os.environ.get(flag) == "1" for flag in
           ("DEPLOOM_MCP_LOCAL_CACHE_ONLY", "DEPLOOM_MCP_MIGRATION_OFFLINE", "DEPLOOM_MCP_KNOWLEDGE_DISABLED")):
        return False
    return _refresh(root, read, if_due=if_due, database=database, domain=domain, schema=schema, parallel=parallel)


def _check_successor(old, previous_pair, index, raw, statement):
    if old and (index["revision"] < old[0]["revision"]
                or index["revision"] == old[0]["revision"] and raw != old[1][0]):
        raise ValueError("Signed revision rollback or substitution")
    if previous_pair is None:
        return
    if statement is None:
        raise freshness.FreshnessError(freshness.MISSING)
    # A legacy process can update the index without advancing this proof.
    try:
        previous = freshness.verified(*previous_pair, index["schema"], public_key_file)
    except freshness.FreshnessError:
        if old is None or index["revision"] <= old[0]["revision"]:
            raise
    else:
        if (statement["revision"] < previous["revision"]
                or (statement["revision"] == previous["revision"]
                    and statement["indexSha256"] != previous["indexSha256"])
                or statement["issuedAt"] < previous["issuedAt"]):
            raise freshness.FreshnessError(freshness.INVALID)


def _prepare_shards(db, index, read, *, parallel):
    shards, seen, missing = {}, set(), []
    def retain(desc, payload, records):
        for record in records:
            identity = record["id"]
            if identity in seen:
                raise ValueError("Knowledge ID duplicated across shards")
            seen.add(identity)
        shards[desc["path"]] = payload

    for bucket, descriptors in index["buckets"].items():
        for desc in descriptors:
            cached = db.execute("SELECT data FROM shard WHERE path=? AND length(data)=?",
                                (desc["path"], desc["bytes"])).fetchone()
            if cached is not None:
                try:
                    records = verified_shard(cached[0], desc, bucket, require_scope=index["schema"] >= 3,
                                             typed=index["schema"] == 4)
                except ERRORS:
                    pass
                else:
                    retain(desc, cached[0], records)
                    continue
            missing.append((bucket, desc))

    def download(entry):
        bucket, desc = entry
        payload = read(desc["path"], desc["bytes"])
        return desc, payload, verified_shard(payload, desc, bucket, require_scope=index["schema"] >= 3,
                                            typed=index["schema"] == 4)

    if not parallel or len(missing) <= 1:
        for entry in missing:
            retain(*download(entry))
    else:
        def fetch_one(entry, result, report):
            if not result.set_running_or_notify_cancel():
                return
            with capture(report=report):
                try:
                    downloaded = download(entry)
                except BaseException as exc:
                    try:
                        record_failure(exc)
                    finally:
                        result.set_exception(exc)
                else:
                    result.set_result(downloaded)

        for first in range(0, len(missing), 4):
            pending = []
            try:
                for entry in missing[first:first + 4]:
                    result, report = Future(), {}
                    pending.append((result, report))
                    # Background refresh must not hold up interpreter shutdown.
                    Thread(target=fetch_one, args=(entry, result, report), daemon=True).start()
                for result, _ in pending:
                    retain(*result.result())
            finally:
                # Pending workers can skip I/O. Running reads finish before rollback.
                running = [result for result, _ in pending if not result.cancel()]
                interrupted = None
                while running:
                    try:
                        wait(running)
                    except KeyboardInterrupt as exc:
                        interrupted = exc
                    else:
                        break
                for _, report in pending:
                    merge_worker(report)
                if interrupted is not None:
                    raise interrupted
    if len(seen) != index["recordCount"]:
        raise ValueError("Incomplete knowledge edition")
    return shards


def _refresh(root, read, *, if_due, database=DB, domain=DOMAIN, schema=SCHEMA, parallel=False):
    try:
        root = Path(root)
        root.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(root / database, timeout=60)) as db:
            _tables(db)
            db.commit()
            db.execute("BEGIN")
            old = _read(db, domain=domain, schema=schema)
            previous_pair = freshness.stored_pair(db)
            if old and if_due and 0 <= time.time() - old[1][2] < 86400:
                try:
                    read_freshness(db, old[0], old[1][0])
                except freshness.FreshnessError:
                    pass
                else:
                    db.rollback()
                    return True
            db.rollback()
            raw = read("index.json", INDEX_LIMIT)
            signature = read("index.sig", 64)
            index = verified_index(raw, signature, domain=domain, schema=schema)
            pair = freshness.fetch_pair(read, required=previous_pair is not None
                                        or index["revision"] >= freshness.MIN_REVISION)
            statement = verified_freshness(*pair, raw, index) if pair is not None else None
            freshness.current(statement, time.time())
            _check_successor(old, previous_pair, index, raw, statement)
            shards = _prepare_shards(db, index, read, parallel=parallel)
            db.execute("BEGIN EXCLUSIVE" if statement is not None else "BEGIN IMMEDIATE")
            stored = db.execute("SELECT raw,sig,checked FROM edition WHERE id=1").fetchone()
            latest_pair = freshness.stored_pair(db)
            if stored != (old[1] if old else None) or latest_pair != previous_pair:
                current = _read(db, domain=domain, schema=schema)
                _check_successor(current, latest_pair, index, raw, statement)
            freshness.current(statement, time.time())
            if pair is not None:
                db.execute("CREATE TABLE IF NOT EXISTS freshness "
                           "(id INTEGER PRIMARY KEY CHECK(id=1),raw BLOB NOT NULL,sig BLOB NOT NULL)")
                db.execute("INSERT INTO freshness(id,raw,sig) VALUES (1,?,?) "
                           "ON CONFLICT(id) DO UPDATE SET raw=excluded.raw,sig=excluded.sig", pair)
            db.execute("DELETE FROM shard")
            db.executemany("INSERT INTO shard(path,data) VALUES (?,?)", shards.items())
            db.execute("INSERT INTO edition(id,raw,sig,checked) VALUES (1,?,?,?) "
                       "ON CONFLICT(id) DO UPDATE SET raw=excluded.raw,sig=excluded.sig,checked=excluded.checked",
                       (raw, signature, int(time.time())))
            freshness.current(statement, time.time())
            db.commit()
            return True
    except ERRORS as exc:
        record_failure(exc)
        return False


def lookup(root, package, from_version, to_version, *, manager="npm", database=DB, domain=DOMAIN, schema=SCHEMA):
    """Return None only if no complete locally trusted v2 edition is available."""
    if (not isinstance(package, str) or not PKG.fullmatch(package)
            or not isinstance(from_version, str) or not VERSION.fullmatch(from_version)
            or not isinstance(to_version, str) or not VERSION.fullmatch(to_version)):
        return None
    if root is None or not (Path(root) / database).is_file():
        return None
    try:
        path = Path(root) / database
        with stable_read(path), closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
            db.execute("BEGIN")
            old = read_index(db, domain=domain, schema=schema)
            if not old:
                return None
            index = old[0]
            window = read_freshness(db, index, old[1][0])
            bucket = hashlib.sha256(package.encode("ascii")).hexdigest()[:2]
            result = {"ok": True, "authority": "ADVISORY_ONLY", "status": "no-matching-record",
                      "snapshotSource": "verified-pages", "snapshotSchema": schema,
                      "knowledge": [], "observations": [], "recipes": []}
            for desc in index["buckets"].get(bucket, []):
                for record in read_shard(db, desc, bucket, window, require_scope=schema >= 3, typed=schema == 4):
                    strength = query_match(record, package, from_version, to_version, manager)
                    if strength:
                        result["knowledge"].append(projection(record, strength))
                        result["status"] = "found"
            result.update(read_freshness(db, index, old[1][0]))
            return result
    except freshness.FreshnessError as exc:
        return {"ok": True, "authority": "ADVISORY_ONLY", "status": "snapshot-unavailable",
                "snapshotSource": "none", "snapshotSchema": schema,
                "knowledge": [], "observations": [], "recipes": [], **exc.details()}
    except ERRORS:
        return None

