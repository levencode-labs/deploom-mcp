"""Classify npm root overrides for manifest intent without modeling resolution."""
from __future__ import annotations

import re

from semantic_version import NpmSpec

from deploom_mcp.workspace_inventory import SECTIONS, safe_spec


_PACKAGE_NAME = re.compile(r"(?:@[a-z0-9][a-z0-9._-]*/)?[a-z0-9][a-z0-9._-]*")
_MAX_RULES = 256
_MAX_DEPTH = 16


def _package_name(name):
    return (isinstance(name, str) and len(name) <= 214 and _PACKAGE_NAME.fullmatch(name) is not None
            and name not in {"node_modules", "favicon.ico"})


def _ordinary_range(spec, *, stable_only):
    if not safe_spec(spec) or len(spec) > 256:
        return False
    spec = " ".join(spec.split())
    if not all(part.strip() for part in spec.split("||")):
        return False
    if stable_only and ("+" in spec or "-" in spec.replace(" - ", "")):
        return False
    try:
        NpmSpec(spec)
    except (ValueError, AttributeError):
        # NpmSpec can raise AttributeError on malformed hyphen range endpoints.
        return False
    return True


def _ordinary_root_reference(name, sections):
    if name == "constructor" or any(not isinstance(section, dict) for section in sections):
        return False
    specs = [section[name] for section in sections if name in section]
    return len(specs) == 1 and _ordinary_range(specs[0], stable_only=False)


def classify_overrides(manifest: dict, target_names: set[str]) -> dict | None:
    """Count selector entries, including nested self rules, up to the traversal limit."""
    if "overrides" not in manifest or manifest["overrides"] == {}:
        return None
    overrides = manifest["overrides"]
    if not isinstance(overrides, dict):
        return {"status": "BLOCKED", "reason": "OVERRIDES_INVALID", "ruleCount": 0}

    sections = [manifest.get(section, {}) for section in SECTIONS]
    pending = [(overrides, 1)]
    count = 0
    issue = {}
    while pending:
        rules, depth = pending.pop()
        count += len(rules)
        if count > _MAX_RULES or depth > _MAX_DEPTH:
            return {"status": "BLOCKED", "reason": "OVERRIDES_LIMIT_EXCEEDED", "ruleCount": count}
        for name, value in rules.items():
            nested = isinstance(value, dict) and bool(value)
            if nested:
                pending.append((value, depth + 1))
            if issue:
                continue
            if name == ".":
                if depth == 1 or not isinstance(value, str):
                    issue = {"reason": "OVERRIDE_SELECTOR_UNSUPPORTED"}
                    continue
            elif not _package_name(name):
                issue = {"reason": "OVERRIDE_SELECTOR_UNSUPPORTED"}
                continue
            elif name in target_names:
                issue = {"reason": "OVERRIDE_EDITS_TARGET", "package": name}
                continue
            if nested:
                continue
            if isinstance(value, str) and value.startswith("$"):
                ref = value[1:]
                if _package_name(ref) and ref in target_names:
                    issue = {"reason": "OVERRIDE_REFERENCES_TARGET", "package": ref}
                elif not _package_name(ref) or not _ordinary_root_reference(ref, sections):
                    issue = {"reason": "OVERRIDE_REFERENCE_UNSUPPORTED"}
            elif not _ordinary_range(value, stable_only=True):
                issue = {"reason": "OVERRIDE_VALUE_UNSUPPORTED"}

    if issue:
        return {"status": "BLOCKED", "ruleCount": count, **issue}
    return {"status": "HELD", "reason": "OVERRIDES_DISJOINT", "ruleCount": count}
