"""Finite Yarn Classic parent proposals. Only the subsequent lock audit verifies impact."""
from __future__ import annotations

import json
import re
import time
from pathlib import Path

from semantic_version import NpmSpec, Version

from deploom_mcp.audit_evidence import AuditError
from deploom_mcp.decisions import normalize_decision_contract
from deploom_mcp.post_upgrade import _local_inputs, audit_upgrade

_REMOVE = "<remove>"
_STABLE = re.compile(r"(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)")
_NAME = re.compile(r"(?:@[a-z0-9][a-z0-9._-]*/)?[a-z0-9][a-z0-9._-]*")


def _check(ok, code):
    if not ok:
        raise AuditError(code, "Cannot establish a bounded parent group from these inputs")


def _metadata(group, registry, names):
    """Reuse only the host's anonymous planning context. Never fetch on a cache miss."""
    import requests
    from registry_metadata_cache import _entry_is_fresh, _entry_path
    from registry_candidate_diagnostics import registry_packument_error
    from registry_request_context import request_context
    from substrate_identity import tool_build_id

    with requests.Session() as session:
        session.trust_env = False
        context, durable = request_context(session, registry, tool_build_id(),
                                           allow_redirects=group["allowRedirects"])
    _check(durable and context, "group-context-unavailable")
    for name in sorted(names):
        path = _entry_path(Path(group["cache"]), registry, name, context)
        try:
            raw = _local_inputs(path.parent, (path.name,), max_file=48 * 1024 * 1024)[path.name]
            entry = json.loads(raw)
            if (not isinstance(entry, dict)
                    or not _entry_is_fresh(entry, registry, name, 86400, time.time(), context)
                    or entry.get("directAnonymousOrigin") is not True
                    or entry["data"].get("name") != name
                    or registry_packument_error(entry["data"], expected_name=name)):
                raise ValueError()
        except (AuditError, ValueError, TypeError, KeyError) as exc:
            raise AuditError("group-metadata-unavailable", f"Refresh planning metadata for {name}") from exc
        yield name, entry["data"]["versions"]


def _solve(current, parents, group, metadata):
    from peer_solver_model import PackageVariable, PeerOptimizationModel, RequiresAny, forbidden
    from peer_solver_goal import solve_goal_choice
    from project_runtime import normalize_npm_range
    from registry_transport_policy import safe_registry_artifact_url

    lines, removals, additions = group["lines"], set(group["removals"]), group["additions"]
    scope = sorted(set(lines) | removals | set(additions))
    node = Version(group["node"])
    domains, records = {}, {}
    for name, versions in metadata:
        held = current.get(name)
        candidates = []
        if name in additions:
            candidates = [additions[name]]
        elif name in lines:
            candidates = sorted((v for v in versions if _STABLE.fullmatch(v)
                                 and Version(v).major in lines[name] and Version(v) > Version(held)),
                                key=Version)
        if held and name not in parents:
            candidates.insert(0, held)
        records[name] = {}
        for v in candidates:
            row = versions.get(v)
            _check(isinstance(row, dict) and row.get("name") == name and row.get("version") == v,
                   "group-version-metadata")
            if v != held:
                if row.get("deprecated") or not safe_registry_artifact_url(
                        group["registry"], row.get("dist", {}).get("tarball", "")):
                    continue
                engines = row.get("engines", {})
                _check(isinstance(engines, dict), "group-engine-metadata")
                if not NpmSpec(normalize_npm_range(engines.get("node", "*"))).match(node):
                    continue
            records[name][v] = row
        if name in removals:
            records[name][_REMOVE] = {}
        domains[name] = tuple(records[name])
        if not domains[name]:
            return {"status": "BLOCKED", "reason": "NO_ELIGIBLE_VERSION", "packages": [name]}
    _check(set(domains) == set(current) | set(additions), "group-metadata-incomplete")
    _check(sum(map(len, domains.values())) <= 1024, "group-domain-limit")

    variables, constraints, requirements, conflicts = [], [], [], set()
    for name, domain in domains.items():
        scores = []
        for rank, v in enumerate(domain):
            # Minimize removals, then changed declarations, then prefer newer approved versions.
            scores.append((v, (-int(v == _REMOVE), -int(v != current.get(name)),
                               *(rank if name == item else 0 for item in scope))))
            row = records[name][v]
            for field in ("peerDependencies", "dependencies", "optionalDependencies"):
                edges = row.get(field, {})
                _check(isinstance(edges, dict), "group-invalid-metadata")
                for provider, spec in edges.items():
                    peer = field == "peerDependencies"
                    if provider not in scope and not (peer and name in scope):
                        continue
                    # An optional dependency still creates a Yarn lock edge.
                    # Only an optional peer can be satisfied by an absent provider.
                    optional = False
                    if peer:
                        optional = row.get("peerDependenciesMeta", {}).get(provider, {}).get("optional") is True
                    if provider not in domains:
                        if not optional:
                            constraints.append(forbidden([(name, v)], reason="MISSING_PEER"))
                            conflicts.add((name, v))
                        continue
                    # For an ordinary edge within the group, require one compatible
                    # provider to avoid silently reinstalling the previous parent.
                    rule = NpmSpec(normalize_npm_range(spec))
                    allowed = tuple(x for x in domains[provider] if
                                    (optional if x == _REMOVE else rule.match(Version(x))))
                    if not allowed:
                        conflicts.add((name, v))
                    requirements.append(RequiresAny((name, v), provider, allowed, reason=field))
        variables.append(PackageVariable(name, current.get(name, ""), domain, tuple(scores)))
    model = PeerOptimizationModel(tuple(variables), tuple(constraints), tuple(requirements), 2 + len(scope))
    result = solve_goal_choice(model)
    if result.status == "unsat":
        blocked = sorted(n for n, domain in domains.items() if all((n, v) in conflicts for v in domain))
        return {"status": "BLOCKED", "reason": "INCOMPATIBLE_ROOTS", "packages": blocked}
    _check(result.status == "optimal" and result.backend == "z3", "group-solver-incomplete")
    chosen = result.assignment
    return {"status": "PROPOSED", "solver": result.backend,
            "updates": {n: chosen[n] for n in scope if n in current and chosen[n] not in (current[n], _REMOVE)},
            "removals": sorted(n for n in removals if chosen[n] == _REMOVE), "devAdditions": additions,
            "domainSizes": {n: len(domains[n]) for n in scope}, "declarationsChecked": len(current)}


def plan(manual, snapshot, registry, assessment, group):
    from lockfile_consistency import validate_yarn_lock
    from deploom_mcp.parent_trial import _affected_parents

    _check(assessment["status"] in ("PASS", "FAIL"), "group-baseline-incomplete")
    parents = _affected_parents(assessment, group["finding"])
    manifest = manual.read_json(snapshot / "package.json")
    lock = snapshot / "yarn.lock"
    _check(not validate_yarn_lock(snapshot, manifest, lock), "group-invalid-lock")
    selectors = {s: row["version"] for row in manual.parse_yarn_lock_entries(lock) for s in row["selectors"]}
    current = {}
    for section in manual.AUDIT_ROOT_SECTIONS:
        for name, spec in manifest.get(section, {}).items():
            version = selectors.get(f"{name}@{spec}")
            _check(name not in current and version and NpmSpec(spec).match(Version(version)), "group-invalid-root")
            current[name] = version
    lines, removals, additions = group["lines"], set(group["removals"]), group["additions"]
    scope = set(lines) | removals | set(additions)
    _check(not scope.intersection(manifest.get("peerDependencies", {})), "group-peer-declaration")
    _check(len(current) <= 256 and set(lines) <= current.keys() and not current.keys() & additions.keys()
           and removals <= manifest.get("devDependencies", {}).keys(), "group-invalid-scope")
    missing = parents - set(lines) - removals
    if missing:
        result = {"status": "BLOCKED", "reason": "PARENTS_OUTSIDE_SCOPE", "packages": sorted(missing)}
    else:
        result = _solve(current, parents, {**group, "registry": registry},
                        _metadata(group, registry, current.keys() | additions.keys()))
    return {**result, "finding": group["finding"], "parents": sorted(parents), "nodeVersion": group["node"],
            "authority": "PLANNING_ONLY", "securityVerified": False, "runtimeVerified": False}


async def plan_parent_group(project_path, finding, registry, source, node_version, approved_version_lines,
                            approved_dev_removals=None, dev_additions=None, deadline_seconds=180):
    error = {"ok": False, "status": "UNKNOWN", "projectModified": False}
    removals, additions = approved_dev_removals or [], dev_additions or {}
    try:
        lines = normalize_decision_contract({"approvedVersionLines": approved_version_lines})["approvedVersionLines"]
        scope = set(lines) | set(removals) | set(additions)
        _check(_STABLE.fullmatch(node_version) and _NAME.fullmatch(finding)
               and len(node_version) <= 64 and len(finding) <= 214
               and len(scope) <= 16 and all(len(n) <= 214 and _NAME.fullmatch(n) for n in scope)
               and len(removals) == len(set(removals)) and all(len(v) <= 64 for v in additions.values())
               and all(_STABLE.fullmatch(v) for v in additions.values()), "group-invalid-scope")
    except (ValueError, TypeError):
        return {**error, "error": {"code": "group-invalid-scope"}}
    group = {"finding": finding, "lines": lines, "node": node_version, "removals": removals, "additions": additions}
    audit = await audit_upgrade(project_path, registry, source, deadline_seconds=deadline_seconds, _group=group)
    proposal = audit.get("postUpgradeAssessment", {}).get("groupPlan")
    if not audit["ok"] or not proposal:
        return {**error, "error": audit.get("error", {"code": "group-incomplete"})}
    if proposal["status"] == "PROPOSED":
        proposal["verification"] = {"tool": "verify_parent_group", "requires": "candidate_project_path",
                                    "arguments": {"project_path": project_path, "registry": registry,
                                                  "source": source, "finding": finding, "updates": proposal["updates"],
                                                  "removals": proposal["removals"],
                                                  "dev_additions": proposal["devAdditions"],
                                                  "expected_source_input_sha256": audit["sourceInputSha256"]}}
    return {"ok": True, **proposal, "source": source, "sourceInputSha256": audit["sourceInputSha256"],
            "projectModified": False, "artifacts": audit["artifacts"],
            "nextAction": "PREPARE_ISOLATED_GROUP_TRIAL" if proposal["status"] == "PROPOSED" else "REVIEW_SCOPE"}
