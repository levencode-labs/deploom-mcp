"""Compare a single pinned Yarn Classic parent in two independently audited locks."""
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
    parent, target = trial["parent"], trial["target"]
    manifest = manual.read_json(before / "package.json")
    candidate = manual.read_json(snapshot / "package.json")
    sections = [s for s in manual.AUDIT_ROOT_SECTIONS if parent in manifest.get(s, {})]
    _require(len(sections) == 1, "trial-parent-ambiguous")
    section = sections[0]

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
    spec = manifest[section][parent]
    current = old.get(f"{parent}@{spec}", {}).get("version")
    try:
        # Pinning an alias by its key would silently switch registry packages.
        original_version = Version(current)
        _require(NpmSpec(spec).match(original_version), "trial-invalid-parent")
    except (TypeError, ValueError) as exc:
        raise AuditError("trial-invalid-parent", "Expected an ordinary registry semver declaration") from exc
    try:
        version = Version(target)
    except ValueError as exc:
        raise AuditError("trial-invalid-target", "Expected a stable version") from exc
    _require(version > original_version and not (version.prerelease or version.build), "trial-invalid-target")
    manifest[section][parent] = target
    _require(candidate == manifest, "trial-manifest-drift")
    new = selectors(snapshot, candidate)
    _require(new.get(f"{parent}@{target}", {}).get("version") == target, "trial-stale-lock")
    _require(all(old[s] == new[s] for s in old.keys() & new.keys()), "trial-unrelated-lock-drift")
    return {"parent": parent, "section": section, "from": current, "to": target}


def compare_findings(parent, before, after, reachable, lower):
    """A path disappearing is not a project-wide fix. Counts alone cannot prove either."""
    def roots(finding):
        result = {}
        for row in finding["versions"]:
            _require(row["rootCount"] == len(row["paths"]), "trial-truncated-roots")
            via = {p["directPackage"] for p in row["paths"]
                   if not (finding["package"] == parent == p["directPackage"] and len(p["chain"]) == 1)}
            if via:
                result[row["version"]] = sorted(via)
        return result

    previous = {f["package"]: f for f in before["findings"]}
    now = {f["package"]: f for f in after["findings"]}
    def parent_pairs(findings):
        return {(name, version) for name, finding in findings.items()
                for version, via in roots(finding).items() if parent in via}

    added = sorted(parent_pairs(now) - parent_pairs(previous))
    changes = []
    for name, finding in previous.items():
        old = roots(finding)
        if not any(parent in names for names in old.values()):
            continue
        new = roots(now[name]) if name in now else {}
        if any(parent in names for names in new.values()):
            status = "STILL_VIA_PARENT"
        elif name in lower or any((name, v) in reachable and v not in new for v in old):
            status = "UNKNOWN"
        elif new:
            status = "OTHER_PARENTS_REMAIN"
        else:
            status = "NOT_FOUND_IN_CANDIDATE"
        changes.append({"package": name, "status": status, "before": old, "after": new})
    _require(changes, "trial-no-transitive-finding")
    introduced = sorted(name for name, row in now.items() if name not in previous
                        or (row["severity"] == "critical" and previous[name]["severity"] != "critical"))
    return {"findings": changes, "newOrEscalatedHighCritical": introduced,
            "newViaParent": [{"package": name, "version": version} for name, version in added]}


async def verify_parent_upgrade(project_path, candidate_project_path, parent, target_version, registry,
                                source, deadline_seconds=180):
    """Read both locks. Neither a contained trial nor a PASS authorizes application."""
    error = {"ok": False, "status": "UNKNOWN", "runtimeVerified": False, "projectModified": False,
             "nextAction": "REVIEW_TRIAL_EVIDENCE"}
    before = await audit_upgrade(project_path, registry, source, deadline_seconds=deadline_seconds)
    baseline = before.get("postUpgradeAssessment", {})
    if not before["ok"] or baseline.get("status") not in ("PASS", "FAIL") or "findings" not in baseline:
        return {**error, "error": before.get("error", {"code": "trial-baseline-incomplete"})}
    trial = {"parent": parent, "target": target_version, "project": project_path,
             "digest": before["sourceInputSha256"], "baseline": baseline}
    after = await audit_upgrade(candidate_project_path, registry, source, deadline_seconds=deadline_seconds,
                                _trial=trial)
    candidate = after.get("postUpgradeAssessment", {})
    if not after["ok"] or candidate.get("status") not in ("PASS", "FAIL") or "parentImpact" not in candidate:
        return {**error, "error": after.get("error", {"code": "trial-candidate-incomplete"})}
    from deploom_mcp.audit_worker import _digest
    try:
        for path, report in ((project_path, before), (candidate_project_path, after)):
            _require(_digest(standalone_inputs(Path(path))) == report["sourceInputSha256"], "trial-input-changed")
    except AuditError as exc:
        return {**error, "error": {"code": exc.code}}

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
    if len(json.dumps(payload, ensure_ascii=False).encode()) > 96 * 1024:
        return {**error, "error": {"code": "trial-output-limit"}, "artifacts": after["artifacts"]}
    return payload
