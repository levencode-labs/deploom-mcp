"""Typed knowledge has an independent signature domain and rollback history.

This edition reuses the established index, transaction and lifetime verifier.
Legacy v2/v3 bytes and trust domains remain valid and are never reinterpreted.
"""
import os
from pathlib import Path

from . import shared_records_v2 as v2

BASE = "https://levencode-labs.github.io/deploom-npm/v4/"
DOMAIN = b"DepLoom public migration records v4\x00"
DB = "signed-records-v4.sqlite"
SCHEMA = 4
ERRORS = v2.ERRORS
verified_freshness = v2.verified_freshness
read_freshness = v2.read_freshness


def explicit_refresh_enabled(root):
    """Activate only in explicit refresh, never by probing a remote endpoint.

    An existing edition keeps its normal refresh route. Readers always apply
    its local publication proof, even when the activation flag is absent.
    """
    return os.environ.get("DEPLOOM_MCP_KNOWLEDGE_V4") == "1" or (Path(root) / DB).is_file()


def verified_shard(raw, desc, bucket):
    return v2.verified_shard(raw, desc, bucket, require_scope=True, typed=True)


def read_shard(db, desc, bucket, window):
    return v2.read_shard(db, desc, bucket, window, require_scope=True, typed=True)


def verified_index(raw, signature):
    return v2.verified_index(raw, signature, domain=DOMAIN, schema=SCHEMA)


def _read(db):
    return v2._read(db, domain=DOMAIN, schema=SCHEMA)


def refresh(root, fetch=v2.get, *, if_due=False):
    return v2.refresh(root, fetch, if_due=if_due, base=BASE, database=DB, domain=DOMAIN, schema=SCHEMA)


def refresh_from_mirror(root, read, *, if_due=False, parallel=False):
    return v2.refresh_from_mirror(root, read, if_due=if_due, database=DB, domain=DOMAIN, schema=SCHEMA, parallel=parallel)


def lookup(root, package, from_version, to_version, *, manager="npm"):
    return v2.lookup(root, package, from_version, to_version, manager=manager,
                     database=DB, domain=DOMAIN, schema=SCHEMA)
