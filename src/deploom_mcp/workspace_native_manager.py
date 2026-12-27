"""Run host-approved pnpm and Yarn PnP workspace profiles on isolated copies."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import platform
import secrets
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory

from deploom_mcp.goal_contract import GoalContractError, canonical_digest
from deploom_mcp.goal_delta_trial import _core
from deploom_mcp.workspace_campaign import _Budget, _directory, _disjoint, _json, _read, _require, _sha
from deploom_mcp.workspace_manager_contract import (
    NODE_VERSION, PROFILES, REGISTRY, held_graph, inspect_source, load_plan, tool_path, tree_digest, verify_graph,
)
from deploom_mcp.workspace_manager_runtime import GRAPH_PROBE, OFFLINE_PRELOAD
from deploom_mcp.workspace_verification_attempt import _publish

_FIELDS = ("sourceKey", "manifestSha256", "lockSha256", "configSha256")


def _file_sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _node():
    executable = shutil.which("node")
    _require(executable is not None, "NATIVE_NODE_UNAVAILABLE")
    return Path(executable).resolve(strict=True)


def _platform():
    _require(platform.machine().lower() in {"amd64", "x86_64"} and sys.platform in {"linux", "win32"},
             "NATIVE_PLATFORM_UNSUPPORTED")
    return f"{sys.platform}-x64"


def _source(project, manager, budget):
    from source_snapshot import source_snapshot_fingerprint

    return {**inspect_source(project, manager),
            "sourceKey": source_snapshot_fingerprint(project, remaining_budget=budget.remaining)}


def _pins(record):
    return {key: record[key] for key in _FIELDS}


def _read_plan(path, expected):
    raw = _read(path, _directory(path.parent), 64 * 1024)
    _require(_sha(raw) == expected, "NATIVE_PLAN_APPROVAL_MISMATCH")
    return raw, load_plan(raw)


def _copy(project, destination, source_key, budget):
    from source_snapshot import bind_source_snapshot, capture_source_snapshot, materialize_source_for_verification

    snapshot = capture_source_snapshot(project, timeout_seconds=budget.remaining())
    _require(snapshot.key == source_key, "NATIVE_SOURCE_PREIMAGE_CHANGED")
    with bind_source_snapshot(snapshot):
        trial, observed, _ = materialize_source_for_verification(
            project, destination, timeout_seconds=budget.remaining())
    _require(trial == destination and observed.key == source_key, "NATIVE_SOURCE_PREIMAGE_CHANGED")


def _source_guard(trial, sealed, manager, budget):
    from source_snapshot import SourceInputPolicy, build_source_tree_manifest

    exclusions = (".pnp.cjs",) if manager == "yarn" else ()
    policy = SourceInputPolicy(excluded_relative_paths=exclusions)
    expected = build_source_tree_manifest(sealed, policy=policy, timeout_seconds=budget.remaining()).key

    def guard():
        observed = build_source_tree_manifest(trial, policy=policy, timeout_seconds=budget.remaining()).key
        _require(observed == expected, "NATIVE_RUNTIME_SOURCE_DRIFT")

    return guard


def _environment(state, cache, manager):
    # Runtime discovery sees only the admitted config, store and executables.
    keys = {"PATH", "SYSTEMROOT", "WINDIR", "TEMP", "TMP", "TMPDIR", "PATHEXT", "COMSPEC", "LANG", "LC_ALL"}
    env = {key: value for key, value in os.environ.items() if key.upper() in keys}
    for key in ("user", "global"):
        config = state / (key + ".npmrc")
        config.touch(exist_ok=False)
        env[f"npm_config_{key}config"] = str(config)
    env.update({key: str(state / key) for key in
                ("XDG_CONFIG_HOME", "XDG_CACHE_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME", "PNPM_HOME")})
    env.update(CI="true", npm_config_update_notifier="false", npm_config_registry=REGISTRY)
    if manager == "yarn":
        env.update(YARN_RC_FILENAME=".deploom-ignored-" + secrets.token_hex(8) + ".yml", YARN_IGNORE_PATH="1",
                   YARN_ENABLE_GLOBAL_CACHE="0", YARN_ENABLE_MIRROR="0", YARN_ENABLE_NETWORK="0",
                   YARN_ENABLE_HARDENED_MODE="0", YARN_ENABLE_TELEMETRY="0", YARN_ENABLE_SCRIPTS="0",
                   YARN_CACHE_FOLDER=str(cache), YARN_NPM_REGISTRY_SERVER=REGISTRY,
                   YARN_CHECKSUM_BEHAVIOR="throw", YARN_NODE_LINKER="pnp", YARN_PNP_MODE="strict",
                   YARN_PNP_FALLBACK_MODE="none", YARN_PNP_ENABLE_ESM_LOADER="0", YARN_PNP_ENABLE_INLINING="1",
                   YARN_INSTALL_STATE_PATH=str(state / "yarn-install-state.gz"),
                   YARN_PNP_UNPLUGGED_FOLDER=str(state / "yarn-unplugged"))
    return env


def _operation(node, env, evidence, preload, trial, label, argv, observations, budget, *, app=False, scoped_read=False):
    from verification_process_supervisor import run_supervised

    status = evidence / f"{label}.network"
    _require(not status.exists(), "NATIVE_OPERATION_ALREADY_ATTEMPTED")
    option_path = json.dumps(preload.as_posix(), ensure_ascii=False)
    marker = f"DEPLOOM_NATIVE_{secrets.token_hex(16)}"
    ready, denied = f"\n{marker}:ready\n", f"\n{marker}:denied\n"
    scoped = {**env, "NODE_OPTIONS": f"--require={option_path}"}
    if app:
        scoped["DEPLOOM_NATIVE_NETWORK_MARKER"] = marker
        reads = [f"--allow-fs-read={trial}", f"--allow-fs-read={preload}"] if scoped_read else ["--allow-fs-read=*"]
        argv = ["--permission", *reads, *argv]
    else:
        scoped["DEPLOOM_NATIVE_MANAGER_NETWORK_STATUS"] = str(status)
    pending = ""
    preloaded = False

    def record_startup(chunk):
        nonlocal pending, preloaded
        if preloaded:
            return
        pending += chunk
        if ready in pending:
            status.write_text("ready\n", encoding="ascii")
            preloaded = True
        pending = pending[-len(ready):]

    result = None
    try:
        result = run_supervised([str(node), *map(str, argv)], trial, base_env=scoped,
                                timeout_seconds=budget.remaining(), max_output_bytes=4 * 1024 * 1024,
                                require_guaranteed_tree=True, progress_label=f"Native workspace {label}",
                                output_observer=record_startup if app else None)
    except (KeyboardInterrupt, subprocess.TimeoutExpired) as exc:
        result = exc
        raise
    finally:
        output = getattr(result, "stdout", "") or ""
        if isinstance(output, bytes):
            output = output.decode("utf-8", errors="replace")
        if app:
            attempts = output.count(denied)
            output = output.replace(ready, "").replace(denied, "")
        else:
            events = _read(status, evidence, 64 * 1024).splitlines() if status.is_file() else []
            preloaded, attempts = b"ready" in events, events.count(b"denied")
        if isinstance(result, subprocess.CompletedProcess):
            result.stdout = output
        (evidence / f"{label}.log").write_text(output, encoding="utf-8")
        supervision = getattr(result, "supervision", None)
        observations.append({"step": label, "argvSha256": canonical_digest(list(map(str, argv))),
                             "outputSha256": _sha(output.encode()), "returnCode": getattr(result, "returncode", None),
                             "networkAttempts": attempts, "networkPreloadReady": preloaded,
                             "outputTruncated": getattr(result, "output_truncated", False),
                             "supervision": getattr(supervision, "quality", None),
                             "descendantsRemaining": getattr(supervision, "descendants_remaining", None),
                             "timedOut": isinstance(result, subprocess.TimeoutExpired),
                             "cancelled": isinstance(result, KeyboardInterrupt)})
    observation = observations[-1]
    _require(observation["networkPreloadReady"] and observation["networkAttempts"] == 0
             and not observation["outputTruncated"],
             "NATIVE_CACHE_ONLY_NETWORK_UNPROVEN")
    _require(observation["supervision"] == "guaranteed-tree" and observation["descendantsRemaining"] == 0,
             "NATIVE_PROCESS_SUPERVISION_UNPROVEN")
    return result


def _install_argv(manager, entry, cache):
    if manager == "yarn":
        return [entry, "install", "--immutable", "--immutable-cache", "--mode=skip-build"]
    return [entry, "install", "--offline", "--frozen-lockfile", "--ignore-scripts", "--ignore-pnpmfile",
            "--strict-peer-dependencies", "--node-linker=isolated", "--package-import-method=copy",
            "--config.manage-package-manager-versions=false", "--config.verify-store-integrity=true",
            "--store-dir", cache, "--reporter=append-only"]


def _runtime(node, entry, cache, state, trial, sealed, plan, source, phase, observations, budget, *, held=None):
    manager = plan["manager"]
    evidence = state / phase
    evidence.mkdir()
    env = _environment(evidence, cache, manager)
    guard = _source_guard(trial, sealed, manager, budget)
    preload, probe = state / "network.cjs", state / "probe.cjs"
    loader = trial / ".pnp.cjs"

    def call(label, argv, *, app=False):
        result = _operation(node, env, evidence, preload, trial, label, argv, observations, budget, app=app)
        guard()
        return result

    def observe_graph(label, startup, loader_sha):
        result = call(label, [*startup, probe, manager, cache, json.dumps(source["owners"])])
        _require(result.returncode == 0, "NATIVE_PHYSICAL_GRAPH_UNPROVEN")
        graph = _json(result.stdout.encode())
        required = "YARN_PNP_CJS" if manager == "yarn" else "PNPM_ISOLATED_VIRTUAL_STORE"
        _require(graph["loader"] == required, "NATIVE_MANAGER_RUNTIME_UNPROVEN")
        if loader_sha is not None:
            _require(_sha(_read(loader, trial, 16 * 1024 * 1024)) == loader_sha, "NATIVE_PNP_LOADER_DRIFT")
        nodes = verify_graph(graph, source["owners"], source["optionalPlatforms"],
                             source["packageArtifacts"], plan["platform"])
        if held is not None:
            _require(held_graph(nodes, plan["heldOwners"]) == held, "NATIVE_HELD_OWNER_DRIFT")
        _publish(evidence / f"{label}.json", graph)
        return {"graph": nodes, "loader": required, "loaderSha256": loader_sha}

    def observe(label, run_checks):
        result = call(label + "-install", _install_argv(manager, entry, cache))
        _require(result.returncode == 0, "NATIVE_FROZEN_INSTALL_FAILED")
        startup, loader_sha = [], None
        if manager == "yarn":
            loader_sha = _sha(_read(loader, trial, 16 * 1024 * 1024))
            startup = ["--require", loader]
        installed = observe_graph(label + "-graph", startup, loader_sha)
        if run_checks:
            for index, check in enumerate(plan["checks"], start=1):
                _read(trial / check[0], trial, 1024 * 1024)
                result = call(f"{label}-app-{index}", [*startup, trial / check[0], *check[1:]], app=True)
                _require(result.returncode == 0, "NATIVE_APP_CHECK_FAILED")
                if loader_sha is not None:
                    _require(_sha(_read(loader, trial, 16 * 1024 * 1024)) == loader_sha, "NATIVE_PNP_LOADER_DRIFT")
            _require(observe_graph(label + "-app-graph", startup, loader_sha) == installed,
                     "NATIVE_APP_CHANGED_DEPENDENCY_GRAPH")
        return installed

    guard()
    clean = observe("clean", phase == "candidate")
    if phase == "baseline":
        return clean
    warm = observe("warm", True)
    _require(clean == warm, "NATIVE_WARM_PROFILE_DRIFT")
    return clean


def fingerprint(args, budget):
    project, bundle, cache = map(_directory, (args.project, args.manager_bundle, args.cache))
    for left, right in ((project, bundle), (project, cache), (bundle, cache)):
        _disjoint(left, right)
    tool_path(args.manager, bundle)
    return {"status": "NATIVE_FINGERPRINT_ONLY", "manager": args.manager, "platform": _platform(),
            "registry": REGISTRY, "source": _pins(_source(project, args.manager, budget)),
            "tools": {"nodeSha256": _file_sha(_node()), "managerTreeSha256": tree_digest(bundle, budget)},
            "cacheSha256": tree_digest(cache, budget)}


def verify(args, budget):
    before, after, bundle, cache = map(_directory, (args.before, args.after, args.manager_bundle, args.cache))
    state = args.state.absolute()
    _directory(state.parent)
    paths = [before, after, bundle, cache, state]
    for index, left in enumerate(paths):
        for right in paths[index + 1:]:
            _disjoint(left, right)
    raw, plan = _read_plan(args.plan.absolute(), args.expected_plan_sha256)
    _require(plan["platform"] == _platform(), "NATIVE_PLATFORM_APPROVAL_MISMATCH")
    manager = plan["manager"]
    node = _node()
    tool_path(manager, bundle)
    _require(_file_sha(node) == plan["tools"]["nodeSha256"] and
             tree_digest(bundle, budget) == plan["tools"]["managerTreeSha256"], "NATIVE_TOOLCHAIN_APPROVAL_MISMATCH")
    _require(tree_digest(cache, budget) == plan["cacheSha256"], "NATIVE_CACHE_APPROVAL_MISMATCH")
    original, candidate = (_source(path, manager, budget) for path in (before, after))
    _require((_pins(original), _pins(candidate)) == (plan["before"], plan["after"]), "NATIVE_SOURCE_PREIMAGE_CHANGED")
    _require(original["owners"] == candidate["owners"] and set(plan["heldOwners"]) <= set(original["owners"]),
             "NATIVE_WORKSPACE_OWNERS_CHANGED")

    state.mkdir()
    (state / "plan.json").write_bytes(raw)
    pristine = {name: state / name for name in ("before", "after")}
    _copy(before, pristine["before"], plan["before"]["sourceKey"], budget)
    _copy(after, pristine["after"], plan["after"]["sourceKey"], budget)
    observations = []
    _publish(state / "admission.json", {"planSha256": _sha(raw), "status": "NATIVE_ATTEMPT_STARTED"})
    try:
        (state / "network.cjs").write_text(OFFLINE_PRELOAD, encoding="utf-8")
        (state / "probe.cjs").write_text(GRAPH_PROBE, encoding="utf-8")
        local_cache, local_bundle = state / "cache", state / "tool"
        shutil.copytree(cache, local_cache, symlinks=True)
        shutil.copytree(bundle, local_bundle, symlinks=True)
        _require(tree_digest(local_cache, budget) == plan["cacheSha256"] and
                 tree_digest(local_bundle, budget) == plan["tools"]["managerTreeSha256"],
                 "NATIVE_COPIED_INPUT_DRIFT")
        entry = tool_path(manager, local_bundle)
        worktrees = {name: state / (name + "-trial") for name in ("before", "after")}
        for name in worktrees:
            _copy(pristine[name], worktrees[name], plan[name]["sourceKey"], budget)
            _require(_pins(_source(pristine[name], manager, budget)) == plan[name], "NATIVE_SOURCE_PREIMAGE_CHANGED")
        tool_evidence = state / "toolchain"
        tool_evidence.mkdir()
        env = _environment(tool_evidence, local_cache, manager)
        preload = state / "network.cjs"
        runtime = _operation(node, env, tool_evidence, preload, worktrees["before"], "node-version",
                             ["-p", "process.version"], observations, budget)
        _require(runtime.returncode == 0 and runtime.stdout.strip() == NODE_VERSION, "NATIVE_NODE_VERSION_UNSUPPORTED")
        runtime = _operation(node, env, tool_evidence, preload, worktrees["before"], "manager-version",
                             [entry, "--version"], observations, budget)
        _require(runtime.returncode == 0 and runtime.stdout.strip() == PROFILES[manager][0],
                 "NATIVE_MANAGER_VERSION_UNSUPPORTED")
        old = _runtime(node, entry, local_cache, state, worktrees["before"], pristine["before"],
                       plan, original, "baseline", observations, budget)
        closure = held_graph(old["graph"], plan["heldOwners"])
        new = _runtime(node, entry, local_cache, state, worktrees["after"], pristine["after"],
                       plan, candidate, "candidate", observations, budget, held=closure)
        _require(tree_digest(local_cache, budget) == plan["cacheSha256"], "NATIVE_APPROVED_CACHE_DRIFT")
        _require(_file_sha(node) == plan["tools"]["nodeSha256"] and
                 tree_digest(local_bundle, budget) == plan["tools"]["managerTreeSha256"],
                 "NATIVE_TOOLCHAIN_APPROVAL_MISMATCH")
        payload = {"status": "NATIVE_ISOLATED_PROFILE_OBSERVED", "authority": "SEALED_SOURCE_DELIVERY",
                   "planSha256": _sha(raw), "manager": manager, "managerVersion": PROFILES[manager][0],
                   "platform": plan["platform"], "runtimeLoader": new["loader"], "loaderSha256": new["loaderSha256"],
                   "before": plan["before"], "after": plan["after"], "tools": plan["tools"],
                   "cacheSha256": plan["cacheSha256"],
                   "heldGraphSha256": canonical_digest(closure), "physicalGraphSha256": canonical_digest(new["graph"]),
                   "heldPathCount": len(closure), "networkScope": "GUARDED_NODE_OPERATIONS",
                   "appChildProcessesAuthorized": False,
                   "networkAttempts": sum(r["networkAttempts"] for r in observations),
                   "operations": observations}
    except KeyboardInterrupt:
        _publish(state / "interrupted.json", {"status": "NATIVE_ATTEMPT_INTERRUPTED", "operations": observations})
        raise
    except (GoalContractError, subprocess.TimeoutExpired, OSError, RuntimeError, ValueError, KeyError, TypeError) as exc:
        code = exc.code if isinstance(exc, GoalContractError) else (
            "NATIVE_OPERATION_TIMEOUT" if isinstance(exc, subprocess.TimeoutExpired) else "NATIVE_OPERATION_UNPROVEN")
        payload = {"status": "NATIVE_ISOLATED_PROFILE_UNPROVEN", "error": {"code": code},
                   "planSha256": _sha(raw), "operations": observations}
    receipt = state / "receipt.json"
    _publish(receipt, payload)
    return {**payload, "receiptSha256": _file_sha(receipt)}


def _destination(state, path):
    output = path.absolute()
    _directory(output.parent)
    _disjoint(output, state)
    _require(output.parent == state.parent and not output.exists() and not output.is_symlink(),
             "NATIVE_OUTPUT_DESTINATION_UNSUPPORTED")
    return output


def _publish_directory(staged, output):
    if os.name == "nt":
        staged.rename(output)  # Windows rename fails if the final name already exists.
        return
    import ctypes
    libc = ctypes.CDLL(None, use_errno=True)
    rename = getattr(libc, "renameat2", None)
    _require(rename is not None, "NATIVE_ATOMIC_DESTINATION_UNSUPPORTED")
    rename.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
    cwd, no_replace = -100, 1  # AT_FDCWD, RENAME_NOREPLACE.
    if rename(cwd, os.fsencode(staged), cwd, os.fsencode(output), no_replace):
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error), str(output))


def finish(args, budget):
    state = _directory(args.state)
    _, plan = _read_plan(state / "plan.json", args.expected_plan_sha256)
    delivery = args.native_command == "apply"
    revision = "after" if delivery else "before"
    if delivery:
        _require((state / "receipt.json").is_file(), "NATIVE_DELIVERY_RECEIPT_UNPROVEN")
        raw = _read(state / "receipt.json", state, 4 * 1024 * 1024)
        receipt = _json(raw)
        _require(_sha(raw) == args.approve_receipt_sha256 and receipt.get("planSha256") == args.expected_plan_sha256
                 and receipt.get("after") == plan["after"] and receipt.get("status") == "NATIVE_ISOLATED_PROFILE_OBSERVED",
                 "NATIVE_DELIVERY_RECEIPT_UNPROVEN")
    output = _destination(state, args.output)
    sealed = _directory(state / revision)
    _require(_pins(_source(sealed, plan["manager"], budget)) == plan[revision], "NATIVE_SEALED_SOURCE_CHANGED")
    with TemporaryDirectory(dir=output.parent, prefix=".deploom-delivery-") as directory:
        staged = Path(directory) / "source"
        _copy(sealed, staged, plan[revision]["sourceKey"], budget)
        _require(_pins(_source(staged, plan["manager"], budget)) == plan[revision], "NATIVE_STAGED_SOURCE_CHANGED")
        _destination(state, output)
        _publish_directory(staged, output)
    return {"status": "NATIVE_CHECKED_SOURCE_DELIVERED" if delivery else "NATIVE_EXACT_PREIMAGE_COPIED",
            "source": plan[revision], "output": str(output), "liveCheckoutWritten": False}


def status(args, budget):
    state = _directory(args.state)
    _read_plan(state / "plan.json", args.expected_plan_sha256)
    for name in ("receipt.json", "interrupted.json"):
        path = state / name
        if path.is_file():
            raw = _read(path, state, 4 * 1024 * 1024)
            return {**_json(raw), "receiptSha256": _sha(raw)}
    return {"status": "NATIVE_ATTEMPT_INCOMPLETE", "processLiveness": "UNOBSERVED"}


def add_native_manager_parser(commands):
    native = commands.add_parser("native-manager", help="Run an approved isolated pnpm or Yarn PnP profile")
    sub = native.add_subparsers(dest="native_command", required=True)
    capture = sub.add_parser("fingerprint")
    capture.add_argument("project", type=Path)
    capture.add_argument("--manager", choices=sorted(PROFILES), required=True)
    execute = sub.add_parser("verify")
    for key in ("before", "after", "state", "plan"):
        execute.add_argument(key, type=Path)
    for mode in (capture, execute):
        mode.add_argument("--manager-bundle", type=Path, required=True)
        mode.add_argument("--cache", type=Path, required=True)
    deliver, restore, read = (sub.add_parser(name) for name in ("apply", "recover", "status"))
    for mode in (deliver, restore, read):
        mode.add_argument("state", type=Path)
    for mode in (deliver, restore):
        mode.add_argument("output", type=Path)
    deliver.add_argument("--approve-receipt-sha256", required=True)
    for mode in (execute, deliver, restore, read):
        mode.add_argument("--expected-plan-sha256", required=True)
    for mode in (capture, execute, deliver, restore, read):
        mode.add_argument("--deadline-seconds", type=int, default=180)


def native_manager_command(args):
    try:
        _core()
        action = {"fingerprint": fingerprint, "verify": verify, "apply": finish, "recover": finish, "status": status}
        result = action[args.native_command](args, _Budget(args.deadline_seconds))
        code = int(result.get("status") == "NATIVE_ISOLATED_PROFILE_UNPROVEN")
    except KeyboardInterrupt:
        code, result = 130, {"error": {"code": "NATIVE_ATTEMPT_INTERRUPTED"}}
    except (GoalContractError, OSError, RuntimeError, ValueError, TypeError, KeyError) as exc:
        code, result = 1, {"error": {"code": exc.code if isinstance(exc, GoalContractError)
                                   else "NATIVE_INPUT_OR_OPERATION_UNPROVEN"}}
    print(json.dumps({"ok": code == 0, **result}, ensure_ascii=True))
    return code
