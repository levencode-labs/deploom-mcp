"""Host-only bridge from an owned npm workspace resolver receipt to Core verification."""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
from pathlib import Path
import re
import sys
import time

from deploom_mcp.distribution import resolve_core_dir


def _candidate_manifests(project, resolver):
    owners = resolver["identity"]["candidateManifestSha256"]
    if not isinstance(owners, dict) or "." not in owners or not 2 <= len(owners) <= 256:
        raise ValueError("invalid resolver manifest inventory")
    from reparse_materialization import is_reparse
    from workspace_npm_obligations import OWNER_PATH

    result = {}
    for owner in owners:
        if owner != "." and (not OWNER_PATH.fullmatch(owner) or "node_modules" in owner.casefold().split("/")):
            raise ValueError("invalid workspace owner")
        member = project
        for part in owner.split("/") if owner != "." else ():
            member /= part
            if is_reparse(member) or getattr(member.lstat(), "st_file_attributes", 0) & 0x400:
                raise ValueError("workspace owner is a reparse point")
        path = member / "package.json"
        if is_reparse(path) or getattr(path.lstat(), "st_file_attributes", 0) & 0x400:
            raise ValueError("workspace manifest is a reparse point")
        with path.open("rb") as stream:
            result[owner] = stream.read(2 * 1024 * 1024 + 1)
    return result


async def audit_workspace_candidate(
    project: Path, *, baseline_lock: Path, resolver_dir: Path, expected_lock_sha256: str,
    expected_resolver_identity_sha256: str, registry: str, output_dir: Path, deadline_seconds: int = 120,
    use_system_proxy: bool = False, policy: dict | None = None,
) -> dict:
    """Run independent npm audit on the exact compiled candidate dependency inputs."""
    from deploom_mcp.audit_worker import read_bytes
    from deploom_mcp.blueprint import resolve_output_outside
    from deploom_mcp.dependency_audit import audit_dependencies, checked_registry
    from deploom_mcp.workspace_inventory import observe_npm_workspace
    from workspace_npm_obligations import compile_npm_workspace_obligations

    if (not re.fullmatch(r"[a-f0-9]{64}", expected_lock_sha256)
            or not re.fullmatch(r"[a-f0-9]{64}", expected_resolver_identity_sha256)):
        raise ValueError("INVALID_CANDIDATE_AUDIT_IDENTITY")
    if (resolver_dir != resolver_dir.resolve(strict=True) or not resolver_dir.is_dir()
            or resolve_output_outside(resolver_dir, output_dir) is None):
        raise ValueError("INVALID_CANDIDATE_AUDIT_ARTIFACT_PATH")
    registry = checked_registry(registry)
    if registry is None:
        raise ValueError("CANDIDATE_AUDIT_REGISTRY_REQUIRED")
    registry_sha256 = hashlib.sha256(registry.encode("utf-8")).hexdigest()
    resolver = json.loads(read_bytes(resolver_dir / "receipt.json"))
    resolver_lock = read_bytes(resolver_dir / "package-lock.json")
    receipt = resolver["receipt"]
    if (receipt.get("candidateLockSha256") != expected_lock_sha256
            or receipt.get("resolverIdentitySha256") != expected_resolver_identity_sha256
            or hashlib.sha256(resolver_lock).hexdigest() != expected_lock_sha256
            or resolver["identity"].get("registrySha256") != registry_sha256):
        raise ValueError("CANDIDATE_AUDIT_RESOLVER_IDENTITY_MISMATCH")
    before = read_bytes(baseline_lock)

    def bind(_digest, _rows, _packages, inputs):
        if inputs["package-lock.json"] != resolver_lock:
            raise ValueError("CANDIDATE_AUDIT_LOCK_MISMATCH")
        manifests = {Path(name).parent.as_posix(): raw for name, raw in inputs.items() if name.endswith("package.json")}
        plan = compile_npm_workspace_obligations(before, resolver_lock, manifests, resolver)
        if "rootNpmrcSha256" in plan:
            from workspace_npm_obligations import supported_workspace_npmrc
            config = inputs.get(".npmrc")
            if not supported_workspace_npmrc(config) or hashlib.sha256(config).hexdigest() != plan["rootNpmrcSha256"]:
                raise ValueError("CANDIDATE_AUDIT_NPMRC_MISMATCH")
        return {name: hashlib.sha256(raw).hexdigest() for name, raw in inputs.items()}

    files = observe_npm_workspace(project, plan_snapshot=bind)
    binding = {"files": files, "lockSha256": expected_lock_sha256, "registrySha256": registry_sha256,
               "resolverIdentitySha256": expected_resolver_identity_sha256}
    if policy is not None:
        from deploom_mcp.workspace_policy_request import validate_workspace_policy

        binding["policy"] = validate_workspace_policy(policy)
    return await audit_dependencies(
        project_path=str(project), package_manager="npm", registry=registry, output_dir=str(output_dir),
        deadline_seconds=deadline_seconds, use_system_proxy=use_system_proxy,
        _candidate_binding=binding,
    )


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest="mode", required=True)
    from deploom_mcp.workspace_check_coverage import add_coverage_parser

    add_coverage_parser(modes)
    drift = modes.add_parser("diagnose-lock-drift", help="Replay two root npm manifests offline for comparison only")
    drift.add_argument("project", type=Path, help="Candidate with its resolved lock")
    drift.add_argument("--baseline-project", required=True, type=Path)
    drift.add_argument("--cache", required=True, type=Path, help="Separate trusted offline npm cache")
    seal = modes.add_parser("source-key", help="Read the current workspace source fingerprint")
    seal.add_argument("project", type=Path)
    verify = modes.add_parser("verify", help="Run explicitly approved commands in a local workspace")
    verify.add_argument("project", type=Path)
    verify.add_argument("--expected-source-key", required=True)
    verify.add_argument("--expected-lock-sha256", required=True)
    verify.add_argument("--expected-resolver-identity-sha256", required=True)
    verify.add_argument("--baseline-lock", required=True, type=Path)
    verify.add_argument("--resolver-dir", required=True, type=Path)
    verify.add_argument("--cache", required=True, type=Path)
    verify.add_argument("--output", required=True, type=Path)
    verify.add_argument("--check", action="append", required=True)
    verify.add_argument("--deadline-seconds", type=int, default=180)
    verify.add_argument("--install", action="store_true", help="Permit one frozen offline npm ci in a clean workspace")
    verify.add_argument("--registry", help="Same trusted registry used for the resolver receipt; required with --install")
    final = modes.add_parser("finalize", help="Recheck an approved verification attempt against the current local trial")
    delivery = modes.add_parser("deliver-targeted", help="Save an approved targeted trial as a separate source snapshot")
    policy_delivery = modes.add_parser("deliver-policy", help="Save a verified trial that meets the approved Yellow/Green policy")
    for command in (final, delivery, policy_delivery):
        command.add_argument("project", type=Path)
        command.add_argument("--expected-source-key", required=True)
        command.add_argument("--expected-lock-sha256", required=True)
        command.add_argument("--expected-resolver-identity-sha256", required=True)
        command.add_argument("--baseline-lock", required=True, type=Path)
        command.add_argument("--resolver-dir", required=True, type=Path)
        command.add_argument("--check", action="append", required=True)
        command.add_argument("--attempt-receipt", required=True, type=Path)
        command.add_argument("--expected-receipt-sha256", required=True)
        command.add_argument("--deadline-seconds", type=int, default=90)
    for command in (verify, final, delivery, policy_delivery):
        command.add_argument("--platform-archive-dir", type=Path,
                             help="Host directory of SRI-pinned optional archives named <sha512 hex>.tgz")
        command.add_argument("--outcome", action="store_true", help="Emit a separate local outcome on stderr")
    final.add_argument("--require-fresh-install", action="store_true")
    for command in (delivery, policy_delivery):
        command.add_argument("--baseline-project", required=True, type=Path)
        command.add_argument("--expected-baseline-source-key", required=True)
        command.add_argument("--destination", required=True, type=Path)
        command.add_argument("--source-repairs-json", type=Path)
    policy_delivery.add_argument("--policy-json", required=True, type=Path)
    policy_delivery.add_argument("--audit-report", required=True, type=Path)
    policy_delivery.add_argument("--expected-audit-sha256", required=True)
    apply = modes.add_parser("apply-delivery", help="Apply an approved delivery in a new isolated copy")
    apply.add_argument("project", type=Path, help="Approved baseline project")
    apply.add_argument("--delivery", required=True, type=Path)
    apply.add_argument("--destination", required=True, type=Path)
    apply.add_argument("--expected-delivery-sha256", required=True)
    apply.add_argument("--expected-profile-sha256", required=True)
    apply.add_argument("--goal", choices=("targeted", "policy"), required=True)
    apply.add_argument("--expected-policy-sha256")
    apply.add_argument("--deadline-seconds", type=int, default=90)
    status = modes.add_parser("verify-status", help="Read an existing workspace verification attempt")
    status.add_argument("output", type=Path)
    audit = modes.add_parser("audit-candidate", help="Audit the exact resolved npm candidate for known advisories")
    audit.add_argument("project", type=Path)
    audit.add_argument("--baseline-lock", required=True, type=Path)
    audit.add_argument("--resolver-dir", required=True, type=Path)
    audit.add_argument("--expected-lock-sha256", required=True)
    audit.add_argument("--expected-resolver-identity-sha256", required=True)
    audit.add_argument("--registry", required=True)
    audit.add_argument("--output-dir", required=True, type=Path)
    audit.add_argument("--deadline-seconds", type=int, default=120)
    audit.add_argument("--use-system-proxy", action="store_true")
    audit.add_argument("--policy-json", type=Path, help="Host-approved workspace Yellow/Green policy")
    args = parser.parse_args(argv)

    if args.mode == "verify-status":
        from deploom_mcp.workspace_verification_attempt import read_workspace_attempt

        try:
            result = read_workspace_attempt(args.output)
        except (OSError, ValueError):
            result = {"status": "WORKSPACE_ATTEMPT_UNPROVEN"}
        print(json.dumps(result))
        return 0 if result["status"] == "CURRENT_WORKSPACE_PROFILE_OBSERVED" else 1

    sys.path.insert(0, str(resolve_core_dir()))
    from source_snapshot import source_snapshot_fingerprint

    if args.mode == "diagnose-lock-drift":
        try:
            from deploom_mcp.workspace_lock_drift import diagnose_lock_drift

            result = diagnose_lock_drift(args.baseline_project, args.project, args.cache)
        finally:
            sys.path.pop(0)
        print(json.dumps(result))
        return 0 if result["status"] == "LOCK_DRIFT_OBSERVED" else 1

    if args.mode == "check-coverage":
        from deploom_mcp.workspace_check_coverage import compare_coverage

        try:
            result = compare_coverage(args, source_snapshot_fingerprint)
        finally:
            sys.path.pop(0)
        print(json.dumps(result))
        return 0 if result["status"] == "COVERAGE_PRESERVED" else 1

    project = args.project.absolute()
    if project != project.resolve(strict=True) or not project.is_dir():
        parser.error("project must be a resolved local directory")
    if args.mode == "apply-delivery":
        from deploom_mcp.workspace_delivery_apply import apply_workspace_delivery

        if (not 1 <= args.deadline_seconds <= 900 or (args.goal == "policy") != bool(args.expected_policy_sha256)
                or not all(re.fullmatch(r"[a-f0-9]{64}", value) for value in
                           (args.expected_delivery_sha256, args.expected_profile_sha256)
                           + ((args.expected_policy_sha256,) if args.expected_policy_sha256 else ()))):
            parser.error("supply approved delivery and profile SHA-256, plus the policy SHA-256 for a policy goal")
        try:
            result = apply_workspace_delivery(
                project, args.delivery, args.destination, expected_receipt_sha256=args.expected_delivery_sha256,
                expected_profile_sha256=args.expected_profile_sha256, goal=args.goal,
                expected_policy_sha256=args.expected_policy_sha256, seconds=args.deadline_seconds,
            )
        except (OSError, RuntimeError, ValueError, KeyError, TypeError) as exc:
            message = str(exc)
            print(message if re.fullmatch(r"[A-Z_]+", message) else "WORKSPACE_APPLY_UNPROVEN", file=sys.stderr)
            return 1
        print(json.dumps(result))
        return 0
    if args.mode == "source-key":
        deadline = time.monotonic() + 30
        print(source_snapshot_fingerprint(project, remaining_budget=lambda: max(0, deadline - time.monotonic())))
        return 0
    if args.mode == "audit-candidate":
        from deploom_mcp.goal_contract import GoalContractError

        try:
            policy = None
            if args.policy_json is not None:
                from deploom_mcp.audit_worker import read_bytes

                policy = json.loads(read_bytes(args.policy_json))
                if not isinstance(policy, dict):
                    raise ValueError("INVALID_WORKSPACE_HEALTH_POLICY")
            result = asyncio.run(audit_workspace_candidate(
                project, baseline_lock=args.baseline_lock, resolver_dir=args.resolver_dir.absolute(),
                expected_lock_sha256=args.expected_lock_sha256,
                expected_resolver_identity_sha256=args.expected_resolver_identity_sha256,
                registry=args.registry, output_dir=args.output_dir.absolute(),
                deadline_seconds=args.deadline_seconds, use_system_proxy=args.use_system_proxy, policy=policy,
            ))
        except (OSError, RuntimeError, ValueError, KeyError) as exc:
            code = exc.code if isinstance(exc, GoalContractError) else (
                str(exc) if re.fullmatch(r"[A-Z_]+", str(exc)) else "CANDIDATE_AUDIT_INPUT_UNPROVEN")
            result = {"ok": False, "error": {"code": code}, "security": {"verdict": "UNKNOWN"}}
        status = result.get("candidateAudit", {}).get("status", "UNKNOWN")
        print(json.dumps({"status": status, "security": result.get("security", {}).get("verdict", "UNKNOWN"),
                          "finalPolicy": result.get("candidateAudit", {}).get("finalPolicy", "NOT_ASSESSED"),
                          "artifacts": result.get("artifacts"),
                          "error": (result.get("error") or {}).get("code")}))
        policy_passed = args.policy_json is None or result.get("candidateAudit", {}).get("finalPolicy") == "PASS"
        return 0 if status == "BOUND_SECURITY_AUDIT_COMPLETE" and policy_passed else 1

    if (not re.fullmatch(r"[a-f0-9]{32}", args.expected_source_key)
            or not all(re.fullmatch(r"[a-f0-9]{64}", digest) for digest in
                       (args.expected_lock_sha256, args.expected_resolver_identity_sha256))):
        parser.error("supply the approved source, lock and resolver identities")
    if not 1 <= args.deadline_seconds <= 900:
        parser.error("use a deadline of 1-900 seconds")
    if args.mode == "verify":
        if args.install != bool(args.registry):
            parser.error("supply --registry exactly when using --install")
        output = args.output.absolute()
        if output.parent != output.parent.resolve(strict=True) or output.is_relative_to(project):
            parser.error("output must be outside the workspace in an existing resolved directory")
    elif not re.fullmatch(r"[a-f0-9]{64}", args.expected_receipt_sha256):
        parser.error("supply the canonical receipt SHA-256 from the approved terminal attempt")

    from deploom_mcp.audit_worker import read_bytes
    from deploom_mcp.workspace_verification_attempt import run_workspace_attempt
    from materialized_workspace_verifier import verify_current_workspace
    from workspace_npm_obligations import compile_npm_workspace_obligations

    from deploom_mcp.workspace_outcome import emit_outcome, host_runtime

    deadline = time.time() + args.deadline_seconds
    plan = baseline = resolver_version = None
    policy_pending = False
    runtime = host_runtime() if args.outcome else None

    def report(**kwargs):
        if args.outcome:
            emit_outcome(args, plan, baseline, runtime, resolver_version=resolver_version,
                         policy_pending=policy_pending, **kwargs)

    try:
        resolver = json.loads(read_bytes(args.resolver_dir / "receipt.json"))
        baseline = read_bytes(args.baseline_lock)
        candidate = read_bytes(args.resolver_dir / "package-lock.json")
        # Platform verification may probe Node. Check the host approval before compiling.
        if (hashlib.sha256(candidate).hexdigest() != args.expected_lock_sha256
                or resolver["receipt"]["resolverIdentitySha256"] != args.expected_resolver_identity_sha256):
            raise ValueError("WORKSPACE_VERIFICATION_APPROVAL_MISMATCH")
        archives = args.platform_archive_dir
        if archives is not None and (not archives.is_absolute() or archives != archives.resolve(strict=True)
                                     or not archives.is_dir() or archives.is_relative_to(project)):
            raise ValueError("WORKSPACE_PLATFORM_ARCHIVE_DIR_INVALID")
        plan = compile_npm_workspace_obligations(
            baseline, candidate, _candidate_manifests(project, resolver), resolver,
            platform_archive_dir=archives,
        )
        resolver_version = resolver["identity"].get("npmVersion")
        if (plan["approvedLockSha256"] != args.expected_lock_sha256
                or plan["resolverIdentitySha256"] != args.expected_resolver_identity_sha256):
            raise ValueError("WORKSPACE_VERIFICATION_APPROVAL_MISMATCH")
        if args.mode in {"deliver-targeted", "deliver-policy"}:
            from deploom_mcp.workspace_source_delivery import deliver_workspace_source, read_source_repairs

            policy_evidence = None
            if args.mode == "deliver-policy":
                from deploom_mcp.workspace_policy_delivery import load_delivery_policy

                policy_pending = True
                policy_evidence = load_delivery_policy(args.audit_report, args.expected_audit_sha256, args.policy_json, plan)
                policy_pending = False
            result = deliver_workspace_source(
                args.destination, args.baseline_project, project,
                baseline_key=args.expected_baseline_source_key, source_key=args.expected_source_key,
                plan=plan, resolver=resolver, commands=args.check, attempt_receipt=args.attempt_receipt,
                expected_receipt_sha256=args.expected_receipt_sha256,
                source_repairs=read_source_repairs(args.source_repairs_json), seconds=args.deadline_seconds,
                policy_evidence=policy_evidence,
            )
            report(final=result)
            print(json.dumps(result))
            return 0
        if args.mode == "finalize":
            from deploom_mcp.workspace_finalize import finalize_workspace_profile

            result = finalize_workspace_profile(
                args.attempt_receipt, project, source_key=args.expected_source_key, plan=plan,
                commands=args.check, install=args.require_fresh_install,
                expected_receipt_sha256=args.expected_receipt_sha256, seconds=args.deadline_seconds,
            )
            report(final=result)
            print(json.dumps(result))
            return 0

        def verify_trial(profile_digest):
            observation = verify_current_workspace(
                project, expected_source_key=args.expected_source_key, dependency_plan=plan,
                commands=args.check, cache_dir=args.cache, deadline=deadline, final_profile_digest=profile_digest,
                materialize=args.install, workspace_registry=args.registry,
            )
            if args.outcome and runtime and runtime == host_runtime():
                observation["outcomeRuntime"] = runtime
            return observation

        receipt = run_workspace_attempt(
            output, project, source_key=args.expected_source_key, plan=plan, commands=args.check,
            install=args.install, verify=verify_trial,
        )
    except (OSError, RuntimeError, ValueError, KeyError) as exc:
        message = str(exc)
        report(error=message)
        print(message if re.fullmatch(r"[A-Z_]+", message) else
              {"deliver-targeted": "WORKSPACE_DELIVERY_UNPROVEN", "deliver-policy": "WORKSPACE_DELIVERY_UNPROVEN",
               "finalize": "WORKSPACE_FINALIZATION_UNPROVEN"}
              .get(args.mode, "WORKSPACE_VERIFICATION_ADMISSION_UNPROVEN"), file=sys.stderr)
        return 1
    report(receipt=receipt)
    print(receipt["status"])
    return 0 if receipt["status"] == "CURRENT_WORKSPACE_PROFILE_OBSERVED" else 1


if __name__ == "__main__":
    raise SystemExit(main())
