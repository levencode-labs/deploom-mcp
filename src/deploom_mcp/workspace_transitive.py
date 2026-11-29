"""Host-only comparison and verification of scoped npm transitive repairs."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import subprocess
import sys
import time

from deploom_mcp.goal_contract import GoalContractError, canonical_digest
from deploom_mcp.goal_delta_trial import _core, _write_exact_files
from deploom_mcp.workspace_campaign import _Budget, _directory, _disjoint, _json, _read, _sha, _selector
from deploom_mcp.workspace_finalize import workspace_toolchain
from deploom_mcp.workspace_inventory import observe_npm_workspace, validate_workspace_targets
from deploom_mcp.workspace_verification_attempt import _publish, read_workspace_attempt, run_workspace_attempt

_REGISTRY = "https://registry.npmjs.org"
_NODE, _NPM = "v24.18.0", "11.16.0"
_SHA = re.compile(r"[0-9a-f]{64}")
_VERSION = re.compile(r"(?:0|[1-9][0-9]*)(?:\.(?:0|[1-9][0-9]*)){2}")
_KINDS = ("parent", "override", "cohort")
_INSTALL = {"dependencies", "devDependencies", "optionalDependencies"}


def _need(value, code):
    if not value:
        raise GoalContractError(code)


def _qualified_toolchain(directory, expected):
    import os
    from workspace_npm_preflight import _workspace_npm_command, isolated_workspace_npm_environment

    _need(sys.platform in {"linux", "win32"}, "TRANSITIVE_PLATFORM_UNSUPPORTED")
    node, cli = _workspace_npm_command()
    native = {"nodeSha256": _sha(Path(node).read_bytes()), "npmCliSha256": _sha(Path(cli).read_bytes())}
    _need(native == expected == workspace_toolchain(), "TRANSITIVE_TOOLCHAIN_CHANGED")
    version = subprocess.check_output([node, "--version"], cwd=directory, timeout=10, text=True,
                                      env=isolated_workspace_npm_environment(os.environ)).strip()
    npm = _json(Path(cli).resolve().parent.parent.joinpath("package.json").read_bytes())
    _need((version, npm.get("name"), npm.get("version")) == (_NODE, "npm", _NPM), "TRANSITIVE_TOOLCHAIN_UNSUPPORTED")


def _plan(raw):
    plan = _json(raw)
    fields = {"schemaVersion", "registry", "toolchain", "sourceSnapshotKey", "inventoryDigest",
              "rootManifestSha256", "lockSha256", "checks", "heldOwners", "advisory", "alternatives"}
    bad = "TRANSITIVE_PLAN_INVALID"
    _need(isinstance(plan, dict) and set(plan) == fields and type(plan["schemaVersion"]) is int
          and plan["schemaVersion"] == 1, bad)
    _need(plan["registry"] == _REGISTRY, "TRANSITIVE_REGISTRY_UNSUPPORTED")
    _need(re.fullmatch(r"[0-9a-f]{32}", plan["sourceSnapshotKey"]) and all(
        _SHA.fullmatch(plan[key]) for key in ("inventoryDigest", "rootManifestSha256", "lockSha256")), bad)
    toolchain = plan["toolchain"]
    _need(isinstance(toolchain, dict) and set(toolchain) == {"nodeSha256", "npmCliSha256"}
          and all(_SHA.fullmatch(value) for value in toolchain.values()), bad)
    _need(isinstance(plan["checks"], list) and 1 <= len(plan["checks"]) <= 32 and all(
        isinstance(item, str) and 1 <= len(item.strip()) <= 4096 for item in plan["checks"]), bad)
    held = plan["heldOwners"]
    _need(isinstance(held, list) and 1 <= len(held) <= 64 and all(
        isinstance(owner, str) and 1 <= len(owner) <= 512 for owner in held) and len(set(held)) == len(held), bad)
    advisory = plan["advisory"]
    _need(isinstance(advisory, dict) and set(advisory) == {"dependency", "affectedPath", "ranges"}
          and isinstance(advisory["dependency"], str) and 1 <= len(advisory["dependency"]) <= 214
          and isinstance(advisory["affectedPath"], str) and 1 <= len(advisory["affectedPath"]) <= 512
          and isinstance(advisory["ranges"], list) and 1 <= len(advisory["ranges"]) <= 16
          and all(isinstance(rng, str) and 1 <= len(rng) <= 256 for rng in advisory["ranges"]), bad)
    alternatives = plan["alternatives"]
    _need(isinstance(alternatives, dict) and set(alternatives) == set(_KINDS), bad)
    for kind in ("parent", "cohort"):
        rows = alternatives[kind]
        validate_workspace_targets(rows)
        _need(isinstance(rows, list) and (len(rows) == 1 if kind == "parent" else 2 <= len(rows) <= 8)
              and len({_selector(row) for row in rows}) == len(rows)
              and all(row["section"] in _INSTALL for row in rows), bad)
    override = alternatives["override"]
    _need(isinstance(override, dict) and {"version"} <= set(override) <= {"version", "policy"}
          and _VERSION.fullmatch(override["version"]), bad)
    return plan


def _inputs(project, plan, *, original=False):
    from workspace_npm_obligations import supported_workspace_npmrc
    from urllib.parse import urlsplit

    def inspect(digest, declarations, packages, inputs):
        _need(len(packages) <= 256, "TRANSITIVE_WORKSPACE_TOO_LARGE")
        manifests = {Path(path).parent.as_posix(): raw for path, raw in inputs.items() if path.endswith("package.json")}
        configs = {path: raw for path, raw in inputs.items() if path.endswith(".npmrc")}
        _need(not configs or set(configs) == {".npmrc"} and supported_workspace_npmrc(configs[".npmrc"]),
              "TRANSITIVE_NPMRC_UNSUPPORTED")
        _need(set(plan["heldOwners"]) <= manifests.keys(), "TRANSITIVE_HELD_OWNER_UNKNOWN")
        for row in packages.values():
            if not row.get("link") and "resolved" in row:
                url = urlsplit(row["resolved"])
                _need((url.scheme, url.netloc) == ("https", "registry.npmjs.org")
                      and not url.query and not url.fragment, "TRANSITIVE_ARTIFACT_REGISTRY_MISMATCH")
        lock = inputs["package-lock.json"]
        if original:
            _need((digest, _sha(manifests["."]), _sha(lock)) ==
                  (plan["inventoryDigest"], plan["rootManifestSha256"], plan["lockSha256"]),
                  "TRANSITIVE_PREIMAGE_MISMATCH")
        return digest, declarations, packages, manifests, lock, configs.get(".npmrc")

    return observe_npm_workspace(project, plan_snapshot=inspect)


def _edge_rows(packages):
    from workspace_npm_lock_delta import _edges

    return {path: _edges(packages, path) for path in packages}


def _closure(packages, edges, owners):
    seen, queue = set(), ["" if owner == "." else owner for owner in owners]
    while queue:
        path = queue.pop()
        if path in seen:
            continue
        seen.add(path)
        entry = packages[path]
        if entry.get("link"):
            queue.append(entry["resolved"])
        queue.extend(provider[0] for _, provider in edges[path].values() if provider)
    return seen


def _finding(packages, advisory):
    from semantic_version import NpmSpec, Version

    target, name = advisory["affectedPath"], advisory["dependency"]
    ranges = [NpmSpec(item) for item in advisory["ranges"]]
    record = packages.get(target)
    _need(record is not None and any(rule.match(Version(record["version"])) for rule in ranges),
          "TRANSITIVE_AFFECTED_INSTANCE_UNPROVEN")
    edges = _edge_rows(packages)
    consumers = [(path, section) for path, rows in edges.items()
                 for (section, dependency), (_, provider) in rows.items()
                 if dependency == name and provider and provider[0] == target]
    _need(bool(consumers) and all(section == "dependencies" for _, section in consumers),
          "TRANSITIVE_TARGET_SCOPE_UNSUPPORTED")
    return consumers, ranges


def _held_and_target(before, after, plan, manifest_owners):
    from semantic_version import Version

    advisory = plan["advisory"]
    consumers, ranges = _finding(before, advisory)
    occupied = after.get(advisory["affectedPath"])
    _need(occupied is None or not any(rule.match(Version(occupied["version"])) for rule in ranges),
          "TRANSITIVE_AFFECTED_INSTANCE_REMAINS")
    old_edges, new_edges = _edge_rows(before), _edge_rows(after)
    held = _closure(before, old_edges, plan["heldOwners"])
    changed = sorted(path for path in held if before[path] != after.get(path) or old_edges[path] != new_edges.get(path))
    _need(not changed, "TRANSITIVE_HELD_BINDING_CHANGED")
    proof = []
    for consumer, section in consumers:
        edge = new_edges.get(consumer, {}).get((section, advisory["dependency"]))
        _need(edge is not None and edge[1] is not None, "TRANSITIVE_TARGET_BINDING_UNPROVEN")
        provider, version = edge[1]
        _need(not any(rule.match(Version(version)) for rule in ranges), "TRANSITIVE_AFFECTED_VERSION_REMAINS")
        proof.append({"consumer": consumer, "beforePath": advisory["affectedPath"],
                      "afterPath": provider, "version": version})
    proof.extend(_affected_owner_bindings(old_edges, new_edges, consumers, manifest_owners, advisory, ranges))
    return {"bindings": proof, "heldPathCount": len(held)}


def _affected_owner_bindings(old_edges, new_edges, consumers, owners, advisory, ranges):
    from collections import defaultdict
    from semantic_version import Version

    target = advisory["affectedPath"]
    target_edge = ("dependencies", advisory["dependency"])
    affected_parents = {path for path, _ in consumers}
    reverse = defaultdict(set)
    for consumer, edges in old_edges.items():
        for _, provider in edges.values():
            if provider:
                reverse[provider[0]].add(consumer)
    affected = set(affected_parents)
    queue = list(affected)
    while queue:
        for consumer in reverse[queue.pop()] - affected:
            affected.add(consumer)
            queue.append(consumer)

    proof = []
    seen = set()
    queue = [(owner, "" if owner == "." else owner, "" if owner == "." else owner)
             for owner in sorted(owners, reverse=True)]
    while queue:
        owner, old, new = state = queue.pop()
        if old not in affected or state in seen:
            continue
        _need(len(seen) < 4096, "TRANSITIVE_OWNER_CLOSURE_LIMIT")
        seen.add(state)
        for declaration, (_, old_provider) in sorted(old_edges[old].items()):
            if not old_provider:
                continue
            terminal = old in affected_parents and declaration == target_edge and old_provider[0] == target
            if not terminal and old_provider[0] not in affected:
                continue
            edge = new_edges.get(new, {}).get(declaration)
            _need(edge is not None and edge[1] is not None, "TRANSITIVE_OWNER_TARGET_BINDING_UNPROVEN")
            provider, version = edge[1]
            if terminal:
                _need(not any(rule.match(Version(version)) for rule in ranges),
                      "TRANSITIVE_OWNER_AFFECTED_VERSION_REMAINS")
                proof.append({"owner": owner, "declaration": list(declaration), "consumer": new,
                              "beforePath": target, "afterPath": provider, "version": version})
            else:
                queue.append((owner, old_provider[0], provider))
    return proof


def _assignment(base, plan, changes):
    from resolution_inventory import npm_lock_resolved_instance

    _, declarations, packages, _, _, _ = base
    request = {_selector(row): row for row in changes}
    assignment, selected = {}, set()
    for row in declarations:
        key = _selector(row)
        owner, section, name = key
        if section not in _INSTALL:
            continue
        installed = npm_lock_resolved_instance(packages, name, "" if owner == "." else owner)
        _need(installed is not None, "TRANSITIVE_BASELINE_BINDING_UNPROVEN")
        target = request.get(key)
        if target:
            _need(owner not in plan["heldOwners"] and target["fromSpec"] == row["declaredSpec"]
                  and target["toVersion"] != installed[1] and not packages[installed[0]].get("link"),
                  "TRANSITIVE_DECLARATION_PREIMAGE_OR_HELD")
            selected.add(installed[0])
        assignment[key] = target["toVersion"] if target else installed[1]
    _need(request.keys() <= assignment.keys(), "TRANSITIVE_DECLARATION_PREIMAGE_OR_HELD")
    if request:
        consumers, _ = _finding(packages, plan["advisory"])
        _need(selected & {consumer for consumer, _ in consumers}, "TRANSITIVE_DIRECT_PARENT_UNPROVEN")
    return assignment, request


def _resolver_delta(before, after, plan, changes, resolver):
    from workspace_npm_lock_delta import check_workspace_lock_delta

    assignment, request = _assignment(before, plan, changes)
    original, candidate = before[3], after[3]
    _need(original.keys() == candidate.keys() and before[5] == after[5],
          "TRANSITIVE_RESOLVER_MANIFEST_SCOPE_CHANGED")
    identity = resolver["identity"]
    _need(identity["sourceManifestSha256"] == {owner: _sha(raw) for owner, raw in original.items()}
          and identity["candidateManifestSha256"] == {owner: _sha(raw) for owner, raw in candidate.items()}
          and identity["assignment"] == [[*key, value] for key, value in sorted(assignment.items())]
          and identity["mutable"] == [list(key) for key in sorted(request)] and identity["reauthor"] is None
          and identity.get("rootNpmrcSha256") == (_sha(before[5]) if before[5] is not None else None),
          "TRANSITIVE_RESOLVER_IDENTITY_CHANGED")
    edits = {}
    for (owner, section, name), row in request.items():
        edits.setdefault(owner, {}).setdefault(section, {})[name] = row["toVersion"]
    for owner, raw in original.items():
        if owner not in edits:
            _need(raw == candidate[owner], "TRANSITIVE_RESOLVER_MANIFEST_SCOPE_CHANGED")
        else:
            expected = _json(raw)
            for section, entries in edits[owner].items():
                expected[section].update(entries)
            _need(expected == _json(candidate[owner]), "TRANSITIVE_RESOLVER_MANIFEST_SCOPE_CHANGED")
    delta = check_workspace_lock_delta(_json(before[4]), _json(after[4]),
                                      {"" if owner == "." else owner: sections for owner, sections in edits.items()},
                                      assignment, set(request), None)
    _need(delta == resolver["receipt"]["lockDelta"] and delta["code"] == "LOCK_IMPACT_CLOSURE_MATCH",
          "TRANSITIVE_RESOLVER_LOCK_DELTA_CHANGED")
    return delta


def _native(base, plan, changes, directory, cache, budget):
    from workspace_npm_preflight import run_workspace_npm_preflight

    _, _, _, manifests, lock, config = base
    assignment, request = _assignment(base, plan, changes)
    return run_workspace_npm_preflight(
        manifests, lock, assignment, frozenset(request), artifacts=directory, cache=cache,
        registry=plan["registry"], timeout_seconds=max(1, min(60, int(budget.remaining()))), root_npmrc=config,
    )


def _npm_lock(project, directory, cache, budget, *, standalone=False):
    from verification_process_supervisor import run_supervised
    from workspace_npm_preflight import WORKSPACE_NPM_POLICY, _workspace_npm_command, isolated_workspace_npm_environment
    import os

    node, npm = _workspace_npm_command()
    files = [directory / (key + ".npmrc") for key in ("user", "global")]
    for path in files:
        path.touch(exist_ok=False)
    policy = WORKSPACE_NPM_POLICY
    if standalone:
        policy = tuple(flag for flag in policy if flag not in {"--workspaces=true", "--include-workspace-root=true"})
        policy = (*policy, "--workspaces=false")
    argv = [node, npm, "install", "--package-lock-only", *policy, "--registry", _REGISTRY,
            "--cache", str(cache), "--userconfig", str(files[0]), "--globalconfig", str(files[1])]
    result = run_supervised(argv, project, timeout_seconds=budget.remaining(),
                            progress_label="P03 npm lock", base_env=isolated_workspace_npm_environment(os.environ))
    log = (result.stdout or "").encode("utf-8", errors="replace")
    (directory / "npm.log").write_bytes(log)
    match = re.search(rb"npm (?:error|ERR!) code ([A-Z][A-Z0-9_]+)", log)
    return {"exitCode": result.returncode, "logSha256": _sha(log),
            "code": match.group(1).decode("ascii") if match else "NPM_RESOLUTION_UNPROVEN"}


_EFFECTIVE = """
const {createRequire} = require('node:module')
const {isAbsolute, relative, sep} = require('node:path')
const Arborist = createRequire(process.argv[1])('@npmcli/arborist')
new Arborist({path: process.cwd(), offline: true, ignoreScripts: true}).loadVirtual().then(root => {
  const edges = []
  for (const node of root.inventory.values()) for (const edge of node.edgesOut.values()) {
    if (edges.length >= 2048) throw new Error('edge limit')
    let raw = edge.rawSpec ?? null, spec = edge.spec ?? null
    if (edge.type === 'workspace') {
      const link = edge.to
      if (!link?.isLink || raw !== 'file:' + link.realpath || raw !== spec) throw new Error('workspace edge')
      const owner = relative(root.path, link.realpath)
      if (!owner || isAbsolute(owner) || owner.split(sep).includes('..')) throw new Error('workspace target')
      raw = spec = 'file:' + owner.split(sep).join('/')
    }
    edges.push([node.location, edge.name, edge.type, raw, spec, edge.to?.location ?? null, edge.error ?? null])
  }
  console.log(JSON.stringify(edges))
}).catch(() => {process.exitCode = 1})
"""


def _effective(project, budget):
    import os
    from verification_process_supervisor import run_supervised
    from workspace_npm_preflight import _workspace_npm_command, isolated_workspace_npm_environment

    node, npm = _workspace_npm_command()
    result = run_supervised([node, "-e", _EFFECTIVE, npm], project,
                            timeout_seconds=budget.remaining(), max_output_bytes=512 * 1024,
                            progress_label="P03 effective npm edges",
                            base_env=isolated_workspace_npm_environment(os.environ))
    _need(result.returncode == 0, "TRANSITIVE_EFFECTIVE_EDGES_UNPROVEN")
    rows = json.loads(result.stdout)
    _need(isinstance(rows, list) and len(rows) <= 2048 and all(
        isinstance(row, list) and len(row) == 7 and all(isinstance(item, str) or item is None for item in row)
        for row in rows), "TRANSITIVE_EFFECTIVE_EDGES_UNPROVEN")
    by_key = {tuple(row[:3]): row[3:] for row in rows}
    _need(len(rows) == len(by_key), "TRANSITIVE_EFFECTIVE_EDGES_UNPROVEN")
    return by_key


def _override_proof(base, trial, before, after, plan, budget):
    from semantic_version import Version
    from workspace_npm_transitive_override import verify_npm_transitive_override

    _, _, old, manifests, lock, config = before
    _, _, new, candidate, new_lock, new_config = after
    request, issue = plan["alternatives"]["override"], plan["advisory"]
    affected = issue["affectedPath"]
    before_root, after_root = _json(manifests["."]), _json(candidate["."])
    old_rules, new_rules = before_root.pop("overrides", {}), after_root.pop("overrides", {})
    _need(before_root == after_root and config == new_config and
          {owner: raw for owner, raw in manifests.items() if owner != "."}
          == {owner: raw for owner, raw in candidate.items() if owner != "."}, "TRANSITIVE_OVERRIDE_FOREIGN_MANIFEST_DELTA")
    left, right = _json(lock), _json(new_lock)
    left.pop("packages")
    right.pop("packages")
    _need(left == right and old.keys() == new.keys() and affected in new
          and all(old[path] == new[path] for path in old if path != affected),
          "TRANSITIVE_OVERRIDE_UNRELATED_LOCK_DELTA")
    _need("." not in plan["heldOwners"] and request.get("policy") in {"ALLOW_OUT_OF_RANGE", "IN_RANGE_ONLY"},
          "TRANSITIVE_OVERRIDE_POLICY_REQUIRED")
    _need(Version(request["version"]) > Version(old[affected]["version"]),
          "TRANSITIVE_OVERRIDE_DOWNGRADE_UNSUPPORTED")
    proof = verify_npm_transitive_override(
        old, new, old_rules, new_rules, issue["dependency"], [affected], issue["ranges"], request["version"],
    )
    _need(proof["code"] == "OVERRIDE_LOCK_BINDINGS_MATCH" and proof["otherLockBindings"] ==
          "UNCHANGED_DECLARED_LOCK_BINDINGS" and proof["remainingAffectedConsumerCount"] == 0,
          proof["code"] if proof["code"] != "OVERRIDE_LOCK_BINDINGS_MATCH" else "TRANSITIVE_OVERRIDE_NONLEAF")
    _need(proof["declaredRange"] == "MATCH" or request["policy"] == "ALLOW_OUT_OF_RANGE",
          "TRANSITIVE_OVERRIDE_OUT_OF_RANGE_UNAPPROVED")
    ancestors = set(proof["consumerPaths"])
    previous, proposed = _effective(base, budget), _effective(trial, budget)
    _need(previous.keys() == proposed.keys(), "TRANSITIVE_EFFECTIVE_SCOPE_CHANGED")
    for consumer in ancestors:
        edge = proposed.get((consumer, issue["dependency"], "prod"))
        _need(edge is not None and edge[1:] == [request["version"], affected, None],
              "TRANSITIVE_EFFECTIVE_TARGET_UNPROVEN")
    pins = []
    for (consumer, name, kind), left_edge in previous.items():
        right_edge = proposed[consumer, name, kind]
        if left_edge == right_edge:
            continue
        _need(not kind.startswith("peer") and left_edge[0] == right_edge[0] and left_edge[2] == right_edge[2]
              and right_edge[3] is None, "TRANSITIVE_EFFECTIVE_SCOPE_CHANGED")
        target = consumer in ancestors and name == issue["dependency"] and right_edge[2] == affected
        parent_pin = (right_edge[2] in ancestors and right_edge[1] == old[right_edge[2]]["version"]
                      and left_edge[3] is None)
        _need(target or parent_pin, "TRANSITIVE_EFFECTIVE_SCOPE_CHANGED")
        if parent_pin:
            pins.append({"consumer": consumer, "dependency": name, "from": left_edge[1], "to": right_edge[1]})
    return {"kind": "SCOPED_LEAF_OVERRIDE_PROOF", "lock": proof, "effectiveAncestorPins": pins,
            "changedPackageCount": int(old[affected] != new[affected]),
            "changedEffectiveEdgeCount": sum(previous[key] != proposed[key] for key in previous),
            "rootBeforeSha256": _sha(manifests["."]), "rootAfterSha256": _sha(candidate["."]),
            "lockBeforeSha256": _sha(lock), "lockAfterSha256": _sha(new_lock),
            "policy": request["policy"]}


def _reauthor_leaf(trial, original, plan, path, cache, budget):
    from workspace_npm_lock_delta import _edges

    advisory, version = plan["advisory"], plan["alternatives"]["override"]["version"]
    name, affected = advisory["dependency"], advisory["affectedPath"]
    old = original[2][affected]
    _need(old.get("version") != version and not old.get("link") and not _edges(original[2], affected),
          "TRANSITIVE_OVERRIDE_REAUTHOR_NONLEAF")
    author = path / "override-leaf"
    author.mkdir()
    leaf = author / "project"
    leaf.mkdir()
    manifest = {"name": "deploom-transitive-leaf", "version": "0.0.0", "private": True,
                "dependencies": {name: version}}
    (leaf / "package.json").write_text(json.dumps(manifest), encoding="utf-8")
    result = _npm_lock(leaf, author, cache, budget, standalone=True)
    _publish(author / "resolution.json", result)
    _need(result["exitCode"] == 0, result["code"])
    authored_lock = _read(leaf / "package-lock.json", leaf)
    packages = _json(authored_lock)["packages"]
    slot = "node_modules/" + name
    _need(set(packages) == {"", slot}, "TRANSITIVE_OVERRIDE_REAUTHOR_NONLEAF")
    authored = packages[slot]
    artifact_url = f"{_REGISTRY}/{name}/-/{name.rsplit('/', 1)[-1]}-{version}.tgz"
    _need(authored["version"] == version and authored["resolved"] == artifact_url
          and re.fullmatch(r"sha512-[A-Za-z0-9+/]{86}==", authored["integrity"])
          and set(authored) <= {"name", "version", "resolved", "integrity", "license", "bin", "engines", "funding"}
          and not _edges(packages, slot) and authored.get("name", name) == name,
          "TRANSITIVE_OVERRIDE_REAUTHOR_ARTIFACT_UNPROVEN")
    # Seed only npm-authored package metadata in the original slot, then let npm
    # normalize the workspace again. All normal original-to-candidate gates follow.
    candidate = _json(original[4])
    placement = {key: old[key] for key in ("dev", "optional", "devOptional", "peer") if key in old}
    candidate["packages"][affected] = {**authored, **placement}
    raw = (json.dumps(candidate, indent=2) + "\n").encode("utf-8")
    _write_exact_files(trial, [("package-lock.json", raw)])
    normalize = path / "override-normalize"
    normalize.mkdir()
    normalization = _npm_lock(trial, normalize, cache, budget)
    _publish(normalize / "resolution.json", normalization)
    _need(normalization["exitCode"] == 0, normalization["code"])
    return {"kind": "NPM_AUTHORED_SAME_SLOT_LEAF", "path": affected,
            "authoredLockSha256": _sha(authored_lock), "seededLockSha256": _sha(raw)}


def _override(base, trial, original, plan, path, cache, budget):
    from workspace_npm_transitive_override import propose_npm_transitive_overrides

    _, _, old, manifests, _, _ = original
    request, issue = plan["alternatives"]["override"], plan["advisory"]
    policy = request.get("policy")
    _need(policy in {"IN_RANGE_ONLY", "ALLOW_OUT_OF_RANGE"}, "TRANSITIVE_OVERRIDE_POLICY_REQUIRED")
    _need("." not in plan["heldOwners"], "TRANSITIVE_OVERRIDE_ROOT_HELD")
    held = _closure(old, _edge_rows(old), plan["heldOwners"])
    _need(issue["affectedPath"] not in held, "TRANSITIVE_HELD_BINDING_CHANGED")
    manifest = _json(manifests["."])
    overrides = manifest.get("overrides", {})
    options = propose_npm_transitive_overrides(old, overrides, issue["dependency"], [issue["affectedPath"]],
                                               issue["ranges"], [request["version"]], only_version=request["version"])
    _need(len(options["options"]) == 1, options["code"])
    option = options["options"][0]
    _need(option["declaredRange"] == "MATCH" or policy == "ALLOW_OUT_OF_RANGE",
          "TRANSITIVE_OVERRIDE_OUT_OF_RANGE_UNAPPROVED")
    _need(option["versionDirection"] == "UPGRADE", "TRANSITIVE_OVERRIDE_DOWNGRADE_UNSUPPORTED")
    manifest["overrides"] = {**overrides, **option["overrides"]}
    _write_exact_files(trial, [("package.json", (json.dumps(manifest, indent=2) + "\n").encode("utf-8"))])
    native_dir = path / "override-npm"
    native_dir.mkdir()
    result = _npm_lock(trial, native_dir, cache, budget)
    _publish(path / "override-resolution.json", result)
    _need(result["exitCode"] == 0, result["code"])
    candidate = _inputs(trial, plan)
    try:
        return _override_proof(base, trial, original, candidate, plan, budget), None
    except GoalContractError as exc:
        if exc.code != "OVERRIDE_TARGET_BINDING_MISMATCH" or _json(candidate[4]) != _json(original[4]):
            raise
    reauthor = _reauthor_leaf(trial, original, plan, path, cache, budget)
    candidate = _inputs(trial, plan)
    return _override_proof(base, trial, original, candidate, plan, budget), reauthor


def _copy(source, output, expected, budget):
    from source_snapshot import materialize_source_for_verification
    from verification_source_closure import require_complete_source_policy

    trial, snapshot, _ = materialize_source_for_verification(source, output, timeout_seconds=budget.remaining())
    require_complete_source_policy(snapshot.input_policy)
    _need(snapshot.key == expected and trial == output, "TRANSITIVE_SOURCE_KEY_MISMATCH")
    return trial, snapshot


def _candidate_source_key(trial, baseline, original, candidate, budget):
    from source_snapshot import capture_source_snapshot, sealed_source_manifest_entries
    from verification_source_closure import require_complete_source_policy

    changed = {Path(owner, "package.json").as_posix(): raw for owner, raw in candidate[3].items()
               if raw != original[3][owner]}
    if candidate[4] != original[4]:
        changed["package-lock.json"] = candidate[4]
    snapshot = capture_source_snapshot(trial, timeout_seconds=budget.remaining())
    budget.remaining()
    require_complete_source_policy(snapshot.input_policy)
    _need(snapshot.policy_key == baseline.policy_key and snapshot.project_relative == baseline.project_relative,
          "TRANSITIVE_SOURCE_POLICY_CHANGED")
    before = {item["path"]: item for item in sealed_source_manifest_entries(baseline)}
    after = {item["path"]: item for item in sealed_source_manifest_entries(snapshot)}
    _need(before.keys() == after.keys() and changed.keys() <= before.keys(), "TRANSITIVE_FOREIGN_SOURCE_CHANGED")
    for name, entry in before.items():
        if name in changed:
            raw = changed[name]
            expected = {**entry, "sha256": _sha(raw), "size": len(raw)}
            _need(entry["kind"] == "file" and expected == after[name], "TRANSITIVE_SOURCE_EDIT_MISMATCH")
        else:
            _need(entry == after[name], "TRANSITIVE_FOREIGN_SOURCE_CHANGED")
    return snapshot.key


def _bind(root, args, budget):
    from source_snapshot import source_snapshot_fingerprint

    raw = _read(root / "plan.json", root, 64 * 1024)
    _need(_sha(raw) == args.expected_plan_sha256, "TRANSITIVE_PLAN_APPROVAL_MISMATCH")
    plan = _plan(raw)
    base = _directory(root / "baseline")
    _need(source_snapshot_fingerprint(base, remaining_budget=budget.remaining) == plan["sourceSnapshotKey"],
          "TRANSITIVE_BASELINE_CHANGED")
    return plan, base, _inputs(base, plan, original=True)


def _row(kind, root, base, original, plan, cache, budget):
    from workspace_npm_obligations import compile_npm_workspace_obligations
    from deploom_mcp.workspace_acceptance import _candidate_manifests

    path = root / kind
    path.mkdir()
    trial, baseline = _copy(base, path / "project", plan["sourceSnapshotKey"], budget)
    changes = [] if kind == "override" else plan["alternatives"][kind]
    proof, reauthor = (_override(base, trial, original, plan, path, cache, budget)
                       if kind == "override" else (None, None))
    start = _inputs(trial, plan) if proof else original
    native = _native(start, plan, changes, path / "native", cache, budget)
    if native["status"] != "RESOLUTION_PASSED":
        keys = ("status", "code", "phase", "conflictCount", "heldConflicts", "heldConflict",
                "consumer", "peer", "requiredRange", "providerPath", "providerVersion", "path", "declaration",
                "npmExitCode", "attempts")
        return {"kind": kind, "verdict": "BLOCKED" if native["status"] == "RESOLUTION_FAILED" else "UNKNOWN",
                "conflict": {key: native[key] for key in keys if key in native}}
    native_dir = _directory(Path(native["workspace"]))
    _need(native_dir.is_relative_to(path / "native"), "TRANSITIVE_RESOLVER_PATH_UNPROVEN")
    native_dir.rename(path / "resolver")
    resolver, lock = _resolver(path)
    candidate_files = _candidate_manifests(path / "resolver", resolver)
    plan_of_install = compile_npm_workspace_obligations(start[4], lock, candidate_files, resolver)
    _need(plan_of_install["resolverToolchain"] == plan["toolchain"], "TRANSITIVE_TOOLCHAIN_CHANGED")
    manifest_edits = [(Path(owner, "package.json").as_posix(), raw) for owner, raw in candidate_files.items()
                      if raw != start[3][owner]]
    _write_exact_files(trial, [*manifest_edits, ("package-lock.json", lock)])
    candidate = _inputs(trial, plan)
    if proof is not None:
        _need((candidate[3], candidate[4]) == (start[3], start[4]), "TRANSITIVE_OVERRIDE_PHYSICAL_ADMISSION_DRIFT")
    delta = _resolver_delta(start, candidate, plan, changes, resolver)
    evidence = _held_and_target(original[2], candidate[2], plan, original[3])
    in_range = proof is None or proof["lock"]["declaredRange"] == "MATCH"
    eligibility = {"status": "APPROVAL_REQUIRED"} if in_range else {
        "status": "UNSUPPORTED", "code": "TRANSITIVE_OVERRIDE_OUT_OF_RANGE_PROFILE_UNSUPPORTED"}
    return {"kind": kind, "verdict": "LOCK_ADMISSIBLE", "authority": "LOCKFILE_ONLY",
            "verificationEligibility": eligibility,
            "installation": "NOT_RUN", "runtime": "NOT_RUN",
            "sourceKey": _candidate_source_key(trial, baseline, original, candidate, budget),
            "proposalLockSha256": _sha(lock), "originalLockSha256": _sha(original[4]),
            "rootManifestSha256": _sha(candidate[3]["."]),
            "physicalResolverBaseline": "CANDIDATE_SELF" if proof else "ORIGINAL_PREIMAGE",
            "resolverIdentitySha256": plan_of_install["resolverIdentitySha256"],
            "changedManifestOwners": sorted(owner for owner, raw in candidate[3].items() if raw != original[3][owner]),
            "lockDelta": delta, "target": evidence, "overrideProof": proof, "overrideReauthor": reauthor}


def _resolver(path):
    artifact = _directory(path / "resolver")
    return (_json(_read(artifact / "receipt.json", artifact)),
            _read(artifact / "package-lock.json", artifact))


def compare(args, budget):
    project, state, cache = _directory(args.project), args.state.absolute(), _directory(args.cache)
    _directory(state.parent)
    _disjoint(project, state)
    _disjoint(project, cache)
    _disjoint(state, cache)
    raw = _read(args.plan.absolute(), args.plan.absolute().parent, 64 * 1024)
    _need(_sha(raw) == args.expected_plan_sha256, "TRANSITIVE_PLAN_APPROVAL_MISMATCH")
    plan = _plan(raw)
    _qualified_toolchain(state.parent, plan["toolchain"])
    original = _inputs(project, plan, original=True)
    _finding(original[2], plan["advisory"])
    state.mkdir()
    (state / "plan.json").write_bytes(raw)
    base, _ = _copy(project, state / "baseline", plan["sourceSnapshotKey"], budget)
    original = _inputs(base, plan, original=True)
    results = {}
    for kind in _KINDS:
        try:
            row = _row(kind, state, base, original, plan, cache, budget)
        except GoalContractError as exc:
            row = {"kind": kind, "verdict": "BLOCKED", "conflict": {"code": exc.code}}
        except (subprocess.TimeoutExpired, TimeoutError):
            row = {"kind": kind, "verdict": "UNKNOWN", "conflict": {"code": "TRANSITIVE_RESOLUTION_TIMEOUT"}}
        results[kind] = {**row, "approvalSha256": canonical_digest([_sha(raw), row])}
    report = {"schemaVersion": 1, "authority": "LOCKFILE_ONLY", "liveCheckoutWritten": False,
              "executionReady": False, "planSha256": _sha(raw), "alternatives": results}
    _publish(state / "comparison.json", report)
    return report


def verify(args, budget):
    from materialized_workspace_verifier import verify_current_workspace
    from source_snapshot import source_snapshot_fingerprint
    from workspace_npm_obligations import compile_npm_workspace_obligations

    root, cache = _directory(args.state), _directory(args.cache)
    _disjoint(root, cache)
    plan, base, original = _bind(root, args, budget)
    _qualified_toolchain(root, plan["toolchain"])
    path = _directory(root / args.kind)
    trial = _directory(path / "project")
    report = _json(_read(root / "comparison.json", root))
    row = dict(report["alternatives"][args.kind])
    approved = row.pop("approvalSha256")
    _need(row["verdict"] == "LOCK_ADMISSIBLE" and args.approve == approved
          == canonical_digest([args.expected_plan_sha256, row]), "TRANSITIVE_CANDIDATE_APPROVAL_MISMATCH")
    current = _inputs(trial, plan)
    _need(_sha(current[4]) == row["proposalLockSha256"] and _sha(current[3]["."]) == row["rootManifestSha256"]
          and source_snapshot_fingerprint(trial, remaining_budget=budget.remaining) == row["sourceKey"],
          "TRANSITIVE_CANDIDATE_CHANGED")
    _need(_held_and_target(original[2], current[2], plan, original[3]) == row["target"],
          "TRANSITIVE_TARGET_PROOF_CHANGED")
    if args.kind == "override":
        proof = _override_proof(base, trial, original, current, plan, budget)
        _need(proof == row["overrideProof"], "TRANSITIVE_OVERRIDE_PROOF_CHANGED")
        _need(proof["lock"]["declaredRange"] == "MATCH", "TRANSITIVE_OVERRIDE_OUT_OF_RANGE_PROFILE_UNSUPPORTED")
    resolver, lock = _resolver(path)
    baseline = current if args.kind == "override" else original
    changes = [] if args.kind == "override" else plan["alternatives"][args.kind]
    _need(_resolver_delta(baseline, current, plan, changes, resolver) == row["lockDelta"],
          "TRANSITIVE_RESOLVER_LOCK_DELTA_CHANGED")
    obligation = compile_npm_workspace_obligations(baseline[4], lock, current[3], resolver)
    _need((obligation["approvedLockSha256"], obligation["resolverIdentitySha256"], obligation["resolverToolchain"]) ==
          (row["proposalLockSha256"], row["resolverIdentitySha256"], plan["toolchain"])
          and obligation["registrySha256"] == _sha(plan["registry"].encode()), "TRANSITIVE_RESOLVER_BINDING_MISMATCH")
    receipt = run_workspace_attempt(
        path / "verification.json", trial, source_key=row["sourceKey"], plan=obligation,
        commands=plan["checks"], install=True,
        verify=lambda profile: verify_current_workspace(
            trial, expected_source_key=row["sourceKey"], dependency_plan=obligation,
            commands=plan["checks"], cache_dir=cache, deadline=time.time() + budget.remaining(),
            final_profile_digest=profile, materialize=True, workspace_registry=plan["registry"]),
    )
    observed = receipt["status"] == "CURRENT_WORKSPACE_PROFILE_OBSERVED"
    final = {"status": "TRANSITIVE_ISOLATED_PROFILE_OBSERVED" if observed else "TRANSITIVE_PROFILE_UNPROVEN",
             "authority": "ISOLATED_CHECKED_SOURCE" if observed else "UNPROVEN", "liveCheckoutWritten": False,
             "originalSourceKey": plan["sourceSnapshotKey"], "candidate": row, "approvalSha256": approved,
             "advisoryScope": "SELECTED_SUPPLIED_RANGES",
             "verificationReceiptSha256": canonical_digest(receipt), "verification": receipt}
    _publish(path / "execution.json", final)
    return final


def recover(args, budget):
    root = _directory(args.state)
    plan, base, _ = _bind(root, args, budget)
    output = args.output.absolute()
    _directory(output.parent)
    _disjoint(output, root)
    _need(not output.exists(), "TRANSITIVE_RECOVERY_DESTINATION_EXISTS")
    # Do not perform a write to an arbitrary project path during recovery.
    _need(output.parent == root.parent, "TRANSITIVE_RECOVERY_DESTINATION_UNSUPPORTED")
    copied, _ = _copy(base, output, plan["sourceSnapshotKey"], budget)
    _inputs(copied, plan, original=True)
    journal = read_workspace_attempt(root / args.kind / "verification.json")
    return {"status": "TRANSITIVE_EXACT_PREIMAGE_COPIED", "sourceSnapshotKey": plan["sourceSnapshotKey"],
            "rootManifestSha256": plan["rootManifestSha256"], "lockSha256": plan["lockSha256"],
            "verificationAttempt": journal, "liveCheckoutWritten": False, "runtime": "NOT_RUN"}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest="action", required=True)
    review, execute, restore = (modes.add_parser(name) for name in ("compare", "verify", "recover"))
    review.add_argument("project", type=Path)
    review.add_argument("state", type=Path)
    review.add_argument("plan", type=Path)
    for mode in (execute, restore):
        mode.add_argument("state", type=Path)
        mode.add_argument("--kind", choices=_KINDS, required=True)
    for mode in (review, execute):
        mode.add_argument("--cache", type=Path, required=True)
    execute.add_argument("--approve", required=True)
    restore.add_argument("output", type=Path)
    for mode in (review, execute, restore):
        mode.add_argument("--expected-plan-sha256", required=True)
        mode.add_argument("--deadline-seconds", type=int, default=180)
    args = parser.parse_args(argv)
    try:
        _core()
        result = {"compare": compare, "verify": verify, "recover": recover}[args.action](
            args, _Budget(args.deadline_seconds))
        ok = result.get("status") != "TRANSITIVE_PROFILE_UNPROVEN"
    except (GoalContractError, OSError, RuntimeError, ValueError, TypeError, KeyError, AttributeError, subprocess.SubprocessError) as exc:
        result = {"error": {"code": exc.code if isinstance(exc, GoalContractError)
                            else "TRANSITIVE_INPUT_OR_OPERATION_UNPROVEN"}}
        ok = False
    print(json.dumps({"ok": ok, **result}, ensure_ascii=True))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
