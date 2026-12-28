"""Narrow host reviews for standalone offline trials. Never alter npm inputs."""
from __future__ import annotations

from semantic_version import NpmSpec, Version

from deploom_mcp.goal_contract import GoalContractError, canonical_digest
from deploom_mcp.workspace_overrides import _ordinary_root_reference, _package_name
from deploom_mcp.workspace_inventory import SECTIONS


def _require(condition):
    if not condition:
        raise GoalContractError("TRIAL_RELATED_LOCK_UNPROVEN")


def peer_reference(manifest, rows, targets):
    """Separate exactly one root peer reference. Classify every remaining rule normally."""
    rules = manifest.get("overrides")
    if not isinstance(rules, dict):
        raise GoalContractError("TRIAL_OVERRIDE_UNPROVEN")
    sections = [manifest.get(key, {}) for key in SECTIONS]
    matches = [(parent, name) for parent, value in rules.items() if isinstance(value, dict) and len(value) == 1
               for name, spec in value.items() if name in targets and spec == "$" + name]
    if len(matches) != 1:
        raise GoalContractError("TRIAL_OVERRIDE_UNPROVEN")
    parent, name = matches[0]
    if (parent in targets or not _package_name(parent) or not _ordinary_root_reference(name, sections)
            or not _ordinary_root_reference(parent, sections) or len(rules) > 128):
        raise GoalContractError("TRIAL_OVERRIDE_UNPROVEN")
    slot = "node_modules/" + parent
    previous = next(group[name] for group in sections if name in group)
    if previous != rows.get("node_modules/" + name, {}).get("version"):
        raise GoalContractError("TRIAL_OVERRIDE_UNPROVEN")
    return ({**manifest, "overrides": {k: v for k, v in rules.items() if k != parent}},
            {"parent": parent, "slot": slot, "peer": name, "from": previous, "reference": "$" + name})


def check_reference(before, after, rules, review):
    from workspace_npm_lock_delta import _edges

    slot, name = review["slot"], review["peer"]
    row = before.get(slot)
    dest = "node_modules/" + name
    if not row or after.get(slot) != row or not row.get("peerDependencies", {}).get(name):
        raise GoalContractError("TRIAL_OVERRIDE_UNPROVEN")
    for rows in (before, after):
        for path, entry in rows.items():
            package = path.rsplit("node_modules/", 1)[-1]
            if path and ({package, entry.get("name")} & {name, review["parent"]}):
                if path not in (slot, dest) or entry.get("name", package) != package or entry.get("link"):
                    raise GoalContractError("TRIAL_OVERRIDE_UNPROVEN")
        edges = _edges(rows, slot)
        if ([key for key in edges if key[1] == name] != [("peerDependencies", name)]
                or (edges["peerDependencies", name][1] or (None,))[0] != dest):
            raise GoalContractError("TRIAL_OVERRIDE_UNPROVEN")
    spec = row["peerDependencies"][name]
    version = after[dest]["version"]
    if version == review["from"] or not NpmSpec(spec).match(Version(version)):
        raise GoalContractError("TRIAL_OVERRIDE_UNPROVEN")
    review.update(to=version, peerRange=spec, parentVersion=row["version"], status="REVIEW_REQUIRED")
    return {**rules, review["parent"]: {name: version}}


def _reachable(rows, roots):
    from workspace_npm_lock_delta import _edges

    seen = set(roots)
    pending = list(roots)
    while pending:
        for (section, _), (_, provider) in _edges(rows, pending.pop()).items():
            if section in ("dependencies", "optionalDependencies") and provider and provider[0] not in seen:
                seen.add(provider[0])
                pending.append(provider[0])
    return seen


def review_related(original, proposed, changes, trial):
    """Prove the full boundary again, independent of the truncated Core diagnostics."""
    from workspace_npm_lock_delta import _edges, _peer_range_evidence

    peers = trial["peerChanges"]
    _require(trial["status"] == "HOLD" and trial["source"] == "OFFLINE_NPM"
             and trial["lockCheck"]["code"] in ("LOCK_UNRELATED_NODE_DELTA", "HELD_LOCK_PROVIDER_CHANGED")
             and trial["peerCheck"]["status"] == "RESOLUTION_PASSED" and not peers["candidateIssueCount"]
             and peers["retainedBindingCount"] == len(peers["retainedBindings"])
             and all(r["slot"] == r["newSlot"] and r["candidateCopies"] == 1
                     and r["rangeStatus"] == "RANGE_COMPATIBLE_BUT_HELD" for r in peers["retainedBindings"]))
    _require(canonical_digest({k: v for k, v in original.items() if k != "packages"})
             == canonical_digest({k: v for k, v in proposed.items() if k != "packages"}))
    a, b = original["packages"], proposed["packages"]
    targets = {"node_modules/" + c["name"] for c in changes
               if a["node_modules/" + c["name"]]["version"] != c["toVersion"]}
    delta = {p for p in (a.keys() | b.keys()) - {""} if canonical_digest(a.get(p)) != canonical_digest(b.get(p))}
    _require(0 < len(delta) <= 256 and len(delta) == trial["changedSlots"])
    root_edges = _edges(b, "")
    for (section, name), (_, provider) in _edges(a, "").items():
        if "node_modules/" + name not in targets:
            _require(provider == root_edges[section, name][1] and (not provider or provider[0] not in delta))
    left, right = _reachable(a, targets), _reachable(b, targets)
    merged = {}
    rows = []
    related = left | right
    for path in sorted(delta):
        old, new = a.get(path, {}), b.get(path, {})
        name = path.rsplit("node_modules/", 1)[-1]
        _require(all(not v.get("link") and v.get("name", name) == name for v in (old, new)))
        if old.get("version") == new.get("version"):
            _require(all(type(v.get("peer", False)) is bool for v in (old, new)))
            _require(canonical_digest({k: v for k, v in old.items() if k != "peer"})
                     == canonical_digest({k: v for k, v in new.items() if k != "peer"}))
        if path not in related:
            root = "node_modules/" + name
            _require(path not in b and "/node_modules/" in path and root in right & delta
                     and canonical_digest(old) == canonical_digest(b[root]))
            merged[path] = root
        else:
            _require(not new or path in right or old.get("version") == new.get("version"))
        rows.append({"slot": path, "from": old.get("version"), "to": new.get("version"),
                     "before": canonical_digest(old), "after": canonical_digest(new)})
        if old.get("version") == new.get("version"):
            rows[-1]["peerFlag"] = {"from": old.get("peer"), "to": new.get("peer")}
    bindings = []
    used = set()
    for path in sorted(a.keys() - {""}):
        dest = merged.get(path, path)
        if dest not in b or a[path].get("version") != b[dest].get("version"):
            continue
        after = _edges(b, dest)
        for key, (spec, prev) in _edges(a, path).items():
            declared, cur = after[key]
            _require(spec == declared)
            if prev == cur:
                continue
            _require(prev and cur and cur[0] in right and cur[0] in delta)
            if prev[0] in merged:
                _require(merged[prev[0]] == cur[0] and prev[1] == cur[1])
                used.add(prev[0])
                if path in merged:
                    continue
            else:
                _require(prev[0] == cur[0])
                old, new = Version(prev[1]), Version(cur[1])
                _require(not (old.prerelease or old.build or new.prerelease or new.build) and old < new
                         and (old.major == new.major or (key[0] == "peerDependencies" and cur[0] in targets)))
            evidence = _peer_range_evidence(spec, a[path]["version"], [prev[1], cur[1]])["candidateCompatibility"]
            _require(evidence[-1]["status"] == "RANGE_COMPATIBLE_BUT_HELD"
                     and (evidence[0]["status"] == "RANGE_COMPATIBLE_BUT_HELD"
                          or (key[0] == "peerDependencies" and cur[0] in targets)))
            bindings.append({"slot": dest, "previousSlot": path, "section": key[0], "dependency": key[1], "range": spec,
                             "fromSlot": prev[0], "toSlot": cur[0], "from": prev[1], "to": cur[1]})
            _require(len(bindings) <= 128)
    _require(used == merged.keys() and bindings)
    return {"status": "REVIEW_REQUIRED", "changes": rows, "deduplicated": merged, "bindings": bindings}
