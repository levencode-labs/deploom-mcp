"""Independent signed publication lifetime for native knowledge indices."""
from hashlib import sha256
import re
import sqlite3
from urllib.error import HTTPError

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from .record_contract import parse


DOMAIN = b"DepLoom public migration freshness v1\x00"
MIN_REVISION = 71
AGE = 7 * 86400
MAX_EPOCH = 4_102_444_800
LIMIT = 1024
MISSING = "KNOWLEDGE_FRESHNESS_MISSING"
INVALID = "KNOWLEDGE_FRESHNESS_INVALID"
EXPIRED = "KNOWLEDGE_FRESHNESS_EXPIRED"
FUTURE = "KNOWLEDGE_FRESHNESS_NOT_YET_VALID"
SHARD_UNAVAILABLE = "KNOWLEDGE_BOUNDED_SHARD_UNAVAILABLE"
INDEX_UNAVAILABLE = "KNOWLEDGE_BOUNDED_INDEX_UNAVAILABLE"
SNAPSHOT_BUSY = "KNOWLEDGE_SNAPSHOT_BUSY"


class FreshnessError(ValueError):
    def __init__(self, reason, statement=None):
        self.reason = reason
        self.statement = statement
        super().__init__(reason)

    def details(self):
        states = {MISSING: "MISSING", INVALID: "INVALID", EXPIRED: "EXPIRED",
                  FUTURE: "NOT_YET_VALID", SHARD_UNAVAILABLE: "FRESH",
                  INDEX_UNAVAILABLE: "FRESH",
                  SNAPSHOT_BUSY: "UNKNOWN"}
        return {"reason": self.reason, **_details(states[self.reason], self.statement)}


def is_bound(result):
    # An unreadable in-progress edition may carry a signed lifetime. Its
    # unknown freshness must not authorize an older timeless fallback.
    return result is not None and result.get("freshness") not in (None, "NOT_TIME_BOUNDED")


def _details(status, statement):
    if statement is None:
        return {"freshness": status}
    return {"freshness": status, "issuedAt": statement["issuedAt"], "expiresAt": statement["expiresAt"]}


def verified(raw, signature, schema, public_pin):
    try:
        if (not isinstance(raw, bytes) or not 0 < len(raw) <= LIMIT
                or not isinstance(signature, bytes) or len(signature) != 64):
            raise ValueError("Invalid publication statement size")
        key = Ed25519PublicKey.from_public_bytes(bytes.fromhex(public_pin.read_text(encoding="ascii").strip()))
        key.verify(signature, DOMAIN + sha256(raw).digest())
        statement = parse(raw)
        if (not isinstance(statement, dict)
                or set(statement) != {"schema", "editionSchema", "revision", "indexSha256", "issuedAt", "expiresAt"}
                or any(type(statement[key]) is not int
                       for key in ("schema", "editionSchema", "revision", "issuedAt", "expiresAt"))
                or statement["schema"] != 1
                or statement["editionSchema"] != schema
                or not 25 <= statement["revision"] < 2**53
                or not isinstance(statement["indexSha256"], str)
                or not re.fullmatch(r"[a-f0-9]{64}", statement["indexSha256"])
                or not 0 < statement["issuedAt"] < statement["expiresAt"] < MAX_EPOCH
                or statement["expiresAt"] - statement["issuedAt"] != AGE):
            raise ValueError("Invalid publication statement binding")
        return statement
    except (OSError, ValueError, InvalidSignature) as exc:
        raise FreshnessError(INVALID) from exc


def current(statement, now):
    if statement is None:
        return _details("NOT_TIME_BOUNDED", None)
    if now < statement["issuedAt"]:
        raise FreshnessError(FUTURE, statement)
    if now >= statement["expiresAt"]:
        raise FreshnessError(EXPIRED, statement)
    return _details("FRESH", statement)


def stored_pair(db):
    # Existing reader databases predate this separate table.
    try:
        objects = db.execute("SELECT type FROM sqlite_master WHERE name='freshness' COLLATE NOCASE").fetchall()
        if not objects:
            return None
        if objects != [("table",)]:
            # Inspect the object type before any SELECT can execute a view.
            raise FreshnessError(INVALID)
        return db.execute("SELECT raw,sig FROM freshness WHERE id=1").fetchone() or (None, None)
    except sqlite3.Error as exc:
        # An unreadable retained proof cannot establish a timeless edition.
        raise FreshnessError(INVALID) from exc


def fetch_pair(read, *, required):
    def optional(path, limit):
        try:
            data = read(path, limit)
            if data is None:
                raise FreshnessError(INVALID)
            return data
        except FileNotFoundError:
            return None
        except HTTPError as exc:
            exc.close()
            if exc.code != 404:
                raise
            return None

    raw = optional("freshness.json", LIMIT)
    signature = optional("freshness.sig", 64)
    if raw is None and signature is None and not required:
        return None
    if raw is None or signature is None:
        raise FreshnessError(MISSING)
    return raw, signature
