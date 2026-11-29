"""Installed-wheel P03 qualification against real public npm artifacts."""
from __future__ import annotations

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import subprocess
import sys

from deploom_mcp.distribution import resolve_core_dir
from deploom_mcp.workspace_finalize import workspace_toolchain
from deploom_mcp.workspace_inventory import observe_npm_workspace

from smoke_react_workspace import check_pinned_artifacts, dump, place
from smoke_workspace_campaign import hashes


REGISTRY = "https://registry.npmjs.org"
APP = "packages/app"
HELD = "packages/held"


def run(out):
    core = resolve_core_dir()
    if core.name != "_core":
        raise RuntimeError("Use the installed wheel")
    sys.path.insert(0, str(core))
    from draft_npm_preflight import _npm_command
    from source_snapshot import source_snapshot_fingerprint
    from workspace_npm_preflight import WORKSPACE_NPM_POLICY, isolated_workspace_npm_environment

    out.mkdir()
    os.environ["GIT_CEILING_DIRECTORIES"] = str(out)
    npm = _npm_command()
    env = isolated_workspace_npm_environment(os.environ)
    cache = out / "cache"
    cache.mkdir()
    configs = [out / "user.npmrc", out / "global.npmrc"]
    for config in configs:
        config.touch(exist_ok=False)
    common = ["--registry", REGISTRY, "--cache", cache, "--userconfig", configs[0], "--globalconfig", configs[1]]

    def invoke(label, argv, *, cwd=out, expected=0, environment=None):
        process = subprocess.run([str(arg) for arg in argv], cwd=cwd, env=environment, capture_output=True,
                                 encoding="utf-8", errors="replace", timeout=240)
        (out / f"{label}.stdout.txt").write_text(process.stdout, encoding="utf-8")
        (out / f"{label}.stderr.txt").write_text(process.stderr, encoding="utf-8")
        if process.returncode != expected:
            raise RuntimeError(f"{label} exit {process.returncode}: {process.stdout[-3500:]} {process.stderr[-1800:]}")
        return process.stdout.strip()

    assert invoke("node-version", [npm[0], "--version"]) == "v24.18.0"
    assert invoke("npm-version", [*npm, "--version"], environment=env) == "11.16.0"
    fixture = Path(__file__).resolve().parents[1] / "tests/fixtures/react_workspace.json"
    pins = json.loads(fixture.read_bytes())["artifacts"]
    extra = {
        "mkdirp@0.5.1": "sha512-SknJC52obPfGQPnjIkXbmA6+5H15E+fR+E4iR2oQ3zzCLbd7/ONua69R/Gw7AgkTLsRG+r5fzksYwWe1AgTyWA==",
        "mkdirp@0.5.5": "sha512-NKmAlESf6jMGym1++R0Ra7wvhV+wFW63FaSOFPwRahvea0gMUcGUhVeAg/0BC0wiv9ih5NYPB1Wn1UEI1/L+xQ==",
        "mkdirp@0.5.6": "sha512-FP+p8RB8OWpF3YZBCrP5gtADmtXApB5AMLn+vdyA+PyxCjrCs00mjyUozssO33cwDeT3wNGdLxJ5M//YqtHAJw==",
        "minimist@0.0.8": "sha512-miQKw5Hv4NS1Psg2517mV4e4dYNaO3++hjAvLOAzKqZ61rH8NS1SK+vbfBWZ5PY/Me/bEWhUwqMghEW5Fb9T7Q==",
        "minimist@1.2.5": "sha512-FM9nNUYrRBAELZQT3xeZQ7fmMOBg6nWNmJKTcgsJeaLstP/UODVpGsr5OhXhhXg6f+qtJ8uiZ+PUxkDWcgIXLw==",
        "minimist@1.2.8": "sha512-2yyAR8qBkN3YuheJanUpWC5U3bb5osDywNB8RzDVlDwDHbocAJveqqj1u8+SVD7jkWT4yvsHCpWqqWqAxb0zCA==",
    }
    for index, spec in enumerate([*pins, *extra]):
        name, version = spec.rsplit("@", 1)
        dist = json.loads(invoke(f"metadata-{index}", [*npm, "view", spec, "dist", "--json", *common], environment=env))
        url = f"{REGISTRY}/{name}/-/{name.rsplit('/', 1)[-1]}-{version}.tgz"
        assert dist["tarball"] == url and re.fullmatch(r"sha512-[A-Za-z0-9+/]{86}==", dist["integrity"]), spec
        if spec in extra:
            pins[spec] = {"name": name, "version": version, "url": url, "integrity": extra[spec]}
        assert pins[spec]["integrity"] == dist["integrity"] and pins[spec]["url"] == dist["tarball"], spec
        invoke(f"cache-{index}", [*npm, "cache", "add", spec, "--ignore-scripts", *common], environment=env)
    (out / "registry-inputs.json").write_bytes(dump(pins))

    project = out / "preimage"
    def owner(name, deps):
        return dump({"name": name, "version": "1.0.0", "private": True, "dependencies": deps})

    files = {
        "package.json": dump({"name": "p03-workspace-fixture", "version": "1.0.0", "private": True,
                              "workspaces": ["packages/*"], "dependencies": {"react": "18.3.1"}}),
        f"{APP}/package.json": owner("p03-app", {"mkdirp": "0.5.5", "react": "18.3.1", "react-dom": "18.3.1"}),
        f"{HELD}/package.json": owner("p03-held", {"is-number": "7.0.0"}),
        "app.cjs": b"""const assert = require('node:assert/strict');
const {spawnSync} = require('node:child_process');
const {createRequire} = require('node:module');
const path = require('node:path');
const fs = require('node:fs');
const get = createRequire(path.resolve('packages/app/package.json'));
const React = get('react');
assert.equal(get('react-dom').version, React.version);
assert.equal(get('react-dom/server').renderToString(React.createElement('b', null, 'ok')), '<b>ok</b>');
const parent = get('mkdirp/package.json');
const bin = get.resolve('mkdirp/' + (typeof parent.bin === 'string' ? parent.bin : parent.bin.mkdirp));
const base = fs.realpathSync(require('node:os').tmpdir());
const temp = fs.mkdtempSync(path.join(base, 'deploom-p03-app-'));
assert.equal(path.dirname(fs.realpathSync(temp)), base);
try {
  const good = spawnSync(process.execPath, [bin, path.join(temp, 'inner', 'leaf')], {encoding: 'utf8'});
  assert.equal(good.status, 0, good.stderr);
  assert(fs.statSync(path.join(temp, 'inner', 'leaf')).isDirectory());
  const blocker = path.join(temp, 'blocker');
  fs.writeFileSync(blocker, 'file');
  const bad = spawnSync(process.execPath, [bin, path.join(blocker, 'leaf')], {encoding: 'utf8'});
  assert.equal(bad.status, 1);
  assert(fs.statSync(blocker).isFile());
} finally {
  fs.rmSync(temp, {recursive: true, force: true});
}
""",
        "held.cjs": b"""const assert = require('node:assert/strict');
const get = require('node:module').createRequire(require('node:path').resolve('packages/held/package.json'));
assert.equal(get('is-number/package.json').version, '7.0.0');
assert.equal(get('is-number')('17'), true);
assert.equal(get('is-number')('no'), false);
""",
        "unrelated.txt": b"original text\n",
    }
    place(project, files)
    lock_only = [*npm, "install", "--package-lock-only", *WORKSPACE_NPM_POLICY, *common]
    # Let npm author the historical compatible leaf, then remove the transient
    # direct pin. The finished preimage has only the published parent's caret edge.
    root_manifest = project / "package.json"
    historical = json.loads(files["package.json"])
    historical["dependencies"]["minimist"] = "1.2.5"
    root_manifest.write_bytes(dump(historical))
    invoke("historical-lock", lock_only, cwd=project, environment=env)
    root_manifest.write_bytes(files["package.json"])
    invoke("baseline-lock", lock_only, cwd=project, environment=env)
    original = hashes(project)
    baseline_lock = json.loads((project / "package-lock.json").read_bytes())["packages"]
    check_pinned_artifacts(baseline_lock, pins, REGISTRY)
    assert baseline_lock["node_modules/minimist"]["version"] == "1.2.5"
    assert "minimist" not in baseline_lock[""]["dependencies"]
    assert baseline_lock["node_modules/mkdirp"]["dependencies"]["minimist"] == "^1.2.5"
    edit = lambda label, name, old, new: {
        "owner": label, "section": "dependencies", "name": name, "fromSpec": old, "toVersion": new}
    parent = edit(APP, "mkdirp", "0.5.5", "0.5.6")
    peers = [edit(".", "react", "18.3.1", "19.0.0"), edit(APP, "react", "18.3.1", "19.0.0"),
             edit(APP, "react-dom", "18.3.1", "19.0.0")]
    checks = ["npm ls --all", "node app.cjs", "node held.cjs"]
    plan = {"schemaVersion": 1, "registry": REGISTRY, "toolchain": workspace_toolchain(),
            "inventoryDigest": observe_npm_workspace(project)["inventoryDigest"],
            "sourceSnapshotKey": source_snapshot_fingerprint(project),
            "rootManifestSha256": original["package.json"], "lockSha256": original["package-lock.json"],
            "checks": checks, "heldOwners": [HELD],
            "advisory": {"dependency": "minimist", "affectedPath": "node_modules/minimist",
                         "ranges": ["<0.2.4", ">=1.0.0 <1.2.6"]},
            "alternatives": {"parent": [parent], "override": {"version": "1.2.8", "policy": "IN_RANGE_ONLY"},
                             "cohort": [parent, *peers]}}

    def p03(label, *args, expected=0):
        return json.loads(invoke(label, [sys.executable, "-m", "deploom_mcp.workspace_transitive", *args],
                                 expected=expected))

    def compare(label, data, *, source=project, expected=0):
        path = out / (label + ".json")
        path.write_bytes(dump(data))
        digest = sha256(path.read_bytes()).hexdigest()
        state = out / label
        result = p03(label + "-compare", "compare", source, state, path, "--cache", cache,
                     "--expected-plan-sha256", digest, expected=expected)
        return state, digest, result

    _, _, wrong_registry = compare("registry-denied", {**plan, "registry": "https://example.invalid"}, expected=1)
    assert wrong_registry["error"]["code"] == "TRANSITIVE_REGISTRY_UNSUPPORTED"
    assert not (out / "registry-denied").exists()
    state, digest, comparison = compare("approved", plan)
    alternatives = comparison["alternatives"]
    _state, _digest, refused = compare("policy-and-peer-control", {
        **plan, "alternatives": {"parent": [parent], "override": {"version": "1.2.8"}, "cohort": [parent, peers[-1]]}})
    assert refused["alternatives"]["override"]["conflict"]["code"] == "TRANSITIVE_OVERRIDE_POLICY_REQUIRED", refused
    peer_conflict = refused["alternatives"]["cohort"]
    assert peer_conflict["verdict"] == "BLOCKED" and peer_conflict["conflict"]["code"] in {
        "ERESOLVE", "HELD_LOCK_PROVIDER_CHANGED", "LOCK_PEER_MISMATCH", "HELD_LOCK_ARTIFACT_CHANGED"}, peer_conflict

    _state, _digest, held_control = compare("held-owner-control", {**plan, "heldOwners": [APP, HELD]})
    assert {kind: row["conflict"]["code"] for kind, row in held_control["alternatives"].items()} == {
        "parent": "TRANSITIVE_DECLARATION_PREIMAGE_OR_HELD",
        "cohort": "TRANSITIVE_DECLARATION_PREIMAGE_OR_HELD",
        "override": "TRANSITIVE_HELD_BINDING_CHANGED",
    }, held_control

    def verify(kind, receipt, *, approval=None, expected=0):
        return p03(receipt[0].name + "-verify-" + kind + ("-denied" if approval else ""),
                   "verify", receipt[0], "--kind", kind, "--expected-plan-sha256", receipt[1], "--cache", cache,
                   "--approve", approval or receipt[2]["alternatives"][kind]["approvalSha256"], expected=expected)

    out_of_range = out / "preimage-out-of-range"
    old_app = json.loads(files[f"{APP}/package.json"])
    old_app["dependencies"]["mkdirp"] = "0.5.1"
    place(out_of_range, {**files, f"{APP}/package.json": dump(old_app)})
    invoke("out-of-range-lock", lock_only, cwd=out_of_range, environment=env)
    old_hashes = hashes(out_of_range)
    old_lock = json.loads((out_of_range / "package-lock.json").read_bytes())["packages"]
    check_pinned_artifacts(old_lock, pins, REGISTRY)
    assert old_lock["node_modules/minimist"]["version"] == "0.0.8"
    old_parent = edit(APP, "mkdirp", "0.5.1", "0.5.6")
    blocked = compare("out-of-range", {
        **plan, "inventoryDigest": observe_npm_workspace(out_of_range)["inventoryDigest"],
        "sourceSnapshotKey": source_snapshot_fingerprint(out_of_range),
        "rootManifestSha256": old_hashes["package.json"], "lockSha256": old_hashes["package-lock.json"],
        "alternatives": {"parent": [old_parent], "override": {"version": "1.2.8", "policy": "ALLOW_OUT_OF_RANGE"},
                         "cohort": [old_parent, *peers]},
    }, source=out_of_range)
    out_of_range_row = blocked[2]["alternatives"]["override"]
    assert out_of_range_row["verdict"] == "LOCK_ADMISSIBLE" and out_of_range_row["runtime"] == "NOT_RUN"
    unsupported = "TRANSITIVE_OVERRIDE_OUT_OF_RANGE_PROFILE_UNSUPPORTED"
    assert out_of_range_row["verificationEligibility"] == {"status": "UNSUPPORTED", "code": unsupported}
    assert verify("override", blocked, expected=1)["error"]["code"] == unsupported
    assert not (blocked[0] / "override" / "verification.json").exists()

    denied = verify("parent", (state, digest, comparison), approval="0" * 64, expected=1)
    assert denied["error"]["code"] == "TRANSITIVE_CANDIDATE_APPROVAL_MISMATCH"
    failure = compare("app-failure", {**plan, "checks": [*checks, 'node -e "process.exit(17)"']})
    (project / "unrelated.txt").write_bytes(b"operator edit after capture\n")
    operator_state = hashes(project)
    verified = {}
    for kind in ("parent", "cohort", "override"):
        row = alternatives[kind]
        if row["verdict"] != "LOCK_ADMISSIBLE":
            continue
        assert row["runtime"] == "NOT_RUN" and row["verificationEligibility"]["status"] == "APPROVAL_REQUIRED"
        assert row["target"]["bindings"][0]["version"] == "1.2.8"
        assert row["physicalResolverBaseline"] == ("CANDIDATE_SELF" if kind == "override" else "ORIGINAL_PREIMAGE")
        if kind == "override":
            assert row["overrideProof"]["kind"] == "SCOPED_LEAF_OVERRIDE_PROOF"
            assert row["overrideProof"]["lock"]["declaredRange"] == "MATCH"
        result = verify(kind, (state, digest, comparison))
        receipt = result["verification"]
        assert result["authority"] == "ISOLATED_CHECKED_SOURCE"
        assert receipt["installation"]["status"] == "FRESH_COLD_FROZEN_INSTALL_OBSERVED"
        assert [row["status"] for row in receipt["commandObservations"]] == ["PASS"] * len(checks)
        checked_lock = json.loads((state / kind / "project/package-lock.json").read_bytes())["packages"]
        check_pinned_artifacts(checked_lock, pins, REGISTRY)
        verified[kind] = result["verificationReceiptSha256"]

    unproven = verify("parent", failure, expected=1)
    assert unproven["status"] == "TRANSITIVE_PROFILE_UNPROVEN" and not unproven["liveCheckoutWritten"]
    failed_receipt = unproven["verification"]
    assert failed_receipt["error"] == "CURRENT_WORKSPACE_COMMAND_FAILED"
    assert [(item["operation"], item["returnCode"]) for item in failed_receipt["operations"]] == [
        ("strict-frozen-install", 0), *[("project-command", 0)] * len(checks), ("project-command", 17)]
    recovered = out / "recovered"
    proof = p03("recovered", "recover", failure[0], recovered, "--kind", "parent",
                "--expected-plan-sha256", failure[1])
    assert proof["status"] == "TRANSITIVE_EXACT_PREIMAGE_COPIED" and hashes(recovered) == original
    assert hashes(project) == operator_state
    assert set(verified) == {"parent", "cohort", "override"}, comparison
    (out / "report.json").write_bytes(dump({"status": "P03_FIXTURE_PASS", "alternatives": alternatives,
                                            "verificationReceipts": verified, "peerConflict": peer_conflict,
                                            "outOfRange": out_of_range_row, "recovery": proof,
                                            "scope": "EXACT_SELECTED_INSTANCE_ONLY"}))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path, required=True)
    run(parser.parse_args().out.resolve())
