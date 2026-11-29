"""Exercise the installed workspace campaign CLI with pinned public React peers."""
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


def hashes(project):
    return {path.relative_to(project).as_posix(): sha256(path.read_bytes()).hexdigest()
            for path in project.rglob("*") if path.is_file()}


def run(out, cache):
    core = resolve_core_dir()
    if core.name != "_core":
        raise RuntimeError("run with the installed MCP wheel")
    sys.path.insert(0, str(core))
    from draft_npm_preflight import _npm_command
    from source_snapshot import source_snapshot_fingerprint
    from workspace_npm_preflight import WORKSPACE_NPM_POLICY, isolated_workspace_npm_environment

    out.mkdir()
    os.environ["GIT_CEILING_DIRECTORIES"] = str(out)
    registry = "https://registry.npmjs.org"
    fixture = json.loads((Path(__file__).resolve().parents[1] / "tests/fixtures/react_workspace.json").read_bytes())
    independent = {"name": "is-number", "version": "6.0.0", "url": registry + "/is-number/-/is-number-6.0.0.tgz",
                   "integrity": "sha512-Wu1VHeILBK8KAWJUAiSZQX94GmOE45Rg6/538fKwiloUu21KncEkYGPqob2oSZ5mUT73vLGrHQjKw3KMPwfDzg=="}
    artifacts = {**fixture["artifacts"], "is-number@6.0.0": independent}
    checks = ["npm ls --all", "node app.cjs", "node held.cjs", "node tools.cjs"]
    npm = _npm_command()
    pin = lambda cwd, artifact: sha256((cwd / artifact).read_bytes()).hexdigest()
    env = isolated_workspace_npm_environment(os.environ)

    def execute(label, argv, cwd=out, environment=None, expected=0):
        result = subprocess.run([*map(str, argv)], cwd=cwd, env=environment, text=True, encoding="utf-8",
                                errors="replace", capture_output=True, timeout=200)
        (out / f"{label}.stdout.txt").write_text(result.stdout, encoding="utf-8")
        (out / f"{label}.stderr.txt").write_text(result.stderr, encoding="utf-8")
        if result.returncode != expected:
            raise RuntimeError(f"{label} exited {result.returncode}: {result.stdout[-2000:]} {result.stderr[-2000:]}")
        return result.stdout.strip()

    if (execute("node", [npm[0], "--version"]), execute("npm", [*npm, "--version"])) != ("v24.18.0", "11.16.0"):
        raise RuntimeError("campaign smoke requires the pinned toolchain")
    for name in ("user.npmrc", "global.npmrc"):
        (out / name).touch(exist_ok=False)
    common = ["--registry", registry, "--cache", cache, "--userconfig", out / "user.npmrc",
              "--globalconfig", out / "global.npmrc"]
    seed = [independent] if cache.exists() else artifacts.values()
    cache.mkdir(exist_ok=True)
    for index, row in enumerate(seed):
        spec = f'{row["name"]}@{row["version"]}'
        found = execute(f"pinned-{index}", [*npm, "view", spec, "dist.integrity", "--json", *common], environment=env)
        if json.loads(found) != row["integrity"]:
            raise RuntimeError("published npm integrity differs from the retained fixture")
        execute(f"cache-{index}", [*npm, "cache", "add", spec, "--ignore-scripts", *common], environment=env)

    project = out / "preimage"
    legacy, app, tools = ("packages/" + name for name in ("legacy", "app", "tools"))
    owner = lambda name, dependencies: dump({"name": f"deploom-campaign-{name}", "version": "1.0.0",
                                            "private": True, "dependencies": dependencies})
    place(project, {
        "package.json": dump({"name": "deploom-campaign-fixture", "version": "1.0.0", "private": True,
                              "workspaces": ["packages/*"], "dependencies": {"react": "18.3.1"}}),
        f"{app}/package.json": owner("app", {"react": "18.3.1", "react-dom": "18.3.1"}),
        f"{legacy}/package.json": owner("legacy", {"js-tokens": "4.0.0"}),
        f"{tools}/package.json": owner("tools", {"is-number": "6.0.0"}),
        "app.cjs": b"""const assert = require('node:assert/strict');
const get = require('node:module').createRequire(require('node:path').resolve('packages/app/package.json'));
const React = get('react');
assert.equal(React.version, require('./campaign-mode.cjs'));
assert.equal(get('react-dom/package.json').version, React.version);
assert.equal(get('react-dom/server').renderToString(React.createElement('main', null, 'campaign')), '<main>campaign</main>');
""",
        "campaign-mode.cjs": b"module.exports = '18.3.1';\n",
        "held.cjs": b"""const assert = require('node:assert/strict');
const get = require('node:module').createRequire(require('node:path').resolve('packages/legacy/package.json'));
assert.equal(get('js-tokens/package.json').version, '4.0.0');
assert.deepEqual('const value = 7'.match(get('js-tokens').default), ['const', ' ', 'value', ' ', '=', ' ', '7']);
""",
        "tools.cjs": b"""const assert = require('node:assert/strict');
const get = require('node:module').createRequire(require('node:path').resolve('packages/tools/package.json'));
assert.equal(get('is-number')('23'), true);
assert.equal(get('is-number')('NaN'), false);
""",
        "unrelated.txt": b"original campaign input\n",
    })
    execute("baseline-lock", [*npm, "install", "--package-lock-only", *WORKSPACE_NPM_POLICY, *common],
            cwd=project, environment=env)
    check_pinned_artifacts(json.loads((project / "package-lock.json").read_bytes())["packages"], artifacts, registry)
    original = hashes(project)
    proposed = out / "repairs"
    place(proposed, {"campaign-mode.cjs": b"module.exports = '19.0.0';\n"})
    version = lambda owner, name: {"owner": owner, "section": "dependencies", "name": name,
                                   "fromSpec": "18.3.1", "toVersion": "19.0.0"}
    selected = [version(".", "react"), version(app, "react"), version(app, "react-dom")]
    tools_cohort = {"id": "tools", "changes": [{"owner": tools, "section": "dependencies", "name": "is-number",
                                                  "fromSpec": "6.0.0", "toVersion": "7.0.0"}]}
    repair = {"path": "campaign-mode.cjs", "beforeSha256": original["campaign-mode.cjs"],
              "afterSha256": pin(proposed, "campaign-mode.cjs")}
    request = {"schemaVersion": 1, "goal": "TARGETED_UPGRADE", "sourceSnapshotKey": source_snapshot_fingerprint(project),
               "baselineLockSha256": original["package-lock.json"], "toolchain": workspace_toolchain(),
               "registry": registry, "checks": checks, "heldOwners": [legacy],
               "cohorts": [tools_cohort, {"id": "react-pair", "changes": selected, "sourceRepairs": [repair]}]}

    def campaign(label, *argv, expected=0):
        output = execute(label, [sys.executable, "-m", "deploom_mcp.workspace_edits", "campaign", *argv], expected=expected)
        return json.loads(output)

    def identity(state, **overrides):
        values = {"campaign-id": state["campaignId"], "expect-checkpoint": state["checkpointIdentity"],
                  "plan-digest": state["planDigest"], **overrides}
        return [item for key, value in values.items() for item in ("--" + key, value)]

    def begin(label, plan):
        path, state = out / (label + ".json"), out / label
        path.write_bytes(dump(plan))
        first = campaign(label + "-begin", "begin", project, state, path,
                         "--expected-plan-sha256", pin(out, path.name))
        return state, first

    def prepare(label, state, current, cohort, repairs=None):
        return campaign(label, "prepare", state, *identity(current), "--cache", cache, "--cohort", cohort,
                        *([] if repairs is None else ["--repairs-dir", repairs]))

    def advance(label, state, current, *, expected=0):
        return campaign(label, "advance", state, *identity(current), "--cache", cache,
                        "--approve", current["prepared"]["sha256"], expected=expected)

    wrong = {"id": "react-pair", "changes": selected}
    write_observation = "PLATFORM_WATCHER_NOT_APPLICABLE"
    if os.name == "nt":
        from source_snapshot import _DirectoryWatcher, _drain_watcher

        watcher = _DirectoryWatcher(out)
        if not watcher.start():
            raise RuntimeError("original checkout watcher did not arm")
        try:
            bad, status = begin("wrong", {**request, "cohorts": [tools_cohort, wrong]})
            good, initial = begin("approved", request)
            if not _drain_watcher(watcher, out) or watcher.errors:
                raise RuntimeError("original checkout write observation is incomplete")
            writes = [name for _action, name in watcher.events
                      if name.replace(chr(92), "/").startswith(project.name + "/")]
            if writes:
                raise RuntimeError(f"campaign wrote into original checkout: {writes}")
            write_observation = "NO_WINDOWS_WRITE_NOTIFICATIONS"
        finally:
            watcher.stop()
    else:
        bad, status = begin("wrong", {**request, "cohorts": [tools_cohort, wrong]})
        good, initial = begin("approved", request)
    status = advance("wrong-baseline", bad, prepare("wrong-baseline-prepared", bad, status, "baseline"))
    initial = advance("approved-baseline", good, prepare("approved-baseline-prepared", good, initial, "baseline"))
    preimage = initial["activeCheckpoint"]
    rejected = campaign("wrong-order", "prepare", good, *identity(initial), "--cache", cache, "--cohort", "react-pair", expected=1)
    if rejected["error"]["code"] != "CAMPAIGN_COHORT_NOT_NEXT" or rejected["activeCheckpoint"] != preimage:
        raise RuntimeError("a wrong intermediate cohort moved the checkpoint")
    paused = campaign("pause", "pause", good, *identity(initial))
    if paused["phase"] != "PAUSED" or paused["stopReason"] != "USER_PAUSED":
        raise RuntimeError("pause was not durable")
    foreign = campaign("foreign-resume", "resume", good, *identity(paused, **{"expect-checkpoint": "0" * 64}), expected=1)
    if foreign["error"]["code"] != "CAMPAIGN_CONTINUATION_IDENTITY_MISMATCH":
        raise RuntimeError("a foreign checkpoint resumed the campaign")
    resumed = campaign("resume", "resume", good, *identity(paused))
    if resumed["activeCheckpoint"] != preimage:
        raise RuntimeError("resume lost the verified checkpoint")

    # Both campaigns captured the approved source. Local edits after capture are outside their write scope.
    (project / "unrelated.txt").write_bytes(b"operator edited this file after capture\n")
    unchanged = hashes(project)
    status = advance("wrong-tools", bad, prepare("wrong-tools-prepared", bad, status, "tools"))
    resumed = advance("approved-tools", good, prepare("approved-tools-prepared", good, resumed, "tools"))
    base, intermediate = status["activeCheckpoint"], resumed["activeCheckpoint"]
    failed = advance("wrong-stage", bad, prepare("wrong-stage-prepared", bad, status, "react-pair"), expected=1)
    if (failed["phase"], failed["stopReason"], failed["activeCheckpoint"]) != (
            "PAUSED", "CURRENT_WORKSPACE_COMMAND_FAILED", base):
        raise RuntimeError(f"wrong stage did not return to the last verified source: {failed}")
    retry = campaign("retry-after-failure", "resume", bad, *identity(failed))
    if retry["activeCheckpoint"] != base or retry["nextCohort"] != "react-pair":
        raise RuntimeError("failed attempt escaped its last verified checkpoint")
    final = advance("approved-stage", good, prepare("approved-stage-prepared", good, resumed, "react-pair", proposed))
    active = final["activeCheckpoint"]
    if (final["phase"] != "COMPLETE" or final["acceptedCohorts"] != 2
            or intermediate["parentCheckpointId"] != preimage["checkpointId"]
            or active["parentCheckpointId"] != intermediate["checkpointId"]):
        raise RuntimeError("the campaign did not accept its exact cohort")
    recovered = good / active["relativeSource"]
    check_pinned_artifacts(json.loads((recovered / "package-lock.json").read_bytes())["packages"], artifacts, registry)
    if (hashes(project) != unchanged or pin(recovered, f"{legacy}/package.json") != original[f"{legacy}/package.json"]
            or pin(recovered, "unrelated.txt") != original["unrelated.txt"] or recovered.joinpath("node_modules").exists()):
        raise RuntimeError("verified isolated delivery modified held or live source")
    for checkpoint in (preimage, intermediate, active):
        receipt = json.loads((good / "attempts" / checkpoint["attemptId"] / "verification.json").read_bytes())
        if ([row["status"] for row in receipt["commandObservations"]] != ["PASS"] * len(checks)
                or receipt["installation"]["status"] != "FRESH_COLD_FROZEN_INSTALL_OBSERVED"):
            raise RuntimeError("accepted checkpoint lacked its full fresh profile")
    from deploom_mcp.workspace_inventory import observe_npm_workspace

    catalog = out / "local-experience"
    catalog.mkdir()
    proposal_file = out / "preventive-request.json"
    previous = good / intermediate["relativeSource"]
    proposal_file.write_bytes(dump({"inventoryDigest": observe_npm_workspace(previous)["inventoryDigest"],
                                   "targets": selected}))
    def experience(label, *argv, expected=0):
        output = execute(label, [sys.executable, "-m", "deploom_mcp.workspace_edits", "experience",
                                 *argv, "--catalog", catalog], expected=expected)
        return json.loads(output)

    foreign_note = experience("experience-refused", "remember", good,
                              *identity(final, **{"expect-checkpoint": "0" * 64}), expected=1)
    if foreign_note["error"]["code"] != "EXPERIENCE_CHECKPOINT_IDENTITY_MISMATCH" or list(catalog.iterdir()):
        raise RuntimeError("A foreign checkpoint populated the catalog.")
    remembered = experience("experience-remembered", "remember", good, *identity(final))
    advised = experience("experience-preventive", "report", previous, proposal_file)
    if (advised["applyAuthorized"] or len(advised["results"]) != 3
            or any(result["history"][0]["status"] != "HISTORICAL_CANDIDATE" for result in advised["results"])
            or any(result["history"][0]["entryId"] != remembered["entryId"] for result in advised["results"])):
        raise RuntimeError("The preventive report failed to bind the exact local predecessor.")
    proposal_file.write_bytes(dump({"inventoryDigest": observe_npm_workspace(previous)["inventoryDigest"],
                                   "targets": selected[:1]}))
    subset = experience("experience-subset", "report", previous, proposal_file)
    if subset["results"][0]["history"][0]["reason"] != "RECIPIENT_COHORT_DIFFERS":
        raise RuntimeError("The preventive report admitted a subset of a coupled cohort.")
    source_bytes = hashes(project)
    proposal_file.write_bytes(dump({"inventoryDigest": observe_npm_workspace(project)["inventoryDigest"],
                                    "targets": selected}))
    changed = experience("experience-changed-recipient", "report", project, proposal_file)
    if any(result["history"][0]["status"] != "UNKNOWN" for result in changed["results"]) or hashes(project) != source_bytes:
        raise RuntimeError("The local report certified or changed a different checkout.")

    (out / "report.json").write_bytes(dump({"status": "P01_FIXTURE_PASSED", "baseline": preimage,
                                          "intermediate": intermediate, "final": active, "failedStopReason": failed["stopReason"],
                                          "originalCheckoutAtBegin": write_observation,
                                          "wrongOrder": rejected["error"]["code"],
                                          "foreignResume": foreign["error"]["code"],
                                          "localExperience": {"entryId": remembered["entryId"],
                                                              "wholeCohort": [r["history"][0]["status"] for r in advised["results"]],
                                                              "partialCohort": subset["results"][0]["history"][0]["reason"],
                                                              "changedSource": [r["history"][0]["status"] for r in changed["results"]]}}))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--cache", required=True, type=Path, help="Disjoint pinned npm cache, seeded if absent")
    args = parser.parse_args()
    run(args.out.resolve(), args.cache.resolve())
