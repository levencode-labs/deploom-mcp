"""Bounded npm workspace path search using the campaign's lock-only cohort checks."""
from __future__ import annotations

from dataclasses import dataclass
import heapq
import itertools
import json
from pathlib import Path, PurePosixPath
import re
from tempfile import TemporaryDirectory

from deploom_mcp.audit_evidence import AuditError
from deploom_mcp.goal_contract import GoalContractError, canonical_digest
from deploom_mcp.goal_delta_trial import _core
from deploom_mcp.goal_report import _plain_under
from deploom_mcp.workspace_campaign import (
    _Budget, _COHORT, _INSTALL_SECTIONS, _SHA, _directory, _disjoint, _json, _plan, _read, _require,
    _resolve_cohort, _selector, _sha, workspace_toolchain,
)
from deploom_mcp.workspace_inventory import observe_npm_workspace, validate_workspace_targets
from deploom_mcp.workspace_source_delivery import _authorized_files

_VERSION = re.compile(r"(?:0|[1-9][0-9]{0,8})\.(?:0|[1-9][0-9]{0,8})\.(?:0|[1-9][0-9]{0,8})")
_CAPS = {"maxStates": 32, "maxTransitions": 128, "maxNativeInvocations": 128, "maxSeconds": 300}


@dataclass(frozen=True)
class Candidate:
    node: str
    project: Path
    lock: str
    manifests: str
    repairs: tuple = ()

    @property
    def key(self):
        return self.node, self.lock, self.manifests, self.repairs


def _changes(selectors, before, after):
    return [{**selector, "fromSpec": old, "toVersion": new}
            for selector, old, new in zip(selectors, before, after) if old != new]


def _request(payload):
    bad = "WORKSPACE_PATH_REQUEST_INVALID"
    fields = {"schemaVersion", "campaign", "selectors", "nodes", "edges", "start", "goal", "limits"}
    _require(isinstance(payload, dict) and set(payload) == fields
             and type(payload["schemaVersion"]) is int and payload["schemaVersion"] == 1, bad)
    selectors, nodes, edges = (payload[key] for key in ("selectors", "nodes", "edges"))
    start, goal = payload["start"], payload["goal"]
    _require(isinstance(selectors, list) and 1 <= len(selectors) <= 16
             and all(isinstance(row, dict) and set(row) == {"owner", "section", "name"}
                     and all(isinstance(value, str) and 1 <= len(value) <= 512 for value in row.values())
                     and row["section"] in _INSTALL_SECTIONS for row in selectors), bad)
    keys = {_selector(row) for row in selectors}
    _require(len(keys) == len(selectors), bad)
    _require(isinstance(nodes, dict) and 2 <= len(nodes) <= _CAPS["maxStates"]
             and isinstance(start, str) and isinstance(goal, str) and start in nodes and goal in nodes and start != goal
             and all(_COHORT.fullmatch(name) and isinstance(versions, list) and len(versions) == len(selectors)
                     and all(isinstance(v, str) and _VERSION.fullmatch(v) for v in versions)
                     for name, versions in nodes.items()) and nodes[start] != nodes[goal], bad)
    validate_workspace_targets([{**s, "fromSpec": version, "toVersion": version}
                                for s, version in zip(selectors, nodes[start])])
    limits = payload["limits"]
    _require(isinstance(limits, dict) and set(limits) == set(_CAPS)
             and all(type(limits[key]) is int and (0 if key == "maxNativeInvocations" else 1) <= limits[key] <= cap
                     for key, cap in _CAPS.items()), bad)
    campaign = payload["campaign"]
    _require(isinstance(campaign, dict) and "cohorts" not in campaign, bad)
    campaign = _plan({**campaign, "cohorts": [{"id": "goal", "changes": _changes(selectors, nodes[start], nodes[goal])}]})
    del campaign["cohorts"]
    _require(not any(s["owner"] in campaign["heldOwners"] for s in selectors), "CAMPAIGN_HELD_OWNER_SELECTED")
    _require(isinstance(edges, list) and len(edges) <= 64, bad)
    by_node = {node: [] for node in nodes}
    seen = {"baseline"}
    repair_paths = set()
    for edge in edges:
        _require(isinstance(edge, dict) and {"id", "from", "to", "cost"} <= edge.keys()
                 <= {"id", "from", "to", "cost", "sourceRepairs"}, bad)
        identity, left, right = edge["id"], edge["from"], edge["to"]
        _require(isinstance(identity, str) and _COHORT.fullmatch(identity) and identity not in seen
                 and isinstance(left, str) and isinstance(right, str) and left in nodes and right in nodes
                 and nodes[left] != nodes[right] and type(edge["cost"]) is int and 1 <= edge["cost"] <= 1000, bad)
        repairs = edge.get("sourceRepairs", [])
        _require(isinstance(repairs, list) and len(repairs) <= 64, bad)
        paths = set()
        for row in repairs:
            _require(isinstance(row, dict) and set(row) == {"path", "beforeSha256", "afterSha256"}
                     and all(isinstance(item, str) for item in row.values())
                     and _SHA.fullmatch(row["beforeSha256"]) and _SHA.fullmatch(row["afterSha256"])
                     and row["beforeSha256"] != row["afterSha256"], bad)
            path = row["path"]
            _require(1 <= len(path) <= 512 and PurePosixPath(path).name.casefold()
                     not in {"package.json", "package-lock.json", "npm-shrinkwrap.json", ".npmrc"}
                     and all(re.fullmatch(r"[A-Za-z0-9_ .-]+", part) and part.rstrip(" .") == part
                             and part.casefold() not in {".git", "node_modules"} for part in path.split("/"))
                     and path.casefold() not in paths, bad)
            paths.add(path.casefold())
            repair_paths.add(path)
        seen.add(identity)
        by_node[left].append({**edge, "cohort": {"id": identity, "changes": _changes(selectors, nodes[left], nodes[right]),
                                                 **({"sourceRepairs": repairs} if repairs else {})}})
    _require(len(repair_paths) <= 128 and len({p.casefold() for p in repair_paths}) == len(repair_paths), bad)
    return campaign, selectors, nodes, by_node, limits


def _baseline(project, campaign, selectors, start, versions):
    from resolution_inventory import npm_lock_resolved_instance

    def bind(_inventory, rows, packages, inputs):
        owners = {Path(name).parent.as_posix(): _sha(raw) for name, raw in inputs.items() if name.endswith("package.json")}
        _require(set(campaign["heldOwners"]) <= owners.keys(), "CAMPAIGN_HELD_OWNER_UNKNOWN")
        lock_hash = _sha(inputs["package-lock.json"])
        _require(lock_hash == campaign["baselineLockSha256"], "WORKSPACE_PATH_BASELINE_LOCK_MISMATCH")
        declarations = {_selector(row): row["declaredSpec"] for row in rows}
        for selector, version in zip(selectors, versions):
            owner, section, name = _selector(selector)
            actual = npm_lock_resolved_instance(packages, name, "" if owner == "." else owner)
            _require(declarations.get((owner, section, name)) == version and actual and actual[1] == version
                     and not packages[actual[0]].get("link"), "WORKSPACE_PATH_BASELINE_VECTOR_MISMATCH")
        return Candidate(start, project, lock_hash, canonical_digest(owners)), owners

    return observe_npm_workspace(project, plan_snapshot=bind)


def _recipe_state(edge, current, baseline, owners, held, memo):
    changed = dict(current.repairs)
    for row in edge.get("sourceRepairs", []):
        name = row["path"]
        owner = next((owner for owner in owners if name.casefold().startswith(owner.casefold() + "/")), ".")
        if owner in held:
            return "CAMPAIGN_HELD_OWNER_SELECTED", ()
        original = changed.get(name)
        if original is None:
            if name not in memo:
                path = _plain_under(baseline / name, baseline)
                memo[name] = _sha(_read(path, baseline)) if path.is_file() else None
            original = memo[name]
        if original != row["beforeSha256"]:
            return "WORKSPACE_PATH_RECIPE_PREIMAGE_MISMATCH", ()
        changed[name] = row["afterSha256"]
    return None, tuple(sorted(changed.items()))


def _probe(current, edge, campaign, scratch, cache, budget, repairs):
    from deploom_mcp.workspace_acceptance import _candidate_manifests
    from workspace_npm_obligations import compile_npm_workspace_obligations

    outcome = _resolve_cohort(current.project, scratch, campaign, edge["cohort"], cache, budget)
    code = outcome["code"]
    if outcome["status"] != "RESOLUTION_PASSED":
        return ("BLOCKED" if outcome["status"] == "RESOLUTION_FAILED" else "UNKNOWN"), code, None, {}
    directory = _plain_under(Path(outcome["workspace"]), scratch)
    resolver = _json(_read(directory / "receipt.json", scratch))
    lock = _read(directory / "package-lock.json", scratch)
    plan = compile_npm_workspace_obligations(_read(current.project / "package-lock.json", current.project), lock,
                                              _candidate_manifests(directory, resolver), resolver)
    identity = resolver["identity"]
    source_manifest_hash = canonical_digest(identity["sourceManifestSha256"])
    if (plan["baselineLockSha256"] != current.lock or source_manifest_hash != current.manifests
            or plan["resolverToolchain"] != campaign["toolchain"]
            or plan["registrySha256"] != _sha(campaign["registry"].encode())
            or plan["resolverIdentitySha256"] != outcome["resolverIdentitySha256"]
            or plan["approvedLockSha256"] != outcome["candidateLockSha256"]):
        return "UNKNOWN", "WORKSPACE_PATH_RESOLVER_IDENTITY_DRIFT", None, {}
    held = campaign["heldOwners"]
    if any(identity["sourceManifestSha256"][owner] != identity["candidateManifestSha256"][owner] for owner in held):
        return "BLOCKED", "CAMPAIGN_HELD_OR_FOREIGN_DECLARATION", None, {}
    _authorized_files(resolver, plan, edge.get("sourceRepairs", []))
    candidate = Candidate(edge["to"], directory, plan["approvedLockSha256"],
                          canonical_digest(identity["candidateManifestSha256"]), repairs)
    return "LOCK_ADMISSIBLE", code, candidate, {"candidateLockSha256": candidate.lock,
                                               "resolverIdentitySha256": plan["resolverIdentitySha256"]}


def _search(initial, project, campaign, edges, owners, goal, limits, scratch, cache, budget):
    serial = itertools.count()
    queue = [(0, next(serial), initial, [])]
    best = {initial.key: 0}
    observed = []
    native = 0
    unknown = False
    memo = {}
    budget_reason = None
    ordered_owners = sorted(owners, key=len, reverse=True)
    while queue and budget_reason is None:
        cost, _, current, path = heapq.heappop(queue)
        if best[current.key] != cost:
            continue
        if current.node == goal:
            if len({step["id"] for step in path}) != len(path):
                path = [{**step, "cohort": {**step["cohort"], "id": f"path-step-{index}"}}
                        for index, step in enumerate(path, 1)]
            return {
                "status": "PATH_PROVEN", "cost": cost, "path": path, "edges": observed,
                "campaignPlan": {**campaign, "cohorts": [edge["cohort"] for edge in path]},
                "optimality": ("UNPROVEN_UNKNOWN_EDGES" if unknown else "MINIMUM_COST_IN_EXPLORED_GRAPH"),
                "search": {"states": len(best), "transitions": len(observed), "nativeInvocationsUpperBound": native},
            }
        for edge in sorted(edges[current.node], key=lambda row: (row["cost"], row["id"])):
            if len(observed) == limits["maxTransitions"]:
                budget_reason = "MAX_TRANSITIONS"
                break
            evidence = {"id": edge["id"], "from": edge["from"], "to": edge["to"], "cost": edge["cost"],
                        "baselineLockSha256": current.lock, "sourceStateDigest": canonical_digest(current.repairs)}
            try:
                budget.remaining()
                code, postimages = _recipe_state(edge, current, project, ordered_owners, campaign["heldOwners"], memo)
                if code:
                    status, candidate, details = "BLOCKED", None, {}
                else:
                    if native + 2 > limits["maxNativeInvocations"]:
                        budget_reason = "MAX_NATIVE_INVOCATIONS"
                        break
                    # Core runs at most the npm resolver and the native peer
                    # observer for one cohort without reauthoring.
                    native += 2
                    status, code, candidate, details = _probe(current, edge, campaign, scratch, cache, budget, postimages)
                budget.remaining()
            except (GoalContractError, OSError, RuntimeError, KeyError, TypeError, ValueError) as exc:
                code = exc.code if isinstance(exc, GoalContractError) else str(exc).partition(":")[0]
                if code == "CAMPAIGN_DEADLINE_EXCEEDED":
                    budget_reason = "MAX_SECONDS"
                    break
                code = code if re.fullmatch("[A-Z][A-Z_0-9]{2,99}", code) else "WORKSPACE_PATH_EDGE_UNPROVEN"
                status, candidate, details = "UNKNOWN", None, {}
            evidence.update(status=status, reason=code, **details)
            observed.append(evidence)
            unknown |= status == "UNKNOWN"
            if candidate is None:
                continue
            next_cost = cost + edge["cost"]
            if candidate.key not in best and len(best) == limits["maxStates"]:
                budget_reason = "MAX_STATES"
                break
            if candidate.key not in best or next_cost < best[candidate.key]:
                best[candidate.key] = next_cost
                heapq.heappush(queue, (next_cost, next(serial), candidate, [*path, {**evidence, "cohort": edge["cohort"]}]))
    return {"status": "BUDGET_EXHAUSTED" if budget_reason else "UNKNOWN" if unknown else "NO_PROVEN_PATH",
            "reason": budget_reason or ("REACHABLE_EDGE_UNPROVEN" if unknown else "ADMITTED_GRAPH_EXHAUSTED"),
            "path": [], "edges": observed,
            "search": {"states": len(best), "transitions": len(observed), "nativeInvocationsUpperBound": native}}


def plan_workspace_path(project, payload, cache, scratch):
    from source_snapshot import source_snapshot_fingerprint, verification_source_snapshot_scope
    from source_snapshot_storage import prefer_snapshot_parent

    campaign, selectors, nodes, edges, limits = _request(payload)
    project, cache, scratch = map(_directory, (project, cache, scratch))
    for other in (cache, scratch):
        _disjoint(project, other)
    _disjoint(cache, scratch)
    _require(workspace_toolchain() == campaign["toolchain"], "CAMPAIGN_TOOLCHAIN_CHANGED")
    budget = _Budget(limits["maxSeconds"])
    with TemporaryDirectory(prefix="deploom-path-", dir=scratch) as directory:
        temporary = Path(directory)
        with prefer_snapshot_parent(temporary), verification_source_snapshot_scope(
            project, timeout_seconds=budget.remaining(), strict_cleanup=True
        ) as snapshot:
            _require(snapshot.key == campaign["sourceSnapshotKey"] and snapshot.capture_root == project,
                     "WORKSPACE_PATH_BASELINE_SOURCE_MISMATCH")
            initial, owners = _baseline(snapshot.root, campaign, selectors, payload["start"], nodes[payload["start"]])
            result = _search(initial, snapshot.root, campaign, edges, owners, payload["goal"], limits,
                             temporary / "edges", cache, budget)
        if result["status"] != "BUDGET_EXHAUSTED":
            try:
                _require(source_snapshot_fingerprint(project, remaining_budget=budget.remaining) == campaign["sourceSnapshotKey"],
                         "WORKSPACE_PATH_BASELINE_SOURCE_CHANGED")
                _require(workspace_toolchain() == campaign["toolchain"], "CAMPAIGN_TOOLCHAIN_CHANGED")
            except GoalContractError as exc:
                if exc.code != "CAMPAIGN_DEADLINE_EXCEEDED":
                    raise
                result = {"status": "BUDGET_EXHAUSTED", "reason": "MAX_SECONDS", "path": [],
                          "edges": result["edges"], "search": result["search"]}
    return {"ok": True, "authority": "PLANNING_ONLY", "verification": "NOT_RUN", "executionReady": False,
            "scope": "DECLARED_EXACT_NPM_WORKSPACE_GRAPH", "requestDigest": canonical_digest(payload),
            "limits": limits, **result}


def add_workspace_path_parser(commands):
    parser = commands.add_parser("plan-path", help="Find a lock-admissible route through approved exact workspace versions")
    parser.add_argument("project", type=Path)
    parser.add_argument("request", type=Path, help="JSON graph and bounded search policy")
    parser.add_argument("--cache", type=Path, required=True)
    parser.add_argument("--scratch", type=Path, required=True)


def workspace_path_command(args):
    try:
        _core()
        source = args.request.absolute()
        request = _json(_read(source, source.parent, 1024 * 1024))
        result = plan_workspace_path(args.project, request, args.cache, args.scratch)
    except (AuditError, ImportError, OSError, ValueError, RuntimeError, KeyError, TypeError) as exc:
        from deploom_mcp.workspace_campaign import _reason
        code = _reason(exc)
        result = ({"ok": True, "status": "BUDGET_EXHAUSTED", "reason": "MAX_SECONDS", "path": [],
                   "edges": [], "authority": "PLANNING_ONLY", "verification": "NOT_RUN", "executionReady": False}
                  if code in ("CAMPAIGN_DEADLINE_EXCEEDED", "SOURCE_MATERIALIZATION_TIMEOUT") else
                  {"ok": False, "error": {"code": code}})
    print(json.dumps(result, ensure_ascii=True, separators=(",", ":")))
    return 0 if result["ok"] else 1
