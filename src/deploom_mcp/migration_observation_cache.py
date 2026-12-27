"""Process-local memo of uncapped, file-local syntax observations."""
from collections import OrderedDict, defaultdict
import json
from threading import Lock

from .migration_sources import digest, encoded

_ENTRIES = OrderedDict()
_NODE_VERSIONS = OrderedDict()
_LOCK = Lock()
_LIMITS = {"perPackage": 16, "total": 48}
_COUNTS = ("parseErrors", "dynamicLoads", "aliasLoads", "dynamicConfigs", "omittedObservations", "omittedSymbols", "unresolvedAliases")


def select(files, identities, context):
    keys = {row["path"]: digest(encoded([context, row["path"], sha, row["configKeys"]]))
            for row, (_, sha) in zip(files, identities, strict=True)}
    hits = {}
    with _LOCK:
        for path, key in keys.items():
            if key in _ENTRIES:
                hits[path] = _ENTRIES[key]
                _ENTRIES.move_to_end(key)
    return keys, hits, [row for row in files if row["path"] not in hits]


def empty(version, context=None):
    with _LOCK:
        node_version = _NODE_VERSIONS.get(context)
    return dict.fromkeys(_COUNTS, 0) | {"parserVersion": version, "parserReportedCpuSeconds": 0.0,
                                      "nodeVersion": node_version,
                                      "observations": [], "observationLimits": dict(_LIMITS), "projectImportsResolved": False,
                                      "sourceEvaluationPerformed": False}


def complete(parsed):
    return parsed.get("observationLimits") == _LIMITS and all(parsed.get(name) == 0 for name in _COUNTS)


def combine(files, hits, parsed, *, prioritized=False):
    if not hits:
        return parsed
    if parsed.get("observationLimits") != _LIMITS or (prioritized and parsed["omittedObservations"]):
        return None
    by_path = defaultdict(list)
    for observation in parsed["observations"]:
        by_path[observation["path"]].append(observation)
    ordered = []
    omitted = parsed["omittedObservations"]
    counts = defaultdict(int)
    for item in files:
        path = item["path"]
        rows = json.loads(hits[path]) if path in hits else by_path[path]
        for row in rows:
            package = row["package"]
            if counts[package] == _LIMITS["perPackage"] or len(ordered) == _LIMITS["total"]:
                if prioritized:
                    # Only the full parse can choose which earlier rows yield to profile matches.
                    return None
                omitted += 1
            else:
                counts[package] += 1
                ordered.append(row)
    # Inserting clean cached rows can only fill the pinned helper's two caps earlier.
    merged = dict(parsed, observations=ordered, omittedObservations=omitted)
    return merged if len(encoded(merged)) <= 65536 else None


def remember(keys, parsed, context=None):
    if not complete(parsed):
        return
    grouped = defaultdict(list)
    for row in parsed["observations"]:
        grouped[row["path"]].append(row)
    if not grouped.keys() <= keys.keys():
        raise ValueError("Unexpected syntax observation path")
    with _LOCK:
        if context is not None and parsed.get("nodeVersion"):
            _NODE_VERSIONS[context] = parsed["nodeVersion"]
            _NODE_VERSIONS.move_to_end(context)
            if len(_NODE_VERSIONS) > 256:
                _NODE_VERSIONS.popitem(last=False)
        for path, key in keys.items():
            _ENTRIES[key] = encoded(grouped[path])
            _ENTRIES.move_to_end(key)
            if len(_ENTRIES) > 256:
                _ENTRIES.popitem(last=False)
