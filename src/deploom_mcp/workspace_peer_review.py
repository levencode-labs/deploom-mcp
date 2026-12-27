"""Read-only, finite React peer review for an exact root npm request."""
from __future__ import annotations

import re
import sys
from threading import Lock

from semantic_version import NpmSpec, Version

from deploom_mcp.distribution import resolve_core_dir
from deploom_mcp.goal_contract import GoalContractError
from deploom_mcp.migration_release import PUBLIC_NPM, public_npm_integrity
from deploom_mcp.workspace_plan_snapshot import _project_registry
from deploom_mcp.workspace_peer_group import RELEASES, collect_group

_PAIR = ("react", "react-dom")
# Public npm tarball SHA-512 in _PAIR order. For each admitted pair the
# archive manifests have react.engines.node >=0.10.0 and react-dom's only
# peer is react@^<version>. Never extrapolate this to other releases.
_RELEASES = {
    "18.2.0": (
        "sha512-/3IjMdb2L9QbBdWiW5e3P2/npwMBaU9mHCSCUzNln0ZCYbcfTsGbTJrU/kGemdH2IWmB2ioZ+zkxtmq6g09fGQ==",
        "sha512-6IMTriUmvsjHUjNtEDudZfuDQUoWXVxKHhlEGSk81n4YFS+r/Kl99wXiwlVXtPBtJenozv2P+hxDsw9eA7Xo6g==",
    ),
    "18.3.1": (
        "sha512-wS+hAgJShR0KhEvPJArfuPVN1+Hz1t0Y6n5jLrGQbkb4urgPE/0Rve+1kMB1v/oWgHgm4WIcV+i7F2pTVj+2iQ==",
        "sha512-5m4nQKp+rZRb09LNH59GM4BxTh9251/ylbKIbpe7TpGxfJ+9kv6BLkLBXIjjspbgbnIBNqlI23tRnTWT0snUIw==",
    ),
    "19.0.0": (
        "sha512-V8AVnmPIICiWpGfm6GLzCR/W5FXLchHop40W4nXBmdlEceh16rCN8O8LNWm5bh5XUX91fh7KpA+W0TgMKmgTpQ==",
        "sha512-4GV5sHFG0e/0AD4X+ySy6UJd3jVl1iNsNHdpad0qhABJ11twS3TTBnseqsKurKcsNqCEFeGL3uLpVChpIO3QfQ==",
    ),
    "19.1.0": (
        "sha512-FS+XFBNvn3GTAWq26joslQgWNoFu08F4kl0J4CgdNKADkdSGXQyTCnKteIAJy96Br6YbpEU1LSzV5dYtjMkMDg==",
        "sha512-Xs1hdnE+DyKgeHJeJznQmYMIBG3TKIHJJT95Q58nHLSrElKlGQqDTR2HQ9fx5CN/Gk6Vh/kupBTDLU11/nDk/g==",
    ),
    "19.2.0": (
        "sha512-tmbWg6W31tQLeB5cdIBOicJDJRR2KzXsV7uSK9iNfLWQ5bIZfxuPEHp7M8wiHyHnn0DD1i7w3Zmin0FtkrwoCQ==",
        "sha512-UlbRu4cAiGaIewkPyiRGJk0imDN2T3JjieT6spoL2UeSf5od4n5LB/mQ4ejmxhCFT1tYe8IvaFulzynWovsEFQ==",
    ),
    "19.3.0": (
        "sha512-E8LUcbtBWt20bbl2YoHfx4ZDBdxVTfOKtCZn9cDSJ4l6/nuoApcpIBcj47t2wZoVX8g2ZHuMHbiShgCR1T5Sog==",
        "sha512-JDk8dgif51OjFoDE70+OT9ICyYr+69HlmihNwp1+Nsfbna3t5sIiCa9ZJktDmQ4/1b/rn26hIAR2uYXDMr5r0Q==",
    ),
    "19.3.1": (
        "sha512-QNhWdt7nrgVWWQG58QuGsAR3jv3Hbe4mb4vz7w2csnHavciZJgda1CPNaldF6eVxv90ud3jUXpKlHL69gO38yw==",
        "sha512-Y0bARz53lhEC1NMCASs0/j+faB/zqt3R8hpvg1e8+61ZVJ4UL0UdC4cBbXfZMcIuhrfgeILTLe+ZeBCavQPtKQ==",
    ),
}
_BUDGET_MS = 2000
# Z3 uses the process-wide default context. Other workspace solves use workers.
_SOLVER = Lock()
_STABLE = re.compile(r"(?:0|[1-9][0-9]{0,8})(?:\.(?:0|[1-9][0-9]{0,8})){2}")


def _unknown(reason):
    return {"status": "UNKNOWN", "reason": reason, "options": []}


def _blocked(review):
    if not isinstance(review, dict) or review.keys() != {"blockedVersions"}:
        raise GoalContractError("INVALID_PEER_REVIEW")
    rules = review["blockedVersions"]
    if not isinstance(rules, dict) or not rules.keys() <= set(_PAIR) | set(RELEASES):
        raise GoalContractError("INVALID_PEER_REVIEW")
    for versions in rules.values():
        if (not isinstance(versions, list) or len(versions) > 64
                or any(not isinstance(v, str) or not _STABLE.fullmatch(v) for v in versions)):
            raise GoalContractError("INVALID_PEER_REVIEW")
    return rules


def review_pair(goal, review, declarations, packages, registry, changes, manifest, inputs, lock_edges):
    blocked = _blocked(review)
    if registry != PUBLIC_NPM or len(changes) != 1 or changes[0]["owner"] != ".":
        return _unknown("PUBLIC_NPM_SINGLE_ROOT_PIN_REQUIRED")
    name, target = changes[0]["name"], changes[0]["toVersion"]
    if name not in _PAIR or target not in _RELEASES or changes[0]["fromSpec"] is None:
        return _unknown("REVIEWED_RELEASE_REQUIRED")
    node = goal.get("environment", {}).get("node", "")
    if not _STABLE.fullmatch(node):
        return _unknown("EXACT_NODE_VERSION_REQUIRED")
    rows = [key for key in declarations if key[2] in _PAIR]
    if (len(rows) != 2 or {k[2] for k in rows} != set(_PAIR)
            or any(owner != "." or section not in {"dependencies", "devDependencies"}
                   for owner, section, _ in rows)):
        return _unknown("UNIQUE_DIRECT_ROOT_PAIR_REQUIRED")
    keys = {k[2]: k for k in rows}
    try:
        # The broader manifest-only route can bind flags the solver cannot honor.
        _project_registry(inputs)
    except GoalContractError:
        return _unknown("NPM_CONFIGURATION_UNMODELED")
    manager = manifest.get("packageManager", "npm")
    npm = goal["environment"].get("npm", "")
    if manager != "npm" and (not _STABLE.fullmatch(npm) or manager != "npm@" + npm):
        return _unknown("NPM_VERSION_UNPROVEN")
    if any(manifest.get(field) for field in ("os", "cpu", "libc", "devEngines")):
        return _unknown("ROOT_RUNTIME_CONSTRAINTS_UNMODELED")
    engines = manifest.get("engines", {})
    if not isinstance(engines, dict) or set(engines) - {"npm", "node"}:
        return _unknown("ROOT_ENGINE_UNSUPPORTED")
    for engine, spec in engines.items():
        value = goal["environment"].get(engine, "")
        if (not _STABLE.fullmatch(value) or not isinstance(spec, str)
                or not re.fullmatch(r"[0-9xX*~^<>=|. ]{1,128}", spec)):
            return _unknown("ROOT_ENGINE_UNPROVEN")
        try:
            if not NpmSpec(spec).match(Version(value)):
                return _unknown("ROOT_ENGINE_MISMATCH")
        except ValueError:
            return _unknown("ROOT_ENGINE_UNSUPPORTED")
    try:
        group, providers = collect_group(packages, declarations, keys, node, lock_edges)
    except (ValueError, TypeError, AttributeError):
        return _unknown("ADDITIONAL_CONSUMERS_OR_INSTANCES")
    if set(blocked) - keys.keys():
        return _unknown("UNMODELED_VERSION_EXCLUSION")
    current = {}
    for i, package in enumerate(_PAIR):
        rec = packages.get("node_modules/" + package, {})
        version = rec.get("version")
        if (not isinstance(version, str) or version not in _RELEASES or rec.get("optional")
                or public_npm_integrity(package, version, rec) != _RELEASES[version][i]):
            return _unknown("BASELINE_ARTIFACT_UNPROVEN")
        expected = {"react": "^" + version} if i else {}
        if (rec.get("peerDependencies", {}) != expected or rec.get("peerDependenciesMeta")
                or any(rec.get(field) for field in ("os", "cpu", "libc", "inBundle"))
                or rec.get("engines", {}) not in ({}, {"node": ">=0.10.0"} if not i else {})
                or any(not isinstance(rec.get(field, {}), dict) or set(rec.get(field, {})).intersection(_PAIR)
                       for field in ("dependencies", "optionalDependencies"))):
            return _unknown("LOCK_METADATA_MISMATCH")
        try:
            if not NpmSpec(declarations[keys[package]]).match(Version(version)):
                return _unknown("BASELINE_RANGE_MISMATCH")
        except ValueError:
            return _unknown("BASELINE_RANGE_UNSUPPORTED")
        current[package] = version
    if len(set(current.values())) != 1 or Version(target) <= Version(current[name]):
        return _unknown("ALIGNED_BASELINE_AND_UPGRADE_REQUIRED")
    if not _SOLVER.acquire(blocking=False):
        return _unknown("SOLVER_BUSY_RETRY")
    try:
        router = "react-router-dom"
        # A second admitted version proves this is a real range narrowing.
        repin = False
        if router in group:
            spec = NpmSpec(declarations[keys[router]])
            current_router, newer_router = (Version(r.version) for r in group[router])
            repin = spec.match(current_router.next_patch()) or spec.match(newer_router)
        return _solve(keys, name, current[name], target, node, blocked, group, providers, repin)
    except (ImportError, OSError, ValueError):
        return _unknown("PEER_MODEL_UNAVAILABLE")
    finally:
        _SOLVER.release()


def _explain(reason, ids):
    source = reason["source"]
    subject = reason["versions"][0]
    name = next(n for n, key in ids.items() if key == subject["package"])
    pin = f"{name}@{subject['version']}"
    if source == "workspace-modeled-peer-range":
        provider = next(n for n, key in ids.items() if key == reason["provider"])
        spec = "^" + subject["version"]
        if name in RELEASES:
            release = next(r for r in RELEASES[name] if r.version == subject["version"])
            spec = (release.peers | release.deps)[provider]
        return f"{pin} requires {provider}@{spec}"
    if source in ("workspace-modeled-engine-range", "workspace-observed-transitive-peer"):
        return pin + " requires " + reason["reason"].split(" requires ", 1)[-1]
    if source == "npm-root-provider-hold":
        return reason["reason"]
    return f"{pin} ({source})"


def _solve(keys, name, old, target, node, blocked, group=None, providers=None, repin=False):
    sys.path.insert(0, str(resolve_core_dir()))
    try:
        import z3  # Load the native library before starting the solver budget.
        from peer_solver_diagnostics import PinDelta, VersionPin, diagnose_peer_conflicts
        from peer_solver_model import forbidden
        from workspace_peer_model import (
            LockedWorkspacePeer, WorkspaceCandidate, WorkspaceDomain, compile_workspace_peer_model, declaration_id,
        )
    finally:
        sys.path.remove(str(resolve_core_dir()))

    group = group or {}
    ids = {n: declaration_id(key) for n, key in keys.items()}
    direct = [n for n in keys if keys[n][1] != "transitive"]
    other = "react-dom" if name == "react" else "react"
    versions = (old, target)
    domains = {
        keys["react"]: WorkspaceDomain(old, tuple(
            WorkspaceCandidate(v, {}, engines={"node": ">=0.10.0"}) for v in versions), mutable=True),
        keys["react-dom"]: WorkspaceDomain(old, tuple(
            WorkspaceCandidate(v, {"react": "^" + v}) for v in versions), mutable=True),
    }
    bindings = {(keys["react-dom"], "react"): keys["react"]}
    desired = dict.fromkeys(_PAIR, target)
    baseline = dict.fromkeys(_PAIR, old)
    for n, releases in group.items():
        baseline[n], desired[n] = (r.version for r in releases)
        # Exact internal dependency edges use the same finite requires-any
        # constraints as peers. External providers remain at observed slots.
        choices = []
        for r in releases:
            edges = r.peers | r.deps
            choices.append(WorkspaceCandidate(r.version, edges, frozenset(r.optional), {"node": r.node}))
            for dep in edges:
                if dep in keys:
                    bindings[keys[n], dep] = keys[dep]
                else:
                    value = providers[dep]
                    bindings[keys[n], dep] = LockedWorkspacePeer(value) if value else None
        domains[keys[n]] = WorkspaceDomain(baseline[n], tuple(choices), mutable=True)
    model = compile_workspace_peer_model(domains, bindings, environment={"node": node})
    # An unchanged direct consumer holds its provider even when its range fits.
    rules = []
    for consumer in direct:
        for provider in _PAIR:
            if (keys[consumer], provider) in bindings:
                rules.append(forbidden(((ids[consumer], baseline[consumer]), (ids[provider], target)),
                                       reason=f"Held {consumer} binds the original {provider} provider",
                                       provenance="npm-root-provider-hold"))
    exclusions = []
    for package in keys:
        for version in (baseline[package], desired[package]):
            if version in blocked.get(package, ()):
                exclusions.append(forbidden(((ids[package], version),), reason="Explicit version exclusion",
                                            provenance="review-blocked-version"))
    model = model.with_constraints(exclusions)
    result = diagnose_peer_conflicts(
        model.with_constraints(rules),
        goals=(VersionPin(ids[name], target, "requested"),),
        holds=tuple(VersionPin(ids[n], baseline[n], "outside requested scope") for n in direct if n != name),
        owners={ids[n]: "package.json" if n in direct else "package-lock.json" for n in keys}, missing_facts=(),
        alternatives=(PinDelta("expand", hold_versions=tuple((ids[n], desired[n]) for n in direct if n != name)),
                      PinDelta("defer", goal_versions=((ids[name], old),))),
        timeout_ms=_BUDGET_MS,
    )
    if result["status"] != "unsat" or not result["cores"] or result["coreSearch"] == "unknown":
        return _unknown("CONFLICT_NOT_PROVEN")
    options = []
    attempts = result["sameGoal"] + result["goalChanges"]
    if len(attempts) != 2 or any(row["status"] not in ("verified", "unsat") for row in attempts):
        return _unknown("REPLAY_INCOMPLETE")
    # A range can be narrowed to the observed router version in an explicitly
    # authorized native request. Check that exact assignment with every direct
    # selector in scope. Engine, peer, dependency and exclusion rules still apply.
    keep_router = None
    if repin:
        pinned = {n: (baseline[n] if n in ("react-router-dom", "react-router", "@remix-run/router")
                      else desired[n]) for n in keys}
        if not model.assignment_issue({ids[n]: v for n, v in pinned.items()}):
            keep_router = pinned
    for row in attempts:
        expand = row["label"] == "expand"
        if expand and keep_router:
            selected = keep_router
        elif row["status"] == "verified":
            selected = {n: row["assignment"][ids[n]] for n in keys}
        else:
            continue
        selectors = [{"owner": ".", "section": keys[n][1], "name": n}
                     for n in direct if n != name and expand]
        option = {
            "keepsGoal": expand, "decision": "REQUEST_SCOPE_APPROVAL" if expand else "DEFER_GOAL",
            "versions": {n: selected[n] for n in direct},
            "additionalSelector": selectors[0] if len(selectors) == 1 else None,
        }
        if group:
            option["additionalSelectors"] = selectors
            option["repinned"] = ["react-router-dom"] if expand and keep_router else []
            option["transitiveVersions"] = {n: selected[n] for n in keys if n not in direct}
        options.append(option)
    integrity = dict(zip(_PAIR, _RELEASES[target]))
    chosen = keep_router or desired
    integrity.update({n: r.integrity for n in group for r in group[n] if r.version == chosen[n]})
    return {
        "status": "CONFLICT", "owner": "package.json", "requested": name, "held": other,
        "baseline": old, "target": target, "node": node,
        "peerRange": "^" + (old if name == "react" else target),
        "reasons": [[_explain(r, ids) for r in core["reasons"]] for core in result["cores"]],
        "coreSearch": result["coreSearch"], "options": options,
        "targetIntegrity": integrity,
        **({"fixedProviders": providers, "consumers": [
            {"name": n, "version": baseline[n], "ranges": group[n][0].peers,
             "currentAcceptsTarget": all(NpmSpec(spec).match(Version(target))
                                         for dep, spec in group[n][0].peers.items() if dep in _PAIR),
             "candidateRanges": group[n][1].peers, "direct": n in direct}
            for n in group if group[n][0].peers]} if group else {}),
        "blockedVersions": blocked,
    }
