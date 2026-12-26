"""Read-only views for the local host bridge. Never accept these as evidence."""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import os
import sys

from deploom_mcp.goal_contract import canonical_digest
from deploom_mcp.workspace_verification_attempt import (
    _load, _paths, read_workspace_attempt, workspace_verification_admission, workspace_verification_profile,
)


def host_runtime():
    """The npm launcher can be identical across different npm releases."""
    from draft_npm_preflight import _npm_command
    from verification_proof import environment_snapshot_fingerprint

    try:
        from workspace_npm_preflight import npm_package_version

        version = npm_package_version(_npm_command()[1])
        if version:
            return {"npmVersion": version, "environment": environment_snapshot_fingerprint(os.environ)}
    except (ImportError, OSError, RuntimeError, ValueError):
        pass
    return None



def _instances(plan, baseline, matched):
    old = json.loads(baseline)["packages"]
    rows = {r["path"]: r for r in plan["instances"]}
    paths = (set(old) - plan["workspaceOwners"].keys() - plan["workspaceLinks"].keys()) | rows.keys()
    for path in sorted(paths):
        before, target = old.get(path), rows.get(path)
        # Core checks the exact set of slots and each name/version. No inferred rows on failure.
        expected = {"name": target["name"], "version": target["version"]} if target else None
        omitted = matched and path in plan.get("platformAbsenceProof", {})
        yield {"path": path, "beforeVersion": before.get("version") if before else None,
               "expected": expected, "observed": expected if matched and not omitted else None,
               **({"absence": "VERIFIED_PLATFORM_INAPPLICABLE"} if omitted else {}),
               "delta": ("REMOVE" if not target else "ADD" if before is None else
                         "HOLD" if target["held"] else "CHANGE")}


def _pinned_attempt(args, admission, historical):
    try:
        path, _ = _paths(args.attempt_receipt)
        if path.is_relative_to(args.project.absolute()):
            return None
        if historical and read_workspace_attempt(path).get("receiptSha256") != args.expected_receipt_sha256:
            return None
        prior = _load(path, path.parent)
        if (canonical_digest(prior) == args.expected_receipt_sha256
                and prior["verificationAdmissionSha256"] == canonical_digest(admission)):
            return prior
    except (OSError, RuntimeError, KeyError, TypeError, ValueError, AttributeError):
        pass
    return None


def _report(args, plan, baseline, runtime, *, resolver_version=None, receipt=None, final=None,
            error=None, policy_pending=False):
    """Only final returned by the host in this invocation can satisfy the delivery goal."""
    now = datetime.now(timezone.utc).isoformat()
    stages = []
    binding = {"mode": args.mode, "sourceAfter": args.expected_source_key,
               "lockAfter": args.expected_lock_sha256, "resolver": args.expected_resolver_identity_sha256,
               "runtime": runtime}
    policy = args.mode == "deliver-policy"
    delivery = args.mode in ("deliver-targeted", "deliver-policy")
    verifying = args.mode == "verify"
    install = args.install if verifying else delivery or args.require_fresh_install

    def stage(name, basis, issue, action, *, required=True, operation=None):
        row = {"stage": name, "required": required, "basis": basis, "evaluatedAt": now,
               "status": "PASS" if not issue else "INCOMPLETE" if required else "NOT_REQUESTED",
               "difference": issue, "nextAction": action if issue and required else "NONE"}
        if operation:
            row.update(exitCode=operation["returnCode"], durationMs=operation.get("durationMs"))
        stages.append(row)

    bound = plan is not None and plan["approvedLockSha256"] == args.expected_lock_sha256 and (
        plan["resolverIdentitySha256"] == args.expected_resolver_identity_sha256
        and hashlib.sha256(baseline).hexdigest() == plan["baselineLockSha256"])
    stage("model", "npm resolver assignment and approved scope", None if bound else "PLAN_OR_BASELINE_UNBOUND",
          "RECHECK_RESOLVER_AND_BASELINE")
    if bound:
        profile = workspace_verification_profile(plan, args.check, install)
        admission = workspace_verification_admission(args.project.absolute(), args.expected_source_key, plan, profile)
        binding.update(resolverNpmVersion=resolver_version, lockBefore=plan["baselineLockSha256"], toolchain=plan["resolverToolchain"],
                       obligations=plan["obligationPlanDigest"], profile=admission["profileSha256"])
        if delivery:
            binding["sourceBefore"] = args.expected_baseline_source_key
        if not verifying and (final or policy_pending):
            receipt = _pinned_attempt(args, admission, policy_pending)
        if receipt and receipt["verificationAdmissionSha256"] == canonical_digest(admission):
            binding.update(attempt=receipt["verificationAttemptId"], receipt=canonical_digest(receipt))
        else:
            receipt = None

    proof = receipt or {}
    current = bool(bound and final and proof and final["verificationReceiptSha256"] == binding["receipt"]
                   and final["attemptId"] == binding["attempt"] and final["profileSha256"] == binding["profile"]
                   and final["sourceSnapshotKey"] == binding["sourceAfter"]
                   and final["resolverIdentitySha256"] == binding["resolver"]
                   and final["lockSha256"] == binding["lockAfter"] and final["toolchain"] == binding["toolchain"]
                   and final["checkCount"] == len(args.check))
    observed = (verifying or current) and proof.get("status") == "CURRENT_WORKSPACE_PROFILE_OBSERVED"
    failure = error or proof.get("error", "")
    if failure == "MaterializedDependencyObligationError":
        # The host strips paths from Core's identity and slot-set errors.
        failure = "DEPENDENCY_OBLIGATION_UNPROVEN"
    checks_failed = verifying and bool(proof) and failure == "CURRENT_WORKSPACE_COMMAND_FAILED"
    if failure in ("WORKSPACE_FINALIZATION_RECEIPT_MISMATCH", "WORKSPACE_FINALIZATION_PROFILE_MISMATCH"):
        stage("profile", "host attempt and ordered commands", "ATTEMPT_OR_PROFILE_CHANGED", "VERIFY_FULL_PROFILE")
    if "SOURCE" in failure or "POSTIMAGE" in failure:
        stage("source", "host-approved source snapshots", "SOURCE_UNPROVEN", "RECHECK_SOURCE_AND_REPAIRS")
    matched = observed or checks_failed
    if proof:
        binding["attemptRuntime"] = proof.get("outcomeRuntime")
    version_ok = runtime and runtime["npmVersion"] == resolver_version and runtime == host_runtime() and (
        not proof or proof.get("status") != "CURRENT_WORKSPACE_PROFILE_OBSERVED"
        or proof.get("outcomeRuntime") == runtime)
    stage("environment", "host environment, Node and npm launcher digests, npm package version",
          None if version_ok and (matched or current) else
          "TOOLCHAIN_CHANGED_OR_UNKNOWN" if not version_ok or "TOOLCHAIN" in failure else "NOT_RECHECKED",
          "REVERIFY_APPROVED_RUNTIME")
    stage("lock", "approved lock v3 and physical npm instance boundaries",
          None if matched else "LOCK_OR_TREE_MISMATCH" if "TREE" in failure or "OBLIGATION" in failure
          or "LOCK" in failure else "NOT_RECHECKED", "COMPARE_LOCK_AND_INSTALLED_SLOTS")
    if observed:
        binding["tree"] = proof["materializedDependencyObligations"]["materializedTreeObservationDigest"]

    operations = proof.get("ownerOperationObservations", proof.get("operations", []))
    by_index = {row["commandIndex"]: row for row in operations}
    ordered = ([None] if install else []) + list(range(1, len(args.check) + 1))
    indexes = [row["commandIndex"] for row in operations]
    if indexes != ordered[:len(indexes)] or any(i is not None and type(i) is not int for i in indexes):
        stage("operations", "host execution order", "OPERATION_SEQUENCE_MISMATCH", "VERIFY_FULL_PROFILE")

    def operation_issue(index):
        op = by_index.get(index)
        if not op:
            return "MISSING_OPERATION"
        if (op["operation"] != ("strict-frozen-install" if index is None else "project-command")
                or type(op["returnCode"]) is not int or op["supervision"] != "guaranteed-tree"
                or op["descendantsRemaining"] != 0 or op["timedOut"] or op["cancelled"]):
            return "OPERATION_UNPROVEN"
        if op["returnCode"] != 0:
            return "NONZERO_EXIT"
        if not matched:
            return "HISTORICAL_ONLY" if not verifying else "EXIT_ZERO_ONLY"
        return None

    stage("install", "host frozen npm ci, scripts disabled", operation_issue(None) if install else "NO_FRESH_INSTALL",
          "RUN_FRESH_OFFLINE_INSTALL", operation=by_index.get(None))
    for index in range(1, len(args.check) + 1):
        stage(f"check-{index}", "ordered host command profile", operation_issue(index),
              f"FIX_AND_RERUN_CHECK_{index}", operation=by_index.get(index))

    passed = bool(policy and current and final["finalPolicy"] == "PASS"
                  and final["policyEvidence"]["auditSha256"] == args.expected_audit_sha256)
    if passed:
        binding.update(policy=final["policyEvidence"]["policySha256"], audit=args.expected_audit_sha256,
                       targetLevel=final["policyEvidence"]["targetLevel"])
    stage("policy", "host-pinned candidate audit", None if passed else "POLICY_UNPROVEN" if policy
          else "NOT_REQUESTED", "REASSESS_EXACT_CANDIDATE", required=policy)
    delivered = (delivery and current and final["baselineSourceSnapshotKey"] == binding["sourceBefore"]
                 and final["deliveredSourceSnapshotKey"] == binding["sourceAfter"]
                 and final["installation"] == "FRESH_COLD_FROZEN_INSTALL_OBSERVED"
                 and final["status"] == ("POLICY_WORKSPACE_SOURCE_DELIVERED" if policy
                                         else "TARGETED_WORKSPACE_SOURCE_DELIVERED"))
    if delivered:
        binding["fileDelta"] = final["exactFileDeltaSha256"]
    prerequisites = all(not s["required"] or not s["difference"] for s in stages)
    stage("goal", "verified source delivery for this request",
          "PREREQUISITES_UNPROVEN" if not prerequisites else None if delivered else
          "DELIVERY_REQUIRED" if not delivery else "DELIVERY_UNPROVEN",
          "CHECK_SOURCE_DELTA_AND_DELIVERY")
    first = next((s for s in stages if s["required"] and s["difference"]), None)
    # Report the gate that stopped the host before downstream checks became unavailable.
    if bound and failure:
        if policy_pending:
            first = next(s for s in stages if s["stage"] == "policy")
        elif failure == "CURRENT_WORKSPACE_INSTALL_NOT_VERIFIED":
            first = next(s for s in stages if s["stage"] == "install")
        elif any(token in failure for token in ("TREE", "OBLIGATION", "LOCK")):
            first = next(s for s in stages if s["stage"] == "lock")
    status = "INCOMPLETE" if first else "PROFILE_SATISFIED"
    label = "policy" if policy else "targeted" if delivery else "trial"
    summary = (f"npm lock v3 {label}: {first['stage']} / {first['difference']}. {first['nextAction']}."
               if first else f"npm lock v3 {label} delivery verified for {len(args.check)} required checks.")
    return {"schemaVersion": 1, "status": status, "firstBlocker": first and first["stage"],
            "prSummary": summary, "binding": binding, "stages": stages,
            "instances": list(_instances(plan, baseline, matched)) if bound else [],
            "physicalMatch": matched, "applyAuthorized": False, "fullAcceptance": False}


def emit_outcome(*args, **kwargs):
    # A projection failure must never change a delivery receipt or its exit code.
    try:
        report = _report(*args, **kwargs)
    except (OSError, RuntimeError, KeyError, TypeError, ValueError, AttributeError):
        report = {"status": "INCOMPLETE", "firstBlocker": "UNBOUND_EVIDENCE"}
    print(json.dumps({"upgradeOutcome": report}), file=sys.stderr)
