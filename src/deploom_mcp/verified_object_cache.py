"""Bounded process-local memo of pure byte validation, never trust lifetime.

The current DB bytes and policy are read before using this cache. Raw bytes in
keys make equal mtime/size and digest-substitution insufficient for a hit. Only
successful validation is remembered; callers receive independent copies.
Freshness, access policy, selected source and filesystem continuity are checked
by their existing readers on every operation, outside this pure memo.
"""
from collections import OrderedDict
from threading import Lock

MAX_RAW_BYTES = 4 * 1024 * 1024
MAX_ENTRIES = 128
_entries = OrderedDict()
_raw_bytes = 0
_lock = Lock()


def _copy_json(value):
    # Verifiers admit only bounded JSON trees, without custom objects, shared
    # mutable aliases or cycles. Copy containers; scalar JSON values are immutable.
    if isinstance(value, dict):
        return {key: _copy_json(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_copy_json(item) for item in value]
    return value


def get(key):
    with _lock:
        entry = _entries.get(key)
        if entry is None:
            return None
        _entries.move_to_end(key)
        value = entry[1]
    return _copy_json(value)


def remember(key, raw_size, value):
    global _raw_bytes
    if raw_size > MAX_RAW_BYTES or MAX_ENTRIES < 1:
        return value
    independent = _copy_json(value)
    with _lock:
        previous = _entries.pop(key, None)
        if previous is not None:
            _raw_bytes -= previous[0]
        _entries[key] = (raw_size, independent)
        _raw_bytes += raw_size
        while _raw_bytes > MAX_RAW_BYTES or len(_entries) > MAX_ENTRIES:
            _, (size, _) = _entries.popitem(last=False)
            _raw_bytes -= size
    return value


def clear():
    global _raw_bytes
    with _lock:
        _entries.clear()
        _raw_bytes = 0
