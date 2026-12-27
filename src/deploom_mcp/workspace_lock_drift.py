"""Host-only comparison of offline npm lock replays. Cannot authorize any delta."""
from __future__ import annotations

import base64
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile

from semantic_version import NpmSpec, Version

from deploom_mcp.goal_contract import GoalContractError, canonical_digest
from deploom_mcp.workspace_inventory import SECTIONS, _pairs, _read_bytes, observe_npm_workspace

_PACKAGE = r"(?:@[a-z0-9_~-][a-z0-9._~-]*/)?[a-z0-9_~-][a-z0-9._~-]*"
_SLOT = re.compile(rf"(?:node_modules/{_PACKAGE}/)*node_modules/({_PACKAGE})")
_REGISTRY = "https://registry.npmjs.org/"
_LIMIT = 32 * 1024 * 1024


def _check_specs(record, held=None, *, trial_slot=None):
    from project_runtime import normalize_npm_range

    aliases = []
    for section in SECTIONS:
        deps = record.get(section, {})
        if not isinstance(deps, dict):
            raise GoalContractError("LOCK_DRIFT_UNSUPPORTED_DEPENDENCY")
        for name, spec in deps.items():
            if not re.fullmatch(_PACKAGE, name) or not isinstance(spec, str) or len(spec) > 2048:
                raise GoalContractError("LOCK_DRIFT_UNSUPPORTED_DEPENDENCY")
            if held and name in held:
                if held[name] != spec:
                    raise GoalContractError("TRIAL_HELD_SPEC_CHANGED")
                continue
            if trial_slot and spec.startswith("npm:"):
                alias = re.fullmatch(rf"npm:({_PACKAGE})@(.+)", spec)
                if not alias:
                    raise GoalContractError("LOCK_DRIFT_UNSUPPORTED_DEPENDENCY")
                spec = alias[2]
                aliases.append((trial_slot, section, name, alias[1], spec))
            if not re.fullmatch(r"[a-zA-Z0-9.*+^~<>=| -]+", spec):
                raise GoalContractError("LOCK_DRIFT_UNSUPPORTED_DEPENDENCY")
            try:
                NpmSpec(normalize_npm_range(spec))
            except ValueError as exc:
                raise GoalContractError("LOCK_DRIFT_UNSUPPORTED_PEER_RANGE" if section == "peerDependencies"
                                        else "LOCK_DRIFT_UNSUPPORTED_DEPENDENCY") from exc
    return aliases


def _trial_aliases(rows, aliases, special):
    from project_runtime import normalize_npm_range
    from resolution_inventory import npm_lock_resolved_instance
    from workspace_npm_lock_delta import peer_context

    for consumer, section, name, actual, spec in aliases:
        peer = section == "peerDependencies"
        instance = npm_lock_resolved_instance(rows, name, peer_context(consumer) if peer else consumer)
        if not instance:
            # Absent optional peers occur in current TypeScript tooling.
            if section == "optionalDependencies" or (
                    peer and rows[consumer].get("peerDependenciesMeta", {}).get(name, {}).get("optional") is True):
                continue
            raise GoalContractError("TRIAL_ALIAS_UNPROVEN")
        path, version = instance
        if (rows[path].get("name") != actual or rows[path].get("link")
                or not NpmSpec(normalize_npm_range(spec)).match(Version(version))):
            raise GoalContractError("TRIAL_ALIAS_UNPROVEN")
        special[path] = "NPM_ALIAS"


def _registry_artifact(path, row, registry=_REGISTRY, alias=False):
    match = _SLOT.fullmatch(path) if len(path) <= 1024 else None
    version = row.get("version")
    if not match or not isinstance(version, str) or not re.fullmatch(r"[0-9A-Za-z.+-]{1,128}", version):
        raise GoalContractError("LOCK_DRIFT_UNSUPPORTED_SLOT")
    Version(version)
    name = row["name"] if alias else match[1]
    url = f"{registry}{name}/-/{name.split('/')[-1]}-{version}.tgz"
    sri = row.get("integrity")
    if (row.get("name", name) != name or row.get("resolved") != url or not isinstance(sri, str)
            or not sri.startswith("sha512-") or len(sri) != 95
            or len(base64.b64decode(sri[7:], validate=True)) != 64):
        raise GoalContractError("LOCK_DRIFT_UNSUPPORTED_ARTIFACT")


def _standalone_row(slot, row):
    # A registry tarball may describe its own source workspaces. Never follow those patterns.
    if not isinstance(row, dict) or row.get("link"):
        return False
    if "workspaces" not in row:
        return True
    patterns = row["workspaces"]
    return bool(slot and isinstance(patterns, list) and all(isinstance(item, str) for item in patterns))


def _lock(raw, *, registry=_REGISTRY, held=None):
    data = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_pairs)
    rows = data.get("packages") if isinstance(data, dict) else None
    allowed = {"name", "version", "lockfileVersion", "requires", "packages"}
    if held is not None and isinstance(data, dict) and type(data.get("dev")) is bool:
        allowed.add("dev")
    if (not isinstance(rows, dict) or "" not in rows or len(rows) > 20000
            or type(data.get("lockfileVersion")) is not int or data["lockfileVersion"] != 3
            or set(data) - allowed):
        raise GoalContractError("LOCK_DRIFT_UNSUPPORTED_LOCK")
    canonical_digest(data)  # Reject non-finite numeric values before invoking npm.
    # Only the trial CLI passes exact root aliases or a root self-link already bound by inventory.
    from deploom_mcp.workspace_inventory import _held_spec

    special = {}
    for name, spec in (held or {}).items():
        kind = _held_spec(name, spec, rows)
        if not kind:
            raise GoalContractError("TRIAL_HELD_SPEC_CHANGED")
        special["node_modules/" + name] = kind
    aliases = []
    for path, row in rows.items():
        if special.get(path) == "SELF_LINK":
            continue
        if not _standalone_row(path, row) or row.get("overrides"):
            raise GoalContractError("LOCK_DRIFT_UNSUPPORTED_LOCK")
        aliases.extend(_check_specs(row, held if not path else None,
                                    trial_slot=path if held is not None else None))
    if aliases:
        _trial_aliases(rows, aliases, special)
    for path, row in rows.items():
        if not path or special.get(path) == "SELF_LINK":
            continue
        _registry_artifact(path, row, registry, special.get(path) == "NPM_ALIAS")
    return data


def _snapshot(project):
    def bind(digest, declarations, packages, inputs):
        if set(inputs) != {"package.json", "package-lock.json"}:
            raise GoalContractError("LOCK_DRIFT_ROOT_ONLY")
        manifest = json.loads(inputs["package.json"].decode("utf-8-sig"), object_pairs_hook=_pairs)
        if any(key in manifest for key in ("workspaces", "overrides", "devEngines")):
            raise GoalContractError("LOCK_DRIFT_ROOT_ONLY")
        canonical_digest(manifest)
        _check_specs(manifest)
        return digest, manifest, inputs

    return observe_npm_workspace(project, plan_snapshot=bind, allow_root_only=True)


def _npm_profile(folder, cache, registry, held):
    env = {k: v for k, v in os.environ.items() if k.upper() in {"PATH", "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT"}}
    env.update(dict.fromkeys(("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "TEMP", "TMP"), str(folder)))
    for config in ("user.npmrc", "global.npmrc"):
        (folder / config).touch(exist_ok=False)
    return env, _npm_flags(folder, cache, registry, held)


def _npm_flags(folder, cache, registry, held):
    from workspace_npm_preflight import WORKSPACE_NPM_POLICY

    flags = [f for f in WORKSPACE_NPM_POLICY if not f.startswith(("--workspaces=", "--include-workspace-root="))]
    argv = [*flags, "--workspaces=false", "--no-update-notifier",
            "--cache", str(cache), "--registry", registry, "--userconfig", str(folder / "user.npmrc"),
            "--globalconfig", str(folder / "global.npmrc")]
    if held is not None:
        # Enforce policy before resolving new transitive specs from cached packuments.
        directories = "root" if "file:." in held.values() else "none"
        argv.extend(["--allow-file=none", "--allow-git=none", "--allow-remote=none",
                     "--allow-directory=" + directories, "--logs-max=0"])
    return argv


def _resolve(folder, manifest, lock, cache, command, *, registry=_REGISTRY, held=None, before=None):
    from verification_process_supervisor import run_supervised

    folder.mkdir()
    (folder / "package.json").write_bytes(manifest)
    target = folder / "package-lock.json"
    target.write_bytes(lock)
    env, flags = _npm_profile(folder, cache, registry, held)
    argv = [*command, "install", "--package-lock-only", *flags]
    if before is not None:
        argv.append("--before=" + before)
    proc = run_supervised(argv, folder, timeout_seconds=60, base_env=env, progress_label="Offline lock comparison")
    if proc.returncode:
        if held is not None:
            for reason in ("ENOTCACHED", "ETARGET", "ERESOLVE", "EBADENGINE"):
                if re.search(rf"(?m)^npm (?:error|ERR!) code {reason}\b", proc.stdout or ""):
                    raise GoalContractError("TRIAL_NPM_" + reason)
        raise GoalContractError("LOCK_DRIFT_NPM_FAILED")
    if _read_bytes(folder / "package.json", 2 * 1024 * 1024) != manifest:
        raise GoalContractError("LOCK_DRIFT_MANIFEST_CHANGED")
    return _lock(_read_bytes(target, _LIMIT), registry=registry, held=held)


def _changes(original, control, candidate):
    groups = {k: [] for k in ("alsoInControl", "candidateOnly", "controlOnly", "differentResults")}
    left, middle, right = (lock["packages"] for lock in (original, control, candidate))
    for path in sorted(left.keys() | middle.keys() | right.keys()):
        old, same, new = (canonical_digest(rows.get(path)) for rows in (left, middle, right))
        if old == same == new:
            continue
        kind = ("alsoInControl" if same == new else "candidateOnly" if old == same
                else "controlOnly" if old == new else "differentResults")
        groups[kind].append(path)
    return {key: {"count": len(paths), "slots": paths[:32]} for key, paths in groups.items()}


def _observe(baseline, candidate, cache):
    from workspace_npm_preflight import _workspace_npm_command, npm_package_version

    paths = (baseline, candidate, cache)
    if (any(not p.is_absolute() or p.drive.startswith("\\") or not p.is_dir() or p.resolve(strict=True) != p
            for p in paths) or any(a.is_relative_to(b) or b.is_relative_to(a)
                                   for a, b in ((baseline, candidate), (baseline, cache), (candidate, cache)))):
        raise GoalContractError("LOCK_DRIFT_SEPARATE_LOCAL_DIRECTORIES_REQUIRED")
    before, manifest, base = _snapshot(baseline)
    after, proposed, trial = _snapshot(candidate)
    unrelated = [canonical_digest({k: v for k, v in doc.items() if k not in SECTIONS})
                 for doc in (manifest, proposed)]
    if unrelated[0] != unrelated[1] or canonical_digest(manifest) == canonical_digest(proposed):
        raise GoalContractError("LOCK_DRIFT_DEPENDENCY_CHANGES_ONLY")
    raw = base["package-lock.json"]
    original = _lock(raw)
    expected = _lock(trial["package-lock.json"])
    command = _workspace_npm_command()
    npm = npm_package_version(command[1])
    if not npm or manifest.get("packageManager", "npm") not in ("npm", "npm@" + npm):
        raise GoalContractError("LOCK_DRIFT_NPM_VERSION_UNPROVEN")
    if any(Path(tempfile.gettempdir()).resolve().is_relative_to(p) for p in paths):
        raise GoalContractError("LOCK_DRIFT_SEPARATE_LOCAL_DIRECTORIES_REQUIRED")
    with tempfile.TemporaryDirectory(prefix="deploom-drift-") as temp:
        work = Path(temp).resolve()
        control = _resolve(work / "control", base["package.json"], raw, cache, command)
        resolved = _resolve(work / "candidate", trial["package.json"], raw, cache, command)
        if canonical_digest(resolved) != canonical_digest(expected):
            raise GoalContractError("LOCK_DRIFT_CANDIDATE_NOT_REPRODUCED")
        repeat = _resolve(work / "repeat", base["package.json"], raw, cache, command)
        if canonical_digest(control) != canonical_digest(repeat):
            raise GoalContractError("LOCK_DRIFT_UNSTABLE_CONTROL")
    if before != _snapshot(baseline)[0] or after != _snapshot(candidate)[0]:
        raise GoalContractError("LOCK_DRIFT_INPUT_CHANGED")
    envelopes = {canonical_digest({k: v for k, v in data.items() if k != "packages"})
                 for data in (original, control, resolved)}
    if len(envelopes) != 1:
        raise GoalContractError("LOCK_DRIFT_ENVELOPE_CHANGED")
    return {"status": "LOCK_DRIFT_OBSERVED", "npm": npm, "baselineInventoryDigest": before,
            "candidateInventoryDigest": after, "baselineLockSha256": hashlib.sha256(raw).hexdigest(),
            "candidateLockSha256": hashlib.sha256(trial["package-lock.json"]).hexdigest(),
            "controlDigest": canonical_digest(control), "changes": _changes(original, control, resolved)}


def diagnose_lock_drift(baseline, candidate, cache):
    try:
        result = _observe(baseline, candidate, cache)
    except GoalContractError as exc:
        result = {"status": "LOCK_DRIFT_UNPROVEN", "reason": exc.code}
    except (ImportError, OSError, RuntimeError, TypeError, ValueError, subprocess.SubprocessError):
        result = {"status": "LOCK_DRIFT_UNPROVEN", "reason": "LOCK_DRIFT_INPUT_OR_RUNTIME_UNAVAILABLE"}
    return {"schemaVersion": 1, "authority": "OFFLINE_LOCK_COMPARISON_ONLY",
            "applyAuthorized": False, "installation": "NOT_RUN", **result}
