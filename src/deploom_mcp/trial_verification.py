"""One explicitly reviewed, disposable npm trial. No delivery or policy authority."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import subprocess
import tempfile

from deploom_mcp import eslint_rules
from deploom_mcp.goal_contract import GoalContractError, canonical_digest
from deploom_mcp.workspace_campaign import _Budget, _json, _require, _sha
from deploom_mcp.workspace_check_coverage import _stylelint_rows
from deploom_mcp.workspace_inventory import _read_bytes, _safe
from deploom_mcp.workspace_lock_drift import _LIMIT, _npm_flags, _npm_profile
from deploom_mcp.workspace_manager_runtime import OFFLINE_PRELOAD
from deploom_mcp.workspace_native_manager import _copy, _file_sha, _operation

_LINT = {"eslint": "eslint/bin/eslint.js", "stylelint": "stylelint/bin/stylelint.mjs"}


def _permitted(trial):
    if trial["source"] != "OFFLINE_NPM" or trial.get("peerCheck", {}).get("status") != "RESOLUTION_PASSED":
        return False
    review = trial["peerChanges"]
    if review["candidateIssueCount"]:
        return False
    if trial["status"] == "NEXT_NATIVE_CHECKS":
        return not review["retainedBindingCount"] and trial["lockCheck"]["code"] == "LOCK_IMPACT_CLOSURE_MATCH"
    return (trial["status"] == "HOLD" and trial["nextAction"] == "REVIEW_HELD_BINDINGS"
            and review.get("scopeReview", {}).get("remainingDelta") == "LOCK_IMPACT_CLOSURE_MATCH"
            and 0 < review["retainedBindingCount"] == len(review["retainedBindings"]) <= 32)


def _tools():
    from workspace_npm_preflight import _workspace_npm_command

    return [Path(p).resolve(strict=True) for p in _workspace_npm_command()]


def _external_tools(project):
    tools = _tools()
    _require(all(not tool.is_relative_to(project) for tool in tools), "TRIAL_PROJECT_TOOLCHAIN_REJECTED")
    return tools


def _snapshot(project, budget):
    from source_snapshot import source_snapshot_fingerprint

    return source_snapshot_fingerprint(project, remaining_budget=budget.remaining)


def _foreign(row, node_host):
    for key, host in (("os", node_host["platform"]), ("cpu", node_host["arch"])):
        allowed = row.get(key)
        if (host and isinstance(allowed, list) and allowed and host not in allowed
                and all(isinstance(v, str) and re.fullmatch("[a-z0-9_]+", v) and v != "any" for v in allowed)):
            return True
    return False


def _platform_omissions(expected, absent, node_host):
    """Only propagate absence when every consumer is already excluded on this platform."""
    from workspace_npm_lock_delta import _edges

    _require(all(expected[p].get("optional") is True for p in absent), "TRIAL_REQUIRED_SLOT_ABSENT")
    foreign = {p for p in absent if _foreign(expected[p], node_host)}
    parents = {p: set() for p in absent if p not in foreign}
    if not parents:
        return 0
    children = {}
    for owner in expected:
        for _, provider in _edges(expected, owner).values():
            if provider and provider[0] in parents:
                parents[provider[0]].add(owner)
                children.setdefault(owner, set()).add(provider[0])
    pending = list(foreign)
    excluded = 0
    while pending:
        owner = pending.pop()
        for child in children.get(owner, ()):
            parents[child].remove(owner)
            if not parents[child]:
                excluded += 1
                pending.append(child)
    _require(excluded == len(parents), "TRIAL_REQUIRED_SLOT_ABSENT")
    return excluded


def _direct_link(path, expected):
    # Compare the link text before following anything, including a possible network target.
    raw = os.readlink(path)
    if os.name == "nt":
        raw = raw.removeprefix("\\\\?\\")
    return raw in (str(expected), os.path.relpath(expected, path.parent))


def _installed_slots(folder, actual, members=()):
    pending = [folder / "node_modules"]
    found = set(members)
    # Inspect member-local installs too. Intermediate node_modules could shadow a root provider.
    for member in members:
        directory = folder / member
        _safe(directory, directory=True)
        for ancestor in directory.parents:
            if ancestor == folder:
                break
            shadow = ancestor / "node_modules"
            _require(not shadow.is_symlink() and not shadow.is_junction() and not shadow.exists(),
                     "TRIAL_WORKSPACE_SHADOW")
        local = directory / "node_modules"
        if local.is_symlink() or local.is_junction() or local.exists():
            pending.append(local)
    while pending:
        directory = pending.pop()
        _safe(directory, directory=True)
        for path in directory.iterdir():
            if directory.name == "node_modules":
                if path.name == ".bin":
                    _safe(path, directory=True)
                    continue
                if path == folder / "node_modules/.package-lock.json":
                    continue
                if path.name.startswith("@"):
                    pending.append(path)
                    continue
            slot = path.relative_to(folder).as_posix()
            _require(slot in actual, "TRIAL_UNEXPECTED_INSTALLED_SLOT")
            found.add(slot)
            if actual[slot].get("link"):
                target = actual[slot]["resolved"]
                _require((target in members if members else target == "")
                         and (path.is_symlink() or path.is_junction())
                         and _direct_link(path, folder / target), "TRIAL_LINK_MISMATCH")
                continue
            _safe(path, directory=True)
            nested = path / "node_modules"
            if nested.is_symlink() or nested.is_junction() or nested.exists():
                pending.append(nested)
    _require(found == actual.keys(), "TRIAL_REQUIRED_SLOT_ABSENT")


def _physical(folder, lock, changes, bindings, node_host, *, members=(), target_slots=None):
    """Compare npm's hidden lock with the reviewed graph and open actual installed manifests."""
    expected = lock["packages"]
    _safe(folder / "node_modules", directory=True)
    actual = _json(_read_bytes(folder / "node_modules/.package-lock.json", _LIMIT))["packages"]
    _require(isinstance(actual, dict) and "" not in actual and not actual.keys() - expected.keys(),
             "TRIAL_UNEXPECTED_INSTALLED_SLOT")
    absent = sorted(expected.keys() - actual.keys() - {""})
    pinned = ({"node_modules/" + change["name"] for change in changes}
              if target_slots is None else set(target_slots))
    pinned.update(members)
    pinned.update("node_modules/" + members[slot] for slot in members)
    pinned.update(binding["slot"] for binding in bindings if binding["slot"] != "")
    pinned.update("node_modules/" + binding["peer"] for binding in bindings)
    _require(pinned <= actual.keys(), "TRIAL_REQUIRED_SLOT_ABSENT")
    inherited = _platform_omissions(expected, absent, node_host)
    _installed_slots(folder, actual, members)
    for slot, row in actual.items():
        _require(canonical_digest(row) == canonical_digest(expected[slot]), "TRIAL_INSTALLED_LOCK_MISMATCH")
        path = folder / slot
        if row.get("link") or slot in members:
            continue
        manifest = _json(_read_bytes(path / "package.json", 2 * 1024 * 1024, root=folder))
        name = row.get("name", slot.rsplit("node_modules/", 1)[-1])
        _require((manifest.get("name"), manifest.get("version")) == (name, row["version"]),
                 "TRIAL_INSTALLED_MANIFEST_MISMATCH")
        for field in ("dependencies", "optionalDependencies", "peerDependencies", "peerDependenciesMeta", "os", "cpu"):
            _require(canonical_digest(manifest.get(field, {})) == canonical_digest(row.get(field, {})),
                     "TRIAL_INSTALLED_METADATA_MISMATCH")
    return {"installedCount": len(actual), "omittedOptionalCount": len(absent), "omittedOptional": absent[:16],
            "omittedViaPlatformParentCount": inherited,
            "expectedInstalledLockDigest": canonical_digest({slot: expected[slot] for slot in actual}),
            "installedLockDigest": canonical_digest(actual)}


def _coverage(baseline, candidate):
    missing = sorted(set(baseline) - set(candidate))
    return {"status": "COVERAGE_REGRESSION" if missing else "COVERAGE_PRESERVED",
            "before": len(baseline), "after": len(candidate), "missingCount": len(missing),
            "missingFiles": missing[:16]}


def _related_slots(review, phase):
    pinned = {"node_modules/" + change["name"] for change in review["changes"]}
    for edge in review["relatedLock"]["bindings"]:
        if phase == "baseline":
            pinned.update((edge["previousSlot"], edge["fromSlot"]))
        else:
            pinned.update((edge["slot"], edge["toSlot"]))
    return pinned


def _run_copy(root, phase, project, review, inputs, manifest, lock, registry, cache, held, budget, result, *, workspace=None, captures=None):
    """Use a fresh source copy and separate npm configs for each side of a lint comparison."""
    state = root / ("state-" + phase)
    state.mkdir()
    folder = root / phase
    _copy(project, folder, review["sourceKey"], budget)
    for name, raw in inputs.items():
        _require(_read_bytes(folder / name, _LIMIT) == raw, "TRIAL_SOURCE_PREIMAGE_CHANGED")
    _require(not (folder / "node_modules").exists() and not (folder / "node_modules").is_symlink()
             and ((folder / ".npmrc").exists() == (".npmrc" in inputs)), "TRIAL_CLEAN_COPY_REQUIRED")
    if phase == "baseline" and "artifactEvidence" in review:
        (folder / "package-lock.json").write_bytes(json.dumps(lock).encode())
    if phase == "candidate":
        manifests = workspace["manifests"] if workspace else {"package.json": manifest}
        for name, data in {**manifests, "package-lock.json": lock}.items():
            edited = json.dumps(data, ensure_ascii=True).encode()
            if not workspace or canonical_digest(data) != canonical_digest(_json(inputs[name])):
                (folder / name).write_bytes(edited)
    if "configRepair" in review:
        from deploom_mcp.lint_config import stage_config

        repair = review["configRepair"]
        stage_config(folder, phase, repair)
        result[phase + "ConfigSha256"] = repair["afterSha256" if phase == "candidate" else "beforeSha256"]
    sealed = _snapshot(folder, budget)
    env, flags = _npm_profile(state, cache, registry, held)
    if workspace:
        from deploom_mcp.workspace_joint_trial import workspace_flags

        flags = workspace_flags(flags)
    node, npm = _external_tools(project)
    observations = result["operations"]
    preload = root / "offline.cjs"

    def run(label, argv, *, app=False):
        _require([_file_sha(node), _file_sha(npm)] == review["toolHashes"], "TRIAL_TOOLCHAIN_CHANGED")
        _require(_snapshot(folder, budget) == sealed, "TRIAL_COPY_CHANGED")
        proc = _operation(node, env, state, preload, folder, phase + "-" + label, argv, observations, budget,
                          app=app, scoped_read=True)
        _require(_snapshot(folder, budget) == sealed, "TRIAL_COPY_CHANGED")
        return proc

    def native(label, args):
        proc = run(label, [npm, *args, *flags])
        _require(proc.returncode == 0, "TRIAL_" + label.upper() + "_FAILED")

    for label, args in review["npmCommands"]:
        native(label, args)
        if label == "install" and phase == "candidate":
            result["installation"] = "OFFLINE_CI_PASSED"

    def inspect_tree():
        tree_scope = {"members": workspace["members"], "target_slots": workspace["targetSlots"]} if workspace else {}
        bindings = review["bindings"] + [{"slot": row["slot"], "peer": row["dependency"]}
                                         for row in review.get("ordinaryPatchBindings", [])]
        if "relatedLock" in review:
            tree_scope["target_slots"] = _related_slots(review, phase)
        return _physical(folder, lock, review["changes"], bindings, review["nodeHost"], **tree_scope)

    physical = inspect_tree()
    result[phase + "Tree"] = physical

    def app(label, argv):
        proc = run(label, argv, app=True)
        _require(inspect_tree() == physical, "TRIAL_TREE_CHANGED")
        return proc

    lint = review["lint"]
    checked = None
    if lint:
        tool = folder / "node_modules" / _LINT[lint]
        if lint == "stylelint" and not tool.exists():
            tool = tool.with_suffix(".js")
        _require(tool.is_file() and tool.resolve() == tool, "TRIAL_LINTER_UNAVAILABLE")
        if lint == "eslint":
            # ESLint removes the cache path on startup even with caching disabled.
            scratch = state / "eslint-cache"
            scratch.mkdir()
            helper = eslint_rules.HELPER
            _require(_file_sha(helper) == review["eslintObserverSha256"], "TRIAL_TOOLCHAIN_CHANGED")
            args = [f"--allow-fs-read={scratch}", f"--allow-fs-write={scratch}", f"--allow-fs-read={helper}",
                    helper, scratch / "unused"]
            if "configRepair" in review:
                args.append(review["configRepair"]["entry"])
            proc = app("lint", args)
            _require(proc.returncode in (0, 1), "TRIAL_LINT_INVOCATION_FAILED")
            checked, result[phase + "Rules"] = eslint_rules.observation(proc.stdout, folder, proc.returncode)
        else:
            args = [tool, "--formatter", "json", "**/*.{css,scss,less}"]
            if "configRepair" in review:
                args[-1:-1] = ["--config", review["configRepair"]["entry"]]
            proc = app("lint", args)
            _require(proc.returncode in (0, 2), "TRIAL_LINT_INVOCATION_FAILED")
            checked = set(_stylelint_rows(_json(proc.stdout.encode()), folder, proc.returncode, set()))
        result[phase + "LintExit"] = proc.returncode
        result[phase + "LintFiles"] = {"count": len(checked), "digest": canonical_digest(sorted(checked))}
    if (phase == "candidate" or captures is not None) and review["tsconfig"]:
        output = root / ("emit" if phase == "candidate" else "baseline-emit")
        output.mkdir()
        compiler = folder / "node_modules/typescript/lib/tsc.js"
        _require(compiler.is_file() and compiler.resolve() == compiler, "TRIAL_COMPILER_UNAVAILABLE")
        proc = app("compile", [f"--allow-fs-write={output}", compiler, "--pretty", "false",
                               "-p", review["tsconfig"], "--composite", "false", "--incremental", "false",
                               "--noEmit", "false", "--noEmitOnError", "true", "--outDir", output])
        emitted = sum(p.is_file() and p.suffix in {".js", ".cjs", ".mjs", ".jsx"} for p in output.rglob("*"))
        field = "compilation" if phase == "candidate" else "baselineCompilation"
        result[field] = {"exit": proc.returncode, "emittedJavaScript": emitted,
                         "diagnostics": sorted(set(re.findall(r"\bTS[0-9]{4,6}\b", proc.stdout)))[:16]}
        if captures is None:
            _require(proc.returncode == 0 and emitted, "TRIAL_COMPILE_FAILED")
        else:
            captures[phase] = (proc.stdout, proc.returncode, folder)
    return checked


def verify_trial(project, cache, trial, options, *, inputs, manifest, proposed, registry, held, changes, workspace=None, effective=None):
    result = {"schemaVersion": 1, "authority": "ISOLATED_CHECKS_ONLY", "trial": trial,
              "applyAuthorized": False, "executionReady": False, "fullAcceptance": False,
              "security": "NOT_EVALUATED", "installation": "NOT_RUN", "operations": [],
              "compilation": "NOT_RUN", "coverage": "NOT_RUN"}
    # A single clean installation can take over four minutes on Windows.
    advisory = getattr(options, "advisory", None) is not None
    compare_ts = getattr(options, "compare_typescript", False)
    budget = _Budget(900 if options.lint or compare_ts or effective is not None else 600 if advisory else 300)
    try:
        drift = None
        if effective is not None:
            _require(not (advisory or getattr(options, "review_lock_drift", False)),
                     "TRIAL_RECOVERY_REQUIRES_SEPARATE_DRIFT_AND_ADVISORY_CHECKS")
        reviewed = trial
        permitted = _permitted(trial)
        if (not workspace and not permitted and getattr(options, "review_related_lock", False)
                and trial.get("lockCheck", {}).get("code") in ("LOCK_UNRELATED_NODE_DELTA", "HELD_LOCK_PROVIDER_CHANGED")):
            from deploom_mcp.trial_related import review_related

            trial["relatedLock"] = review_related(effective or _json(inputs["package-lock.json"]), proposed, changes, trial)
            permitted = True
        if (not workspace and not permitted and trial.get("lockCheck", {}).get("code") == "LOCK_UNRELATED_NODE_DELTA"
                and trial.get("nextAction") == "REVIEW_LOCK_DELTA" and trial["source"] == "OFFLINE_NPM"):
            result["nextAction"] = "REPEAT_WITH_REVIEW_LOCK_DRIFT"
            if getattr(options, "review_lock_drift", False):
                from deploom_mcp.trial_drift import review_metadata

                drift, checked = review_metadata(project, inputs, proposed, manifest, cache, registry,
                                                 held, changes, trial,
                                                 review_patch=getattr(options, "review_patch_bindings", False))
                result["lockDrift"] = drift
                result["nextAction"] = drift["nextAction"]
                if checked and _permitted({**checked, "source": trial["source"]}):
                    drift.update(status="REQUIRES_EXPLICIT_REVIEW", nextAction="REVIEW_METADATA_AND_BINDINGS")
                    result["nextAction"] = drift["nextAction"]
                    reviewed = checked
                    permitted = True
        if not permitted:
            return {**result, "status": "BLOCKED", "reason": trial.get("reason", trial.get("nextAction"))}
        if workspace:
            _require(not (options.lint or options.tsconfig or advisory or getattr(options, "repair_config", None)),
                     "TRIAL_WORKSPACE_SUPPORTS_NATIVE_CHECKS_ONLY")
        _require(not compare_ts or options.tsconfig, "TRIAL_INVALID_TSCONFIG")
        if options.tsconfig is not None:
            path = Path(options.tsconfig)
            _require(re.fullmatch(r"[a-zA-Z0-9_./-]+\.json", options.tsconfig)
                     and path.as_posix() == options.tsconfig and not path.is_absolute()
                     and ".." not in path.parts and "node_modules" not in path.parts
                     and (project / path).resolve(strict=True) == project / path, "TRIAL_INVALID_TSCONFIG")
        from npm_platform_obligations import observe_node_host

        hashes = [_file_sha(path) for path in _external_tools(project)]
        review = {"schemaVersion": 1, "trialDigest": canonical_digest(trial), "sourceKey": _snapshot(project, budget),
                  "projectDigest": _sha(str(project).encode()), "candidateDigest": trial["candidateDigest"],
                  "changes": changes, "bindings": trial["peerChanges"]["retainedBindings"],
                  "cacheDigest": _sha(str(cache.resolve(strict=True)).encode()),
                  "npmFlags": _npm_flags(Path("<state>"), "<cache>", registry, held),
                  "npmCommands": [["lock_tree", ["ls", "--package-lock-only", "--all", "--parseable"]],
                                  ["install", ["ci"]], ["installed_tree", ["ls", "--all", "--parseable"]]],
                  "nodeHost": observe_node_host(expected_node_sha256=hashes[0]),
                  "toolHashes": hashes, "npm": trial["npm"],
                  "lint": options.lint, "tsconfig": options.tsconfig, "scriptsEnabled": False,
                  "checkProfile": "offline-trial-v2",
                  "cleanInstalls": 2 if options.lint or advisory or compare_ts else 1}
        if compare_ts:
            review["compareTypescript"] = True
        if workspace:
            from deploom_mcp.workspace_joint_trial import workspace_flags

            review.update(checkProfile="offline-workspace-trial-v1", npmFlags=workspace_flags(review["npmFlags"]),
                          workspaceMembers=workspace["members"], targetSlots=workspace["targetSlots"],
                          affectedOwners=trial["affectedOwners"])
        for field in ("artifactEvidence", "overrideReview", "relatedLock"):
            if field in trial:
                review[field] = trial[field]
        ordinary = reviewed["peerChanges"].get("scopeReview", {}).get("ordinaryPatchBindings", [])
        if ordinary:
            _require(getattr(options, "review_patch_bindings", False), "TRIAL_PATCH_BINDING_REVIEW_REQUIRED")
            review["ordinaryPatchBindings"] = ordinary
        if advisory:
            from deploom_mcp.trial_advisory import check_root, review_result, review_target

            check_root(_json(inputs["package.json"]), _json(inputs["package-lock.json"]))
            check_root(manifest, proposed)
            review["advisory"], records = review_target(project, options)
            result["security"] = "UNPROVEN"
        if drift:
            review["lockDrift"] = drift
        if options.lint or advisory or compare_ts:
            review["checkOrder"] = ["candidate", "baseline"]
        if options.lint == "eslint":
            review["eslintObserverSha256"] = _file_sha(eslint_rules.HELPER)
            review["checkProfile"] = "offline-eslint-rules-v1"
            result["ruleComparison"] = {"status": "UNPROVEN"}
        if getattr(options, "repair_config", None) is not None:
            from deploom_mcp.lint_config import propose

            # File coverage does not prove which rules ran, or that their semantics are equivalent.
            result["configRuleEffect"] = "UNPROVEN"
            review["configRepair"] = propose(project, options.repair_config, options.recipe, lint=options.lint,
                                             original=_json(inputs["package-lock.json"]), proposed=proposed,
                                             changes=changes)
            _require(_snapshot(project, budget) == review["sourceKey"], "TRIAL_SOURCE_CHANGED")
        digest = canonical_digest(review)
        result.update(review=review, reviewDigest=digest)
        if not options.install:
            return {**result, "status": "AWAITING_APPROVAL"}
        _require(options.approved_review == digest, "TRIAL_STALE_OR_PARTIAL_APPROVAL")
        with tempfile.TemporaryDirectory(prefix="deploom-approved-") as temp:
            root = Path(temp).resolve()
            (root / "offline.cjs").write_text(OFFLINE_PRELOAD, encoding="utf-8")
            # A broken original lock must not hide a successful repair or imply equal lint coverage.
            if options.lint:
                result["coverage"] = {"status": "COVERAGE_UNPROVEN", "phase": "candidate"}
            result["phase"] = "candidate"
            captures = {}
            extra = {"captures": captures} if compare_ts else {}
            candidate = _run_copy(root, "candidate", project, review, inputs, manifest, proposed,
                                  registry, cache, held, budget, result, **extra,
                                  **({"workspace": workspace} if workspace else {}))
            if options.lint or advisory or compare_ts:
                result["phase"] = "baseline"
                if options.lint:
                    result["coverage"]["phase"] = "baseline"
                baseline = _run_copy(root, "baseline", project, review, inputs, _json(inputs["package.json"]),
                                     effective or _json(inputs["package-lock.json"]), registry, cache, held, budget, result, **extra)
                result["phase"] = "comparison"
            if compare_ts:
                from .typecheck_comparison import compare

                _require(_snapshot(project, budget) == review["sourceKey"], "TRIAL_SOURCE_CHANGED")
                try:
                    comparison = compare(captures["baseline"], captures["candidate"], locations=True)
                except ValueError:
                    raise GoalContractError("TRIAL_INCOMPLETE_TYPESCRIPT_OUTPUT") from None
                for field in ("compilation", "baselineCompilation"):
                    run = result[field]
                    _require(run["exit"] or run["emittedJavaScript"], "TRIAL_COMPILE_FAILED")
                result["typecheckComparison"] = comparison
                _require(not result["compilation"]["exit"], "TRIAL_COMPILE_FAILED")
                _require(not result["baselineCompilation"]["exit"], "TRIAL_BASELINE_COMPILE_FAILED")
            if advisory:
                report = review_result(root, _json(inputs["package-lock.json"]), proposed, review, result, records)
                _require(review_target(project, options)[0] == review["advisory"], "ADVISORY_EDITION_CHANGED")
                result["advisory"] = report
                result["security"] = "SINGLE_ADVISORY_" + report["status"]
                _require(report["status"] == "REMOVED", result["security"])
            if options.lint:
                result["coverage"] = _coverage(baseline, candidate)
                if options.lint == "eslint":
                    result["ruleComparison"] = eslint_rules.compare(baseline, candidate)
                _require(not result["coverage"]["missingCount"], "TRIAL_COVERAGE_REGRESSION")
                if options.lint == "eslint":
                    status = result["ruleComparison"]["status"]
                    _require(status != "RULE_REGRESSION", "TRIAL_ESLINT_RULE_REGRESSION")
                    _require(status == "NO_WEAKENING_OBSERVED", "TRIAL_ESLINT_OPTIONS_REVIEW_REQUIRED")
                if options.lint == "stylelint" and "configRepair" in review:
                    _require(any(f.endswith(".scss") for f in baseline & candidate), "TRIAL_SCSS_COVERAGE_UNPROVEN")
                _require(result["candidateLintExit"] == 0, "TRIAL_LINT_FAILED")
                if options.lint == "eslint":
                    _require(result["baselineLintExit"] == 0, "TRIAL_BASELINE_LINT_FAILED")
            _require(_snapshot(project, budget) == review["sourceKey"], "TRIAL_SOURCE_CHANGED")
        result.pop("nextAction", None)
        return {**result, "phase": "complete", "status": "REQUESTED_CHECKS_PASSED"}
    except GoalContractError as exc:
        if result.get("phase") == "baseline":
            result["nextAction"] = "REPRODUCE_BASELINE_SEPARATELY_AND_REVIEW_AGAIN"
            if exc.code == "TRIAL_LOCK_TREE_FAILED":
                result["baselineIssue"] = "ORIGINAL_LOCK_REJECTED_BY_NPM_LS"
                result["nextAction"] = "CHECK_ORIGINAL_LOCK_WITH_NPM_LS_PACKAGE_LOCK_ONLY"
        elif result.get("phase") == "candidate":
            result["nextAction"] = "CHECK_CANDIDATE_BEFORE_COMPARING"
        return {**result, "status": "STOPPED", "reason": exc.code}
    except (OSError, RuntimeError, ValueError, TypeError, KeyError, subprocess.SubprocessError) as exc:
        reason = "TRIAL_VERIFICATION_UNPROVEN"
        if isinstance(exc, (TimeoutError, subprocess.TimeoutExpired)) or str(exc).startswith("SOURCE_MATERIALIZATION_TIMEOUT:"):
            reason = "TRIAL_VERIFICATION_TIMEOUT"
        return {**result, "status": "STOPPED", "reason": reason}
