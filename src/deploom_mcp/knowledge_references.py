"""Optional bundled reference links, bound to exact signed record content.

The catalog was reviewed against retained immutable Git bytes. References are
not part of a publisher's signed record and their target bytes are not present
in the client. No URL is fetched and no evidence level is upgraded here.
"""
from functools import lru_cache
from copy import deepcopy
import hashlib
import json
from pathlib import Path

CATALOG_SHA256 = "c3f122c0d5e2dd0bd430e49f680652ad657bc0853bdf40ea049635e715433948"
CATALOG = Path(__file__).with_name("knowledge-reference-catalog.json")


def _parse(raw):
    if not isinstance(raw, bytes) or len(raw) > 100_000 or hashlib.sha256(raw).hexdigest() != CATALOG_SHA256:
        raise ValueError("Reference catalog bytes differ from reviewed source")
    data = json.loads(raw)
    if data.get("schema") != 1 or not isinstance(data.get("records"), dict):
        raise ValueError("Invalid reference catalog")
    return data


@lru_cache(maxsize=1)
def _catalog():
    try:
        with CATALOG.open("rb") as stream:
            return _parse(stream.read(100_001))
    except (OSError, ValueError, TypeError):
        return None


def references_for(record):
    catalog = _catalog()
    if catalog is None:
        return None
    entry = catalog["records"].get(record["id"])
    if entry is None:
        return None
    raw_record = {key: value for key, value in record.items() if key not in {"evidenceScope", "applicability"}}
    if record.get("schema") == 3:
        raw_record["schema"] = 2
    raw = (json.dumps(raw_record, sort_keys=True, separators=(",", ":"), ensure_ascii=True) + "\n").encode()
    if (hashlib.sha256(raw).hexdigest() != entry["recordSha256"]
            or record["evidence"]["source"] != entry["source"]
            or record["evidence"]["fixtureSha256"] != entry["fixtureSha256"]
            or ("evidenceScope" in record and record["evidenceScope"]["retainedInputSha256"] != entry["retainedInputSha256"])):
        return None
    return {"provenance": {"kind": "BUNDLED_REVIEWED_REFERENCE_CATALOG", "catalogSha256": CATALOG_SHA256,
                           "sourceCommit": catalog["sourceCommit"], "signedRecord": False,
                           "referencedBytesAvailable": False},
            **{key: deepcopy(entry[key]) for key in ("reports", "manifests", "ci", "jointMigration")}}
