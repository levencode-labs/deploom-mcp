"""Finite alternatives for an exact npm request. Every proposal requires its own live review."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import sys
import tempfile
from types import SimpleNamespace

from semantic_version import Version

from deploom_mcp.dependency_audit import AuditError
from deploom_mcp.distribution import resolve_core_dir
from deploom_mcp.goal_contract import GoalContractError, canonical_digest
from deploom_mcp.workspace_campaign import _require
from deploom_mcp.workspace_goal_request import validate_goal_request
from deploom_mcp.workspace_input_io import bound_directory
from deploom_mcp.workspace_inventory import _read, observe_npm_workspace
from deploom_mcp.workspace_native_intent import _PACKAGE_NAME, _PUBLIC_REGISTRY
from deploom_mcp.workspace_plan_snapshot import _requested_registry, _workspace_registry
from deploom_mcp.workspace_replan_discovery import RelatedDiscovery, _STABLE
from deploom_mcp.workspace_trial import trial_lock


def _domains(request, choices, packages):
    bad = "REPLAN_INVALID_DOMAIN"
    _require(request.get("responseMode") == "EDITS" and request.get("editsStrategy") == "NATIVE_INTENT"
             and request.get("goalKind") == "TARGETED_UPGRADE" and len(choices) <= 32, bad)
    validate_goal_request({k: v for k, v in request.items() if k not in
                           ("responseMode", "compactEdits", "editsStrategy")})
    _requested_registry(request, online_metadata=True)
    env = request.get("environment", {})
    _require(type(request.get("compactEdits", False)) is bool and "preflight" not in request
             and isinstance(env, dict) and env.keys() <= {"node", "npm"}
             and all(isinstance(v, str) and _STABLE.fullmatch(v) for v in env.values()), bad)
    direct = packages[""]
    _require("workspaces" not in direct and "candidateLimit" not in request, bad)
    original, domains, sections, baseline = {}, {}, {}, {}
    for row in request["scope"]:
        name = row["selector"]["name"]
        _require(row["selector"].get("owner") == "." and name not in original and row.get("exactTarget"), bad)
        original[name] = row
        domains[name] = [row["exactTarget"]]
    for option in sorted(choices):
        name, sep, version = option.partition("=")
        _require(sep and _STABLE.fullmatch(version), bad)
        if name in original:
            _require(Version(version).major in original[name]["approvedLines"], "REPLAN_OUTSIDE_APPROVED_LINES")
        domain = domains.setdefault(name, [None])
        _require(version not in domain and len(domain) < 6, bad)
        domain.append(version)
    _require(0 < len(domains) <= 12, bad)
    for name, versions in domains.items():
        _require(len(name) <= 214 and _PACKAGE_NAME.fullmatch(name), bad)
        fields = [k for k in ("dependencies", "devDependencies", "optionalDependencies") if name in direct.get(k, {})]
        row = packages.get("node_modules/" + name, {})
        _require(len(fields) == 1 and fields[0] != "optionalDependencies" and not row.get("link")
                 and row.get("name", name) == name and _STABLE.fullmatch(row.get("version", "")), bad)
        sections[name] = fields[0]
        baseline[name] = Version(row["version"])
        if name in original:
            _require(original[name]["selector"].get("section") == fields[0], bad)
        for version in versions:
            if version is not None:
                _require(_STABLE.fullmatch(version) and Version(version) >= baseline[name]
                         and version != direct[fields[0]][name], bad)
    return original, domains, sections, baseline


def _peer_risks(packages, domains):
    """Approximate only existing consumers. A new lock can move or replace a consumer."""
    from workspace_npm_lock_delta import _edges, _peer_range_evidence

    risks = []
    for path, row in sorted(packages.items()):
        if not row.get("peerDependencies", {}).keys() & domains.keys():
            continue
        for (section, name), (spec, provider) in _edges(packages, path).items():
            if (section != "peerDependencies" or name not in domains or not provider
                    or provider[0] != "node_modules/" + name):
                continue
            versions = [v or provider[1] for v in domains[name]]
            proof = _peer_range_evidence(spec, row.get("version"), versions)
            for i, result in enumerate(proof["candidateCompatibility"]):
                if result["status"] == "RANGE_COMPATIBLE_BUT_HELD":
                    continue
                consumer = path.removeprefix("node_modules/")
                risks.append((name, i, consumer if path and consumer in domains else None,
                              {"consumer": path, "peer": name, "range": proof["peerRange"], **result}))
                _require(len(risks) <= 512, "REPLAN_PEER_LIMIT")
    return risks


def _assignments(domains, original, baseline, risks, candidate_risks=()):
    import z3

    solver = z3.Optimize()
    solver.set(timeout=2000)
    variables = {name: z3.Int("option_" + str(i)) for i, name in enumerate(domains)}
    extra, different, majors, penalties = [], [], [], []
    order = 0
    for name, x in variables.items():
        values = domains[name]
        solver.add(x >= 0, x < len(values))
        order = order * len(values) + x
        (different if name in original else extra).append(z3.If(x != 0, 1, 0))
        for index, value in enumerate(values):
            if value and Version(value).major != baseline[name].major:
                majors.append(z3.If(x == index, 1, 0))
    for name, i, consumer, _ in risks:
        match = variables[name] == i
        if consumer:
            retained = [variables[consumer] == j for j, v in enumerate(domains[consumer])
                        if not v or Version(v) == baseline[consumer]]
            match = z3.And(match, z3.Or(*retained))
        penalties.append(z3.If(match, 1, 0))
    for consumer, i, peer, j, _ in candidate_risks:
        match = variables[consumer] == i
        if peer:
            match = z3.And(match, variables[peer] == j)
        penalties.append(z3.If(match, 1, 0))
    for terms in (penalties, different, extra, majors):
        if terms:
            solver.minimize(z3.Sum(*terms))
    solver.minimize(order)
    # Always measure the exact original first, even if a stale peer predicts failure.
    first = True
    while True:
        if first:
            indices = dict.fromkeys(domains, 0)
            first = False
        else:
            status = solver.check()
            if status == z3.unsat:
                return
            _require(status == z3.sat, "REPLAN_SOLVER_UNKNOWN")
            model = solver.model()
            indices = {k: model[x].as_long() for k, x in variables.items()}
        solver.add(z3.Or(*(x != indices[k] for k, x in variables.items())))
        yield _proposal(domains, indices, baseline, risks, candidate_risks)


def _proposal(domains, indices, baseline, risks, candidate_risks):
    assignment = {k: domains[k][i] for k, i in indices.items()}
    warnings = [r for k, i, consumer, r in risks if indices[k] == i and
                (not consumer or not assignment[consumer] or Version(assignment[consumer]) == baseline[consumer])]
    target_warnings = [r for consumer, i, peer, j, r in candidate_risks
                       if indices[consumer] == i and (not peer or indices[peer] == j)]
    return assignment, warnings, target_warnings


def _candidate(request, assignment, original, sections):
    rows = []
    for name, version in assignment.items():
        if version is None:
            continue
        row = original.get(name) or {"selector": {"name": name, "owner": ".", "section": sections[name]},
                                     "approvedLines": [Version(version).major]}
        rows.append({**row, "exactTarget": version})
    return {**request, "scope": rows}


def _evaluate(project, cache, path, request, inventory, options):
    with path.open("x", encoding="utf-8") as stream:
        json.dump(request, stream)
    result = trial_lock(project, path, cache=cache, verification=options)
    trial = result.get("trial", result)
    digest = canonical_digest(request)
    _require(trial.get("inventoryDigest", inventory) == inventory and
             trial.get("requestDigest", digest) == digest
             and result.get("reason") != "TRIAL_INPUT_CHANGED", "REPLAN_SNAPSHOT_CHANGED")
    checked = result["status"] == "AWAITING_APPROVAL"
    if checked:
        _require(trial.get("inventoryDigest") == inventory and trial.get("source") == "OFFLINE_NPM"
                 and trial.get("requestDigest") == digest and trial.get("candidateDigest")
                 and result.get("reviewDigest"), "REPLAN_INCOMPLETE_TRIAL")
    delta = trial.get("lockCheck", {})
    return {"status": "REVIEW_REQUIRED" if checked else "BLOCKED_OR_UNPROVEN",
            "reason": result.get("reason"), "nextAction": "VERIFY_SEPARATELY" if checked else trial.get("nextAction"),
            **{k: trial[k] for k in ("conflictChain", "cacheMiss") if k in trial},
            "lockCode": delta.get("code"), "held": delta.get("declaration"),
            "candidateDigest": trial.get("candidateDigest"), "changedSlots": trial.get("changedSlots"),
            "patchBindings": result.get("review", {}).get("ordinaryPatchBindings", []),
            "reviewDigest": result.get("reviewDigest")}


def replan(project, request_path, cache, choices, exclude=(), budget=4, *,
           review_patch_bindings=False, discover_related=False, artifact_snapshot=None, artifact_sha256=None,
           compare_typescript=None, typecheck_results=()):
    result = {"schemaVersion": 1, "authority": "ALTERNATIVES_ONLY", "applyAuthorized": False,
              "executionReady": False, "fullAcceptance": False, "installation": "NOT_RUN",
              "security": "NOT_EVALUATED", "environment": "NOT_EVALUATED"}
    core = str(resolve_core_dir())
    sys.path.insert(0, core)
    try:
        _require(type(budget) is int and 1 <= budget <= 8 and len(exclude) <= 16
                 and all(re.fullmatch("[0-9a-f]{64}", s) for s in exclude), "REPLAN_INVALID_BUDGET_OR_EXCLUSION")
        raw, request = _read(request_path.absolute(), 1024 * 1024)
        def snapshot():
            return observe_npm_workspace(project, native_intent=True, allow_root_only=True,
                                         plan_snapshot=lambda digest, _, rows, inputs: (digest, rows, inputs))
        inventory, packages, inputs = snapshot()
        original, domains, sections, baseline = _domains(request, choices, packages)
        discovery = None
        found = []
        if discover_related:
            requested = _requested_registry(request, online_metadata=True)
            configured = os.environ.get("DEPLOOM_WORKSPACE_NPM_REGISTRY")
            if configured is None and requested == _PUBLIC_REGISTRY:
                configured = _PUBLIC_REGISTRY
            _require(configured, "WORKSPACE_REQUEST_REGISTRY_NOT_AUTHORIZED")
            registry = _workspace_registry(configured, inputs, requested, native_intent=True)
            project_root = project.resolve(strict=True)
            _require(cache.is_absolute() and not cache.drive.startswith("\\")
                     and ".." not in cache.parts
                     and not project_root.is_relative_to(cache) and not cache.is_relative_to(project_root),
                     "TRIAL_SEPARATE_LOCAL_CACHE_REQUIRED")
            with bound_directory(Path(cache.anchor), cache):
                pass
            discovery = RelatedDiscovery(cache, registry, packages)
            found = discovery.discover(original, domains, len(choices))
            original, domains, sections, baseline = _domains(request, (*choices, *found), packages)

        def proposals():
            def ranked():
                targets = list(discovery.peer_risks(domains)) if discovery else ()
                return _assignments(domains, original, baseline, _peer_risks(packages, domains), targets)

            yield from ranked()
            if (not discovery or not attempts or not attempts[0]["originalGoal"]
                    or any(a["status"] == "REVIEW_REQUIRED" for a in attempts)):
                return
            option = discovery.conflict_provider(attempts[0].get("conflictChain", {}), packages, domains, original,
                                                 len(choices) + len(found))
            if option:
                name, version = option
                _, extended, fields, installed = _domains(request, (*choices, *found, name + "=" + version), packages)
                domains.update(extended)
                sections.update(fields)
                baseline.update(installed)
                for assignment, warnings, target_warnings in ranked():
                    if assignment[name]:
                        yield assignment, warnings, target_warnings

            # Extend only a measured failing combination, retaining every earlier companion.
            # The caller appends new attempts as we yield, so a second parent can follow.
            for attempt in attempts:
                if any(a["status"] == "REVIEW_REQUIRED" for a in attempts):
                    return
                chain = attempt.get("conflictChain")
                if not chain or attempt["changedTargets"] or attempt["reason"] != "TRIAL_NPM_ERESOLVE":
                    continue
                extras = {r["selector"]["name"]: r["exactTarget"] for r in attempt["request"]["scope"]
                          if r["selector"]["name"] not in original}
                versions = discovery.parent_options(chain, packages, original, domains | extras, len(choices))
                for version in versions:
                    parent = chain["requirements"][0]["from"]
                    additions = [k + "=" + v for k, v in {**extras, parent: version}.items()]
                    _, extended, fields, installed = _domains(request, additions, packages)
                    sections.update(fields)
                    baseline.update(installed)
                    indices = {k: len(v) - 1 for k, v in extended.items()}
                    yield _proposal(extended, indices, installed, _peer_risks(packages, extended),
                                    discovery.peer_risks(extended))

        _require(not typecheck_results or compare_typescript, "REPLAN_INVALID_TYPECHECK_EVIDENCE")
        options = SimpleNamespace(install=False, approved_review=None, tsconfig=compare_typescript, lint=None,
                                  compare_typescript=compare_typescript is not None,
                                  advisory=None, review_lock_drift=artifact_snapshot is None, review_patch_bindings=review_patch_bindings,
                                  artifact_snapshot=artifact_snapshot, artifact_sha256=artifact_sha256)
        attempts, skipped, exhausted = [], [], True
        # Windows TEMP can use an 8.3 alias. Bound reads require the actual parent path.
        parent = Path(tempfile.gettempdir()).resolve(strict=True)
        _require(not parent.is_relative_to(project.resolve(strict=True)), "REPLAN_UNSAFE_TEMP")
        with tempfile.TemporaryDirectory(prefix="deploom-search-", dir=parent) as tmp:
            for assignment, warnings, target_warnings in proposals():
                proposal = _candidate(request, assignment, original, sections)
                digest = canonical_digest(proposal)
                if digest in skipped or any(a["requestDigest"] == digest for a in attempts):
                    continue
                if digest in exclude:
                    skipped.append(digest)
                    continue
                if len(attempts) >= budget:
                    exhausted = False
                    break
                trial = _evaluate(project, cache, Path(tmp) / f"request-{len(attempts)}.json", proposal, inventory, options)
                added = [name for name, v in assignment.items() if v and name not in original]
                revised = [name for name in original if original[name]["exactTarget"] != assignment[name]]
                attempts.append({"request": proposal, "requestDigest": digest, "additionalTargets": added,
                                 "changedTargets": revised, "originalGoal": not (added or revised),
                                 "majorChanges": sum(bool(v) and Version(v).major != baseline[k].major
                                                     for k, v in assignment.items()),
                                 "baselinePeerRisks": warnings[:16], "riskCount": len(warnings), **trial})
                if discovery is not None:
                    attempts[-1]["candidatePeerRisks"] = target_warnings[:16]
        if discovery is not None:
            discovery.check()
        _require(inventory == snapshot()[0] and raw == _read(request_path.absolute(), 1024 * 1024)[0],
                 "REPLAN_SNAPSHOT_CHANGED")
        candidates = [i for i in attempts if i["status"] == "REVIEW_REQUIRED"]
        candidates.sort(key=lambda a: (len(a["changedTargets"]), len(a["additionalTargets"]),
                                       a["majorChanges"], a["changedSlots"]))
        if compare_typescript is not None:
            from .typecheck_comparison import prioritize

            result["typecheckRanking"] = prioritize(candidates, typecheck_results)
        best = candidates[0] if candidates else None
        return {**result, "status": "REVIEW_REQUIRED" if best else "NO_REVIEWABLE_OPTION",
                "inventoryDigest": inventory, "attempts": attempts, "excluded": skipped,
                "reviewPatchBindings": review_patch_bindings, "domainExhausted": exhausted,
                "preferredRequestDigest": best["requestDigest"] if best else None,
                **({"discovery": discovery.report()} if discovery is not None else {})}
    except GoalContractError as exc:
        return {**result, "status": "UNPROVEN", "reason": exc.code}
    except AuditError:
        return {**result, "status": "UNPROVEN", "reason": "WORKSPACE_REQUEST_REGISTRY_NOT_AUTHORIZED"}
    except (ValueError, KeyError, TypeError, OSError, AttributeError, ImportError, RecursionError, OverflowError):
        return {**result, "status": "UNPROVEN", "reason": "REPLAN_INPUT_OR_RUNTIME_UNAVAILABLE"}
    finally:
        sys.path.remove(core)
