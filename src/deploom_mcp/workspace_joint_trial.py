"""Disposable npm workspace resolution with owner and peer evidence."""
from __future__ import annotations

from collections import defaultdict
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile

from semantic_version import NpmSpec, Version

from deploom_mcp.goal_contract import GoalContractError, canonical_digest
from deploom_mcp.workspace_campaign import _Budget, _require
from deploom_mcp.workspace_inventory import SECTIONS, _pairs, _read_bytes, observe_npm_workspace
from deploom_mcp.workspace_lock_drift import (
    _LIMIT, _PACKAGE, _check_specs, _npm_profile, _registry_artifact, _standalone_row, _trial_aliases,
)
from deploom_mcp.workspace_manager_runtime import OFFLINE_PRELOAD
from deploom_mcp.workspace_native_manager import _operation
from deploom_mcp.workspace_overrides import classify_overrides


# Observe every effective edge using the same npm distribution as the resolver.
# Read the lock only. Never load code from any recorded package.
_OBSERVE_EDGES = r'''
const {createRequire} = require('node:module');
const npmRequire = createRequire(process.argv[1]);
const Arborist = npmRequire('@npmcli/arborist');
const semver = npmRequire('semver');
const packages = JSON.parse(require('node:fs').readFileSync('package-lock.json', 'utf8')).packages;
new Arborist({path: process.cwd(), offline: true, ignoreScripts: true, legacyPeerDeps: false})
    .loadVirtual().then(root => {
      let peers = 0, optionalPeers = 0, missingOptionalPeers = 0, peerIssues = 0, dependencyIssues = 0;
      const peerDetails = [], dependencyDetails = [];
      let unknownPeers = 0;
      for (const [slot, record] of Object.entries(packages)) {
        const node = root.inventory.get(slot);
        if (!node || Boolean(record.link) !== node.isLink) throw new Error('Unmatched lock record');
        if (node.isLink) continue;
        const rawPeers = record.peerDependencies ?? {};
        for (const [name, raw] of Object.entries(rawPeers)) {
          if (Object.hasOwn(record.dependencies ?? {}, name) ||
              Object.hasOwn(record.optionalDependencies ?? {}, name)) continue;
          const edge = node.edgesOut.get(name);
          if (!edge?.peer || raw !== edge.rawSpec) throw new Error('Unmatched effective peer');
        }
        for (const edge of node.edgesOut.values()) {
          if (edge.type === 'workspace') continue;
          const provider = edge.to;
          const locked = provider && packages[provider.isLink ? provider.target?.location : provider.location];
          const version = locked?.version ?? null;
          let error = provider && !locked ? 'UNOBSERVED_PROVIDER' : edge.error;
          if (edge.peer) {
            peers++;
            if (provider && (typeof version !== 'string' || !version)) {
              error = 'LOCK_PEER_PROVIDER_VERSION_UNOBSERVED';
              unknownPeers++;
            }
            if (edge.optional) {
              optionalPeers++;
              if (!provider) missingOptionalPeers++;
            }
            // A root override can make npm accept an artifact outside the consumer's declaration.
            if (!error && provider && edge.spec !== edge.rawSpec &&
                !semver.satisfies(version, edge.rawSpec, {loose: true})) error = 'OVERRIDE_OUTSIDE_PEER_RANGE';
            if (error) peerIssues++;
          } else if (error) dependencyIssues++;
          const details = edge.peer ? peerDetails : dependencyDetails;
          if (error && details.length < 32) details.push({consumer: slot, dependency: edge.name,
            section: edge.type, declaredRange: edge.rawSpec, effectiveRange: edge.spec,
            provider: provider?.location ?? null, version, error});
        }
      }
      console.log(JSON.stringify({peers, optionalPeers, missingOptionalPeers, peerIssues, dependencyIssues,
                                  ...(unknownPeers ? {unknownPeers} : {}), issues: peerDetails.concat(dependencyDetails).slice(0, 32)}));
    }).catch(error => { console.error(error.message); process.exitCode = 1; });
'''


def _json(raw):
    return json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_pairs)


def _manifest_path(owner):
    return f"{owner}/package.json" if owner else "package.json"


def _manifests(inputs):
    manifests = {name: _json(raw) for name, raw in inputs.items() if name.endswith("package.json")}
    root = manifests["package.json"]
    members = {path.removesuffix("/package.json"): row["name"] for path, row in manifests.items()
               if path != "package.json"}
    _require("workspaces" in root and members, "TRIAL_NPM_WORKSPACES_REQUIRED")
    _require(not any(parent.as_posix() in members for owner in members for parent in Path(owner).parents),
             "TRIAL_NESTED_WORKSPACES_UNSUPPORTED")
    _require(all(not (row.keys() & {"devEngines", "acceptDependencies", "bundleDependencies", "bundledDependencies"})
                 for row in manifests.values()), "TRIAL_WORKSPACE_MANIFEST_UNSUPPORTED")
    _require(all(not (set(row) & {"workspaces", "overrides", "packageManager"}) for path, row in manifests.items()
                 if path != "package.json"), "TRIAL_WORKSPACE_MEMBER_CONFIG_UNSUPPORTED")
    return manifests, members


def _workspace_lock(raw, manifests, members, registry):
    data = _json(raw)
    rows = data.get("packages")
    _require(type(data.get("lockfileVersion")) is int and data["lockfileVersion"] == 3
             and not data.keys() - {"name", "version", "lockfileVersion", "requires", "packages"}
             and isinstance(rows, dict) and len(rows) <= 20000, "TRIAL_UNSUPPORTED_WORKSPACE_LOCK")
    canonical_digest(data)
    owners = {"", *members}
    links = {f"node_modules/{name}": {"resolved": owner, "link": True} for owner, name in members.items()}
    _require(owners | links.keys() <= rows.keys(), "TRIAL_WORKSPACE_MEMBERSHIP_CHANGED")
    aliases, registry_rows = [], {}
    for slot, row in rows.items():
        if slot in links:
            _require(row == links[slot], "TRIAL_WORKSPACE_LINK_CHANGED")
            continue
        if slot in owners:
            manifest = manifests[_manifest_path(slot)]
            _require(isinstance(row, dict) and not row.get("link") and not row.get("resolved")
                     and not row.get("integrity") and not row.get("overrides"), "TRIAL_UNSUPPORTED_WORKSPACE_OWNER")
            for field in (*SECTIONS, "name", "version", "peerDependenciesMeta", "workspaces"):
                _require(row.get(field, manifest.get("name") if field == "name" and slot else None)
                         == manifest.get(field), "TRIAL_WORKSPACE_MANIFEST_LOCK_MISMATCH")
        else:
            _require(_standalone_row(slot, row) and not any(row.get(key) for key in (
                "overrides", "inBundle", "hasShrinkwrap", "acceptDependencies", "bundleDependencies",
                "bundledDependencies")), "TRIAL_UNSUPPORTED_WORKSPACE_LOCK")
            owner, sep, suffix = slot.partition("/node_modules/")
            registry_rows[slot] = "node_modules/" + suffix if sep and owner in members else slot
            _require(len(slot) <= 1024, "TRIAL_UNSUPPORTED_WORKSPACE_LOCK")
        # npm loose semver tolerates comma separators in peer comparator sets.
        # The trusted npm observer still checks the exact raw declaration below.
        peers = row.get("peerDependencies", {})
        if isinstance(peers, dict) and any(isinstance(spec, str) and "," in spec for spec in peers.values()):
            _require(all(isinstance(spec, str) and ("," not in spec or re.fullmatch(
                r"[<>=~^][0-9A-Za-z.*+^~<>= -]+(?:, *[<>=~^][0-9A-Za-z.*+^~<>= -]+)+", spec))
                for spec in peers.values()), "TRIAL_WORKSPACE_PEER_RANGE_UNSUPPORTED")
            row = {**row, "peerDependencies": {name: " ".join(spec.replace(",", " ").split()) for name, spec in peers.items()}}
        aliases.extend(_check_specs(row, trial_slot=slot, trial_rows=rows))
    special = {}
    _trial_aliases(rows, aliases, special)
    for slot, artifact in registry_rows.items():
        _registry_artifact(artifact, rows[slot], registry, slot in special)
    return data


def workspace_flags(flags, *, legacy_replay=False):
    selected = [flag for flag in flags if flag not in ("--workspaces=false", "--legacy-peer-deps=false")]
    return [*selected, "--workspaces=true", "--include-workspace-root=true",
            "--legacy-peer-deps=" + ("true" if legacy_replay else "false")]


def _config(inputs, registry, *, override_replay):
    from deploom_mcp.workspace_plan_snapshot import _project_registry

    raw = inputs.get(".npmrc", b"")
    legacy = re.fullmatch(rb"(?:registry=https://registry\.npmjs\.org/?\r?\n)?legacy-peer-deps=true(?:\r?\n)?", raw)
    if legacy and override_replay and registry == "https://registry.npmjs.org/":
        _require(set(inputs) - {".npmrc"} == {path for path in inputs if not path.endswith(".npmrc")},
                 "TRIAL_WORKSPACE_MEMBER_CONFIG_UNSUPPORTED")
        return True
    configured = _project_registry(inputs)
    _require(configured in (None, registry.rstrip("/")), "TRIAL_WORKSPACE_REGISTRY_MISMATCH")
    return False


def _toolchain(project, cache, manifest, environment):
    from workspace_npm_preflight import _workspace_npm_command, npm_package_version

    temp = Path(tempfile.gettempdir()).resolve()
    _require(cache.is_absolute() and not cache.drive.startswith("\\") and cache.is_dir()
             and cache.resolve(strict=True) == cache and not any(
                 x.is_relative_to(y) for x, y in ((cache, project), (project, cache), (temp, project), (temp, cache))),
             "TRIAL_SEPARATE_LOCAL_CACHE_REQUIRED")
    node, npm = (Path(tool).resolve(strict=True) for tool in _workspace_npm_command())
    _require(not any(tool.is_relative_to(project) or tool.is_relative_to(cache) for tool in (node, npm)),
             "TRIAL_PROJECT_TOOLCHAIN_REJECTED")
    version = npm_package_version(npm)
    _require(version and Version("11.16.0") <= Version(version) < Version("12.0.0")
             and manifest.get("packageManager", "npm") in ("npm", "npm@" + version)
             and environment.get("npm", version) == version, "TRIAL_NPM_VERSION_UNPROVEN")
    return node, npm, version


def _selected(original, candidate, changes, owners):
    from resolution_inventory import npm_lock_resolved_instance
    from workspace_npm_lock_delta import INSTALL_SECTIONS, _edges, check_workspace_lock_delta

    before, after = original["packages"], candidate["packages"]
    deltas, assignment, mutable = defaultdict(dict), {}, set()
    targets, affected = [], set()
    normalized = dict(before)
    for change in changes:
        owner, section, name, pin = (change[key] for key in ("owner", "section", "name", "toVersion"))
        path = "" if owner == "." else owner
        left, right = (npm_lock_resolved_instance(graph, name, path) for graph in (before, after))
        _require(left and right and right[1] == pin and not after[right[0]].get("link")
                 and after[right[0]].get("name", name) == name, "TRIAL_WORKSPACE_TARGET_MISMATCH")
        if left[1] != pin:
            mutable.add((owner, section, name))
        else:
            row = normalized[path]
            normalized[path] = {**row, section: {**row[section], name: pin}}
        deltas[path].setdefault(section, {})[name] = pin
        targets.append({**change, "beforeSlot": left[0], "candidateSlot": right[0], "beforeVersion": left[1]})
        affected.add(path)
    # Include reverse workspace dependents for check selection even when their declarations stay fixed.
    links = {}
    for owner in owners:
        for section in INSTALL_SECTIONS:
            for name in after[owner].get(section, {}):
                left, right = (npm_lock_resolved_instance(graph, name, owner) for graph in (before, after))
                if section == "optionalDependencies" and not left and not right:
                    continue
                if right is None:
                    raise GoalContractError("TRIAL_WORKSPACE_REQUIRED_PROVIDER_MISSING")
                assignment[owner or ".", section, name] = right[1]
        for _, instance in _edges(after, owner).values():
            if instance and after[instance[0]].get("link"):
                links.setdefault(after[instance[0]]["resolved"], set()).add(owner)
    pending = list(affected)
    while pending:
        dependents = links.get(pending.pop(), set()) - affected
        pending.extend(dependents)
        affected.update(dependents)
    delta = check_workspace_lock_delta({**original, "packages": normalized}, candidate, deltas, assignment, mutable, None)
    if delta["code"] == "LOCK_OWNER_RECORD_CHANGED":
        path = delta["path"]
        expected = {**normalized[path], **{section: {**normalized[path].get(section, {}), **pins}
                    for section, pins in deltas.get(path, {}).items()}}
        delta["changedFields"] = sorted(key for key in expected.keys() | after[path].keys()
                                        if expected.get(key) != after[path].get(key))
    return delta, targets, sorted(owner or "." for owner in affected)


def _override_parents(lock, rules):
    from workspace_npm_lock_delta import _edges

    rows = lock["packages"]
    edges = []
    for parent, from_rule in rules.items():
        name, pin = next(iter(from_rule.items()))
        parents = [slot for slot, row in rows.items() if not row.get("link") and "node_modules/" in slot
                   and slot.rsplit("node_modules/", 1)[-1] == parent and row.get("name", parent) == parent]
        _require(parents, "TRIAL_OVERRIDE_PARENT_UNOBSERVED")
        for slot in sorted(parents):
            bindings = [(section, spec, provider) for (section, dependency), (spec, provider) in _edges(rows, slot).items()
                        if dependency == name and section in ("dependencies", "optionalDependencies")]
            _require(len(bindings) == 1 and bindings[0][2], "TRIAL_OVERRIDE_EDGE_UNOBSERVED")
            section, spec, provider = bindings[0]
            target = Version(pin)
            _require(target.major == Version(provider[1]).major and target >= Version(provider[1])
                     and NpmSpec(spec).match(target) and not rows[provider[0]].get("link"),
                     "TRIAL_OVERRIDE_TARGET_OUTSIDE_BASELINE_LINE")
            edges.append({"consumer": slot, "section": section, "dependency": name, "targetVersion": pin,
                          "provider": provider[0], "version": provider[1]})
    return edges


def _override_report(original, candidate, rules):
    from workspace_npm_lock_delta import _edges

    baseline = _override_parents(original, rules)
    rows, before = candidate["packages"], original["packages"]
    dependency = baseline[0]["dependency"]
    unchanged = all(before.get(slot) == rows.get(slot) for slot in before.keys() | rows.keys()
                    if slot.rsplit("node_modules/", 1)[-1] != dependency)
    observed = []
    for edge in baseline:
        slot, section, name = (edge[key] for key in ("consumer", "section", "dependency"))
        _, instance = _edges(rows, slot).get((section, name), (None, None))
        observed.append({**edge, "candidateProvider": instance[0] if instance else None,
                         "candidateVersion": instance[1] if instance else None})
    return {"bindingCount": len(observed), "bindings": observed[:32],
            "mismatchCount": sum(edge["targetVersion"] != edge["candidateVersion"] for edge in observed),
            "otherLockRowsUnchanged": unchanged}


def _stages(project, cache, inputs, edited, members, registry, original, before, environment, rules, report):
    legacy_replay = _config(inputs, registry, override_replay=bool(rules))
    operations = report["workspaceOperations"] = []
    evidence = []
    observations = []
    budget = _Budget(180)
    node, npm, report["npm"] = _toolchain(project, cache, edited["package.json"], environment)
    with tempfile.TemporaryDirectory(prefix="deploom-workspaces-") as temp:
        root = Path(temp).resolve()
        folder, state = root / "candidate", root / "state"
        folder.mkdir()
        state.mkdir()
        preload = root / "offline.cjs"
        preload.write_text(OFFLINE_PRELOAD, encoding="utf-8")
        staged = {path: inputs[path] for path in edited}
        if ".npmrc" in inputs:
            staged[".npmrc"] = inputs[".npmrc"]
        for path, data in staged.items():
            target = folder / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
        lock_path = folder / "package-lock.json"
        lock_path.write_bytes(inputs["package-lock.json"])
        env, flags = _npm_profile(state, cache, registry, {})
        flags = workspace_flags(flags, legacy_replay=legacy_replay)
        if before:
            flags.append("--before=" + before)
        report["workspaceProfile"] = {"legacyPeerReplay": legacy_replay, "scriptsEnabled": False}

        def run(label, argv):
            try:
                proc = _operation(node, env, state, preload, folder, label, argv, observations, budget)
            finally:
                if observations and observations[-1]["step"] == label:
                    operations.append({key: value for key, value in observations[-1].items()
                                       if key not in {"argvSha256", "outputSha256"}})
            if proc.returncode:
                match = re.search(r"(?m)^npm (?:error|ERR!) code ([A-Z0-9_]+)\b", proc.stdout or "")
                code = match[1] if match and match[1] in {"ENOTCACHED", "ETARGET", "ERESOLVE", "EBADENGINE", "EOVERRIDE"} else "FAILED"
                raise GoalContractError("TRIAL_WORKSPACE_NPM_" + code)
            _require(all(_read_bytes(folder / path, 2 * 1024 * 1024) == raw for path, raw in staged.items()),
                     "TRIAL_WORKSPACE_STAGED_INPUT_CHANGED")
            _require(not (folder / "node_modules").exists(), "TRIAL_WORKSPACE_RESOLUTION_INSTALLED_FILES")
            return proc

        def inspect(label, manifests):
            raw = _read_bytes(lock_path, _LIMIT)
            lock = _workspace_lock(raw, manifests, members, registry)
            proc = run(label + "-edges", ["-e", _OBSERVE_EDGES, npm])
            _require(_read_bytes(lock_path, _LIMIT) == raw, "TRIAL_WORKSPACE_STAGED_LOCK_CHANGED")
            checks = json.loads(proc.stdout)
            observed = {"stage": label, "candidateDigest": canonical_digest(lock), **checks}
            if rules and label != "baseline":
                observed["overrideCheck"] = _override_report(original, lock, rules)
            evidence.append(observed)
            return lock

        report["workspaceStages"] = evidence
        if "node" in environment:
            proc = run("node-version", ["-p", "process.version"])
            _require(proc.stdout.strip() == "v" + environment["node"], "TRIAL_NODE_VERSION_MISMATCH")
        baseline = _manifests(inputs)[0]
        inspect("baseline", baseline)
        for path, changed in edited.items():
            if changed != baseline[path]:
                staged[path] = json.dumps(changed, ensure_ascii=True).encode()
                (folder / path).write_bytes(staged[path])
        run("solve", [npm, "install", "--package-lock-only", *flags])
        candidate = inspect("solve", edited)
        if rules and evidence[-1]["overrideCheck"]["mismatchCount"]:
            dependency = next(iter(next(iter(rules.values()))))
            run("targeted-update", [npm, "update", dependency, "--package-lock-only", *flags])
            candidate = inspect("targeted-update", edited)
    return candidate, evidence[-1]


def evaluate_workspace(project, cache, candidate_path, before, inputs, changes, registry, report, captured,
                       request, *, rules=None):
    manifests, members = _manifests(inputs)
    url = registry.rstrip("/") + "/"
    original = _workspace_lock(inputs["package-lock.json"], manifests, members, url)
    for item in changes:
        owner = "" if item["owner"] == "." else item["owner"]
        manifest = manifests[_manifest_path(owner)]
        _require(sum(item["name"] in manifest.get(section, {}) for section in SECTIONS[:3]) == 1,
                 "TRIAL_WORKSPACE_TARGET_AMBIGUOUS")
        manifest[item["section"]][item["name"]] = item["toVersion"]
    root = manifests["package.json"]
    if rules:
        _require(not root.get("overrides"), "TRIAL_OVERRIDE_EXISTING_RULES_REQUIRE_REVIEW")
        _override_parents(original, rules)
        root["overrides"] = rules
    overrides = classify_overrides(root, {change["name"] for change in changes})
    _require(not overrides or overrides["status"] == "HELD", "TRIAL_WORKSPACE_OVERRIDES_UNSUPPORTED")
    if overrides and not rules:
        report["overrideReview"] = overrides
    if candidate_path is not None:
        _config(inputs, url, override_replay=False)
        data = _read_bytes(candidate_path.absolute(), _LIMIT)
        proposed = _workspace_lock(data, manifests, members, url)
        report["suppliedLockSha256"] = hashlib.sha256(data).hexdigest()
        delta, targets, affected = _selected(original, proposed, changes, {"", *members})
        passed = delta["status"] == "RESOLUTION_PASSED"
        return {"status": "REVIEW_ONLY" if passed else "HOLD",
                "nextAction": "REPRODUCE_OFFLINE" if passed else "REVIEW_LOCK_DELTA", "lockCheck": delta,
                "targets": targets, "affectedOwners": affected, "candidateDigest": canonical_digest(proposed)}
    proposed, observed = _stages(project, cache, inputs, manifests, members, url, original, before,
                                 request.get("environment", {}), rules, report)
    issue_count = observed["peerIssues"]
    peers = {"status": "RESOLUTION_FAILED" if issue_count else "RESOLUTION_PASSED",
             "code": "LOCK_PEER_MISMATCH" if issue_count else "LOCK_ASSIGNMENT_AND_PEERS_MATCH",
             "checkedCount": observed["peers"], "issueCount": issue_count}
    if issue_count and observed.get("unknownPeers") == issue_count:
        peers.update(status="UNKNOWN", code="LOCK_PEER_PROVIDER_VERSION_UNOBSERVED")
    outcome = {"candidateDigest": canonical_digest(proposed), "peerCheck": peers,
               "peerChanges": {"candidateIssueCount": issue_count, "retainedBindingCount": 0, "retainedBindings": []}}
    if rules:
        return {**outcome, "overrideCheck": observed["overrideCheck"], "status": "HOLD",
                "nextAction": "REVIEW_CANDIDATE_PEERS" if issue_count else "REVIEW_SCOPED_OVERRIDE_DELTA"}
    delta, targets, affected = _selected(original, proposed, changes, {"", *members})
    action = "VERIFY_NATIVE_TREE"
    if issue_count:
        action = "REVIEW_CANDIDATE_PEERS"
    elif observed["dependencyIssues"]:
        action = "REVIEW_REQUIRED_DEPENDENCIES"
    elif delta["status"] != "RESOLUTION_PASSED":
        action = "REVIEW_LOCK_DELTA"
    captured.update(inputs=inputs, manifest=root, proposed=proposed, registry=url, held={}, changes=changes,
                    workspace={"members": members, "manifests": manifests, "targetSlots": sorted({t["candidateSlot"] for t in targets})})
    return {**outcome, "lockCheck": delta, "targets": targets, "affectedOwners": affected,
            "status": "NEXT_NATIVE_CHECKS" if action == "VERIFY_NATIVE_TREE" else "HOLD", "nextAction": action}


def scoped_override_trial(project, request, evaluate):
    from deploom_mcp.dependency_audit import AuditError
    from deploom_mcp.workspace_plan_snapshot import _requested_registry, _workspace_registry

    _require(type(request.get("schemaVersion")) is int and request["schemaVersion"] == 1
             and request.keys() <= {"schemaVersion", "goalKind", "registry", "environment", "overrides"},
             "TRIAL_SCOPED_OVERRIDE_REQUEST_INVALID")
    environment = request.get("environment", {})
    _require(isinstance(environment, dict) and environment.keys() <= {"node", "npm"}
             and all(isinstance(v, str) for v in environment.values()), "TRIAL_SCOPED_OVERRIDE_REQUEST_INVALID")
    try:
        registry = _requested_registry(request, online_metadata=True)
        # _config checks the project separately, including the diagnostic-only legacy profile.
        _workspace_registry(os.environ.get("DEPLOOM_WORKSPACE_NPM_REGISTRY", registry), {}, registry)
    except AuditError:
        raise GoalContractError("TRIAL_WORKSPACE_REGISTRY_MISMATCH") from None
    _require(registry == "https://registry.npmjs.org", "TRIAL_WORKSPACE_REGISTRY_MISMATCH")
    rules = request.get("overrides")
    _require(isinstance(rules, dict) and 1 <= len(rules) <= 32, "TRIAL_SCOPED_OVERRIDE_REQUEST_INVALID")
    names = set()
    for parent, children in rules.items():
        _require(re.fullmatch(_PACKAGE, parent) and isinstance(children, dict) and len(children) == 1,
                 "TRIAL_SCOPED_OVERRIDE_REQUEST_INVALID")
        name, pin = next(iter(children.items()))
        _require(parent != name and re.fullmatch(_PACKAGE, name) and isinstance(pin, str)
                 and re.fullmatch(r"(?:0|[1-9][0-9]{0,8})(?:\.(?:0|[1-9][0-9]{0,8})){2}", pin),
                 "TRIAL_SCOPED_OVERRIDE_REQUEST_INVALID")
        names.add(name)
    _require(len(names) == 1, "TRIAL_SCOPED_OVERRIDE_REQUEST_INVALID")

    def bind(digest, inputs_declarations, packages, inputs):
        return evaluate(digest, inputs, inputs_declarations, [], registry, rules=rules)

    return observe_npm_workspace(project, plan_snapshot=bind)
