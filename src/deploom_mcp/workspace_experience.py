"""Host-local history of accepted npm workspace checkpoints."""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import errno
import json
import os
from pathlib import Path
import re
import time
import uuid

from deploom_mcp import workspace_campaign as campaign
from deploom_mcp.goal_contract import GoalContractError, canonical_digest
from deploom_mcp.host_evidence_policy import private_package
from deploom_mcp.migration_sources import digest, encoded
from deploom_mcp.shared_knowledge_batch import lookup_batch
from deploom_mcp.workspace_input_io import bound_directory, open_bound_file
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


@contextmanager
def _writer_lock(binding, budget):
    path = binding.path / ".experience-writer.lock"
    budget.remaining()
    target, kwargs = (path, {}) if os.name == "nt" else (path.name, {"dir_fd": binding.fd})
    try:
        os.close(os.open(target, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600, **kwargs))
    except FileExistsError:
        pass
    with open_bound_file(path, binding) as guard:
        fd = guard.fileno()
        campaign._require(os.fstat(fd).st_nlink == 1, "EXPERIENCE_WRITER_GUARD_INVALID")
        if os.name == "nt":
            import msvcrt

            def try_lock():
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            def try_lock():
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        while True:
            budget.remaining()
            try:
                try_lock()
                break
            except OSError as exc:
                if exc.errno not in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                    raise
                time.sleep(min(0.025, budget.remaining()))
        yield


def _publish(binding, data, budget):
    raw = encoded(data)
    campaign._require(len(raw) <= _BYTES, "EXPERIENCE_CATALOG_LIMIT")
    name = digest(raw) + ".json"
    with _writer_lock(binding, budget):
        names = _names(binding)
        if name in names:
            campaign._require(_entry(binding, name) == data, "EXPERIENCE_ENTRY_CHANGED")
        else:
            campaign._require(len(names) < _LIMIT, "EXPERIENCE_CATALOG_LIMIT")
            _write_entry(binding, data, raw, name)
    return name[:-5]


def _write_entry(binding, data, raw, name):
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


def _sealed_inventory(root, state, budget):
    from source_snapshot import SourceCaptureError, sealed_source_manifest_entries

    try:
        snapshot = campaign._source(root, state, budget, as_snapshot=True)
        entries = sealed_source_manifest_entries(snapshot)
    except SourceCaptureError as exc:
        raise GoalContractError("EXPERIENCE_CHECKPOINT_SOURCE_CHANGED") from exc
    pins = {os.path.normcase(row["path"]): row.get("sha256") for row in entries}
    code = "EXPERIENCE_CHECKPOINT_INVENTORY_CHANGED"
    campaign._require(len(pins) == len(entries)
                      and pins.get("package-lock.json") == campaign._checkpoint(state)["lockSha256"], code)

    def observe(inventory_digest, _declarations, _packages, inputs):
        configs = {os.path.normcase((Path(name).parent / ".npmrc").as_posix())
                   for name in inputs if Path(name).name == "package.json"}
        observed = {os.path.normcase(name): digest(raw) for name, raw in inputs.items()}
        campaign._require((configs & pins.keys()) <= observed.keys()
                          and all(pins.get(name) == sha for name, sha in observed.items()), code)
        return inventory_digest

    return snapshot.root, observe_npm_workspace(snapshot.root, plan_snapshot=observe)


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
    verification = campaign._json(campaign._read(root / "attempts" / checkpoint["attemptId"] / "verification.json", root))
    campaign._require(canonical_digest(verification) == checkpoint["verificationReceiptSha256"]
                      and verification["status"] == "CURRENT_WORKSPACE_PROFILE_OBSERVED",
                      "EXPERIENCE_VERIFICATION_RECEIPT_CHANGED")
    _, observed = _sealed_inventory(root, state, budget)
    parent, previous_inventory = _sealed_inventory(root, {**state, "checkpoints": state["checkpoints"][:-1]}, budget)
    propose_workspace_targets(parent, previous_inventory, cohort["changes"])
    # The catalog carries the staged source proof and its exact predecessor, never check commands or source bytes.
    now = datetime.now(timezone.utc).replace(microsecond=0)
    entry = {"schemaVersion": 1, "authority": "HOST_LOCAL_ADVISORY_ONLY",
             "recordedAt": now.isoformat(), "expiresAt": (now + timedelta(days=args.expires_days)).isoformat(),
             "campaignId": state["campaignId"], "planDigest": state["planDigest"],
             "checkpointId": checkpoint["checkpointId"], "parentCheckpointId": previous["checkpointId"],
             "fromSourceKey": previous["sourceSnapshotKey"], "fromLockSha256": previous["lockSha256"],
             "toSourceKey": checkpoint["sourceSnapshotKey"], "toLockSha256": checkpoint["lockSha256"],
             "toInventoryDigest": observed, "toolchain": plan["toolchain"],
             "registrySha256": canonical_digest(plan["registry"]), "heldOwnersDigest": canonical_digest(plan["heldOwners"]),
             "checkProfileSha256": checkpoint["profileSha256"],
             "verificationReceiptSha256": checkpoint["verificationReceiptSha256"],
             "deliverySha256": checkpoint["deliverySha256"], "recipeSha256": canonical_digest(cohort.get("sourceRepairs", [])),
             "targets": cohort["changes"]}
    with _catalog(args.catalog, root, Path(state["projectPath"]), writes=True) as binding:
        campaign._require(campaign._load(root) == state, "EXPERIENCE_CAMPAIGN_CHANGED")
        budget.remaining()
        entry_id = _publish(binding, entry, budget)
    return {"ok": True, "status": "HOST_LOCAL_OBSERVATION_RECORDED", "entryId": entry_id,
            "checkpointId": entry["checkpointId"], "expiresAt": entry["expiresAt"], "applyAuthorized": False}


def _observe_entry(row, *, source, lock, toolchain, now, cohort_matches=True):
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
    if not cohort_matches:
        differences.append("cohort")
    if not recorded <= now < expiry:
        status, reason = "UNKNOWN", "HOST_LOCAL_OBSERVATION_STALE"
    elif differences:
        status = "UNKNOWN"
        reason = "RECIPIENT_COHORT_DIFFERS" if not cohort_matches else "RECIPIENT_IDENTITY_DIFFERS"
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
    with _catalog(args.catalog, project) as binding:
        records = [(name[:-5], _entry(binding, name)) for name in _names(binding)]
    private_targets = [x for x in proposal["targets"] if private_package(x["name"]) and _VERSION.fullmatch(x["fromSpec"])]
    private_queries = [{"package": t["name"], "from_version": t["fromSpec"], "to_version": t["toVersion"],
                        "package_manager": "npm"} for t in private_targets[:32] if t["fromSpec"] != t["toVersion"]]
    private = lookup_batch(None, private_queries, project_path=str(project)) if private_queries else None
    campaign._require(observe_npm_workspace(project)["inventoryDigest"] == proposal["inventoryDigest"]
                      and source_snapshot_fingerprint(project, remaining_budget=budget.remaining) == source,
                      "EXPERIENCE_RECIPIENT_CHANGED")
    cohort = sorted(proposal["targets"], key=campaign._selector)
    records = [(name, entry, sorted(entry["targets"], key=campaign._selector) == cohort) for name, entry in records]
    while True:
        now = datetime.now(timezone.utc)
        bound = None
        results = []
        for target in proposal["targets"]:
            candidates = []
            for name, entry, cohort_matches in records:
                if target in entry["targets"]:
                    fact = _observe_entry(entry, source=source, lock=lock, toolchain=identity, now=now,
                                          cohort_matches=cohort_matches)
                    candidates.append({"entryId": name, **fact, "checkpointId": entry["checkpointId"],
                                       "expiresAt": entry["expiresAt"], "checkProfileSha256": entry["checkProfileSha256"],
                                       "recipeSha256": entry["recipeSha256"], "deliverySha256": entry["deliverySha256"]})
            candidates.sort(key=lambda row: (row["status"] == "HISTORICAL_CANDIDATE", row["expiresAt"], row["entryId"]), reverse=True)
            history = candidates[:8]
            for candidate in history:
                if candidate["status"] == "HISTORICAL_CANDIDATE":
                    expiry = datetime.fromisoformat(candidate["expiresAt"])
                    bound = expiry if bound is None else min(bound, expiry)
            results.append({"target": target, "history": history, "omittedHistory": max(0, len(candidates) - 8),
                            "status": "CHECK_REQUIRED" if candidates else "NO_LOCAL_OBSERVATION"})
        budget.remaining()
        if bound is None or datetime.now(timezone.utc) < bound:
            break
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
