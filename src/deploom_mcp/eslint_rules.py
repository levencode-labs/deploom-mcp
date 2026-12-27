"""Compare local ESLint observations without returning project text or rule arguments."""
from collections import Counter
from pathlib import Path
import re

from deploom_mcp.goal_contract import canonical_digest
from deploom_mcp.workspace_campaign import _json, _require
from deploom_mcp.workspace_check_coverage import _eslint_rows, _RULE

HELPER = Path(__file__).with_suffix(".cjs")
_MARKER = "\nDEPLOOM_ESLINT_REPORT="
_INVALID = "TRIAL_ESLINT_RULES_UNPROVEN"


def _hash(value):
    return isinstance(value, str) and re.fullmatch("[0-9a-f]{64}", value)


def observation(output, folder, exit_code):
    # The supervisor combines stdout and stderr. Plugins can warn before the report.
    _require(output.count(_MARKER) == 1, _INVALID)
    report = _json(output.partition(_MARKER)[2].encode())
    _require(isinstance(report, dict) and isinstance(report.get("profiles"), dict), _INVALID)
    rows = report.get("files")
    checked = _eslint_rows(rows, folder, exit_code, set())
    profiles = {}
    for key, entries in report["profiles"].items():
        _require(_hash(key) and isinstance(entries, list), _INVALID)
        rules = {}
        for entry in entries:
            _require(isinstance(entry, list) and len(entry) == 3, _INVALID)
            name, severity, options = entry
            _require(isinstance(name, str) and _RULE.fullmatch(name) and name not in rules
                     and type(severity) is int and severity in (1, 2) and _hash(options), _INVALID)
            rules[name] = (severity, options)
        profiles[key] = rules
    files = {}
    pairs = 0
    for row in rows:
        path = Path(row["filePath"]).relative_to(folder).as_posix()
        key = row.get("profile")
        _require(path in checked and isinstance(key, str) and key in profiles, _INVALID)
        pairs += len(profiles[key])
        _require(pairs <= 2_000_000, "TRIAL_ESLINT_RULE_LIMIT")
        messages = Counter()
        for m in row["messages"]:
            line, column = m.get("line"), m.get("column")
            _require(_hash(m["message"]) and all(v is None or type(v) is int and v > 0 for v in (line, column)),
                     _INVALID)
            messages[m["ruleId"], m["severity"], line, column, m["message"]] += 1
        files[path] = profiles[key], messages
    summary = {"configuredPairs": pairs, "findings": sum(sum(m.values()) for _, m in files.values()),
               "profileDigest": canonical_digest(sorted((p, canonical_digest(r)) for p, (r, _) in files.items()))}
    return files, summary


def compare(baseline, candidate):
    """Compare only shared paths. File loss has a separate, stricter gate."""
    categories = ("disabled", "weakened", "optionsChanged", "strengthened", "enabled",
                  "noLongerReported", "newFindings")
    changes = {name: {"count": 0, "examples": []} for name in categories}
    totals = {name: Counter() for name in categories}

    def record(category, count=1, **detail):
        group = changes[category]
        group["count"] += count
        totals[category][rule] += count
        if len(group["examples"]) < 16:
            group["examples"].append({"file": path, "rule": rule, **detail})

    common = baseline.keys() & candidate.keys()
    for path in sorted(common):
        old, before = baseline[path]
        new, after = candidate[path]
        for rule in sorted(old.keys() | new.keys()):
            a, x = old.get(rule, (0, None))
            b, y = new.get(rule, (0, None))
            if a != b:
                kind = ("disabled" if not b else "enabled" if not a else "weakened" if b < a else "strengthened")
                record(kind, before=a, after=b)
            if a and b and x != y:
                record("optionsChanged")
        for category, diff in (("noLongerReported", before - after), ("newFindings", after - before)):
            for (rule, severity, line, column, _), n in diff.items():
                record(category, n, severity=severity, line=line, column=column)
    for name, counts in totals.items():
        changes[name]["distinctRules"] = len(counts)
        changes[name]["byRule"] = dict(counts.most_common(32))
    status = "NO_WEAKENING_OBSERVED"
    if not common:
        status = "UNPROVEN"
    elif changes["disabled"]["count"] or changes["weakened"]["count"]:
        status = "RULE_REGRESSION"
    elif changes["optionsChanged"]["count"]:
        status = "OPTIONS_REVIEW_REQUIRED"
    return {"status": status, "commonFiles": len(common), **changes}
