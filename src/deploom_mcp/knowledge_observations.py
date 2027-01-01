"""Read explicit project inputs once for typed knowledge; never execute project code."""
from __future__ import annotations

import hashlib
import json
import platform
import re
import sys
import time
from pathlib import Path

from .goal_contract import GoalContractError, canonical_digest
from .knowledge_lock_identity import npm_inputs, npm_slot
from .knowledge_recipient import _matches, _override, _spec, native_dependencies, observe_declarations
from .workspace_input_io import selected_root
from .workspace_inventory import SECTIONS, _pairs, _read, _read_bytes, _safe

_PNPM_DECLARATION = re.compile(
    r"pnpm@((?:0|[1-9][0-9]*)(?:\.(?:0|[1-9][0-9]*)){2})(?:\+sha(?:224|256|512)\.[a-f0-9]+)?"
)
_PNPM_LOCK_LIMIT = 2 * 1024 * 1024
_PNPM_CONFLICTS = ("package-lock.json", "npm-shrinkwrap.json", "yarn.lock", "bun.lock", "bun.lockb",
                   "deno.lock", "pnpm-workspace.yaml")


def _pnpm_conflict(project):
    for name in _PNPM_CONFLICTS:
        try:
            (project / name).lstat()
        except FileNotFoundError:
            continue
        return True
    return False


def _pnpm_declaration(project, needed):
    """Observe an explicit manager declaration for typed cards with one root importer."""
    from .workspace_manager_contract import _yaml

    if not project.is_absolute() or ".." in project.parts:
        return None
    try:
        with selected_root(project, _safe(project, directory=True)) as handle:
            if _pnpm_conflict(project):
                return None
            manifest_raw, manifest = _read(project / "package.json", 2 * 1024 * 1024,
                                           root=project, root_handle=handle)
            declared = manifest.get("packageManager")
            if "workspaces" in manifest or not isinstance(declared, str) or len(declared) > 256:
                return None
            match = _PNPM_DECLARATION.fullmatch(declared)
            if match is None:
                return None
            lock_raw = _read_bytes(project / "pnpm-lock.yaml", _PNPM_LOCK_LIMIT, root=project, root_handle=handle)
            # Multiple documents or non-root importers can only supply advisory
            # selector diagnostics. Avoid building the entire package graph here.
            normalized = lock_raw.replace(b"\r\n", b"\n")
            importers_prefix = normalized.partition(b"\nimporters:\n")[2].partition(b"\npackages:\n")[0]
            if b"\n---\n" in normalized or len(re.findall(rb"(?m)^  [^ \n].*:$", importers_prefix)) > 1:
                return None
            lock = _yaml(lock_raw)
            if not isinstance(lock, dict) or str(lock.get("lockfileVersion")) != "9.0":
                return None
            importers = lock.get("importers")
            if not isinstance(importers, dict) or set(importers) != {"."} or not isinstance(importers["."], dict):
                return None
            captured = {"package.json": manifest_raw, "pnpm-lock.yaml": lock_raw}
            if any(_read_bytes(project / name, len(raw), root=project, root_handle=handle) != raw
                   for name, raw in captured.items()) or _pnpm_conflict(project):
                return None
    except (OSError, ValueError, TypeError, GoalContractError, RecursionError):
        return None
    result = {"status": "OBSERVED", "manager": "pnpm", "managerMode": "pnpm", "managerVersion": match[1],
            "managerBasis": "LOCAL_PNPM_DECLARATION", "continuity": "READ_TWICE_ONLY_NOT_AN_EXECUTION_BINDING",
            "inputDigest": canonical_digest({name: hashlib.sha256(raw).hexdigest() for name, raw in captured.items()})}
    result["dependencies"] = native_dependencies("pnpm", lock_raw, manifest, needed, lock)
    observe_declarations(result, manifest, needed)
    for name in needed:
        if _override(lock.get("overrides"), name):
            result["_resolutionPolicy"][name] = "RESOLUTION_OVERRIDE"
    return result


def _npm_lock_dependencies(packages, needed, lock_name, lock_digest):
    if not isinstance(packages, dict):
        raise ValueError("Invalid npm lock packages")
    owners = {name: [] for name in sorted(needed)}
    first_version, multiple_slots, mixed_versions = {}, set(), set()
    for slot, entry in packages.items():
        _, separator, name = ("/" + slot).rpartition("/node_modules/")
        if separator:
            if name in needed:
                version = npm_slot(entry, name)
                if name in first_version:
                    multiple_slots.add(name)
                    if version is None or first_version[name] != version:
                        mixed_versions.add(name)
                else:
                    first_version[name] = version
        elif isinstance(entry, dict):
            declared = set()
            for section in SECTIONS:
                declared.update(needed.intersection(entry.get(section, {})))
            for name in declared:
                if len(owners[name]) <= 16:
                    owners[name].append(slot)

    dependencies, ambiguous_selections = {}, set()
    for name, declaring in owners.items():
        if not declaring:
            continue
        if len(declaring) > 16:
            dependencies[name] = [{"version": None, "reason": "DEPENDENCY_OWNER_LIMIT"}]
            continue
        # A signed predicate names the dependency but cannot distinguish installed owners.
        if name in mixed_versions:
            dependencies[name] = [{"version": None, "reason": "LOCKED_DEPENDENCY_OWNER_AMBIGUOUS"}]
            continue
        if name in multiple_slots or len(declaring) > 1:
            ambiguous_selections.add(name)
        rows = []
        for owner in sorted(declaring):
            segments = owner.split("/") if owner else []
            candidates = ["/".join([*segments[:depth], "node_modules", name])
                          for depth in range(len(segments), -1, -1)]
            slot = next((candidate for candidate in candidates if candidate in packages), None)
            version = npm_slot(packages.get(slot), name)
            section, spec = _spec(packages[owner], name)
            if version is None or not section or _matches(version, spec) is None:
                rows.append({"version": None, "reason": "OWNING_LOCK_ENTRY_UNAVAILABLE"})
            else:
                rows.append({"version": version, "lockEntry": slot, "workspace": owner or ".",
                             **({"selectorMismatch": True} if not _matches(version, spec) else {}),
                             "path": lock_name, "beforeSha256": lock_digest})
        dependencies[name] = rows
    return dependencies, ambiguous_selections


def enrich(observation, project_path, predicates, *, syntax=None, selected_packages=None, packages=()):
    observed = _typed_observation(observation, project_path, predicates, syntax=syntax,
                                  selected_packages=selected_packages, packages=packages)
    # Isolate diagnostic-only hints from the signed applicability evaluator.
    dependencies = observed.get("dependencies", {})
    missing = set(packages) - dependencies.keys()
    npm_context = None
    if observed.get("manager") == "npm" and observed.get("contextDigest"):
        # A nested version prevents a signed owner claim. A checked root slot
        # can still answer the narrower question about the root declaration.
        npm_context = observed["contextDigest"]
        missing.update(name for name in packages if any(
            row.get("reason") in {"LOCKED_DEPENDENCY_OWNER_AMBIGUOUS", "OWNING_LOCK_ENTRY_UNAVAILABLE"}
            for row in dependencies.get(name, ())))
    if project_path and missing and observed.get("reason") != "PROJECT_INPUT_UNAVAILABLE_OR_CHANGED":
        from .knowledge_lock_diagnostics import lock_hints
        return {**observed, "_lockHints": lock_hints(project_path, missing, npm_context=npm_context)}
    return observed


def _typed_observation(observation, project_path, predicates, *, syntax, selected_packages, packages):
    if not project_path or not (predicates or packages):
        return observation
    needed = set(packages) | {p["package"] for p in predicates if p["kind"] in {"PEER_VERSION", "TOOLCHAIN_VERSION"}}
    if observation.get("status") != "OBSERVED":
        if observation.get("reason") not in {"unsupported-manager", "WORKSPACE_INPUT_LIMIT"}:
            return observation
        observation = _pnpm_declaration(Path(project_path), needed) or observation
        if observation.get("status") != "OBSERVED":
            return observation
    result = dict(observation)
    project = Path(project_path)
    captured = {}

    def read(name, limit):
        raw = _read_bytes(project / name, limit, root=project)
        captured[name] = raw
        return json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_pairs)

    try:
        if observation.get("managerBasis") == "LOCAL_PNPM_DECLARATION":
            manifest = None  # Already bound to the pnpm lock and checked twice.
        else:
            manifest = read("package.json", 2 * 1024 * 1024)
            observe_declarations(result, manifest, needed)
        workspace_kind = observation.get("workspaceKind")
        if workspace_kind in {"NPM_WORKSPACES", "OTHER_WORKSPACES"}:
            result["workspaceMode"] = "WORKSPACE"
        elif workspace_kind == "STANDALONE" and observation.get("manager") != "pnpm":
            result["workspaceMode"] = "STANDALONE"
        else:
            result.pop("workspaceMode", None)
        declared = (manifest or {}).get("packageManager", "")
        match = re.fullmatch(r"(?:npm|pnpm|yarn)@(\d+\.\d+\.\d+)(?:\+sha(?:224|256|512)\.[a-f0-9]+)?", declared)
        if (manifest is not None and "packageManager" in manifest
                and (not match or declared.partition("@")[0] != result.get("manager"))):
            raise ValueError("Conflicting package manager declaration")
        if match:
            result["managerVersion"] = match[1]
        dependencies = result.get("dependencies", {})
        if result.get("manager") == "yarn":
            from .workspace_manager_contract import _yaml
            if result.get("managerMode") == "yarn-berry":
                try:
                    raw = _read_bytes(project / ".yarnrc.yml", 64 * 1024, root=project)
                    captured[".yarnrc.yml"] = raw
                    config = _yaml(raw)
                    linker = config.get("nodeLinker") if isinstance(config, dict) else None
                    if linker in ("node-modules", "pnp"):
                        result["managerMode"] = "yarn-berry-" + linker
                        result["linkerBasis"] = "DECLARED_YARNRC_NODE_LINKER"
                except FileNotFoundError:
                    pass
            captured["yarn.lock"] = _read_bytes(project / "yarn.lock", 2 * 1024 * 1024, root=project)
            dependencies = native_dependencies(result["managerMode"], captured["yarn.lock"], manifest, needed)
        if result.get("manager") == "npm":
            try:
                lock = read("npm-shrinkwrap.json", 32 * 1024 * 1024)
                lock_name = "npm-shrinkwrap.json"
            except FileNotFoundError:
                lock = read("package-lock.json", 32 * 1024 * 1024)
                lock_name = "package-lock.json"
            if needed:
                workspace = workspace_kind == "NPM_WORKSPACES"
                if workspace != ("workspaces" in manifest):
                    raise ValueError("Workspace context changed")
                checked = npm_inputs(lock, manifest, needed, workspace)
                if workspace:
                    from .workspace_inventory import observe_npm_workspace
                    verified = observe_npm_workspace(project)
                    hashes = verified["identity"]["manifestInputs"]
                    if any(hashes.get(name) != hashlib.sha256(raw).hexdigest() for name, raw in captured.items()):
                        raise ValueError("Workspace changed")
                dependencies, ambiguous_selections = _npm_lock_dependencies(
                    checked, needed, lock_name, hashlib.sha256(captured[lock_name]).hexdigest(),
                )
                if ambiguous_selections:
                    result["_ambiguousDependencySelections"] = sorted(ambiguous_selections)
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
        if result.get("manager") in ("npm", "yarn"):
            # A newly created/removed lock or linker file invalidates the observation too.
            from .knowledge_lock_diagnostics import _canonical
            from .project_capabilities import _inputs
            if _canonical(project) not in captured:
                raise ValueError("Conflicting lockfiles")
            with selected_root(project, _safe(project, directory=True)) as handle:
                current, _ = _inputs(project, handle)
            if canonical_digest({name: hashlib.sha256(raw).hexdigest() for name, raw in current.items()}) != result["inputDigest"]:
                raise GoalContractError("KNOWLEDGE_PROJECT_INPUT_CHANGED")
        if captured:
            result["contextDigest"] = canonical_digest({name: hashlib.sha256(raw).hexdigest()
                                                        for name, raw in captured.items()})
        else:
            result["contextDigest"] = result["inputDigest"]
        return result
    except (OSError, ValueError, TypeError, KeyError, GoalContractError, RecursionError, AttributeError):
        return {"status": "UNAVAILABLE", "reason": "PROJECT_INPUT_UNAVAILABLE_OR_CHANGED",
                "_resolutionPolicy": result.get("_resolutionPolicy", {})}


def public_observation(observation):
    """Keep source observations on their cards; never emit manifests or private source bodies."""
    # A manager is observable from a verified local lock even when the entire
    # workspace cannot be inventoried. Keep it separate from predicate inputs.
    hints = observation.get("_lockHints")
    if hints and observation.get("status") != "OBSERVED":
        profile = next(iter(hints.values()))[3]
        if profile["manager"] in ("pnpm", "npm"):
            return {**profile, "capabilityReason": observation.get("reason")}
    return {key: value for key, value in observation.items()
            if not key.startswith("_") and key not in {"syntax", "dependencies", "selectedPackages"}}
