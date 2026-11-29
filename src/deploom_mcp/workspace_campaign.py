"""Host-controlled, checkpointed execution of exact npm workspace cohorts."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
import tempfile
import time
import uuid

from deploom_mcp.audit_evidence import AuditError
from deploom_mcp.dependency_audit import checked_registry
from deploom_mcp.goal_contract import GoalContractError, canonical_digest
from deploom_mcp.goal_delta_trial import _core, _write_exact_files
from deploom_mcp.goal_report import _plain_under
from deploom_mcp.workspace_finalize import workspace_toolchain
from deploom_mcp.workspace_inventory import _pairs, _read_bytes, observe_npm_workspace, validate_workspace_targets
from deploom_mcp.workspace_policy_delivery import load_delivery_policy
from deploom_mcp.workspace_policy_request import validate_workspace_policy
from deploom_mcp.workspace_source_delivery import _authorized_files, deliver_workspace_source
from deploom_mcp.workspace_verification_attempt import (
    run_workspace_attempt, workspace_verification_admission, workspace_verification_profile,
)

_SHA = re.compile(r"[0-9a-f]{64}")
_KEY = re.compile(r"[0-9a-f]{32}")
_COHORT = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}")
_IN_FLIGHT = {"PREPARING", "VERIFYING"}
_PHASES = {"READY", "PREPARED", "PAUSED", "COMPLETE"} | _IN_FLIGHT
_BASELINE = {"id": "baseline", "changes": [], "sourceRepairs": []}
_INSTALL_SECTIONS = {"dependencies", "devDependencies", "optionalDependencies"}


def _require(condition, code):
    if not condition:
        raise GoalContractError(code)


def _sha(raw):
    return hashlib.sha256(raw).hexdigest()


def _json(raw):
    return json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_pairs)


def _read(path, root, limit=16 * 1024 * 1024):
    return _read_bytes(_plain_under(path, root), limit, root=root)


def _directory(path):
    path = Path(path).absolute()
    _plain_under(path, path)
    _require(path.is_dir() and path == path.resolve(strict=True), "CAMPAIGN_PATH_INVALID")
    return path


def _disjoint(left, right):
    _require(not (left.is_relative_to(right) or right.is_relative_to(left)), "CAMPAIGN_PATH_OVERLAP")


def _selector(row):
    return row["owner"], row["section"], row["name"]


def _plan(value):
    fields = {"schemaVersion", "goal", "sourceSnapshotKey", "baselineLockSha256", "toolchain",
              "registry", "checks", "heldOwners", "cohorts"}
    definition = "CAMPAIGN_PLAN_INVALID"
    _require(isinstance(value, dict) and fields <= value.keys() <= fields | {"policy", "immutableInstances"}
             and type(value["schemaVersion"]) is int and value["schemaVersion"] == 1, definition)
    _require(value["goal"] in ("TARGETED_UPGRADE", "MONOREPO_TO_POLICY")
             and ("policy" in value) == (value["goal"] == "MONOREPO_TO_POLICY"), definition)
    _require(_KEY.fullmatch(value["sourceSnapshotKey"]) and _SHA.fullmatch(value["baselineLockSha256"]), definition)
    tools = value["toolchain"]
    _require(isinstance(tools, dict) and set(tools) == {"nodeSha256", "npmCliSha256"}
             and all(_SHA.fullmatch(item) for item in tools.values()), definition)
    registry = checked_registry(value["registry"])
    _require(registry and registry.startswith("https://"), "CAMPAIGN_REGISTRY_INVALID")
    checks = value["checks"]
    _require(isinstance(checks, list) and 1 <= len(checks) <= 64
             and all(isinstance(item, str) and 1 <= len(item) <= 4096 and item.strip() for item in checks), definition)
    for key, limit in (("heldOwners", 256), ("immutableInstances", 128)):
        items = value.get(key, [])
        _require(isinstance(items, list) and len(items) <= limit
                 and all(isinstance(item, str) and 1 <= len(item) <= 512 for item in items)
                 and len(set(items)) == len(items), definition)
    cohorts = value["cohorts"]
    _require(isinstance(cohorts, list) and 1 <= len(cohorts) <= 32, definition)
    ids = {"baseline"}
    for row in cohorts:
        _require(isinstance(row, dict) and {"id", "changes"} <= row.keys() <= {"id", "changes", "sourceRepairs"}
                 and _COHORT.fullmatch(row["id"]) and row["id"] not in ids, definition)
        ids.add(row["id"])
        validate_workspace_targets(row["changes"])
        keys = {_selector(item) for item in row["changes"]}
        _require(len(keys) == len(row["changes"]) and all(key[1] in _INSTALL_SECTIONS for key in keys), definition)
        _require(not any(key[0] in value["heldOwners"] for key in keys), "CAMPAIGN_HELD_OWNER_SELECTED")
        repairs = row.get("sourceRepairs", [])
        _require(isinstance(repairs, list) and len(repairs) <= 64, definition)
    policy = {"policy": validate_workspace_policy(value["policy"])} if "policy" in value else {}
    return {**value, **policy, "registry": registry}


def _cohort(state):
    ordinal = len(state["checkpoints"])
    if ordinal == 0:
        return _BASELINE
    sequence = state["plan"]["cohorts"]
    return sequence[ordinal - 1] if ordinal <= len(sequence) else None


def _checkpoint(state):
    return state["checkpoints"][-1] if state["checkpoints"] else None


def _base_id(state):
    return (_checkpoint(state) or {}).get("checkpointId", "initial")


def _save(root, state):
    from verification_stage_checkpoint import write_atomic

    write_atomic(_plain_under(root / "state.json", root),
                 {"state": state, "sha256": canonical_digest(state)})


def _load(root):
    path = root / "state.json"
    _require(path.is_file(), "CAMPAIGN_NOT_FOUND")
    envelope = _json(_read(path, root, 4 * 1024 * 1024))
    state = envelope["state"]
    bad = "CAMPAIGN_STATE_CHANGED"
    _require(envelope["sha256"] == canonical_digest(state) and state["schemaVersion"] == 1
             and state["planDigest"] == canonical_digest(state["plan"]) and _KEY.fullmatch(state["campaignId"])
             and state["phase"] in _PHASES and state["statePathDigest"] == canonical_digest(str(root)), bad)
    parent = "initial"
    sequence = [_BASELINE, *state["plan"]["cohorts"]]
    _require(len(state["checkpoints"]) <= len(sequence), bad)
    for checkpoint, cohort in zip(state["checkpoints"], sequence):
        evidence = {key: value for key, value in checkpoint.items() if key != "checkpointId"}
        _require(checkpoint["checkpointId"] == canonical_digest(evidence) and _KEY.fullmatch(checkpoint["attemptId"])
                 and checkpoint["parentCheckpointId"] == parent and checkpoint["cohortId"] == cohort["id"]
                 and checkpoint["campaignId"] == state["campaignId"] and checkpoint["planDigest"] == state["planDigest"],
                 bad)
        parent = checkpoint["checkpointId"]
    attempt_id, prepared = state["attemptId"], state["prepared"]
    _require(attempt_id is None or _KEY.fullmatch(attempt_id), bad)
    _require((state["phase"] in {"PREPARED", "VERIFYING"}) == (prepared is not None), bad)
    if prepared:
        evidence = {key: value for key, value in prepared.items() if key != "sha256"}
        _require(prepared["sha256"] == canonical_digest(evidence) and prepared["attemptId"] == attempt_id
                 and prepared["checkpointId"] == parent and prepared["cohortId"] == _cohort(state)["id"]
                 and prepared["campaignId"] == state["campaignId"] and prepared["planDigest"] == state["planDigest"],
                 bad)
    return state


def _status(state):
    next_cohort = _cohort(state)
    return {"ok": True, "campaignId": state["campaignId"], "planDigest": state["planDigest"],
            "phase": state["phase"], "stopReason": state["stopReason"], "activeCheckpoint": _checkpoint(state),
            "checkpointIdentity": _base_id(state), "baselineVerified": bool(state["checkpoints"]),
            "acceptedCohorts": max(0, len(state["checkpoints"]) - 1), "cohortCount": len(state["plan"]["cohorts"]),
            "nextCohort": next_cohort["id"] if next_cohort else None, "prepared": state.get("prepared"),
            "finalPolicy": (_checkpoint(state) or {}).get("finalPolicy", "NOT_ASSESSED"),
            "liveCheckoutWritten": False}


class _Budget:
    def __init__(self, seconds):
        _require(1 <= seconds <= 900, "CAMPAIGN_DEADLINE_INVALID")
        self.deadline = time.monotonic() + seconds

    def remaining(self):
        result = self.deadline - time.monotonic()
        _require(result > 0, "CAMPAIGN_DEADLINE_EXCEEDED")
        return result


def _check_initial(project, plan):
    inventory = observe_npm_workspace(project)
    owners = {row["owner"] for row in inventory["owners"]}
    internal = {row["name"] for row in inventory["owners"] if row["owner"] != "."}
    _require(set(plan["heldOwners"]) <= owners, "CAMPAIGN_HELD_OWNER_UNKNOWN")
    versions = {_selector(row): row["declaredSpec"] for row in inventory["declarations"]}
    for cohort in plan["cohorts"]:
        for row in cohort["changes"]:
            key = _selector(row)
            _require(key in versions and versions[key] == row["fromSpec"] and key[2] not in internal,
                     "CAMPAIGN_COHORT_PREIMAGE_MISMATCH")
            versions[key] = row["toVersion"]


def _assert_delivery_binding(proof, checkpoint, parent_key, request):
    policy = request["goal"] == "MONOREPO_TO_POLICY" and checkpoint["cohortId"] == request["cohorts"][-1]["id"]
    expected = {
        "schemaVersion": 1, "status": "POLICY_WORKSPACE_SOURCE_DELIVERED" if policy else "TARGETED_WORKSPACE_SOURCE_DELIVERED",
        "finalPolicy": "PASS" if policy else "NOT_ASSESSED", "sourceSnapshotDirectory": "verified-source",
        "baselineSourceSnapshotKey": parent_key, "sourceSnapshotKey": checkpoint["sourceSnapshotKey"],
        "deliveredSourceSnapshotKey": checkpoint["sourceSnapshotKey"], "lockSha256": checkpoint["lockSha256"],
        "resolverIdentitySha256": checkpoint["resolverIdentitySha256"], "toolchain": request["toolchain"],
        "profileSha256": checkpoint["profileSha256"], "verificationReceiptSha256": checkpoint["verificationReceiptSha256"],
        "attemptId": checkpoint["verificationAttemptId"], "admissionSha256": checkpoint["admissionSha256"],
        "physicalTreeSha256": checkpoint["physicalTreeSha256"], "checkCount": len(request["checks"]),
        "installation": "FRESH_COLD_FROZEN_INSTALL_OBSERVED", "applyAuthorized": False, "fullAcceptance": False,
    }
    _require(isinstance(proof, dict) and expected.keys() <= proof.keys()
             and canonical_digest({key: proof[key] for key in expected}) == canonical_digest(expected),
             "CAMPAIGN_DELIVERY_BINDING_MISMATCH")
    if policy:
        _require(proof.get("policyEvidence", {}).get("policySha256") == canonical_digest(request["policy"]),
                 "CAMPAIGN_DELIVERY_BINDING_MISMATCH")


def _open_bound_source(root, snapshot_path, expected_key, expected_lock, budget, *, as_snapshot=False):
    from source_snapshot import open_source_snapshot
    from verification_source_closure import require_complete_source_policy

    snapshot_path = _plain_under(snapshot_path, root)
    _plain_under(snapshot_path / "manifest.json", root)
    _plain_under(snapshot_path / "tree", root)
    snapshot = open_source_snapshot(snapshot_path, expected_key=expected_key, timeout_seconds=budget.remaining())
    require_complete_source_policy(snapshot.input_policy)
    _require(snapshot.project_relative == Path(".")
             and _sha(_read(snapshot.root / "package-lock.json", root)) == expected_lock,
             "CAMPAIGN_CHECKPOINT_SOURCE_CHANGED")
    return snapshot if as_snapshot else snapshot.root


def _source(root, state, budget, *, as_snapshot=False):
    request = state["plan"]
    _require(workspace_toolchain() == request["toolchain"], "CAMPAIGN_TOOLCHAIN_CHANGED")
    current = _checkpoint(state)
    if not current:
        return _open_bound_source(root, root / "baseline", request["sourceSnapshotKey"],
                                  request["baselineLockSha256"], budget, as_snapshot=as_snapshot)
    delivery = _plain_under(root / "attempts" / current["attemptId"] / "delivery", root)
    raw = _read(delivery / "receipt.json", root)
    _require(_sha(raw) == current["deliverySha256"], "CAMPAIGN_CHECKPOINT_RECEIPT_CHANGED")
    parent = state["checkpoints"][-2] if len(state["checkpoints"]) > 1 else request
    _assert_delivery_binding(_json(raw), current, parent["sourceSnapshotKey"], request)
    return _open_bound_source(root, delivery / "verified-source", current["sourceSnapshotKey"],
                              current["lockSha256"], budget, as_snapshot=as_snapshot)


def _begin(args, budget):
    from source_snapshot import (
        _tree_object_identity, persist_source_snapshot, source_snapshot_fingerprint, verification_source_snapshot_scope,
    )
    from source_snapshot_storage import prefer_snapshot_parent

    project, root = _directory(args.project), args.state.absolute()
    original_identity = _tree_object_identity(project)
    _require(original_identity is not None, "CAMPAIGN_BASELINE_SOURCE_UNPROVEN")
    parent = _directory(root.parent)
    _plain_under(root, parent)
    _disjoint(project, root)
    _require(not root.exists(), "CAMPAIGN_STATE_EXISTS")
    request = args.plan.absolute()
    plan_bytes = _read(request, request.parent, 1024 * 1024)
    _require(_sha(plan_bytes) == args.expected_plan_sha256, "CAMPAIGN_PLAN_APPROVAL_MISMATCH")
    plan = _plan(_json(plan_bytes))
    _require(plan["toolchain"] == workspace_toolchain(), "CAMPAIGN_TOOLCHAIN_CHANGED")
    state = {"schemaVersion": 1, "projectPath": str(project), "campaignId": uuid.uuid4().hex,
             "statePathDigest": canonical_digest(str(root)),
             "plan": plan, "planDigest": canonical_digest(plan), "phase": "READY", "stopReason": None,
             "attemptId": None, "prepared": None, "checkpoints": []}
    with tempfile.TemporaryDirectory(prefix=".deploom-campaign-", dir=parent) as directory:
        staging = Path(directory) / "campaign"
        staging.mkdir()
        with prefer_snapshot_parent(staging), verification_source_snapshot_scope(
            project, timeout_seconds=budget.remaining(), strict_cleanup=True
        ) as snapshot:
            _require(snapshot.key == plan["sourceSnapshotKey"] and snapshot.capture_root == project,
                     "CAMPAIGN_BASELINE_SOURCE_MISMATCH")
            persist_source_snapshot(snapshot, staging / "baseline", timeout_seconds=budget.remaining())
            _check_initial(_source(staging, state, budget), plan)
        _save(staging, state)
        # The live watcher uses a Windows write barrier. Re-read the full live
        # manifest instead, without a memo or a sentinel in the user's tree.
        _require(_tree_object_identity(project) == original_identity
                 and source_snapshot_fingerprint(project, remaining_budget=budget.remaining) == plan["sourceSnapshotKey"]
                 and _directory(project) == project and _tree_object_identity(project) == original_identity,
                 "CAMPAIGN_BASELINE_SOURCE_CHANGED")
        _require(not root.exists(), "CAMPAIGN_STATE_EXISTS")
        staging.rename(root)
    return _status(state)


def _cache(args, root, state):
    cache = _directory(args.cache)
    _disjoint(root, cache)
    _disjoint(Path(state["projectPath"]), cache)
    return cache


_UNBOUND_NPMRC = object()


def _resolve_cohort(base, artifacts, plan, cohort, cache, budget, *, strict_deadline=False,
                    expected_npmrc_sha256=_UNBOUND_NPMRC):
    from resolution_inventory import npm_lock_resolved_instance
    from workspace_npm_obligations import supported_workspace_npmrc
    from workspace_npm_preflight import run_workspace_npm_preflight

    def preflight(_inventory, rows, packages, inputs):
        changes = {_selector(row): row for row in cohort["changes"]}
        assignment = {}
        for row in rows:
            key = _selector(row)
            if key[1] not in _INSTALL_SECTIONS:
                continue
            actual = npm_lock_resolved_instance(packages, key[2], "" if key[0] == "." else key[0])
            _require(actual is not None, "CAMPAIGN_BASELINE_RESOLUTION_UNPROVEN")
            target = changes.get(key)
            if target:
                _require(row["declaredSpec"] == target["fromSpec"] and actual[1] != target["toVersion"],
                         "CAMPAIGN_COHORT_PREIMAGE_MISMATCH")
            assignment[key] = target["toVersion"] if target else actual[1]
        _require(changes.keys() <= assignment.keys(), "CAMPAIGN_COHORT_PREIMAGE_MISMATCH")
        manifests = {Path(path).parent.as_posix(): raw for path, raw in inputs.items() if path.endswith("package.json")}
        configs = {path: raw for path, raw in inputs.items() if path.endswith(".npmrc")}
        _require(not configs or set(configs) == {".npmrc"} and supported_workspace_npmrc(configs[".npmrc"]),
                 "CAMPAIGN_NPMRC_UNSUPPORTED")
        return manifests, inputs["package-lock.json"], assignment, frozenset(changes), configs.get(".npmrc")

    manifests, lock, assignment, mutable, config = observe_npm_workspace(base, plan_snapshot=preflight)
    if expected_npmrc_sha256 is not _UNBOUND_NPMRC:
        _require((_sha(config) if config is not None else None) == expected_npmrc_sha256,
                 "WORKSPACE_PATH_RESOLVER_IDENTITY_DRIFT")
    remaining = budget.remaining()
    deadline_options = {}
    if strict_deadline:
        _require(remaining >= 1, "CAMPAIGN_DEADLINE_EXCEEDED")
        deadline_options["deadline_monotonic"] = budget.deadline
    return run_workspace_npm_preflight(
        manifests, lock, assignment, mutable, artifacts=artifacts, cache=cache,
        registry=plan["registry"], timeout_seconds=max(1, min(60, int(remaining))),
        immutable_instances=frozenset(plan.get("immutableInstances", [])), root_npmrc=config,
        **deadline_options,
    )



def _native_resolver(base, attempt, state, cohort, cache, budget):
    result = _resolve_cohort(base, attempt / "native", state["plan"], cohort, cache, budget)
    _require(result["status"] == "RESOLUTION_PASSED", result["code"])
    directory = _plain_under(Path(result["workspace"]), attempt / "native")
    directory.rename(attempt / "resolver")


def _receipt_plan(base, attempt, source, root):
    from deploom_mcp.workspace_acceptance import _candidate_manifests
    from workspace_npm_obligations import compile_npm_workspace_obligations

    resolver = _json(_read(attempt / "resolver" / "receipt.json", root))
    lock = _read(attempt / "resolver" / "package-lock.json", root)
    plan = compile_npm_workspace_obligations(_read(base / "package-lock.json", root), lock,
                                             _candidate_manifests(source, resolver), resolver)
    return resolver, plan


def _prepared_files(base, attempt, root, state, cohort, args):
    resolver, plan = _receipt_plan(base, attempt, attempt / "resolver", root)
    identity = resolver["identity"]
    held = set(state["plan"]["heldOwners"])
    requested = {_selector(row): row["toVersion"] for row in cohort["changes"]}
    assigned = {tuple(row[:3]): row[3] for row in identity["assignment"]}
    _require(plan["resolverToolchain"] == state["plan"]["toolchain"], "CAMPAIGN_TOOLCHAIN_CHANGED")
    _require({tuple(key) for key in identity["mutable"]} == requested.keys()
             and all(assigned.get(key) == version for key, version in requested.items())
             and identity["reauthor"] is None
             and all(identity["sourceManifestSha256"][owner] == identity["candidateManifestSha256"][owner] for owner in held),
             "CAMPAIGN_HELD_OR_FOREIGN_DECLARATION")
    files = _authorized_files(resolver, plan, cohort.get("sourceRepairs", []))
    _require(cohort != _BASELINE or all(old == new for old, new in files.values()), "CAMPAIGN_BASELINE_LOCK_DRIFT")
    repairs = {row["path"] for row in cohort.get("sourceRepairs", [])}
    owners = sorted(identity["sourceManifestSha256"], key=len, reverse=True)
    for name in repairs:
        owner = next((owner for owner in owners if name.casefold().startswith(owner.casefold() + "/")), ".")
        _require(owner not in held, "CAMPAIGN_HELD_OWNER_SELECTED")
    _require(bool(args.repairs_dir) == bool(repairs), "CAMPAIGN_SOURCE_REPAIRS_INPUT_REQUIRED")
    if repairs:
        repairs_dir = _directory(args.repairs_dir)
        _disjoint(repairs_dir, root)
    result = []
    for name, (before, after) in files.items():
        original = _read(base / name, root)
        _require(_sha(original) == before, "CAMPAIGN_CANDIDATE_PREIMAGE_CHANGED")
        if before != after:
            owner = repairs_dir if name in repairs else attempt / "resolver"
            raw = _read(owner / name, owner)
            _require(_sha(raw) == after, "CAMPAIGN_CANDIDATE_POSTIMAGE_CHANGED")
            result.append((name, raw))
    return plan, result


def _prepare(root, state, args, base, budget):
    from source_snapshot import materialize_source_for_verification, source_snapshot_fingerprint

    cohort = _cohort(state)
    _require(state["phase"] == "READY" and cohort and args.cohort == cohort["id"], "CAMPAIGN_COHORT_NOT_NEXT")
    cache = _cache(args, root, state)
    attempt_id = uuid.uuid4().hex
    attempt = _plain_under(root / "attempts" / attempt_id, root)
    state.update(phase="PREPARING", attemptId=attempt_id, stopReason=None)
    _save(root, state)
    attempt.mkdir(parents=True)
    _native_resolver(base, attempt, state, cohort, cache, budget)
    plan, updates = _prepared_files(base, attempt, root, state, cohort, args)
    trial, snapshot, _ = materialize_source_for_verification(base, attempt / "project", timeout_seconds=budget.remaining())
    _require(snapshot.key == (_checkpoint(state) or state["plan"])["sourceSnapshotKey"],
             "CAMPAIGN_BASELINE_SOURCE_MISMATCH")
    _write_exact_files(trial, updates)
    prepared = {"attemptId": attempt_id, "cohortId": cohort["id"], "checkpointId": _base_id(state),
                "campaignId": state["campaignId"], "planDigest": state["planDigest"],
                "sourceSnapshotKey": source_snapshot_fingerprint(trial, remaining_budget=budget.remaining),
                "lockSha256": plan["approvedLockSha256"], "resolverIdentitySha256": plan["resolverIdentitySha256"]}
    state.update(phase="PREPARED", prepared={**prepared, "sha256": canonical_digest(prepared)})
    _save(root, state)


def _advance(root, state, args, base, budget):
    from materialized_workspace_verifier import verify_current_workspace
    from source_snapshot import source_snapshot_fingerprint

    prepared = state["prepared"]
    _require(state["phase"] == "PREPARED" and prepared and args.approve == prepared["sha256"],
             "CAMPAIGN_PREPARATION_APPROVAL_MISMATCH")
    cohort, request = _cohort(state), state["plan"]
    attempt = _plain_under(root / "attempts" / state["attemptId"], root)
    trial = _plain_under(attempt / "project", root)
    cache = _cache(args, root, state)
    policy_stage = request["goal"] == "MONOREPO_TO_POLICY" and len(state["checkpoints"]) == len(request["cohorts"])
    _require(bool(args.audit_report and args.audit_sha256) == policy_stage
             and (bool(args.audit_report) == bool(args.audit_sha256)), "CAMPAIGN_POLICY_EVIDENCE_REQUIRED")
    state.update(phase="VERIFYING", stopReason=None)
    _save(root, state)
    resolver, plan = _receipt_plan(base, attempt, trial, root)
    _require(plan["resolverToolchain"] == request["toolchain"]
             and plan["approvedLockSha256"] == prepared["lockSha256"]
             and plan["resolverIdentitySha256"] == prepared["resolverIdentitySha256"]
             and _sha(_read(trial / "package-lock.json", root)) == prepared["lockSha256"]
             and source_snapshot_fingerprint(trial, remaining_budget=budget.remaining) == prepared["sourceSnapshotKey"],
             "CAMPAIGN_PREPARED_BYTES_CHANGED")
    policy = None
    if policy_stage:
        from verification_stage_checkpoint import write_atomic

        policy_path = _plain_under(attempt / "policy.json", root)
        write_atomic(policy_path, request["policy"])
        policy = load_delivery_policy(args.audit_report, args.audit_sha256, policy_path, plan)
    commands = request["checks"]
    profile = workspace_verification_profile(plan, commands, True)
    admission = workspace_verification_admission(trial, prepared["sourceSnapshotKey"], plan, profile)
    verification = attempt / "verification.json"
    receipt = run_workspace_attempt(
        verification, trial, source_key=prepared["sourceSnapshotKey"], plan=plan, commands=commands, install=True,
        verify=lambda profile: verify_current_workspace(
            trial, expected_source_key=prepared["sourceSnapshotKey"], dependency_plan=plan, commands=commands,
            cache_dir=cache, deadline=time.time() + budget.remaining(), final_profile_digest=profile, materialize=True,
            workspace_registry=request["registry"],
        ),
    )
    _require(receipt["status"] == "CURRENT_WORKSPACE_PROFILE_OBSERVED", receipt.get("error", "CAMPAIGN_CHECK_UNPROVEN"))
    verification_digest = canonical_digest(receipt)
    _require(receipt.get("verificationAdmissionSha256") == canonical_digest(admission)
             and _KEY.fullmatch(receipt.get("verificationAttemptId", "")), "CAMPAIGN_VERIFICATION_BINDING_MISMATCH")
    parent_key = (_checkpoint(state) or request)["sourceSnapshotKey"]
    delivery = _plain_under(attempt / "delivery", root)
    proof = deliver_workspace_source(
        delivery, base, trial, baseline_key=parent_key,
        source_key=prepared["sourceSnapshotKey"], plan=plan, resolver=resolver, commands=commands,
        attempt_receipt=verification, expected_receipt_sha256=verification_digest,
        source_repairs=cohort.get("sourceRepairs", []), seconds=budget.remaining(), policy_evidence=policy,
    )
    raw = _read(delivery / "receipt.json", root)
    persisted = _json(raw)
    _require(canonical_digest(persisted) == canonical_digest(proof), "CAMPAIGN_DELIVERY_RECEIPT_CHANGED")
    checkpoint = {key: prepared[key] for key in ("attemptId", "cohortId", "sourceSnapshotKey", "lockSha256",
                                                 "resolverIdentitySha256", "campaignId", "planDigest")}
    checkpoint.update(parentCheckpointId=_base_id(state), profileSha256=canonical_digest(profile),
                      deliverySha256=_sha(raw), verificationReceiptSha256=verification_digest,
                      verificationAttemptId=receipt["verificationAttemptId"], admissionSha256=canonical_digest(admission),
                      physicalTreeSha256=receipt["materializedDependencyObligations"]["materializedTreeObservationDigest"],
                      relativeSource=(delivery / "verified-source" / "tree").relative_to(root).as_posix(),
                      finalPolicy="PASS" if policy_stage else "NOT_ASSESSED", checkCount=len(commands))
    _assert_delivery_binding(persisted, checkpoint, parent_key, request)
    _open_bound_source(root, delivery / "verified-source", checkpoint["sourceSnapshotKey"], checkpoint["lockSha256"], budget)
    state["checkpoints"].append({**checkpoint, "checkpointId": canonical_digest(checkpoint)})
    state.update(phase="READY" if _cohort(state) else "COMPLETE", prepared=None, attemptId=None)
    _save(root, state)


def _admit_command(root, args):
    state = _load(root)
    project = Path(state["projectPath"])
    _plain_under(project, project)
    _disjoint(project, root)
    if args.campaign_operation != "status":
        _require(args.campaign_id == state["campaignId"] and args.expect_checkpoint == _base_id(state)
                 and args.plan_digest == state["planDigest"], "CAMPAIGN_CONTINUATION_IDENTITY_MISMATCH")
    return state


def _command(root, args, budget):
    from run_writer_lock import acquire, release

    admitted = _admit_command(root, args)
    _plain_under(root.with_name("." + root.name + ".writer-lock"), root.parent)
    writer = _plain_under(root / "writer.json", root)
    operation = args.campaign_operation
    try:
        lease = acquire(writer, "npm-workspace-campaign", lambda: False,
                        timeout=0 if operation == "status" else min(3, budget.remaining()))
    except TimeoutError:
        if operation == "status":
            return {**_status(_admit_command(root, args)), "writerBusy": True}
        raise
    try:
        state = _admit_command(root, args)
        _require((admitted["campaignId"], admitted["planDigest"]) == (state["campaignId"], state["planDigest"]),
                 "CAMPAIGN_CONTINUATION_IDENTITY_MISMATCH")
        if state["phase"] in _IN_FLIGHT:
            state.update(phase="PAUSED", stopReason="CAMPAIGN_OPERATION_INTERRUPTED", prepared=None)
            _save(root, state)
        if operation == "status":
            return _status(state)
        try:
            base = _source(root, state, budget)
            if operation == "pause":
                _require(state["phase"] in {"READY", "PREPARED"}, "CAMPAIGN_CANNOT_PAUSE")
                state.update(phase="PAUSED", stopReason="USER_PAUSED", prepared=None)
                _save(root, state)
            elif operation == "resume":
                _require(state["phase"] == "PAUSED", "CAMPAIGN_CANNOT_RESUME")
                state.update(phase="READY", stopReason=None, prepared=None, attemptId=None)
                _save(root, state)
            elif operation == "prepare":
                _prepare(root, state, args, base, budget)
            else:
                _advance(root, state, args, base, budget)
        except (AuditError, KeyboardInterrupt, KeyError, OSError, RuntimeError, TypeError, ValueError) as exc:
            disk = _load(root)
            code = _reason(exc)
            if disk["phase"] in _IN_FLIGHT:
                disk.update(phase="PAUSED", stopReason=code, prepared=None)
                _save(root, disk)
            return {**_status(disk), "ok": False, "error": {"code": code}}
        return _status(state)
    finally:
        release(writer, lease)


def _reason(exc):
    if isinstance(exc, KeyboardInterrupt):
        return "CAMPAIGN_OPERATION_INTERRUPTED"
    if isinstance(exc, TimeoutError) and str(exc).startswith("RUN_LOCK_BUSY:"):
        return "CAMPAIGN_OPERATION_RUNNING"
    if isinstance(exc, GoalContractError):
        return exc.code
    if isinstance(exc, AuditError):
        return "CAMPAIGN_AUDIT_OR_REGISTRY_UNPROVEN"
    token = str(exc).partition(":")[0]
    return token if re.fullmatch("[A-Z][A-Z_0-9]{2,99}", token) else "CAMPAIGN_INPUT_OR_OPERATION_UNPROVEN"


def add_campaign_parser(commands):
    campaign = commands.add_parser("campaign", help="Run a locally approved, checkpointed npm workspace campaign")
    modes = campaign.add_subparsers(dest="campaign_operation", required=True)
    begin = modes.add_parser("begin", help="Capture the approved baseline and cohort sequence")
    begin.add_argument("project", type=Path)
    begin.add_argument("state", type=Path)
    begin.add_argument("plan", type=Path)
    begin.add_argument("--expected-plan-sha256", required=True)
    status = modes.add_parser("status", help="Read progress and any durable stop reason")
    status.add_argument("state", type=Path)
    for name, description in (
        ("prepare", "Resolve and stage the next exact cohort without running checks"),
        ("advance", "Verify the approved preparation and accept its isolated source"),
        ("pause", "Pause at the current accepted checkpoint"),
        ("resume", "Resume from the exact accepted checkpoint"),
    ):
        command = modes.add_parser(name, help=description)
        command.add_argument("state", type=Path)
        command.add_argument("--campaign-id", required=True)
        command.add_argument("--expect-checkpoint", required=True)
        command.add_argument("--plan-digest", required=True)
        if name in {"prepare", "advance"}:
            command.add_argument("--cache", type=Path, required=True)
        if name == "prepare":
            command.add_argument("--cohort", required=True)
            command.add_argument("--repairs-dir", type=Path)
        if name == "advance":
            command.add_argument("--approve", required=True, help="Exact preparation SHA-256 from prepare")
            command.add_argument("--audit-report", type=Path)
            command.add_argument("--audit-sha256")
    for parser in modes.choices.values():
        parser.add_argument("--deadline-seconds", type=int, default=180)


def campaign_command(args):
    try:
        _core()
        from source_snapshot_storage import prefer_snapshot_parent

        budget = _Budget(args.deadline_seconds)
        if args.campaign_operation == "begin":
            result = _begin(args, budget)
        else:
            root = _directory(args.state)
            with prefer_snapshot_parent(root):
                result = _command(root, args, budget)
    except (AuditError, ImportError, KeyboardInterrupt, KeyError, OSError, RuntimeError, TypeError, ValueError) as exc:
        result = {"ok": False, "error": {"code": _reason(exc)}}
    print(json.dumps(result, ensure_ascii=True, separators=(",", ":")))
    return 0 if result["ok"] else 1
