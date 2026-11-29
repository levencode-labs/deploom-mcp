"""Prove and replay a two-step npm workspace path using the installed CLI."""
from __future__ import annotations

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys

from deploom_mcp.distribution import resolve_core_dir
from deploom_mcp.workspace_finalize import workspace_toolchain
from smoke_react_workspace import check_pinned_artifacts, dump, place
from smoke_workspace_campaign import hashes

_NUMBER_INTEGRITIES = {
    "5.0.0": "sha512-LmVHHP5dTJwrwZg2Jjqp7K5jpvcnYvYD1LMpvGadMsMv5+WXoDSLBQ0+zmuBJmuZGh2J2K845ygj/YukxUnr4A==",
    "6.0.0": "sha512-Wu1VHeILBK8KAWJUAiSZQX94GmOE45Rg6/538fKwiloUu21KncEkYGPqob2oSZ5mUT73vLGrHQjKw3KMPwfDzg==",
}
_CHECK = b"""const assert = require('node:assert/strict');
const {createRequire} = require('node:module');
const {resolve} = require('node:path');
const forOwner = owner => createRequire(resolve('packages/' + owner + '/package.json'));
const mode = require('./migration-mode.cjs');
const tools = forOwner('tools');
assert.equal(tools('is-number/package.json').version, mode.number);
assert.equal(tools('is-number')('42'), true);
const app = forOwner('app');
const react = app('react');
assert.equal(react.version, mode.react);
assert.equal(app('react-dom/package.json').version, mode.react);
assert.equal(app('react-dom/server').renderToString(react.createElement('main', null, 'path proof')), '<main>path proof</main>');
const held = forOwner('held');
assert.equal(held('js-tokens/package.json').version, '4.0.0');
assert.deepEqual('value = 7'.match(held('js-tokens').default), ['value', ' ', '=', ' ', '7']);
"""


def run(out, cache):
    core = resolve_core_dir()
    if core.name != "_core":
        raise RuntimeError("run with the installed MCP wheel")
    sys.path.insert(0, str(core))
    from draft_npm_preflight import _npm_command
    from source_snapshot import source_snapshot_fingerprint
    from workspace_npm_preflight import WORKSPACE_NPM_POLICY, isolated_workspace_npm_environment

    out.mkdir()
    scratch, empty_cache = out / "scratch", out / "empty-cache"
    scratch.mkdir()
    empty_cache.mkdir()
    os.environ["GIT_CEILING_DIRECTORIES"] = str(out)
    registry = "https://registry.npmjs.org"
    fixture = json.loads((Path(__file__).resolve().parents[1] / "tests/fixtures/react_workspace.json").read_bytes())
    older = {f"is-number@{version}": {"name": "is-number", "version": version, "integrity": integrity,
                                    "url": f"{registry}/is-number/-/is-number-{version}.tgz"}
             for version, integrity in _NUMBER_INTEGRITIES.items()}
    artifacts = {**fixture["artifacts"], **older}
    npm = _npm_command()
    env = isolated_workspace_npm_environment(os.environ)

    def execute(label, argv, directory=out, environment=None):
        result = subprocess.run([*map(str, argv)], cwd=directory, env=environment, capture_output=True,
                                text=True, encoding="utf-8", errors="replace", timeout=200)
        (out / (label + ".stdout.txt")).write_text(result.stdout, encoding="utf-8")
        (out / (label + ".stderr.txt")).write_text(result.stderr, encoding="utf-8")
        if result.returncode:
            raise RuntimeError(f"{label} exited {result.returncode}: {result.stdout[-2400:]} {result.stderr[-2400:]}")
        return result.stdout.strip()

    def cli(label, *args, environment=None):
        return json.loads(execute(label, [sys.executable, "-m", "deploom_mcp.workspace_edits", *args], environment=environment))

    if (execute("node", [npm[0], "--version"]), execute("npm", [*npm, "--version"])) != ("v24.18.0", "11.16.0"):
        raise RuntimeError("unexpected Node/npm toolchain")
    for config in ("user.npmrc", "global.npmrc"):
        (out / config).touch(exist_ok=False)
    common = ["--registry", registry, "--cache", cache, "--userconfig", out / "user.npmrc", "--globalconfig", out / "global.npmrc"]
    seed = older if cache.exists() else artifacts
    cache.mkdir(exist_ok=True)
    for index, (spec, row) in enumerate(seed.items()):
        observed = execute(f"pin-{index}", [*npm, "view", spec, "dist.integrity", "--json", *common], environment=env)
        if json.loads(observed) != row["integrity"]:
            raise RuntimeError("public npm integrity drift")
        execute(f"seed-{index}", [*npm, "cache", "add", spec, "--ignore-scripts", *common], environment=env)

    project, state = out / "original", out / "campaign"
    app, legacy, tools = ("packages/" + name for name in ("app", "held", "tools"))
    owner = lambda name, deps: dump({"name": f"deploom-path-{name}", "version": "1.0.0", "private": True, "dependencies": deps})
    profile = ["npm ls --all", "node verify.cjs"]
    mode = lambda number, react: b"module.exports = " + dump({"number": number, "react": react})
    modes = [mode("5.0.0", "18.3.1"), mode("6.0.0", "18.3.1"), mode("7.0.0", "19.0.0")]
    place(project, {
        "package.json": dump({"name": "deploom-path-fixture", "version": "1.0.0", "private": True,
                              "workspaces": ["packages/*"], "dependencies": {"react": "18.3.1"}}),
        f"{app}/package.json": owner("app", {"react": "18.3.1", "react-dom": "18.3.1"}),
        f"{tools}/package.json": owner("tools", {"is-number": "5.0.0"}),
        f"{legacy}/package.json": owner("held", {"js-tokens": "4.0.0"}),
        "migration-mode.cjs": modes[0],
        ".npmrc": b"save-exact=true\n",
        "verify.cjs": _CHECK,
    })
    execute("baseline-lock", [*npm, "install", "--package-lock-only", *WORKSPACE_NPM_POLICY, *common],
            directory=project, environment=env)
    check_pinned_artifacts(json.loads((project / "package-lock.json").read_bytes())["packages"], artifacts, registry)
    original = hashes(project)
    selector = lambda owner, package: {"owner": owner, "section": "dependencies", "name": package}
    repair = lambda left, right: [{"path": "migration-mode.cjs", "beforeSha256": sha256(modes[left]).hexdigest(),
                                   "afterSha256": sha256(modes[right]).hexdigest()}]
    graph = {
        "schemaVersion": 1, "start": "old", "goal": "final",
        "campaign": {"schemaVersion": 1, "goal": "TARGETED_UPGRADE", "registry": registry,
                     "sourceSnapshotKey": source_snapshot_fingerprint(project),
                     "baselineLockSha256": original["package-lock.json"], "toolchain": workspace_toolchain(),
                     "checks": profile, "heldOwners": [legacy]},
        "selectors": [selector(tools, "is-number"), selector(".", "react"),
                      selector(app, "react"), selector(app, "react-dom")],
        "nodes": {"old": ["5.0.0"] + ["18.3.1"] * 3, "bridge": ["6.0.0"] + ["18.3.1"] * 3,
                  "split": ["5.0.0", "18.3.1", "18.3.1", "19.0.0"], "final": ["7.0.0"] + ["19.0.0"] * 3},
        "edges": [
            {"id": "direct", "from": "old", "to": "final", "cost": 1, "sourceRepairs": repair(1, 2)},
            {"id": "split", "from": "old", "to": "split", "cost": 1},
            {"id": "bridge", "from": "old", "to": "bridge", "cost": 2, "sourceRepairs": repair(0, 1)},
            {"id": "finish", "from": "bridge", "to": "final", "cost": 2, "sourceRepairs": repair(1, 2)},
        ],
        "limits": {"maxStates": 8, "maxTransitions": 8, "maxNativeInvocations": 12, "maxSeconds": 120},
    }

    def plan(label, request, cache_dir=cache, environment=None):
        path = out / (label + ".json")
        path.write_bytes(dump(request))
        return cli(label, "plan-path", project, path, "--cache", cache_dir, "--scratch", scratch, environment=environment)

    selected = plan("found", graph)
    no_path = plan("no-path", {**graph, "edges": [graph["edges"][0]]})
    unknown = plan("unknown", {**graph, "edges": [graph["edges"][2]]}, empty_cache)
    exhausted = plan("budget", {**graph, "edges": [graph["edges"][2]],
                                "limits": {**graph["limits"], "maxNativeInvocations": 0}})
    fake_npm = out / "foreign-npm" / "npm-cli.js"
    place(fake_npm.parent, {fake_npm.name: b"console.error('npm error code ERESOLVE'); process.exitCode = 1;\n"})
    foreign = plan("foreign", {**graph, "edges": [graph["edges"][2]]},
                   environment={**os.environ, "DEPLOOM_WORKSPACE_NPM_ENTRYPOINT": str(fake_npm)})
    terminal = (selected, no_path, unknown, exhausted, foreign)
    if ([row["status"] for row in terminal] !=
            ["PATH_PROVEN", "NO_PROVEN_PATH", "UNKNOWN", "BUDGET_EXHAUSTED", "UNKNOWN"]
            or [edge["reason"] for edge in foreign["edges"]] != ["WORKSPACE_PATH_RESOLVER_IDENTITY_DRIFT"]
            or "campaignPlan" in foreign):
        raise RuntimeError(f"unexpected planning statuses or foreign resolver evidence: {terminal}")
    observed = {row["id"]: row for row in selected["edges"]}
    if ([row["id"] for row in selected["path"]] != ["bridge", "finish"] or selected["executionReady"] is not False
            or selected["authority"] != "PLANNING_ONLY" or selected["verification"] != "NOT_RUN"
            or observed["direct"]["reason"] != "WORKSPACE_PATH_RECIPE_PREIMAGE_MISMATCH"
            or observed["split"]["status"] != "BLOCKED"
            or observed["split"]["reason"] not in {"ERESOLVE", "LOCK_PEER_MISMATCH", "HELD_LOCK_PROVIDER_CHANGED"}
            or observed["split"]["resolverToolchain"] != graph["campaign"]["toolchain"]
            or any(observed[edge]["rootNpmrcSha256"] != original[".npmrc"] for edge in ("split", "bridge", "finish"))
            or len(observed["split"]["resolverIdentitySha256"]) != 64
            or len(observed["split"]["resolverReceiptSha256"]) != 64
            or len(observed["split"]["sourceManifestSetSha256"]) != 64
            or selected["search"]["nativeInvocationsUpperBound"] > graph["limits"]["maxNativeInvocations"]):
        raise RuntimeError(f"search evidence or bounded authority differs: {selected}")

    plan_file = out / "approved.json"
    plan_file.write_bytes(dump(selected["campaignPlan"]))
    active = cli("begin", "campaign", "begin", project, state, plan_file,
                 "--expected-plan-sha256", sha256(plan_file.read_bytes()).hexdigest())
    for index, stage in enumerate(("baseline", "bridge", "finish")):
        identity = ["--campaign-id", active["campaignId"], "--plan-digest", active["planDigest"],
                    "--expect-checkpoint", active["checkpointIdentity"]]
        repairs = []
        if index:
            repair_dir = out / ("repair-" + stage)
            place(repair_dir, {"migration-mode.cjs": modes[index]})
            repairs = ["--repairs-dir", repair_dir]
        prepared = cli(stage + "-prepare", "campaign", "prepare", state, *identity, "--cohort", stage, "--cache", cache, *repairs)
        if index and (prepared["prepared"]["lockSha256"] != observed[stage]["candidateLockSha256"]
                      or prepared["prepared"]["resolverIdentitySha256"] != observed[stage]["resolverIdentitySha256"]):
            raise RuntimeError("P01 re-resolution differs from the lock-only proof")
        active = cli(stage + "-advance", "campaign", "advance", state, *identity, "--cache", cache,
                     "--approve", prepared["prepared"]["sha256"])
        checkpoint = active["activeCheckpoint"]
        verified = json.loads((state / "attempts" / checkpoint["attemptId"] / "verification.json").read_bytes())
        if (verified["installation"]["status"] != "FRESH_COLD_FROZEN_INSTALL_OBSERVED"
                or [row["status"] for row in verified["commandObservations"]] != ["PASS"] * len(profile)):
            raise RuntimeError("accepted edge did not run the real P01 profile")
    result = state / active["activeCheckpoint"]["relativeSource"]
    if (active["phase"] != "COMPLETE" or hashes(project) != original
            or sha256((result / f"{legacy}/package.json").read_bytes()).hexdigest() != original[f"{legacy}/package.json"]):
        raise RuntimeError("P01 replay changed held or original source")
    check_pinned_artifacts(json.loads((result / "package-lock.json").read_bytes())["packages"], artifacts, registry)
    (out / "report.json").write_bytes(dump({"status": "P02_FIXTURE_PASSED", "planning": selected, "checkpoint": active,
                                          "negativeCases": {label: row["status"] for label, row in
                                                            zip(("exhausted", "unknown", "noPath", "foreignResolver"),
                                                                (exhausted, unknown, no_path, foreign))},
                                          "foreignResolver": foreign["edges"]}))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--cache", required=True, type=Path)
    args = parser.parse_args()
    run(args.out.resolve(), args.cache.resolve())
