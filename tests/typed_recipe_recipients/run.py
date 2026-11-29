"""Run an independent public recipient's fixed profile on baseline, held, and repaired arms."""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from unittest.mock import patch

from cases import CASES
from deploom_mcp import goal_delta_trial as trial
from deploom_mcp.distribution import resolve_core_dir
from deploom_mcp.goal_contract import canonical_digest
from deploom_mcp.goal_execution_registry import OPERATION, load_host_registration
from deploom_mcp.goal_worker import prepare_goal_plan
from deploom_mcp.workspace_edits import _plan_native_intent, apply_workspace_patch
from deploom_mcp.workspace_impact import build_project_impact

_DONOR_REVISION = "f347055ce49c8a1adf591880655f3e7aba3a37f2"
_SECTIONS = ("dependencies", "devDependencies")
_PREVIEW_IDS = {"date-fns3-named-imports", "jest-dom6-entrypoint"}
_INSTALL = ("npm", "ci", "--ignore-scripts", "--engine-strict", "--strict-peer-deps", "--no-audit", "--no-fund")
_RESOLVE = ("npm", "install", "--package-lock-only", "--ignore-scripts", "--engine-strict",
            "--strict-peer-deps", "--no-audit", "--no-fund")


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def encode(value):
    return (json.dumps(value, ensure_ascii=True, indent=2) + "\n").encode()


def command(cwd, args, timeout=90):
    if args[0] == "npm":
        sys.path.insert(0, str(resolve_core_dir()))
        try:
            from draft_npm_preflight import _npm_command
            args = (*_npm_command(), *args[1:])
        finally:
            sys.path.pop(0)
    try:
        process = subprocess.run(args, cwd=cwd, capture_output=True, timeout=timeout)
    except subprocess.TimeoutExpired as error:
        return 124, (error.stdout or b"") + (error.stderr or b"") + b"\nCOMMAND_TIMEOUT\n"
    return process.returncode, process.stdout + process.stderr


def checked(cwd, args):
    code, output = command(cwd, args)
    if code:
        raise ValueError(f"{args[0]} exited {code}: {output.decode(errors='replace')[-1200:]}")
    return output.decode().strip()


def project_files(directory, files):
    directory.mkdir()
    for name, raw in files.items():
        target = directory / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(raw)


def donor_inputs(fixture, recipe_id, case, arm):
    if case.alias_locks:
        lock = json.loads((fixture / "package-lock.json").read_bytes())
        entry = lock["packages"][f"node_modules/{case.package}-{arm}"]
        name, version = case.package, entry["version"]
        if (entry.get("name"), version) != (name, case.baseline if arm == "before" else case.target):
            raise ValueError("wrong immutable aliases")
        manifest = {"name": fixture.name, "private": True, "version": "1.0.0", "devDependencies": {name: version}}
        lock["packages"] = {"": dict(manifest), f"node_modules/{name}": entry}
    else:
        manifest = json.loads((fixture / arm / "package.json").read_bytes())
        lock = json.loads((fixture / arm / "package-lock.json").read_bytes())
        if recipe_id == "date-fns3-named-imports" and arm == "before":
            # The checked donor uses its after arm's esbuild/TS on both variants.
            # Copy those exact lock records into the independent baseline.
            future, future_lock = donor_inputs(fixture, recipe_id, case, "after")
            for name in ("esbuild", "typescript"):
                manifest["dependencies"][name] = future["dependencies"][name]
            lock["packages"].update({name: record for name, record in future_lock["packages"].items()
                                     if name not in ("", "node_modules/date-fns")})
    manifest["name"] = "typed-recipe-recipient-" + recipe_id
    lock["name"] = manifest["name"]
    lock["packages"][""] = {key: manifest[key] for key in ("name", "version", *_SECTIONS) if key in manifest}
    for location, record in lock["packages"].items():
        if location and (not record.get("resolved", "").startswith("https://registry.npmjs.org/")
                         or not record.get("integrity")):
            raise ValueError(f"unbound donor tarball: {location}")
    return manifest, lock


def stage(directory, inputs, sources):
    manifest, lock = inputs
    project_files(directory, {**{name: text.encode() for name, text in sources.items()},
                              "package.json": encode(manifest), "package-lock.json": encode(lock)})


def run_arm(directory, arm, case, out, incident):
    rows = []
    args = _RESOLVE if arm == "held" and case.held_lock == "manifest-only" else _INSTALL
    lock = directory / "package-lock.json"
    expected_lock = lock.read_bytes() if lock.exists() else None
    install_code, output = command(directory, args)
    path = f"{arm}-install.log"
    (out / path).write_bytes(output)
    rows.append({"name": "install", "argv": args, "exitCode": install_code, "log": path, "sha256": sha(output)})
    for index, argv in enumerate(case.checks):
        if install_code:
            rows.append({"name": f"check-{index+1}", "argv": argv, "status": "NOT_RUN_INSTALL_FAILED"})
            continue
        code, output = command(directory, argv)
        path = f"{arm}-check-{index+1}.log"
        (out / path).write_bytes(output)
        rows.append({"name": f"check-{index+1}", "argv": argv, "exitCode": code, "log": path, "sha256": sha(output)})
    incident[arm] = rows
    failures = [row for row in rows if row.get("exitCode", 0)]
    errors = incident.setdefault("profileErrors", [])
    if expected_lock is not None and lock.read_bytes() != expected_lock:
        errors.append(f"{arm} changed its frozen lock")
    if arm == "held":
        matched = [row["name"] for row in failures if case.held_failure.encode() in (out / row["log"]).read_bytes()]
        if not matched:
            errors.append(f"held arm did not reproduce the registered failure: {case.held_failure}")
        unexpected = [row["name"] for row in failures if row["name"] not in matched]
        if unexpected:
            errors.append(f"held arm failed unexpectedly: {', '.join(unexpected)}")
        incident["failureLocalization"] = {"expected": case.held_failure, "matchedSteps": matched,
                                           "unexpectedFailedSteps": unexpected}
    elif failures:
        errors.append(f"{arm} failed {', '.join(row['name'] for row in failures)}")


def baseline_advisory(base, case, recipe_id, old_lock, incident):
    package = case.package
    target = {"declaration": [".", "dependencies", package],
              "baselineLock": [f"node_modules/{package}", case.baseline], "selectedVersion": case.target}
    if recipe_id == "vite8-vue-peer":
        companion = "node_modules/@vitejs/plugin-vue"
        target["recipePeer"] = {"package": "@vitejs/plugin-vue", "version": old_lock["packages"][companion]["version"],
                                "lockEntry": companion, "beforeSha256": sha((base / "package-lock.json").read_bytes())}
    impact = build_project_impact(base, [target], ["."], sha((base / "package-lock.json").read_bytes()))
    recipe, = impact["transitions"][0]["typedRecipes"]
    incident["localization"] = recipe["failureLocalization"]
    incident["recipientPredicateStatus"] = recipe["status"]
    if recipe["status"] != "APPLICABLE" or recipe["verificationScope"] != "DONOR_ONLY":
        raise ValueError(f"wrong applicability: {recipe['status']} for {recipe_id}")
    if recipe_id in _PREVIEW_IDS:
        verified = {}
        for row in impact["recipePatchPreviews"]:
            raw = (base / row["path"]).read_bytes()
            if row["status"] != "PREVIEW_ONLY" or sha(raw) != row["beforeSha256"]:
                raise ValueError("preimage is unbound")
            for edit in reversed(row["edits"]):
                start, end = edit["startByte"], edit["endByte"]
                if raw[start:end] != edit["before"].encode():
                    raise ValueError("edit preimage differs")
                raw = raw[:start] + edit["after"].encode() + raw[end:]
            if sha(raw) != row["afterSha256"]:
                raise ValueError("postimage differs")
            verified[row["path"]] = raw.decode()
        if verified != case.after:
            raise ValueError("preview and approved independent source repair differ")


def apply_source(candidate, case, state, recipe_id, out, incident, prepare_only):
    sys.path.insert(0, str(resolve_core_dir()))
    from source_snapshot import verification_source_snapshot_scope

    checked(candidate, ["git", "init", "-q"])
    checked(candidate, ["git", "add", "."])
    checked(candidate, ["git", "-c", "user.name=DepLoom Fixture CI", "-c", "user.email=fixture@example.invalid",
                        "-c", "commit.gpgSign=false", "commit", "-qm", "independent recipient preimage"])
    sources = {path: text.encode() for path, text in case.after.items()}
    policy = {"healthPolicy": "REPORT_ONLY", "hardPolicyRequired": False,
              "transitiveChangePolicy": "EXACT_HOST_ENUMERATED"}
    profile = {"commands": [" ".join(argv) for argv in (_INSTALL, *case.checks)],
               "requiredChecks": ["fixture-profile"], "projectChecks": "strict",
               "verificationPurpose": "intermediate-candidate"}
    goal = {"schemaVersion": 2, "goalKind": "functional-maintenance", "healthPolicy": "REPORT_ONLY",
            "goalId": recipe_id, "exactTargets": {case.package: case.target}, "mutablePackages": [case.package],
            "immutablePackages": [], "excludedPackages": [], "requiredChecks": profile["requiredChecks"],
            "acceptPartial": False, "allowSourceRepair": True, "policyDigest": canonical_digest(policy),
            "sourceRepairAllowlist": [{"path": path, "beforeSha256": sha(case.before[path].encode())} for path in sources]}
    host_manifest = state / "recipient-registration.json"
    with verification_source_snapshot_scope(candidate, timeout_seconds=15, strict_cleanup=True) as snapshot:
        binding = prepare_goal_plan(candidate, goal)["binding"]
        authorization = {"operation": OPERATION, "bindingDigest": binding["bindingDigest"],
                         "profileDigest": canonical_digest(profile), "targetMapDigest": canonical_digest(goal["exactTargets"])}
        entry = {"runId": recipe_id, "candidateId": "fixture", "projectPath": str(candidate), "goal": goal,
                 "binding": binding, "profile": profile, "policy": policy, "authorization": authorization,
                 "status": "OPEN", "deadlineUTC": (datetime.now(timezone.utc) + timedelta(minutes=4)).isoformat()}

        def publish():
            manifest = encode({"schemaVersion": 1, "entries": [entry]})
            host_manifest.write_bytes(manifest)
            os.environ["DEPLOOM_MCP_EXECUTION_MANIFEST_SHA256"] = sha(manifest)

        with patch.dict(os.environ, {"DEPLOOM_MCP_EXECUTION_MANIFEST": str(host_manifest)}):
            publish()
            registration = load_host_registration(recipe_id, "fixture", binding["bindingDigest"], OPERATION, state_root=state)
            proposal = trial.propose_exact_delta(registration, snapshot, (candidate / "package.json").read_bytes(),
                                                 (candidate / "package-lock.json").read_bytes(), sources)
            entry["deltaAuthorization"] = {
                "schemaVersion": 1, "operation": trial.APPLY_OPERATION, "origin": "ENGINEERING_CONTROL",
                "candidateDigest": proposal.candidate_digest, "deltaDigest": proposal.delta_digest,
                "bindingDigest": binding["bindingDigest"], "profileDigest": canonical_digest(profile),
                "sourceSnapshotKey": snapshot.key, "transitiveScope": "EXACT_HOST_ENUMERATED",
                "stateRootDigest": canonical_digest({"hostStateRoot": str(state)}),
            }
            publish()
            grant = trial.load_host_delta_grant(recipe_id, "fixture", binding["bindingDigest"],
                                                trial.APPLY_OPERATION, proposal, state_root=state)
            incident["sourceApplication"] = {"authority": "ENGINEERING_CONTROL", "checks": profile["commands"],
                                             "exactFileDelta": proposal.descriptor["sourceConfigEdits"]}

            def verify(project, *_):
                if not prepare_only:
                    run_arm(project, "repaired", case, out, incident)
                return {"fullAcceptance": False}

            result = trial._apply_authorized_private_trial(grant, proposal, snapshot, _verification_action=verify)
            if result["status"] != "VERIFIER_TRIAL_CLOSED_AWAITING_BASELINE_CLEANUP":
                raise RuntimeError(f"private trial status: {result['status']}")
            incident["sourceApplication"]["trialStatus"] = result["status"]
    if snapshot.root.exists():
        raise RuntimeError("private baseline snapshot cleanup not observed")
    incident["sourceApplication"]["baselineSnapshotCleanup"] = "CONFIRMED"
    if any((candidate / path).read_bytes() != case.before[path].encode() for path in sources):
        raise RuntimeError("private trial changed its baseline")


def apply_dependencies(project, before, after, incident):
    scope = []
    for section in _SECTIONS:
        for name, version in after.get(section, {}).items():
            current = before.get(section, {}).get(name)
            if current != version:
                scope.append({"selector": {"name": name, "owner": ".", "section": section}, "exactTarget": version,
                              "approvedLines": [int(version.split(".", 1)[0])],
                              **({"operation": "ADD"} if current is None else {})})
    result = _plan_native_intent(project, {"schemaVersion": 3, "goalKind": "TARGETED_UPGRADE", "responseMode": "EDITS",
        "editsStrategy": "NATIVE_INTENT", "registry": "https://registry.npmjs.org", "scope": scope})
    if not result["ok"]:
        raise RuntimeError(f"native intent refused fixture: {result['error']}")
    manifest_path = project / "package.json"
    old_sha = sha(manifest_path.read_bytes())
    artifact = result["patch"]
    apply_workspace_patch(project, result["inventoryDigest"], Path(artifact["path"]), artifact["sha256"])
    if json.loads(manifest_path.read_bytes()) != after:
        raise RuntimeError("manifest patch differs from the approved candidate")
    incident["sourceApplication"] = {"authority": "MANIFEST_INTENT_ONLY", "beforeSha256": old_sha,
                                      "afterSha256": sha(manifest_path.read_bytes()), "sourceRepairs": []}


def run_case(args, out, receipt):
    recipe_id = args.recipe
    case = CASES[recipe_id]
    fixture = args.donor / "fixtures" / recipe_id
    before, old_lock = donor_inputs(fixture, recipe_id, case, "before")
    after, new_lock = donor_inputs(fixture, recipe_id, case, "after")
    if (old_lock["packages"][f"node_modules/{case.package}"]["version"],
            new_lock["packages"][f"node_modules/{case.package}"]["version"]) != (case.baseline, case.target):
        raise ValueError("donor lock versions differ from the registered transition")
    receipt["transition"] = {"package": case.package, "from": case.baseline, "to": case.target}
    receipt["registeredProfile"] = case.checks
    receipt["frozenLocks"] = {"baselineShapeSha256": sha(encode(old_lock)), "candidateShapeSha256": sha(encode(new_lock))}
    with tempfile.TemporaryDirectory(prefix="typed-recipe-recipient-") as temp:
        work = Path(temp).resolve()
        state, base, held, candidate = (work / name for name in ("state", "baseline", "held", "candidate"))
        state.mkdir()
        with patch.dict(os.environ, {"DEPLOOM_MCP_STATE_DIR": str(state), "DEPLOOM_MCP_LOCAL_CACHE_ONLY": "1",
                                     "DEPLOOM_MCP_RECORDS_DIR": str(state / "records"),
                                     "DEPLOOM_WORKSPACE_NPM_REGISTRY": "https://registry.npmjs.org",
                                     "TZ": "UTC", "NPM_CONFIG_REGISTRY": "https://registry.npmjs.org"}):
            stage(base, (before, old_lock), case.before)
            baseline_advisory(base, case, recipe_id, old_lock, receipt)
            if not args.prepare_only:
                run_arm(base, "baseline", case, out, receipt)
                if case.held_lock == "manifest-only":
                    held_manifest = {**before, "dependencies": {**before["dependencies"], case.package: case.target}}
                    project_files(held, {"package.json": encode(held_manifest)})
                else:
                    held_inputs = (after, new_lock) if case.held_lock == "after" else donor_inputs(fixture, recipe_id, case, "held")
                    if not case.held_sources.keys() <= case.after.keys():
                        raise ValueError("held source overrides must be confined to repaired files")
                    if case.held_sources:
                        receipt["heldSourceOverrides"] = {path: sha(text.encode()) for path, text in case.held_sources.items()}
                    stage(held, held_inputs, {**case.before, **case.held_sources})
                run_arm(held, "held", case, out, receipt)
            if case.after:
                stage(candidate, (after, new_lock), case.before)
                apply_source(candidate, case, state, recipe_id, out, receipt, args.prepare_only)
            else:
                stage(candidate, (before, old_lock), case.before)
                # npm ci consumes the reviewed target lock only after manifest patch verification.
                apply_dependencies(candidate, before, after, receipt)
                (candidate / "package-lock.json").write_bytes(encode(new_lock))
                if not args.prepare_only:
                    run_arm(candidate, "repaired", case, out, receipt)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--recipe", required=True, choices=sorted(CASES))
    parser.add_argument("--donor", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--prepare-only", action="store_true")
    args = parser.parse_args()
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=False)
    receipt = {"schemaVersion": 1, "scope": "INDEPENDENT_RECIPIENT_FIXTURE",
               "recipe": args.recipe, "status": "FAILED", "upstreamAcceptance": "NOT_OBSERVED"}
    try:
        revision = checked(args.donor, ["git", "rev-parse", "HEAD"])
        if revision != _DONOR_REVISION:
            raise ValueError("unexpected donor checkout")
        checked(args.donor, ["git", "diff", "--exit-code", "HEAD", "--", f"fixtures/{args.recipe}"])
        receipt["donorRevision"] = revision
        receipt["toolchain"] = {"node": checked(out, ["node", "--version"]), "npm": checked(out, ["npm", "--version"]),
                                "python": sys.version.split()[0]}
        if not args.prepare_only and (receipt["toolchain"]["node"], receipt["toolchain"]["npm"]) != ("v24.18.0", "11.16.0"):
            raise ValueError("recipient verification requires the pinned Node and npm releases")
        receipt["mcpRevision"] = checked(Path(__file__).resolve().parents[2], ["git", "rev-parse", "HEAD"])
        run_case(args, out, receipt)
        if receipt.get("profileErrors"):
            raise RuntimeError("; ".join(receipt["profileErrors"]))
        receipt["status"] = "PREPARED_WITHOUT_INSTALL_OR_CHECKS" if args.prepare_only else "RECIPIENT_FIXTURE_PASS"
    except Exception as error:
        receipt["error"] = f"{type(error).__name__}: {error}"
        raise
    finally:
        (out / "receipt.json").write_bytes(encode(receipt))


if __name__ == "__main__":
    main()
