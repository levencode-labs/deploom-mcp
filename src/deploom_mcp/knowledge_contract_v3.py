"""Versioned typed record schema for the parallel v4 signed edition.

Strict deployed v2/v3 readers continue to receive schema-2 records. An optional
typed condition has authority only when it is included in this signed record.
"""
import json

from . import knowledge_contract_v2 as legacy
from .knowledge_predicates import validate as validate_predicates


def validate_record(row, *, source_pattern=legacy.SOURCE):
    if not isinstance(row, dict) or type(row.get("schema")) is not int or row["schema"] != 3:
        raise ValueError("Typed knowledge requires record schema 3")
    if "evidenceScope" not in row:
        raise ValueError("Typed knowledge requires explicit evidence scope")
    old = {key: value for key, value in row.items() if key != "applicability"}
    old["schema"] = 2
    legacy.validate_record(old, source_pattern=source_pattern)
    if "applicability" in row:
        validate_predicates(row["applicability"], len(row["conditions"]))
    if len(json.dumps(row, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()) > legacy.MAX_RECORD_BYTES:
        raise ValueError("Typed knowledge record exceeds budget")
    return row
