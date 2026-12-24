"""Compare pinned Yarn Classic parent upgrades in two independently audited locks."""
from __future__ import annotations

import json
import re
from pathlib import Path

from semantic_version import NpmSpec, Version
from deploom_mcp.audit_evidence import AuditError
from deploom_mcp.post_upgrade import audit_upgrade, standalone_inputs


def _require(condition, code):
    if not condition:
        raise AuditError(code, "Cannot isolate and verify the requested parent upgrade")


def _locked_version(selectors, name, spec):
    current = selectors.get(f"{name}@{spec}", {}).get("version")
    try:
        # Pinning an alias by its key would silently switch registry packages.
        version = Version(current)
        matches = NpmSpec(spec).match(version)
    except (TypeError, ValueError) as exc:
        raise AuditError("trial-invalid-parent", "Expected an ordinary registry semver declaration") from exc
    _require(matches, "trial-invalid-parent")
    return version


def _stable_version(target):
    _require(isinstance(target, str) and len(target) <= 64, "trial-invalid-target")
    try:
        version = Version(target)
    except ValueError as exc:
        raise AuditError("trial-invalid-target", "Expected a stable version") from exc
    _require(not (version.prerelease or version.build), "trial-invalid-target")
    return version


def prepare_trial(manual, request, inputs, snapshot):
    """Bind the baseline again and reject unrelated edits before candidate egress."""
    from deploom_mcp.audit_worker import _digest
    from lockfile_consistency import validate_yarn_lock
    from registry_transport_policy import safe_registry_artifact_url

    trial = request["parentTrial"]
    original = standalone_inputs(Path(trial["project"]))
    _require(_digest(original) == trial["digest"], "trial-baseline-changed")
    before = Path(request["privateDir"]) / "baseline"
    before.mkdir()
    for name in ("package.json", "yarn.lock"):
        (before / name).write_bytes(original[name])
    for name in (inputs.keys() | original.keys()) - {"package.json", "yarn.lock"}:
        _require(inputs.get(name) == original.get(name), "trial-config-changed")
    parent = trial["parent"]
    group = not isinstance(parent, str)
    updates = trial["updates"] if group else {parent: trial["target"]}
    removals = trial["removals"] if group else []
    additions = trial["devAdditions"] if group else {}
    manifest = manual.read_json(before / "package.json")
    candidate = manual.read_json(snapshot / "package.json")

    artifacts = {}

    def selectors(folder, data):
        lock = folder / "yarn.lock"
        _require(not validate_yarn_lock(folder, data, lock), "trial-invalid-lock")
        rows = {}
        for entry in manual.parse_yarn_lock_entries(lock, include_artifact=True):
            # Yarn Classic appends the tarball SHA-1 after the URL.
            url = re.sub(r"#[a-fA-F0-9]{40}$", "", entry.get("resolved", ""))
            _require(safe_registry_artifact_url(request["registry"], url), "trial-foreign-artifact")
            for key in entry.pop("selectors"):
                _require(key not in rows, "trial-duplicate-selector")
                name, spec = manual._yarn_selector_name_and_spec(key)
                identity = (manual._npm_alias_target(name, spec), entry["version"])
                _require(artifacts.setdefault(identity, entry) == entry, "trial-artifact-drift")
                rows[key] = entry
        return rows

    old = selectors(before, manifest)
    sections = manual.SECTIONS if group else manual.AUDIT_ROOT_SECTIONS
    declarations = [(section, name, spec) for section in sections for
                    name, spec in manifest.get(section, {}).items()]
    edits = []
    for name in sorted(updates.keys() | set(removals) | additions.keys()):
        existing = [(section, spec) for section, declared, spec in declarations if declared == name]
        if name in additions:
            _require(not existing, "trial-addition-already-declared")
            target = additions[name]
            manifest.setdefault("devDependencies", {})[name] = target
            edits.append({"parent": name, "section": "devDependencies", "from": None, "to": target})
            continue
        _require(len(existing) == 1, "trial-parent-ambiguous")
        section, spec = existing[0]
        _require(section in manual.AUDIT_ROOT_SECTIONS, "trial-parent-ambiguous")
        current = _locked_version(old, name, spec)
        target = updates.get(name)
        if target is None:
            _require(section == "devDependencies", "trial-removal-not-dev")
            del manifest[section][name]
        else:
            _require(_stable_version(target) > current, "trial-invalid-target")
            manifest[section][name] = target
        edits.append({"parent": name, "section": section, "from": str(current), "to": target})
    _require(candidate == manifest, "trial-manifest-drift")
    new = selectors(snapshot, candidate)
    _require(all(new.get(f"{name}@{target}", {}).get("version") == target
                 for name, target in (updates | additions).items()), "trial-stale-lock")
    _require(all(old[s] == new[s] for s in old.keys() & new.keys()), "trial-unrelated-lock-drift")
    if group:
        held = {f"{name}@{spec}" for section, name, spec in declarations
                if section in manual.AUDIT_ROOT_SECTIONS and name not in parent}
        _require(held <= old.keys() & new.keys(), "trial-held-lock-selector-lost")
        return {"edits": edits}
    return edits[0]


def compare_findings(parent, before, after, reachable, lower):
    """A path disappearing is not a project-wide fix. Counts alone cannot prove either."""
    group = not isinstance(parent, str)
    parents = set(parent) if group else {parent}

    def roots(finding, *, include_direct=False):
        result = {}
        for row in finding["versions"]:
            _require(row["rootCount"] == len(row["paths"]), "trial-truncated-roots")
            via = {p["directPackage"] for p in row["paths"]
                   if include_direct or not (finding["package"] == p["directPackage"] and p["directPackage"] in parents
                           and len(p["chain"]) == 1)}
            if via:
                result[row["version"]] = sorted(via)
        return result

    previous = {f["package"]: f for f in before["findings"]}
    now = {f["package"]: f for f in after["findings"]}

    def parent_pairs(findings):
        return {(name, version, root) for name, finding in findings.items()
                for version, via in roots(finding, include_direct=group).items()
                for root in via if root in parents}

    added = sorted(parent_pairs(now) - parent_pairs(previous))
    changes = []
    for name, finding in previous.items():
        old = roots(finding)
        if not any(parents.intersection(names) for names in old.values()):
            continue
        new = roots(now[name]) if name in now else {}
        if any(parents.intersection(names) for names in new.values()):
            status = "STILL_VIA_PARENT"
        elif name in lower or any((name, v) in reachable and v not in new for v in old):
            status = "UNKNOWN"
        elif name in now:
            status = "OTHER_PARENTS_REMAIN"
        else:
            status = "NOT_FOUND_IN_CANDIDATE"
        changes.append({"package": name, "status": status, "before": old, "after": new})
    _require(changes, "trial-no-transitive-finding")
    introduced = sorted(name for name, row in now.items() if name not in previous
                        or (row["severity"] == "critical" and previous[name]["severity"] != "critical"))
    return {"findings": changes, "newOrEscalatedHighCritical": introduced,
            "newViaParent": [{"package": name, "version": version, **({"parent": root} if group else {})}
                             for name, version, root in added]}


def _incomplete_trial(code):
    return {"ok": False, "status": "UNKNOWN", "runtimeVerified": False, "projectModified": False,
            "nextAction": "REVIEW_TRIAL_EVIDENCE", "error": {"code": code}}


def _affected_parents(baseline, finding):
    target = next((item for item in baseline["findings"] if item["package"] == finding), None)
    _require(target is not None, "trial-finding-not-in-baseline")
    roots = set()
    for row in target["versions"]:
        _require(row["rootCount"] == len(row["paths"]), "trial-truncated-roots")
        _require(all(len(path["chain"]) > 1 for path in row["paths"]), "trial-direct-finding")
        roots.update(path["directPackage"] for path in row["paths"])
    _require(2 <= len(roots) <= 16, "trial-finding-not-shared")
    return roots


async def verify_parent_upgrade(project_path, candidate_project_path, parent, target_version, registry,
                                source, deadline_seconds=180):
    return await _verify_trial(project_path, candidate_project_path, {"parent": parent, "target": target_version},
                               registry, source, deadline_seconds)


async def verify_parent_group(project_path, candidate_project_path, finding, updates, removals, dev_additions,
                              registry, source, deadline_seconds=180, expected_source_input_sha256=None):
    """Verify one authorized set of parent edits in two independently audited locks."""
    _package = re.compile(r"(?:@[a-zA-Z0-9][a-zA-Z0-9_.~-]*/)?[a-zA-Z0-9][a-zA-Z0-9_.~-]*")
    names = [*updates, *removals, *dev_additions]
    if (not 2 <= len(names) <= 16 or len(set(names)) != len(names)
            or not all(0 < len(name) <= 214 and _package.fullmatch(name) for name in [finding, *names])):
        return _incomplete_trial("trial-invalid-group")
    try:
        for target in (*updates.values(), *dev_additions.values()):
            _stable_version(target)
    except AuditError as exc:
        return _incomplete_trial(exc.code)
    trial = {"parent": sorted(names), "finding": finding, "updates": updates, "removals": removals,
             "devAdditions": dev_additions, "expectedDigest": expected_source_input_sha256}
    return await _verify_trial(project_path, candidate_project_path, trial, registry, source, deadline_seconds)


async def _verify_trial(project_path, candidate_project_path, trial, registry, source, deadline_seconds):
    """Read both locks. Neither a contained trial nor a PASS authorizes application."""
    before = await audit_upgrade(project_path, registry, source, deadline_seconds=deadline_seconds)
    baseline = before.get("postUpgradeAssessment", {})
    if not before["ok"] or baseline.get("status") not in ("PASS", "FAIL") or "findings" not in baseline:
        failure = _incomplete_trial("trial-baseline-incomplete")
        return {**failure, "error": before.get("error", failure["error"])}
    if "finding" in trial:
        if trial["expectedDigest"] is not None and before["sourceInputSha256"] != trial["expectedDigest"]:
            return _incomplete_trial("trial-plan-stale")
        try:
            required = _affected_parents(baseline, trial["finding"])
        except AuditError as exc:
            return _incomplete_trial(exc.code)
        missing = required - trial["updates"].keys() - set(trial["removals"])
        if missing:
            return {**_incomplete_trial("trial-uncovered-parents"), "missingParents": sorted(missing)}
    trial = {**trial, "project": project_path, "digest": before["sourceInputSha256"], "baseline": baseline}
    after = await audit_upgrade(candidate_project_path, registry, source, deadline_seconds=deadline_seconds,
                                _trial=trial)
    candidate = after.get("postUpgradeAssessment", {})
    if not after["ok"] or candidate.get("status") not in ("PASS", "FAIL") or "parentImpact" not in candidate:
        failure = _incomplete_trial("trial-candidate-incomplete")
        return {**failure, "error": after.get("error", failure["error"])}
    if "finding" in trial and "findings" not in candidate:
        return {**_incomplete_trial("trial-output-limit"), "artifacts": after["artifacts"]}
    from deploom_mcp.audit_worker import _digest
    try:
        for path, report in ((project_path, before), (candidate_project_path, after)):
            _require(_digest(standalone_inputs(Path(path))) == report["sourceInputSha256"], "trial-input-changed")
    except AuditError as exc:
        return _incomplete_trial(exc.code)

    def summary(report):
        assessment = report["postUpgradeAssessment"]
        return {"sourceInputSha256": report["sourceInputSha256"], "artifacts": report["artifacts"],
                **{k: assessment[k] for k in ("generatedAt", "status", "packageTotals", "freshness")}}

    impact = candidate["parentImpact"]
    statuses = {row["status"] for row in impact["findings"]}
    status = ("UNKNOWN" if "UNKNOWN" in statuses else
              "FINDINGS_REMAIN" if impact["newViaParent"] or statuses != {"NOT_FOUND_IN_CANDIDATE"}
              else "TARGET_FINDINGS_CLEARED")
    payload = {"ok": True, "source": source, "status": status, **impact,
               "baseline": summary(before), "candidate": summary(after),
               "evidenceScope": "AUDITED_YARN_CLASSIC_LOCKS", "resolverVerified": False,
               "runtimeVerified": False, "projectModified": False,
               "nextAction": "REVIEW_CANDIDATE" if status == "TARGET_FINDINGS_CLEARED"
               and not impact["newOrEscalatedHighCritical"] else "REVIEW_TRIAL_EVIDENCE"}
    if "finding" in trial:
        target = next((row for row in impact["findings"] if row["package"] == trial["finding"]), None)
        if target is None:
            return _incomplete_trial("trial-target-impact-missing")
        payload.update(targetFinding=trial["finding"], targetStatus=target["status"], requiredParents=sorted(required))
        payload["remainingFindings"] = {
            row["package"]: sorted({p["directPackage"] for v in row["versions"] for p in v["paths"]})
            for row in candidate["findings"]}
        if (target["status"] == "NOT_FOUND_IN_CANDIDATE" and status != "UNKNOWN"
                and not impact["newViaParent"] and not impact["newOrEscalatedHighCritical"]):
            payload["nextAction"] = ("PLAN_REMAINING_GAPS" if candidate["status"] == "FAIL"
                                     else "VERIFY_INSTALL_AND_PROJECT_CHECKS")
    if len(json.dumps(payload, ensure_ascii=False).encode()) > 96 * 1024:
        return {**_incomplete_trial("trial-output-limit"), "artifacts": after["artifacts"]}
    return payload
