"""YELLOW audit of one Yarn Classic project and a bounded follow-up for the agent."""
from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path

from deploom_mcp.audit_evidence import AuditError
from deploom_mcp.decisions import _workspace_safe, normalize_decision_contract, workspace_coverage
from deploom_mcp.dependency_audit import LOCKS, audit_dependencies, checked_registry
from deploom_mcp.goal_contract import GoalContractError
from deploom_mcp.workspace_input_io import bound_directory, open_bound_file


def _local_inputs(path, required, optional=(), *, check_only=False, max_file=None):
    from deploom_mcp.audit_worker import MAX_FILE

    if not path.is_absolute() or ".." in path.parts or str(path).startswith(("//", "\\\\")):
        raise AuditError("audit-local-path-required", "Use an absolute local path")
    if os.name == "nt":
        import ctypes
        if ctypes.windll.kernel32.GetDriveTypeW(path.anchor) != 3:
            raise AuditError("audit-local-path-required", "Use a fixed local drive")
    # Even exists() can follow a local link to a network share on Windows.
    inputs = {}
    errors = []
    try:
        with bound_directory(Path(path.anchor), path) as parent:
            for name in dict.fromkeys((*required, *optional)):
                file = path / name
                if not _workspace_safe(file, directory=False, errors=errors, required=name in required):
                    if errors:
                        raise AuditError("audit-local-path-required", "Expected local regular audit inputs without links")
                    continue
                if check_only:
                    continue
                with open_bound_file(file, parent) as stream:
                    inputs[name] = stream.read((max_file or MAX_FILE) + 1)
                if len(inputs[name]) > (max_file or MAX_FILE) or sum(map(len, inputs.values())) > 64 * 1024 * 1024:
                    raise AuditError("input-too-large", "Audit input exceeds size limit")
    except (OSError, GoalContractError) as exc:
        raise AuditError("audit-local-path-required", "Could not bind local audit inputs") from exc
    return inputs


def standalone_inputs(project, *, check_only=False):
    from deploom_mcp.audit_worker import CONFIG_NAMES

    return _local_inputs(project, ("package.json", "yarn.lock"),
                         (*LOCKS, *CONFIG_NAMES, ".pnp.cjs", ".pnp.js", ".pnpmfile.cjs"), check_only=check_only)


def _snapshot_inputs(manual, snapshot, registry, *, candidate=False):
    """Only the host selects and pins the historical evidence. Never execute a CLI here."""
    prefix = "DEPLOOM_MCP_CANDIDATE_SNAPSHOT" if candidate else "DEPLOOM_MCP_AUDIT_SNAPSHOT"
    directory = Path(os.environ.get(prefix + "_DIR", ""))
    pin = os.environ.get(prefix + "_SHA256")
    if not directory.is_absolute() or not pin or not re.fullmatch("[a-f0-9]{64}", pin):
        raise AuditError("audit-snapshot-unconfigured", "Host must select and pin a Core audit snapshot")
    files = _local_inputs(directory, ("manual-audit.json", "yarn-inventory-npm-audit.json"))
    saved, raw = files["manual-audit.json"], files["yarn-inventory-npm-audit.json"]
    if hashlib.sha256(saved + b"\0" + raw).hexdigest() != pin:
        raise AuditError("audit-snapshot-untrusted", "Host evidence digest mismatch")
    data = json.loads(saved)
    audit = data["audit"]
    if (data["schemaVersion"] != 2 or data["packageManager"] != "yarn"
            or data["dependencyInputHash"] != manual.dependency_input_identity(snapshot)[0]
            or checked_registry(data["registry"]) != registry
            or checked_registry(audit["effectiveRegistry"]) != registry
            or audit["engine"] != "yarn-inventory" or audit["trusted"] is not True
            or data["auditComplete"] is not True or audit["complete"] is not True
            or not data.get("generatedAt")):
        raise AuditError("audit-snapshot-mismatch", "Core snapshot does not match the project or registry")
    return raw.decode("utf-8"), audit["exitCode"], data["lag"], data["generatedAt"], audit


def check_project(inputs, manifests, project, root):
    manifest = json.loads(inputs["package.json"].decode("utf-8-sig"))
    if (root != project or manifests != ["package.json"] or "workspaces" in manifest
            or workspace_coverage(project)["reconciliationRequired"]
            or any(name in inputs for name in (".yarnrc.yml", "lerna.json"))
            or any(name in inputs for name in (".pnp.cjs", ".pnp.js", ".pnpmfile.cjs"))):
        raise AuditError("audit-upgrade-scope", "Requires a standalone Yarn Classic lock owner")
    for section in ("dependencies", "devDependencies", "optionalDependencies", "peerDependencies"):
        entries = manifest.get(section, {})
        if not isinstance(entries, dict) or any(
                not re.fullmatch(r"(?:@[a-zA-Z0-9][a-zA-Z0-9_.~-]*/)?[a-zA-Z0-9][a-zA-Z0-9_.~-]*", name)
                or not isinstance(spec, str) for name, spec in entries.items()):
            raise AuditError("audit-invalid-declaration", "Expected named registry declarations")


def assess(manual, snapshot, registry, inventory, path_map, stdout, code, lag, generated_at, saved=None, *,
           trial=None, change=None, group=None):
    """Project the captured native evidence through the same gate as the Core CLI."""
    if not inventory["complete"] or not manual._inventory_response_verified(stdout, code, path_map):
        raise AuditError("audit-inventory-unverified", "npm response does not cover the Yarn inventory")
    deps = manual.direct_dependencies(snapshot)
    if (len(deps) != len(lag) or any(row.get("policyMonths") != 12 or
            any(row.get(key) != dep[key] for key in ("section", "name", "spec", "current"))
            for dep, row in zip(deps, lag))):
        raise AuditError("audit-lag-mismatch", "Expected 12-month evidence for every declaration")
    details = manual.parse_npm_audit_details(stdout)
    manual._replace_synthetic_node_paths(details, path_map, inventory["directPackages"])
    if saved is not None:
        canonical = {k: v for k, v in inventory.items() if k != "pairs"}
        canonical["packageVersionPairs"] = len(path_map)
        if (saved.get("canonicalInventory") != canonical or saved.get("packageDetails") != details["packages"]
                or any(saved.get(key) != details[key] for key in ("packageTotals", "advisoryTotals", "nodeTotals"))):
            raise AuditError("audit-snapshot-mismatch", "Core report and native inventory evidence disagree")
    audit = {"engine": "yarn-inventory", "inventoryResponseVerified": True, "complete": True,
             "trusted": True, "canonicalInventory": {"complete": True}, "notes": [],
             "packageDetails": details["packages"], "packageTotals": details["packageTotals"],
             "advisoryTotals": details["advisoryTotals"]}
    report = manual.finish_audit_report(
        snapshot, "", registry, "yarn", deps, audit, lag, *manual.dependency_input_identity(snapshot),
        generated_at=generated_at,
    )
    result = report["postUpgradeAssessment"]
    result["generatedAt"] = generated_at
    result["inventorySize"] = len(path_map)
    result["lagging"] = sorted({row["name"] for row in lag if row["status"] == "lagging"})
    if group:
        from deploom_mcp.parent_group import plan
        try:
            result["groupPlan"] = plan(manual, snapshot, registry, result, group)
        except AuditError:
            raise
        except (ValueError, KeyError, TypeError, AttributeError) as exc:
            raise AuditError("group-invalid-evidence", "Cannot model these declarations or metadata") from exc
    if trial and result["status"] in ("PASS", "FAIL"):
        from deploom_mcp.parent_trial import compare_findings
        lower = {name for name, row in details["packages"].items() if row["severity"] not in result["limits"]}
        impact = compare_findings(trial["parent"], trial["baseline"], result, set(inventory["pairs"]), lower)
        result["parentImpact"] = {**change, **impact}
    return result


def read_snapshot(request):
    """Offline-only worker entrypoint. No registry configuration, commands or fallback."""
    import manual_dependency_audit as manual
    from deploom_mcp.audit_worker import collect_inputs, detect_manager, _digest

    root, project = Path(request["root"]), Path(request["project"])
    inputs, manifests, issues = collect_inputs(root, project, standalone=True)
    detect_manager(inputs, "yarn-classic")
    check_project(inputs, manifests, project, root)
    if issues:
        raise AuditError("audit-upgrade-scope", "Incomplete workspace coverage")
    snapshot = Path(request["privateDir"]) / "snapshot"
    snapshot.mkdir()
    for name, raw in inputs.items():
        (snapshot / name).write_bytes(raw)
    registry = request["registry"]
    trial = request.get("parentTrial")
    change = None
    if trial:
        from deploom_mcp.parent_trial import prepare_trial
        change = prepare_trial(manual, request, inputs, snapshot)
    stdout, code, lag, generated, saved = _snapshot_inputs(manual, snapshot, registry, candidate=bool(trial))
    inventory = manual.canonical_yarn_inventory(snapshot)
    path_map = manual._write_yarn_inventory_lock(Path(request["privateDir"]), inventory)
    result = assess(manual, snapshot, registry, inventory, path_map, stdout, code, lag, generated, saved,
                    trial=trial, change=change, group=request.get("parentGroup"))
    after, _, issues = collect_inputs(root, project, standalone=True)
    if issues or inputs != after:
        raise AuditError("audit-input-changed", "Dependency inputs changed during assessment")
    return {"ok": True, "runId": request["runId"], "sourceInputSha256": _digest(inputs),
            "provenance": request["provenance"], "postUpgradeAssessment": result,
            "source": "HOST_SNAPSHOT", "runtimeVerified": False, "projectModified": False}


def followup(assessment, approved, project, registry, *, allow_latest=False):
    """Never relax scope or declare a transitive fix based on a parent update."""
    if assessment["status"] != "FAIL":
        return {"action": assessment["nextAction"]}
    excess = assessment["overLimit"]
    roots = {}
    shared = {}
    truncated = False
    for finding in assessment["findings"]:
        if finding["severity"] not in excess:
            continue
        parents = set()
        complete = True
        for version in finding["versions"]:
            truncated |= version["rootCount"] > len(version["paths"])
            complete &= version["rootCount"] == len(version["paths"])
            for path in version["paths"]:
                roots.setdefault(path["directPackage"], set()).add(finding["package"])
                parents.add(path["directPackage"])
                complete &= len(path.get("chain", [])) > 1
        if complete and 2 <= len(parents) <= 16:
            shared[finding["package"]] = sorted(parents)
    stale = assessment["lagging"] if assessment["freshness"]["shortfall"] else []
    candidates = set(roots).union(stale)
    allowed = sorted(name for name in candidates if approved.get(name))
    result = {"action": "REVIEW_SCOPE", "rootPathsTruncated": truncated,
              "directParents": {name: sorted(roots[name]) for name in sorted(roots)},
              "outsideApproval": sorted(candidates.difference(allowed))}
    if shared:
        result["sharedFindings"] = shared
        result["groupTool"] = "plan_parent_group"
    if allow_latest is True and allowed and not truncated and len(allowed) <= 1024:
        result.update(action="REPLAN", nextCall={"tool": "get_upgrade_plan", "arguments": {
            "project_path": project, "registry": registry, "target_level": "yellow",
            "min_lag_ok_pct": 80, "target_mode": "advisory",
            "objective": "latest-compatible-in-approved-lines", "mutable_packages": allowed,
            "approved_version_lines": {name: approved[name] for name in allowed},
        }})
    return result


async def audit_upgrade(project_path, registry, source, approved_version_lines=None, deadline_seconds=180,
                        *, allow_latest_in_approved_lines=False, _trial=None, _group=None):
    error = {"ok": False, "status": "UNKNOWN", "runtimeVerified": False, "nextAction": "REPEAT_AUDIT"}
    try:
        if source not in ("live", "snapshot") or not registry:
            raise AuditError("invalid-audit-source", "Select live or snapshot and an explicit registry")
        standalone_inputs(Path(project_path), check_only=True)
        registry = checked_registry(registry)
        approved = normalize_decision_contract({"approvedVersionLines": approved_version_lines})["approvedVersionLines"]
        if source == "live" and (not registry.startswith("https://") or
                checked_registry(os.environ.get("DEPLOOM_STANDALONE_AUDIT_EGRESS_REGISTRY")) != registry):
            raise AuditError("audit-registry-not-approved", "Host must approve the exact HTTPS audit registry")
        response = await audit_dependencies(project_path=project_path, package_manager="yarn-classic",
            registry=registry, deadline_seconds=deadline_seconds, include_lag=True, _upgrade_source=source,
            _parent_trial=_trial, _parent_group=_group)
    except AuditError as exc:
        return {**error, "error": {"code": exc.code, "message": str(exc)}}
    except OSError:
        return {**error, "error": {"code": "audit-local-path-required"}}
    except ValueError:
        return {**error, "error": {"code": "invalid-approval"}}
    if not response.get("ok") or not response.get("postUpgradeAssessment"):
        return {**error, "error": response.get("error", {"code": "audit-incomplete"})}
    assessment = response["postUpgradeAssessment"]
    action = followup(assessment, approved, project_path, registry, allow_latest=allow_latest_in_approved_lines)
    payload = {"ok": True, "source": source, "sourceInputSha256": response["sourceInputSha256"],
               "runtimeVerified": False, "projectModified": False, "artifacts": response["artifacts"],
               "postUpgradeAssessment": assessment, "followup": action}
    if len(json.dumps(payload, ensure_ascii=False).encode()) > 96 * 1024:
        payload["followup"] = {"action": "READ_FULL_AUDIT"}
        payload["postUpgradeAssessment"] = {k: v for k, v in assessment.items() if k not in ("findings", "lagging")}
    return payload
