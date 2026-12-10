"""Bounded operational history; never an authority for snapshot readiness."""
from __future__ import annotations

import hashlib
import json
import os
import tempfile
import time
from pathlib import Path
from .source_diagnostics import projection as observation_projection

FILE = "last-refresh.json"
SOURCES = ("osv", "knowledgeV1", "knowledgeV2", "knowledgeV3")
OPTIONAL_SOURCES = ("knowledgeV4",)
REASONS = {"SNAPSHOT_UNAVAILABLE", "SNAPSHOT_STALE", "REFRESH_DISABLED_BY_POLICY",
           "KNOWLEDGE_REFRESH_FAILED"}


def _projection(value):
    if (not isinstance(value, dict) or value.get("schemaVersion") != 1
            or not isinstance(value.get("cacheRootsSha256"), str)
            or len(value["cacheRootsSha256"]) != 64
            or any(char not in "0123456789abcdef" for char in value["cacheRootsSha256"])
            or type(value.get("attemptedAt")) is not int
            or not 0 <= value["attemptedAt"] <= int(time.time()) + 300
            or not isinstance(value.get("sources"), dict)
            or not set(SOURCES) <= set(value["sources"]) <= set(SOURCES + OPTIONAL_SOURCES)):
        raise ValueError("Invalid refresh history")
    sources = {}
    for name in SOURCES + tuple(n for n in OPTIONAL_SOURCES if n in value["sources"]):
        row = value["sources"][name]
        if not isinstance(row, dict) or row.get("status") not in ("READY", "UNKNOWN"):
            raise ValueError("Invalid refresh history")
        sources[name] = {"status": row["status"]}
        if row["status"] == "UNKNOWN":
            reason = row.get("reason")
            sources[name]["reason"] = reason if reason in REASONS else "REFRESH_FAILED"
        observed = observation_projection(row.get("observations"))
        if observed is not None:
            sources[name]["observations"] = observed
    return {"schemaVersion": 1, "attemptedAt": value["attemptedAt"], "sources": sources,
            "cacheRootsSha256": value["cacheRootsSha256"],
            "authority": "OPERATIONAL_HISTORY_ONLY"}


def _binding(root, records_root):
    root = Path(root)
    records = Path(records_root) if records_root is not None else root.parent / "records"
    raw = json.dumps([os.path.normcase(str(path.resolve())) for path in (root, records)],
                     ensure_ascii=True, separators=(",", ":")).encode()
    return hashlib.sha256(raw).hexdigest()


def read(root, records_root=None):
    try:
        with (Path(root) / FILE).open("rb") as stream:
            raw = stream.read(16_385)
        if len(raw) > 16_384:
            raise ValueError("Refresh history exceeds bound")
        value = _projection(json.loads(raw))
        if value["cacheRootsSha256"] != _binding(root, records_root):
            return {"status": "NOT_APPLICABLE", "authority": "OPERATIONAL_HISTORY_ONLY"}
        return {"status": "RECORDED", **value}
    except FileNotFoundError:
        return {"status": "NOT_RECORDED", "authority": "OPERATIONAL_HISTORY_ONLY"}
    except (OSError, ValueError, TypeError, KeyError):
        return {"status": "UNREADABLE", "authority": "OPERATIONAL_HISTORY_ONLY"}


def record(root, report, records_root=None):
    """Called by explicit refresh only. Never create a missing cache directory."""
    root = Path(root)
    if not root.is_dir():
        return False
    try:
        value = _projection({"schemaVersion": 1, "attemptedAt": int(time.time()),
                             "sources": report["sources"], "cacheRootsSha256": _binding(root, records_root)})
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=root,
                                         prefix=".refresh-", delete=False) as stream:
            staged = Path(stream.name)
            json.dump(value, stream, sort_keys=True, separators=(",", ":"))
            stream.write("\n")
        try:
            os.replace(staged, root / FILE)
        finally:
            staged.unlink(missing_ok=True)
        return True
    except (OSError, ValueError, TypeError, KeyError):
        return False
