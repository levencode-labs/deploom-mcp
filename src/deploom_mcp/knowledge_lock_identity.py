"""Admit local lock evidence only for identifiable registry slots and owners."""
from __future__ import annotations

import re
from urllib.parse import unquote, urlsplit

from .knowledge_contract_v2 import VERSION
from .workspace_inventory import SECTIONS


def registry_archive(url, name, version):
    """A URL, when present, must agree with the claimed package and version."""
    if not isinstance(url, str) or len(url) > 2048 or any(ord(c) < 33 for c in url):
        return False
    try:
        parsed = urlsplit(url)
    except ValueError:
        return False
    suffix = f"/{name}/-/{name.rpartition('/')[2]}-{version}.tgz"
    return bool(parsed.scheme == "https" and parsed.hostname and not parsed.username and not parsed.password
                and not parsed.query and (not parsed.fragment or re.fullmatch("[a-fA-F0-9]{40,128}", parsed.fragment))
                and unquote(parsed.path).endswith(suffix))


def npm_slot(entry, name):
    if (not isinstance(entry, dict) or entry.get("name", name) != name or entry.get("link")
            or entry.get("inBundle") or entry.get("bundled")):
        return None
    version = entry.get("version")
    if not isinstance(version, str) or not VERSION.fullmatch(version):
        return None
    if "resolved" in entry and not registry_archive(entry["resolved"], name, version):
        return None
    return version


def npm_inputs(lock, manifest, needed, workspace):
    """Member keys are only admissible after full workspace inventory validation."""
    if type(lock.get("lockfileVersion")) is not int or lock["lockfileVersion"] not in (2, 3):
        raise ValueError("Unsupported npm lock generation")
    packages = lock.get("packages")
    if not isinstance(packages, dict) or len(packages) > 100000:
        raise ValueError("Invalid npm lock")
    root = packages.get("", {})
    if not isinstance(root, dict) or root.get("link"):
        raise ValueError("Invalid root")
    for section in SECTIONS:
        declared = manifest.get(section, {})
        locked = root.get(section, {})
        if not isinstance(locked, dict) or not isinstance(declared, dict):
            raise ValueError("Invalid dependency section")
        if any((name in declared) != (name in locked) or declared.get(name) != locked.get(name)
               for name in needed):
            raise ValueError("Stale lock declaration")
    for slot in packages:
        if not slot:
            continue
        parts = slot.split("/")
        if any(part in ("", ".", "..") or not re.fullmatch(r"[A-Za-z0-9_~@.-]+", part) for part in parts):
            raise ValueError("Unsafe npm slot")
        if not workspace and parts[0] != "node_modules":
            raise ValueError("Unexpected lock owner")
    return packages


def pnpm_registry_entry(entry, name, version):
    if not isinstance(entry, dict):
        return False
    resolution = entry.get("resolution", {})
    if (not isinstance(resolution, dict)
            or any(key in resolution for key in ("repo", "commit", "directory", "type"))):
        return False
    if "tarball" in resolution and not registry_archive(resolution["tarball"], name, version):
        return False
    return entry.get("name", name) == name and entry.get("version", version) == version


def pnpm_peer_conflicts(bindings, dependencies):
    """Detect known provider conflicts without interpreting suffixes as proof."""
    conflicts = set()
    for resolution, snapshot in bindings:
        for name, rows in dependencies.items():
            declared = rows[0]["version"]
            providers = set(re.findall(r"\(" + re.escape(name) + r"@([^()]+)", resolution))
            for key in ("dependencies", "optionalDependencies"):
                entries = snapshot.get(key, {})
                if not isinstance(entries, dict):
                    conflicts.add(name)
                elif name in entries:
                    value = entries[name]
                    if not isinstance(value, str):
                        conflicts.add(name)
                    else:
                        providers.add(value.partition("(")[0])
            if providers - {declared}:
                conflicts.add(name)
    return conflicts
