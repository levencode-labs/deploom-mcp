"""Host-local history of accepted npm workspace checkpoints."""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import uuid

from deploom_mcp import workspace_campaign as campaign
from deploom_mcp.goal_contract import GoalContractError, canonical_digest
from deploom_mcp.host_evidence_policy import private_package
from deploom_mcp.migration_sources import digest, encoded
from deploom_mcp.shared_knowledge_batch import lookup_batch
from deploom_mcp.workspace_input_io import bound_directory
from deploom_mcp.workspace_inventory import _read_bytes, observe_npm_workspace, propose_workspace_targets

_LIMIT = 256
_BYTES = 65_536
_ENTRY = re.compile(r"[a-f0-9]{64}[.]json")
_VERSION = re.compile(r"[0-9]+[.][0-9]+[.][0-9]+")


@contextmanager
def _catalog(path, *excluded, writes=False):
    root = campaign._directory(path)
    for other in excluded:
        campaign._disjoint(root, other)
    if os.name == "nt":
        import ctypes
        campaign._require(ctypes.windll.kernel32.GetDriveTypeW(str(root.anchor)) == 3,
                          "EXPERIENCE_LOCAL_STORE_REQUIRED")
    with bound_directory(Path(root.anchor), root, share_child_writes=writes) as binding:
        yield binding


def _names(binding):
    directory = binding.path if os.name == "nt" else binding.fd
    names = []
    with os.scandir(directory) as entries:
        for position, entry in enumerate(entries):
            campaign._require(position < _LIMIT * 4, "EXPERIENCE_CATALOG_LIMIT")
            if _ENTRY.fullmatch(entry.name):
                names.append(entry.name)
                campaign._require(len(names) <= _LIMIT, "EXPERIENCE_CATALOG_LIMIT")
    return sorted(names)


def _entry(binding, name):
    raw = _read_bytes(binding.path / name, _BYTES, parent_binding=binding)
    campaign._require(digest(raw) + ".json" == name, "EXPERIENCE_ENTRY_CHANGED")
    record = campaign._json(raw)
    campaign._require(record["schemaVersion"] == 1 and record["authority"] == "HOST_LOCAL_ADVISORY_ONLY",
                      "EXPERIENCE_ENTRY_INVALID")
    return record


def _publish(binding, data):
    raw = encoded(data)
    campaign._require(len(raw) <= _BYTES and len(_names(binding)) < _LIMIT, "EXPERIENCE_CATALOG_LIMIT")
    name = digest(raw) + ".json"
    temporary = ".entry-" + uuid.uuid4().hex + ".tmp"
    if os.name == "nt":
        target, staged = binding.path / name, binding.path / temporary
        open_args = {}
        link = lambda: os.rename(staged, target)
    else:
        staged = temporary
        open_args = {"dir_fd": binding.fd}
        link = lambda: os.link(staged, name, src_dir_fd=binding.fd, dst_dir_fd=binding.fd, follow_symlinks=False)
    fd = os.open(staged, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600, **open_args)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        try:
            link()
        except FileExistsError:
            campaign._require(_entry(binding, name) == data, "EXPERIENCE_ENTRY_CHANGED")
    finally:
        try:
            os.unlink(staged, **open_args)
        except FileNotFoundError:
            pass
    return name[:-5]


def remember(args, budget):
    root = campaign._directory(args.campaign)
    state = campaign._load(root)
    checkpoint = campaign._checkpoint(state)
    campaign._require(len(state["checkpoints"]) >= 2 and checkpoint["checkpointId"] == args.expect_checkpoint
                      and state["campaignId"] == args.campaign_id and state["planDigest"] == args.plan_digest,
                      "EXPERIENCE_CHECKPOINT_IDENTITY_MISMATCH")
    campaign._require(1 <= args.expires_days <= 90, "EXPERIENCE_EXPIRY_INVALID")
    plan, previous = state["plan"], state["checkpoints"][-2]
    cohort = plan["cohorts"][len(state["checkpoints"]) - 2]
    source = campaign._source(root, state, budget)
    verification = campaign._json(campaign._read(root / "attempts" / checkpoint["attemptId"] / "verification.json", root))
    campaign._require(canonical_digest(verification) == checkpoint["verificationReceiptSha256"]
                      and verification["status"] == "CURRENT_WORKSPACE_PROFILE_OBSERVED",
                      "EXPERIENCE_VERIFICATION_RECEIPT_CHANGED")
    observed = observe_npm_workspace(source)
    parent = campaign._source(root, {**state, "checkpoints": state["checkpoints"][:-1]}, budget)
    previous_inventory = observe_npm_workspace(parent)
    propose_workspace_targets(parent, previous_inventory["inventoryDigest"], cohort["changes"])
    # The catalog carries the staged source proof and its exact predecessor, never check commands or source bytes.
    now = datetime.now(timezone.utc).replace(microsecond=0)
    entry = {"schemaVersion": 1, "authority": "HOST_LOCAL_ADVISORY_ONLY",
             "recordedAt": now.isoformat(), "expiresAt": (now + timedelta(days=args.expires_days)).isoformat(),
             "campaignId": state["campaignId"], "planDigest": state["planDigest"],
             "checkpointId": checkpoint["checkpointId"], "parentCheckpointId": previous["checkpointId"],
             "fromSourceKey": previous["sourceSnapshotKey"], "fromLockSha256": previous["lockSha256"],
             "toSourceKey": checkpoint["sourceSnapshotKey"], "toLockSha256": checkpoint["lockSha256"],
             "toInventoryDigest": observed["inventoryDigest"], "toolchain": plan["toolchain"],
             "registrySha256": canonical_digest(plan["registry"]), "heldOwnersDigest": canonical_digest(plan["heldOwners"]),
             "checkProfileSha256": checkpoint["profileSha256"],
             "verificationReceiptSha256": checkpoint["verificationReceiptSha256"],
             "deliverySha256": checkpoint["deliverySha256"], "recipeSha256": canonical_digest(cohort.get("sourceRepairs", [])),
             "targets": cohort["changes"]}
    with _catalog(args.catalog, root, Path(state["projectPath"]), writes=True) as binding:
        campaign._require(campaign._load(root) == state, "EXPERIENCE_CAMPAIGN_CHANGED")
        budget.remaining()
        entry_id = _publish(binding, entry)
    return {"ok": True, "status": "HOST_LOCAL_OBSERVATION_RECORDED", "entryId": entry_id,
            "checkpointId": entry["checkpointId"], "expiresAt": entry["expiresAt"], "applyAuthorized": False}


def _observe_entry(row, *, source, lock, toolchain, now):
    expiry = datetime.fromisoformat(row["expiresAt"])
    recorded = datetime.fromisoformat(row["recordedAt"])
    campaign._require(expiry.tzinfo is not None and recorded.tzinfo is not None
                      and timedelta(0) < expiry - recorded <= timedelta(days=90), "EXPERIENCE_EXPIRY_INVALID")
    differences = []
    for label, actual, expected in (("source", source, row["fromSourceKey"]),
                                    ("lock", lock, row["fromLockSha256"]),
                                    ("toolchain", toolchain, row["toolchain"])):
        if actual != expected:
            differences.append(label)
    if not recorded <= now < expiry:
        status, reason = "UNKNOWN", "HOST_LOCAL_OBSERVATION_STALE"
    elif differences:
        status, reason = "UNKNOWN", "RECIPIENT_IDENTITY_DIFFERS"
    else:
        status, reason = "HISTORICAL_CANDIDATE", "RECIPIENT_CHECKS_REQUIRED"
    return {"status": status, "reason": reason, "differingPredicates": differences}


def report(args, budget):
    from source_snapshot import source_snapshot_fingerprint

    project = campaign._directory(args.project)
    request = args.request.absolute()
    desired = campaign._json(campaign._read(request, request.parent, _BYTES))
    campaign._require(set(desired) == {"inventoryDigest", "targets"}, "EXPERIENCE_REPORT_REQUEST_INVALID")
    proposal = propose_workspace_targets(project, desired["inventoryDigest"], desired["targets"])
    source = source_snapshot_fingerprint(project, remaining_budget=budget.remaining)
    lock = digest(_read_bytes(project / "package-lock.json", 32 * 1024 * 1024, root=project))
    identity = campaign.workspace_toolchain()
    now = datetime.now(timezone.utc)
    with _catalog(args.catalog, project) as binding:
        records = [(name[:-5], _entry(binding, name)) for name in _names(binding)]
    results = []
    for target in proposal["targets"]:
        candidates = []
        for name, entry in records:
            if target in entry["targets"]:
                fact = _observe_entry(entry, source=source, lock=lock, toolchain=identity, now=now)
                candidates.append({"entryId": name, **fact, "checkpointId": entry["checkpointId"],
                                   "expiresAt": entry["expiresAt"], "checkProfileSha256": entry["checkProfileSha256"],
                                   "recipeSha256": entry["recipeSha256"], "deliverySha256": entry["deliverySha256"]})
        candidates.sort(key=lambda row: (row["status"] == "HISTORICAL_CANDIDATE", row["expiresAt"], row["entryId"]), reverse=True)
        results.append({"target": target, "history": candidates[:8], "omittedHistory": max(0, len(candidates) - 8),
                        "status": "CHECK_REQUIRED" if candidates else "NO_LOCAL_OBSERVATION"})
    private_targets = [x for x in proposal["targets"] if private_package(x["name"]) and _VERSION.fullmatch(x["fromSpec"])]
    private_queries = [{"package": t["name"], "from_version": t["fromSpec"], "to_version": t["toVersion"],
                        "package_manager": "npm"} for t in private_targets[:32] if t["fromSpec"] != t["toVersion"]]
    private = lookup_batch(None, private_queries, project_path=str(project)) if private_queries else None
    campaign._require(observe_npm_workspace(project)["inventoryDigest"] == proposal["inventoryDigest"]
                      and source_snapshot_fingerprint(project, remaining_budget=budget.remaining) == source,
                      "EXPERIENCE_RECIPIENT_CHANGED")
    return {"ok": True, "status": "PREVENTIVE_REPORT", "authority": "HOST_LOCAL_ADVISORY_ONLY",
            "sourceSnapshotKey": source, "lockSha256": lock, "inventoryDigest": proposal["inventoryDigest"],
            "results": results, "privateKnowledge": private, "omittedPrivateQueries": max(0, len(private_targets) - 32),
            "requiresProjectVerification": True, "applyAuthorized": False}


def add_experience_parser(commands):
    parser = commands.add_parser("experience", help="record accepted local checkpoints and inspect a proposed dependency delta")
    verbs = parser.add_subparsers(dest="experience_action", required=True)
    learn = verbs.add_parser("remember")
    learn.add_argument("campaign", type=Path)
    learn.add_argument("--campaign-id", required=True)
    learn.add_argument("--plan-digest", required=True)
    learn.add_argument("--expect-checkpoint", required=True)
    learn.add_argument("--expires-days", type=int, default=30)
    inspect = verbs.add_parser("report")
    inspect.add_argument("project", type=Path)
    inspect.add_argument("request", type=Path)
    for sub in (learn, inspect):
        sub.add_argument("--catalog", type=Path, required=True)
        sub.add_argument("--deadline-seconds", type=int, default=60)


def experience_command(args):
    try:
        campaign._core()
        operation = remember if args.experience_action == "remember" else report
        result = operation(args, campaign._Budget(args.deadline_seconds))
    except GoalContractError as exc:
        result = {"ok": False, "error": {"code": exc.code}}
    except (ImportError, OSError, ValueError, KeyError, TypeError):
        result = {"ok": False, "error": {"code": "EXPERIENCE_INPUT_UNAVAILABLE"}}
    print(json.dumps(result, ensure_ascii=True, separators=(",", ":")))
    return 0 if result["ok"] else 1
