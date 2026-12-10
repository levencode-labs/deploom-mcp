"""Read explicit project inputs once for typed knowledge; never execute project code."""
from __future__ import annotations

import hashlib
import json
import platform
import re
import sys
import time
from pathlib import Path

from .goal_contract import GoalContractError
from .workspace_inventory import _read_bytes


def enrich(observation, project_path, predicates, *, syntax=None, selected_packages=None):
    if not project_path or observation.get("status") != "OBSERVED" or not predicates:
        return observation
    result = dict(observation)
    project = Path(project_path)
    captured = {}

    def read(name, limit):
        raw = _read_bytes(project / name, limit, root=project)
        captured[name] = raw
        return json.loads(raw)

    try:
        manifest = read("package.json", 2 * 1024 * 1024)
        workspace_kind = observation.get("workspaceKind")
        if workspace_kind in {"NPM_WORKSPACES", "OTHER_WORKSPACES"}:
            result["workspaceMode"] = "WORKSPACE"
        elif workspace_kind == "STANDALONE" and observation.get("manager") != "pnpm":
            result["workspaceMode"] = "STANDALONE"
        else:
            result.pop("workspaceMode", None)
        declared = manifest.get("packageManager", "")
        match = re.fullmatch(r"(?:npm|pnpm|yarn)@(\d+\.\d+\.\d+)(?:\+sha(?:224|256|512)\.[a-f0-9]+)?", declared)
        if match and declared.split("@", 1)[0] == result.get("manager"):
            result["managerVersion"] = match[1]
        dependencies = {}
        if result.get("manager") == "npm":
            try:
                lock = read("npm-shrinkwrap.json", 32 * 1024 * 1024)
                lock_name = "npm-shrinkwrap.json"
            except FileNotFoundError:
                lock = read("package-lock.json", 32 * 1024 * 1024)
                lock_name = "package-lock.json"
            needed = {p["package"] for p in predicates if p["kind"] in {"PEER_VERSION", "TOOLCHAIN_VERSION"}}
            for name in sorted(needed):
                rows = []
                packages = lock.get("packages", {})
                owners = [slot for slot, entry in packages.items() if isinstance(entry, dict)
                          and not slot.startswith("node_modules/") and "/node_modules/" not in slot
                          and any(name in entry.get(section, {}) for section in
                                  ("dependencies", "devDependencies", "optionalDependencies", "peerDependencies"))]
                for owner in sorted(owners):
                    segments = owner.split("/") if owner else []
                    candidates = ["/".join([*segments[:depth], "node_modules", name])
                                  for depth in range(len(segments), -1, -1)]
                    slot = next((candidate for candidate in candidates if candidate in packages), None)
                    entry = packages.get(slot)
                    if (isinstance(entry, dict) and entry.get("name", name) == name and not entry.get("link")
                            and isinstance(entry.get("version"), str)):
                        rows.append({"version": entry["version"], "lockEntry": slot, "workspace": owner or ".",
                                     "path": lock_name, "beforeSha256": hashlib.sha256(captured[lock_name]).hexdigest()})
                    else:
                        rows.append({"version": None, "workspace": owner or ".", "reason": "OWNING_LOCK_ENTRY_UNAVAILABLE"})
                if rows:
                    dependencies[name] = rows if len(rows) <= 16 else [{"version": None, "reason": "DEPENDENCY_OWNER_LIMIT"}]
        result["dependencies"] = dependencies
        if selected_packages is not None:
            result["selectedPackages"] = sorted(set(selected_packages))
        machine = platform.machine().lower()
        arch = {"x86_64": "x64", "amd64": "x64", "aarch64": "arm64", "arm64": "arm64",
                "i686": "ia32", "i386": "ia32", "armv7l": "arm"}.get(machine)
        result["platform"] = {"os": sys.platform, "arch": arch, "basis": "CURRENT_HOST_NOT_DEPLOYMENT_TARGET"}
        if syntax is None and any(p["kind"] in {"IMPORT_EXPORT", "API_USAGE", "MODULE_LOADING", "CONFIG_USAGE", "NODE_VERSION"} for p in predicates):
            from .goal_execution_registry import configured_state_root
            from .migration_usage import inspect_usage
            from .workspace_impact import _CONFIGS
            packages = sorted({p["package"] for p in predicates if "package" in p} |
                              {p["recipientPackage"] for p in predicates if "recipientPackage" in p})
            configs = [(pattern, package, tuple(set(keys) | {p["key"] for p in predicates
                        if p["kind"] == "CONFIG_USAGE" and p["package"] == package}))
                       for package, (pattern, keys) in _CONFIGS.items() if package in packages]
            syntax = inspect_usage(project, packages, configured_state_root(), deadline=time.monotonic() + 5,
                                   source_identity=result["inputDigest"], config_keys=configs)
        if syntax is not None:
            result["syntax"] = syntax
            if syntax.get("nodeVersion"):
                result["nodeVersion"] = syntax["nodeVersion"]
            result["unresolvedAliases"] = bool((syntax.get("localCoverage") or {}).get("unresolvedAliases"))
        for name, raw in captured.items():
            if _read_bytes(project / name, len(raw), root=project) != raw:
                raise GoalContractError("KNOWLEDGE_PROJECT_INPUT_CHANGED")
        result["contextDigest"] = hashlib.sha256(json.dumps({name: hashlib.sha256(raw).hexdigest()
                                                for name, raw in sorted(captured.items())}, sort_keys=True).encode()).hexdigest()
        return result
    except (OSError, ValueError, TypeError, KeyError, GoalContractError):
        return {**observation, "typedContextReason": "PROJECT_INPUT_UNAVAILABLE_OR_CHANGED"}


def public_observation(observation):
    """Keep source observations on their cards; never emit manifests or private source bodies."""
    return {key: value for key, value in observation.items()
            if not key.startswith("_") and key not in {"syntax", "dependencies", "selectedPackages"}}
