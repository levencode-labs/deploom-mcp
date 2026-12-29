"""Host-only npm lock trial. Never saves a patch, approves peers or installs packages."""
from __future__ import annotations

from datetime import datetime
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile

from semantic_version import NpmSpec, Version

from deploom_mcp.distribution import resolve_core_dir
from deploom_mcp.goal_contract import GoalContractError, canonical_digest
from deploom_mcp.workspace_inventory import _pairs, _read_bytes, observe_npm_workspace
from deploom_mcp.workspace_lock_drift import _check_specs, _LIMIT, _lock, _peer_validation_rows, _resolve
from deploom_mcp.workspace_peer_consent import _stable_branch


def _peer_changes(before, after, targets):
    """Distinguish a missing old slot from compatibility of its replacement."""
    from workspace_npm_lock_delta import _edges, _peer_range_evidence

    def identity(row):
        # Omitted link and explicit false denote the same registry artifact.
        return row["version"], row["resolved"], row["integrity"]

    def bindings(rows):
        for slot, row in sorted(rows.items()):
            if not row.get("peerDependencies", {}).keys() & targets.keys():
                continue
            for (section, name), (spec, provider) in _edges(rows, slot).items():
                if section != "peerDependencies" or name not in targets or not provider:
                    continue
                if provider[0] != "node_modules/" + name:
                    continue
                version = targets[name]
                match = _peer_range_evidence(spec, row.get("version"), [version])
                status = match["candidateCompatibility"][0]["status"]
                if status == "RANGE_UNKNOWN" and _stable_branch(spec, version):
                    status = "RANGE_COMPATIBLE_BUT_HELD"
                yield (slot, name), status

    # Reusing a URL and integrity with different dependency metadata cannot prove a removal.
    metadata = {}
    for rows in (before, after):
        for slot, row in rows.items():
            if not slot or row.get("link"):
                continue
            key = identity(row)
            fields = {k: row.get(k, {}) for k in ("dependencies", "optionalDependencies",
                                                  "peerDependencies", "peerDependenciesMeta")}
            if metadata.setdefault(key, fields) != fields:
                raise GoalContractError("TRIAL_ARTIFACT_METADATA_CHANGED")
    old, new = dict(bindings(before)), dict(bindings(after))
    updated = {"node_modules/" + name for name in targets}
    # A nested consumer can survive under an upgraded parent, even at another slot.
    retained = {}
    for slot, name in new:
        # The validated registry URL binds the actual package name, even if its alias changes.
        retained.setdefault((identity(after[slot]) if slot else (), name), []).append(slot)
    held = []
    removed = []
    for (slot, name), status in old.items():
        matches = retained.get((identity(before[slot]) if slot else (), name), [])
        if matches:
            provider = "node_modules/" + name
            held.append({"slot": slot, "peer": name, "newSlot": matches[0] if len(matches) == 1 else None,
                         "candidateCopies": len(matches), "consumerVersion": before[slot].get("version"),
                         "range": before[slot]["peerDependencies"][name] if status != "RANGE_UNKNOWN" else None,
                         "rangeStatus": status, "from": before[provider]["version"], "to": after[provider]["version"]})
        if status != "RANGE_INCOMPATIBLE" or slot in after:
            continue
        parent = slot.split("/node_modules/", 1)[0]
        if (parent in after and parent in updated
                and before[parent].get("version") != after[parent].get("version")):
            removed.append({"slot": slot, "peer": name, "underUpdatedRoot": parent})
    issues = [{"slot": slot, "peer": name, "rangeStatus": status,
               "previouslyIncompatible": old.get((slot, name)) == "RANGE_INCOMPATIBLE"}
              for (slot, name), status in new.items() if status != "RANGE_COMPATIBLE_BUT_HELD"]
    return {"previousIncompatible": list(old.values()).count("RANGE_INCOMPATIBLE"),
            "retainedBindingCount": len(held), "retainedBindings": held[:32],
            "absentUnderUpdatedRootCount": len(removed), "absentUnderUpdatedRoot": removed[:8],
            "candidateBindings": len(new), "candidateIssueCount": len(issues), "candidateIssues": issues[:8]}


def _review_patch_edges(before, after, targets, delta):
    """List unchanged installed consumers of direct patch targets for separate consent."""
    from workspace_npm_lock_delta import _edges, _peer_range_evidence

    rows = delta.get("heldConflicts", [delta])
    if delta.get("heldConflictCount", len(rows)) > 32:
        return []
    bindings = []
    for conflict in rows:
        if conflict.get("section") != "dependencies":
            continue
        slot, name = conflict["path"], conflict["dependency"]
        if (not slot or name not in targets or slot not in before or before[slot] != after.get(slot)
                or before[slot].get("optional") or before[slot].get("link")
                or name in before[slot].get("optionalDependencies", {})
                or before[slot].get("peerDependencies", {}).get(name, before[slot]["dependencies"][name])
                != before[slot]["dependencies"][name] or name in before[slot].get("peerDependenciesMeta", {})):
            return []
        versions = []
        for graph in (before, after):
            spec, resolved = _edges(graph, slot)["dependencies", name]
            if not resolved or resolved[0] != "node_modules/" + name:
                return []
            versions.append(resolved[1])
        old, new = map(Version, versions)
        proof = _peer_range_evidence(spec, before[slot].get("version"), versions)
        if (not old.major or old.prerelease or old.build or new.prerelease or new.build
                or (old.major, old.minor) != (new.major, new.minor) or new <= old
                or str(new) != targets[name] or any(row["status"] != "RANGE_COMPATIBLE_BUT_HELD"
                                                    for row in proof["candidateCompatibility"])):
            return []
        bindings.append({"slot": slot, "dependency": name, "section": "dependencies",
                         "consumerVersion": before[slot]["version"], "range": spec,
                         "from": str(old), "to": str(new)})
    return bindings


def _review_scope(before, after, review, delta, compare, patch_edges=()):
    """Prove that exactly the listed bindings explain any Core hold."""
    rows = review["retainedBindings"]
    if (not rows or len(rows) != review["retainedBindingCount"]
            or delta["code"] not in {"HELD_LOCK_PROVIDER_CHANGED", "LOCK_IMPACT_CLOSURE_MATCH"}):
        return None
    keys = {(r["slot"], r["peer"]) for r in rows}
    # The root is a real consumer when its unchanged peer is also an explicit dev target.
    # It never has a row in npm's hidden lock. Inventory pins the manifest on both sides.
    from workspace_npm_lock_delta import _peer_range_evidence

    for slot, name in keys:
        if slot:
            continue
        root = before["packages"][""]
        if name not in root.get("devDependencies", {}):
            return None
        versions = [doc["packages"]["node_modules/" + name]["version"] for doc in (before, after)]
        proof = _peer_range_evidence(root["peerDependencies"][name], root.get("version"), versions)
        if any(v["status"] != "RANGE_COMPATIBLE_BUT_HELD" for v in proof["candidateCompatibility"]):
            return None
    if any(r["slot"] != r["newSlot"] or r["candidateCopies"] != 1
           or r["rangeStatus"] != "RANGE_COMPATIBLE_BUT_HELD" for r in rows):
        return None
    conflicts = delta.get("heldConflicts", [delta] if delta["code"] == "HELD_LOCK_PROVIDER_CHANGED" else [])
    if patch_edges:
        # Core caps its displayed conflicts at eight. Recheck all remaining edges,
        # including those hidden by that cap, before the ordinary peer review.
        def without_patch_edges(lock):
            records = dict(lock["packages"])
            for item in patch_edges:
                slot, name = item["slot"], item["dependency"]
                record = dict(records[slot])
                for section in ("dependencies", "peerDependencies"):
                    if name in record.get(section, {}):
                        record[section] = {k: v for k, v in record[section].items() if k != name}
                records[slot] = record
            return {**lock, "packages": records}

        left, right = without_patch_edges(before), without_patch_edges(after)
        remaining = compare(left, right)
        count = remaining.get("heldConflictCount", int(remaining["code"] == "HELD_LOCK_PROVIDER_CHANGED"))
        if count + len(patch_edges) != delta.get("heldConflictCount", 1):
            return None
        return _review_scope(left, right, review, remaining, compare)
    if len(conflicts) != delta.get("heldConflictCount", len(conflicts)) or any(
        c.get("section") != "peerDependencies" or c["code"] != "HELD_LOCK_PROVIDER_CHANGED"
        or (c["path"], c["dependency"]) not in keys for c in conflicts
    ):
        return None

    def without_reviewed_peers(lock):
        records = dict(lock["packages"])
        for slot, name in sorted(keys):
            record = records[slot]
            peers = dict(record["peerDependencies"])
            del peers[name]
            records[slot] = {**record, "peerDependencies": peers}
        return {**lock, "packages": records}

    # Keep Core's original verdict. Only the diagnostic copies omit the reviewed edges.
    remaining = compare(without_reviewed_peers(before), without_reviewed_peers(after))
    if remaining["code"] != "LOCK_IMPACT_CLOSURE_MATCH":
        return None
    direct = {(c["path"], c["dependency"]) for c in conflicts if c["section"] == "peerDependencies"}
    return {"coreBindingCount": len(direct), "additionalBindingCount": len(keys - direct),
            "remainingDelta": remaining["code"]}


def _inherited_rules(rows, overrides):
    """Abstain when a rule might apply beyond its immediate parent."""
    from workspace_npm_lock_delta import _edges

    scopes = {name: set(value) - {"."} for name, value in overrides.items() if isinstance(value, dict)}
    if not scopes:
        return {}
    descendants = {}
    pending = []
    for slot, row in rows.items():
        name = slot.rsplit("node_modules/", 1)[-1]
        if slot and row.get("name", name) != name and (name in scopes or row["name"] in scopes):
            raise GoalContractError("TRIAL_OVERRIDE_UNPROVEN")
        if slot and scopes.get(name):
            pending.append((slot, scopes[name]))
    while pending:
        slot, names = pending.pop()
        for _, provider in _edges(rows, slot).values():
            if not provider:
                continue
            seen = descendants.setdefault(provider[0], set())
            if not names <= seen:
                seen.update(names)
                pending.append((provider[0], seen))
    return descendants


def _check_required(rows, overrides):
    """Check direct install edges, including dependencies of newly selected packages."""
    from project_runtime import normalize_npm_range
    from resolution_inventory import npm_lock_resolved_instance

    # Only plain global rules and one parent level have a local interpretation.
    for value in overrides.values():
        values = value.values() if isinstance(value, dict) else (value,)
        if any(not isinstance(spec, str) or spec.startswith("$") for spec in values):
            raise GoalContractError("TRIAL_OVERRIDE_UNPROVEN")
    descendants = _inherited_rules(rows, overrides)
    for slot, row in rows.items():
        parent = row.get("name", slot.rsplit("node_modules/", 1)[-1])
        rules = overrides.get(parent, {}) if slot else {}
        sections = ("dependencies", "optionalDependencies") if slot else (
            "dependencies", "devDependencies", "optionalDependencies")
        for section in sections:
            for name, spec in row.get(section, {}).items():
                optional = section == "optionalDependencies"
                if not optional and name in row.get("optionalDependencies", {}):
                    continue
                provider = npm_lock_resolved_instance(rows, name, slot)
                if not provider and optional:
                    continue
                if not provider:
                    raise GoalContractError("TRIAL_REQUIRED_PROVIDER_MISSING")
                if name in descendants.get(slot, ()):
                    raise GoalContractError("TRIAL_OVERRIDE_UNPROVEN")
                if spec.startswith("npm:") or (not slot and spec == "file:."):
                    continue  # Alias identity/range and the exact self-link were checked while reading the lock.
                rule = overrides.get(name)
                if isinstance(rule, dict):
                    rule = rule.get(".")
                if isinstance(rules, dict) and name in rules:
                    if rule is not None:
                        raise GoalContractError("TRIAL_OVERRIDE_UNPROVEN")
                    rule = rules[name]
                if (rows[provider[0]].get("name", name) != name or rows[provider[0]].get("link")
                        or not NpmSpec(normalize_npm_range(rule or spec)).match(Version(provider[1]))):
                    raise GoalContractError("TRIAL_REQUIRED_PROVIDER_MISMATCH")


def _compare(original, proposed, changes, overrides, *, review_patch=False):
    from resolution_inventory import npm_lock_resolved_instance
    from workspace_npm_lock_delta import check_workspace_lock_delta, INSTALL_SECTIONS
    from workspace_npm_preflight import check_workspace_lock

    before, after = original["packages"], proposed["packages"]
    expected = dict(before[""])
    normalized = dict(before[""])
    deltas, changed, targets = {}, set(), {}
    for item in changes:
        section, name, pin = item["section"], item["name"], item["toVersion"]
        deltas.setdefault(section, {})[name] = pin
        slot = "node_modules/" + name
        if after.get(slot, {}).get("name", name) != name or after.get(slot, {}).get("version") != pin:
            raise GoalContractError("TRIAL_TARGET_OR_ROOT_MISSING")
        # A range repin changes the owner declaration but cannot release its locked artifact or peers.
        if before[slot]["version"] != pin:
            changed.add((".", section, name))
            targets[name] = pin
        else:
            normalized[section] = {**normalized[section], name: pin}
        expected[section] = {**expected[section], name: pin}
    if canonical_digest(expected) != canonical_digest(after[""]):
        raise GoalContractError("TRIAL_ROOT_MISMATCH")
    assignment = {}
    for section in INSTALL_SECTIONS:
        for name in expected.get(section, {}):
            instance = npm_lock_resolved_instance(after, name, "")
            if not instance and section == "optionalDependencies" and not npm_lock_resolved_instance(before, name, ""):
                continue
            if not instance:
                raise GoalContractError("TRIAL_TARGET_OR_ROOT_MISSING")
            assignment[".", section, name] = instance[1]
    peers = check_workspace_lock(_peer_validation_rows(before, after), assignment)
    review = _peer_changes(before, after, targets)
    peer_failure = review["candidateIssueCount"] or peers["status"] != "RESOLUTION_PASSED"
    try:
        _check_required(after, overrides)
    except GoalContractError as exc:
        return {"status": "UNPROVEN", "reason": exc.code, "peerCheck": peers, "peerChanges": review,
                "nextAction": "REVIEW_CANDIDATE_PEERS" if peer_failure else "REVIEW_REQUIRED_DEPENDENCIES"}
    comparison = {**original, "packages": {**before, "": normalized}}
    def compare(left, right):
        return check_workspace_lock_delta(left, right, {"": deltas}, assignment, changed, None)

    delta = compare(comparison, proposed)
    # A missing consumer is only an observation. Neither it nor a matching peer range waives a hold.
    if peer_failure:
        action = "REVIEW_CANDIDATE_PEERS"
    elif delta["status"] != "RESOLUTION_PASSED":
        action = ("REVIEW_HELD_BINDINGS" if delta["code"] == "HELD_LOCK_PROVIDER_CHANGED"
                  else "REVIEW_LOCK_DELTA")
    else:
        action = "REVIEW_HELD_BINDINGS" if review["retainedBindingCount"] else "VERIFY_NATIVE_TREE"
    if action == "REVIEW_HELD_BINDINGS":
        patches = (_review_patch_edges(before, after, targets, delta)
                   if review_patch and delta["code"] == "HELD_LOCK_PROVIDER_CHANGED"
                   and all(k not in targets and isinstance(v, str) and not v.startswith("$")
                           for k, v in overrides.items()) else [])
        if any(edge["slot"].rsplit("node_modules/", 1)[-1] in overrides for edge in patches):
            patches = []
        scope = _review_scope(comparison, proposed, review, delta, compare, patches)
        if scope and patches:
            scope["ordinaryPatchBindings"] = patches
        if scope:
            review["scopeReview"] = scope
    return {"status": "NEXT_NATIVE_CHECKS" if action == "VERIFY_NATIVE_TREE" else "HOLD",
            "nextAction": action,
            "peerChanges": review, "peerCheck": peers, "lockCheck": delta,
            "changedSlots": sum(before.get(p) != after.get(p) for p in (before.keys() | after.keys()) - {""})}


def _offline(project, cache, manifest, raw, registry, held, before, captured=None):
    from workspace_npm_preflight import _workspace_npm_command, npm_package_version

    temp = Path(tempfile.gettempdir()).resolve()
    if (not cache.is_absolute() or cache.drive.startswith("\\") or not cache.is_dir()
            or cache.resolve(strict=True) != cache or cache.is_relative_to(project)
            or project.is_relative_to(cache) or temp.is_relative_to(project) or temp.is_relative_to(cache)):
        raise GoalContractError("TRIAL_SEPARATE_LOCAL_CACHE_REQUIRED")
    command = _workspace_npm_command()
    if any(Path(tool).resolve().is_relative_to(project) for tool in command):
        raise GoalContractError("TRIAL_PROJECT_TOOLCHAIN_REJECTED")
    npm = npm_package_version(command[1])
    # Restrict trials to the npm line verified to enforce source controls in Arborist.
    if (not npm or not Version("11.16.0") <= Version(npm) < Version("12.0.0")
            or manifest.get("packageManager", "npm") not in ("npm", "npm@" + npm)):
        raise GoalContractError("TRIAL_NPM_VERSION_UNPROVEN")
    if "devEngines" in manifest:
        raise GoalContractError("TRIAL_DEV_ENGINES_UNSUPPORTED")
    _check_specs(manifest, held)
    with tempfile.TemporaryDirectory(prefix="deploom-trial-") as folder:
        result = _resolve(Path(folder) / "candidate", json.dumps(manifest).encode(), raw, cache,
                          command, registry=registry, held=held, before=before, captured=captured)
    return result, npm


def trial_lock(project, request_path, *, cache=None, candidate=None, before=None, verification=None):
    """Validate the same snapshot and exact upgrade scope as the ordinary native route."""
    from deploom_mcp.workspace_edits import _plan_native_intent, _validate_edits_request

    report = {"schemaVersion": 1, "authority": "LOCK_TRIAL_ONLY", "executionReady": False,
              "applyAuthorized": False, "installation": "NOT_RUN", "security": "NOT_EVALUATED",
              "source": "SUPPLIED_LOCK" if candidate is not None else "OFFLINE_NPM"}
    core = str(resolve_core_dir())
    sys.path.insert(0, core)
    try:
        if (cache is None) == (candidate is None):
            raise GoalContractError("TRIAL_ONE_SOURCE_REQUIRED")
        if before is not None:
            try:
                if candidate is not None or len(before) != 20:
                    raise ValueError
                datetime.strptime(before, "%Y-%m-%dT%H:%M:%SZ")
            except (TypeError, ValueError):
                raise GoalContractError("TRIAL_INVALID_CUTOFF") from None
            report.update(source="OFFLINE_NPM_AS_OF", before=before)
        request_raw = _read_bytes(request_path.absolute(), 1024 * 1024)
        request = json.loads(request_raw.decode("utf-8-sig"), object_pairs_hook=_pairs)
        overrides = isinstance(request, dict) and request.get("goalKind") == "SCOPED_NPM_OVERRIDES"
        if overrides:
            if candidate is not None or before is not None:
                raise GoalContractError("TRIAL_SCOPED_OVERRIDE_REQUIRES_LIVE_RESOLUTION")
        else:
            if not isinstance(request, dict) or request.get("editsStrategy") != "NATIVE_INTENT":
                raise GoalContractError("TRIAL_NATIVE_INTENT_REQUIRED")
            _validate_edits_request(request)
        report["requestDigest"] = canonical_digest(request)

        captured = {}
        snapshot = getattr(verification, "artifact_snapshot", None)
        pin = getattr(verification, "artifact_sha256", None)
        references = getattr(verification, "review_overrides", False)
        extended = snapshot is not None or pin is not None or references or getattr(verification, "review_related_lock", False)
        if extended and (overrides or candidate is not None or before is not None):
            raise GoalContractError("TRIAL_STANDALONE_REQUIRED")

        def prepare(inputs, packages, manifest, targets, registry):
            if snapshot is not None or pin is not None:
                from deploom_mcp.trial_artifacts import recover

                effective, report["artifactEvidence"] = recover(
                    project.resolve(), cache, snapshot, pin, inputs["package-lock.json"], registry.rstrip("/") + "/")
                captured["effective"] = effective
                packages = effective["packages"]
            if references:
                from deploom_mcp.trial_related import peer_reference

                manifest, report["overrideReview"] = peer_reference(manifest, packages, targets)
            return packages, manifest

        def evaluate(digest, inputs, declarations, changes, registry, *, rules=None):
            raw = inputs["package-lock.json"]
            report.update(inventoryDigest=digest, baselineLockSha256=hashlib.sha256(raw).hexdigest())
            if rules or any(path != "package.json" and path.endswith("/package.json") for path in inputs):
                from deploom_mcp.workspace_joint_trial import evaluate_workspace

                return evaluate_workspace(project.resolve(), cache, candidate, before, inputs, changes, registry,
                                          report, captured, request, rules=rules)
            held = {d["name"]: d["declaredSpec"] for d in declarations if "heldKind" in d}
            url = registry.rstrip("/") + "/"
            if "effective" in captured:
                raw = json.dumps(captured["effective"]).encode()
            original = _lock(raw, registry=url, held=held)
            manifest = json.loads(inputs["package.json"].decode("utf-8-sig"))
            if candidate is not None:
                data = _read_bytes(candidate.absolute(), _LIMIT)
                proposed = _lock(data, registry=url, held=held)
                report["suppliedLockSha256"] = hashlib.sha256(data).hexdigest()
            else:
                for item in changes:
                    manifest[item["section"]][item["name"]] = item["toVersion"]
                proposed, report["npm"] = _offline(project.resolve(), cache, manifest, raw, url, held, before, captured)
                if verification is not None and before is None:
                    captured.update(inputs=inputs, manifest=manifest, proposed=proposed, registry=url,
                                    held=held, changes=changes)
            if extended:
                integrity = {}
                for lock in (original, proposed):
                    for row in lock["packages"].values():
                        url = row.get("resolved")
                        if url and integrity.setdefault(url, row.get("integrity")) != row.get("integrity"):
                            raise GoalContractError("TRIAL_ARTIFACT_INTEGRITY_CHANGED")
            rules = manifest.get("overrides", {})
            if references:
                from deploom_mcp.trial_related import check_reference

                rules = check_reference(original["packages"], proposed["packages"], rules, report["overrideReview"])
            return {"candidateDigest": canonical_digest(proposed),
                    **_compare(original, proposed, changes, rules,
                               review_patch=getattr(verification, "review_patch_bindings", False))}

        if overrides:
            from deploom_mcp.workspace_joint_trial import scoped_override_trial

            outcome = scoped_override_trial(project, request, evaluate)
        else:
            outcome = _plan_native_intent(project, request, trial=evaluate, **({"prepare_trial": prepare} if extended else {}))
        if "error" not in outcome or captured.keys() & {"conflictChain", "cacheMiss"}:
            if (observe_npm_workspace(project, allow_root_only=True, native_intent=True)["inventoryDigest"]
                    != report["inventoryDigest"] or _read_bytes(request_path.absolute(), 1024 * 1024) != request_raw):
                raise GoalContractError("TRIAL_INPUT_CHANGED")
        if "error" in outcome:
            if "conflictChain" in captured and outcome["error"]["code"] == "TRIAL_NPM_ERESOLVE":
                chain = captured["conflictChain"]
                report.update(conflictChain=chain, nextAction="CHECK_PROVIDER_VERSION"
                              if chain["found"]["version"] is None else "REVIEW_CONFLICT_CHAIN")
            if "cacheMiss" in captured and outcome["error"]["code"] == "TRIAL_NPM_ENOTCACHED":
                report.update(cacheMiss=captured["cacheMiss"], nextAction="CHECK_OFFLINE_METADATA")
            for field in ("overrideReview", "package"):
                if field in outcome["error"]:
                    report[field] = outcome["error"][field]
            raise GoalContractError(outcome["error"]["code"])
        if candidate is not None:
            if hashlib.sha256(_read_bytes(candidate.absolute(), _LIMIT)).hexdigest() != report["suppliedLockSha256"]:
                raise GoalContractError("TRIAL_INPUT_CHANGED")
        if (candidate is not None or before is not None) and outcome["status"] == "NEXT_NATIVE_CHECKS":
            outcome.update(status="REVIEW_ONLY", nextAction="REPRODUCE_OFFLINE")
        if verification is not None and not overrides:
            if not captured or report["source"] != "OFFLINE_NPM":
                raise GoalContractError("TRIAL_LIVE_RESOLUTION_REQUIRED")
            from deploom_mcp.trial_verification import verify_trial

            return verify_trial(project, cache, {**report, **outcome}, verification, **captured)
        return {**report, **outcome}
    except GoalContractError as exc:
        return {**report, "status": "UNPROVEN", "reason": exc.code}
    except (OSError, ValueError, RuntimeError, TypeError, KeyError, AttributeError, ImportError,
            subprocess.SubprocessError, OverflowError):
        return {**report, "status": "UNPROVEN", "reason": "TRIAL_INPUT_OR_RUNTIME_UNAVAILABLE"}
    finally:
        sys.path.remove(core)
