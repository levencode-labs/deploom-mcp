"""Compare one advisory across two confirmed physical npm package trees."""
from __future__ import annotations

from collections import defaultdict
import json
import re


_PACKAGE = r"(?:@[a-z0-9_~-][a-z0-9._~-]*/)?[a-z0-9_~-][a-z0-9._~-]*"
_NAME = re.compile(_PACKAGE)
_SLOT = re.compile(rf"(?:node_modules/{_PACKAGE}/)*node_modules/({_PACKAGE})")
_VERSION = re.compile(r"[0-9A-Za-z.+-]{1,128}")
_SECTIONS = ("peerDependencies", "dependencies", "optionalDependencies", "devDependencies")
_MAX_SLOTS = 20_000
_MAX_DECLARATIONS = 100_000
_MAX_WALK = 200_000
_MAX_PATH_HOPS = 8_192
_MAX_REPORT_BYTES = 512 * 1024


class _Unproven(ValueError):
    pass


def _name(value):
    return isinstance(value, str) and len(value) <= 214 and _NAME.fullmatch(value)


def _graph(packages, package, members):
    from resolution_inventory import npm_lock_resolution_slots
    from workspace_npm_lock_delta import _edges, peer_context

    if not isinstance(packages, dict) or not isinstance(packages.get(""), dict):
        raise _Unproven("MISSING_ROOT")
    if len(packages) > _MAX_SLOTS:
        raise _Unproven("SLOT_LIMIT")

    root = packages[""]
    if root.get("link") or bool(members) != bool(root.get("workspaces")):
        raise _Unproven("UNSUPPORTED_ROOT")
    root_version = root.get("version")
    if not isinstance(root_version, str) or not _VERSION.fullmatch(root_version):
        root_version = None
    versions = {"": root_version}
    targets = {}
    declarations = 0
    for slot, row in packages.items():
        if not isinstance(slot, str) or not isinstance(row, dict):
            raise _Unproven("INVALID_SLOT")
        if slot in members:
            if (not _name(members[slot]) or members[slot] == package
                    or ("version" in row and not _VERSION.fullmatch(row["version"]))):
                raise _Unproven("UNSUPPORTED_MEMBER")
            versions[slot] = row.get("version")
        elif slot:
            owner, sep, suffix = slot.partition("/node_modules/")
            relative = "node_modules/" + suffix if sep and owner in members else slot
            match = _SLOT.fullmatch(relative) if len(slot) <= 1024 else None
            if not match:
                raise _Unproven("INVALID_SLOT")
            if row.get("link"):
                if members:
                    if (row.get("resolved") not in members
                            or slot != "node_modules/" + members[row["resolved"]]):
                        raise _Unproven("UNSUPPORTED_LINK")
                    continue
                if row != {"link": True, "resolved": ""} or row["link"] is not True:
                    raise _Unproven("UNSUPPORTED_LINK")
                name, version = root.get("name"), root_version
            else:
                name, version = row.get("name", match[1]), row.get("version")
            if not _name(name) or not isinstance(version, str) or not _VERSION.fullmatch(version):
                raise _Unproven("SLOT_IDENTITY_UNPROVEN")
            versions[slot] = version
            if name == package:
                targets[slot] = version

        for section in _SECTIONS:
            deps = row.get(section, {})
            if not isinstance(deps, dict):
                raise _Unproven("INVALID_DECLARATIONS")
            declarations += len(deps)
            if declarations > _MAX_DECLARATIONS:
                raise _Unproven("DECLARATION_LIMIT")
            if any(not _name(name) for name in deps):
                raise _Unproven("INVALID_DECLARATIONS")
        if not isinstance(row.get("peerDependenciesMeta", {}), dict):
            raise _Unproven("INVALID_PEER_METADATA")

    outgoing, incoming = defaultdict(list), defaultdict(list)
    for member in sorted(members):
        name = members[member]
        outgoing[""].append(("workspaces", name, member))
        incoming[member].append(("", "workspaces", name))
    for slot, row in packages.items():
        # A self-link re-enters the root, which already starts every simple route.
        if row.get("link"):
            continue
        selected = {}
        resolved = _edges(packages, slot)
        for section in _SECTIONS:
            if slot and slot not in members and section == "devDependencies":
                continue
            for name in row.get(section, {}):
                if (section, name) in resolved:
                    _, provider = resolved[section, name]
                    selected[name] = (section, provider)
        for name, (section, provider) in sorted(selected.items()):
            if provider is None and members:
                # The version resolver abstains on versionless workspaces. The installed
                # link still proves a path, even for an optional declaration.
                context = peer_context(slot) if section == "peerDependencies" else slot
                nearest = next((p for p in npm_lock_resolution_slots(name, context) if p in packages), None)
                if nearest is not None:
                    link = packages[nearest]
                    if not link.get("link") or link.get("resolved") not in members:
                        raise _Unproven("PROVIDER_IDENTITY_MISMATCH")
                    provider = (nearest, None)
            if provider is None:
                meta = row.get("peerDependenciesMeta", {}).get(name, {})
                if section == "peerDependencies" and not isinstance(meta, dict):
                    raise _Unproven("INVALID_PEER_METADATA")
                if section == "optionalDependencies" or (
                    section == "peerDependencies" and meta.get("optional") is True
                ):
                    continue
                raise _Unproven("REQUIRED_PROVIDER_UNPROVEN", {
                    "consumerSlot": slot, "section": section, "dependency": name,
                })
            location, _ = provider
            spec = row[section][name]
            if not isinstance(spec, str) or not spec or len(spec) > 2048:
                raise _Unproven("INVALID_DECLARATIONS")
            expected = name
            if spec.startswith("npm:"):
                alias = re.fullmatch(rf"npm:({_PACKAGE})(?:@[^@]+)?", spec)
                if not alias:
                    raise _Unproven("INVALID_ALIAS")
                expected = alias[1]
            target = packages[location]
            if target.get("link") and target.get("resolved") in members:
                location = target["resolved"]
                if members[location] != expected:
                    raise _Unproven("PROVIDER_IDENTITY_MISMATCH")
                if not slot:
                    # Arborist keeps the root workspace edge over a same-name declaration.
                    continue
            elif target.get("link"):
                if slot or spec != "file:.":
                    raise _Unproven("UNSUPPORTED_LINK")
            elif target.get("name", location.rsplit("node_modules/", 1)[-1]) != expected:
                raise _Unproven("PROVIDER_IDENTITY_MISMATCH")
            outgoing[slot].append((section, name, location))
            incoming[location].append((slot, section, name))
    return targets, versions, outgoing, incoming


def _routes(targets, outgoing, incoming):
    """Enumerate simple paths to a target without expanding irrelevant branches."""
    leads_to_target = set(targets)
    pending = list(targets)
    while pending:
        for consumer, _, _ in incoming.get(pending.pop(), ()):
            if consumer not in leads_to_target:
                leads_to_target.add(consumer)
                pending.append(consumer)

    if "" not in leads_to_target:
        return
    stack = [iter(outgoing.get("", ()))]
    route, seen = [], {""}
    walked, reported_hops = 0, 0
    while stack:
        step = next(stack[-1], None)
        if step is None:
            stack.pop()
            if route:
                seen.remove(route.pop()[2])
            continue
        walked += 1
        if walked > _MAX_WALK:
            raise _Unproven("PATH_WALK_LIMIT")
        location = step[2]
        if location not in leads_to_target or location in seen:
            continue
        route.append(step)
        seen.add(location)
        stack.append(iter(outgoing.get(location, ())))
        if location in targets:
            reported_hops += len(route)
            if reported_hops > _MAX_PATH_HOPS:
                raise _Unproven("PATH_HOP_LIMIT")
            yield tuple(route)


def _step(edge):
    section, dependency, slot = edge
    return {"section": section, "dependency": dependency, "slot": slot}


def _observe(packages, package, affected, members):
    from osv_offline import is_exact_version

    targets, versions, outgoing, incoming = _graph(packages, package, members)
    findings = {}
    for version in set(targets.values()):
        value = affected.get(version)
        findings[version] = value if type(value) is bool and is_exact_version(version) else None

    routes, owners = {}, defaultdict(set)
    for route in _routes(targets, outgoing, incoming):
        slot = route[-1][2]
        owners[slot].add(route[0])
        if findings[targets[slot]] is True:
            routes[route] = targets[slot]
    instances = []
    for slot, version in sorted(targets.items()):
        instance = {
            "slot": slot,
            "version": version,
            "affected": findings[version],
            "dependents": [
                {**_step((section, dependency, consumer)), "version": versions[consumer]}
                for consumer, section, dependency in sorted(incoming.get(slot, ()))
            ],
            "rootOwners": [_step(edge) for edge in sorted(owners[slot])],
        }
        if packages[slot].get("link"):
            instance["linkedTo"] = ""
        instances.append(instance)
    return {
        "instances": instances,
        "affectedCount": sum(row["affected"] is True for row in instances),
    }, routes


def compare_paths(before, after, package, affected, *, members=()):
    """Return a JSON-compatible comparison for one advisory.

    The caller confirms both installed trees, adds each source root as "",
    and supplies a bool for every target version. Empty slot in a dependent
    denotes the project root. Routes use the actual slot at each hop and
    terminal versions are kept separately from route identity.
    """
    if not _name(package) or not isinstance(affected, dict):
        return {"status": "UNPROVEN", "reason": "INVALID_INPUT"}
    result = {"package": package}
    phase = "before"
    try:
        result["before"], previous = _observe(before, package, affected, members)
        phase = "after"
        result["after"], current = _observe(after, package, affected, members)
    except _Unproven as exc:
        result.update(status="UNPROVEN", reason=exc.args[0], phase=phase)
        if len(exc.args) > 1:
            result["unresolvedEdge"] = exc.args[1]
    else:
        if any(row["affected"] is None for side in ("before", "after") for row in result[side]["instances"]):
            result.update(status="UNPROVEN", reason="AFFECTED_VERSION_UNPROVEN")
        else:
            paths = {"removed": [], "remaining": [], "new": []}
            for route in sorted(previous.keys() | current.keys()):
                group = ("removed" if route not in current else
                         "new" if route not in previous else "remaining")
                paths[group].append({
                    "steps": [_step(edge) for edge in route],
                    "beforeVersion": previous.get(route),
                    "afterVersion": current.get(route),
                })
            result["paths"] = paths
            if result["after"]["affectedCount"]:
                result["status"] = "REMAINING"
            elif result["before"]["affectedCount"]:
                result["status"] = "REMOVED"
            else:
                result["status"] = "NOT_OBSERVED"

    # All emitted fields are ASCII, so compact serialized characters equal bytes.
    size = 0
    for part in json.JSONEncoder(separators=(",", ":")).iterencode(result):
        size += len(part)
        if size > _MAX_REPORT_BYTES:
            return {"package": package, "status": "UNPROVEN", "reason": "REPORT_SIZE_LIMIT"}
    return result
