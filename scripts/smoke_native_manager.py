"""Installed CLI acceptance against real pnpm and Yarn PnP registry caches."""
from __future__ import annotations

import argparse
from hashlib import sha256, sha512
import base64
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import time

from deploom_mcp.distribution import resolve_core_dir
from deploom_mcp.workspace_manager_contract import PROFILES, REGISTRY, tree_digest
from deploom_mcp.workspace_campaign import _Budget

MANAGER_SRI = {
    "pnpm": "sha512-Af+K5xtEGZA7ZcYPstydNM+LtuBtA73hEu8496NNaQTEJLpmvqXNzxKJAjC/OflYBHMUDtnJRv7zKLblI4o0Wg==",
    "yarn": "sha512-r0AVfpKUXIbgajKFY0wWMZLwZou+CJmtqt+Y5LTimbPaA78srI0SnLJIS4ikPE1mv8YTPQ7mqRUdoDB7W+kDDA==",
}
APP = "apps/team/app"
HELD = "packages/held"
LIB = "packages/lib"
APP_CODE = b"""const assert = require('node:assert/strict');
const mode = process.argv[2];
if (process.argv[3] === 'wait') {
  setTimeout(() => process.exit(99), 60_000);
} else if (process.argv[3] === 'network') {
  require('node:net').connect(9, '127.0.0.1');
} else {
  assert.equal(Boolean(process.versions.pnp), mode === 'yarn');
  assert.equal(process.permission.has('fs.write', __filename), false);
  assert.throws(() => require('node:child_process').spawnSync(process.execPath, ['--version']),
    {code: 'ERR_ACCESS_DENIED', permission: 'ChildProcess'});
  const React = require('react');
  assert.equal(require('react-dom').version, React.version);
  assert.equal(require('react-dom/server').renderToString(React.createElement('b', null, 'ok')), '<b>ok</b>');
  assert.equal(require('native-lib').tag, 17);
  assert.equal(require('digit-alias')('17'), true);
  assert.equal(require('digit-alias')('word'), false);
}
"""
HELD_CODE = b"""const assert = require('node:assert/strict');
assert.equal(require('is-number')('17'), true);
assert.equal(require('is-number')('word'), false);
"""


def dump(value):
    return (json.dumps(value, indent=2, sort_keys=True) + "\n").encode()


def files(path):
    return {file.relative_to(path).as_posix(): sha256(file.read_bytes()).hexdigest()
            for file in path.rglob("*") if file.is_file()}


def run(out, manager):
    core = resolve_core_dir()
    assert core.name == "_core", core
    sys.path.insert(0, str(core))
    from draft_npm_preflight import _npm_command

    version, package, relative_entry, lockname, config = PROFILES[manager]
    out.mkdir()
    manager_artifacts = out / "manager-package"
    manager_artifacts.mkdir()
    cache = out / "approved-cache"
    cache.mkdir()
    npm = _npm_command()
    cli = Path(sys.executable).with_name("deploom-workspace.exe" if os.name == "nt" else "deploom-workspace")
    assert cli.is_file(), cli
    env = {key: value for key, value in os.environ.items()
           if not key.upper().startswith(("PNPM_", "YARN_", "NPM_CONFIG_", "COREPACK_", "NODE_"))}
    env["GIT_CEILING_DIRECTORIES"] = str(out)

    def invoke(label, argv, *, cwd=out, runtime_env=env, expected=0):
        process = subprocess.run([str(arg) for arg in argv], cwd=cwd, env=runtime_env, capture_output=True,
                                 encoding="utf-8", errors="replace", timeout=420)
        (out / f"{label}.stdout.txt").write_text(process.stdout, encoding="utf-8")
        (out / f"{label}.stderr.txt").write_text(process.stderr, encoding="utf-8")
        if process.returncode != expected:
            raise RuntimeError(f"{label}: exit {process.returncode}: {process.stdout[-6000:]} {process.stderr[-2400:]}")
        return process.stdout

    package_spec = f"{package}@{version}"
    dist = json.loads(invoke("manager-dist", [*npm, "view", package_spec, "dist", "--json", "--registry", REGISTRY]))
    row, = json.loads(invoke("manager-download", [*npm, "pack", package_spec, "--ignore-scripts", "--json",
                                                  "--registry", REGISTRY, "--pack-destination", manager_artifacts]))
    arch = manager_artifacts / row["filename"]
    actual = "sha512-" + base64.b64encode(sha512(arch.read_bytes()).digest()).decode("ascii")
    assert dist["integrity"] == actual == row["integrity"] == MANAGER_SRI[manager]
    assert dist["tarball"] == f"{REGISTRY}/{package}/-/{package.rsplit('/', 1)[-1]}-{version}.tgz"
    (out / "manager-download-proof.json").write_bytes(dump({"package": package_spec, "integrity": actual}))
    with tarfile.open(arch) as archive:
        archive.extractall(manager_artifacts, filter="data")
    bundle = manager_artifacts / "package"
    entry = bundle / relative_entry
    assert invoke("node-version", [npm[0], "--version"]).strip() == "v24.18.0"
    assert invoke("manager-version", [npm[0], entry, "--version"]).strip() == version

    manager_env = {**env, "GIT_CEILING_DIRECTORIES": str(out), "CI": "false"}
    if manager == "yarn":
        manager_env.update(YARN_CACHE_FOLDER=str(cache), YARN_ENABLE_GLOBAL_CACHE="0", YARN_ENABLE_MIRROR="0",
                           YARN_ENABLE_TELEMETRY="0", YARN_ENABLE_SCRIPTS="0", YARN_ENABLE_HARDENED_MODE="0",
                           YARN_NPM_REGISTRY_SERVER=REGISTRY, YARN_ENABLE_NETWORK="1",
                           YARN_PNP_ENABLE_ESM_LOADER="0", YARN_PNP_ENABLE_INLINING="1",
                           YARN_PNP_FALLBACK_MODE="none")

    def manifest(name, dependencies=None, **kwargs):
        return dump({"name": name, "version": "1.0.0", "private": True,
                     "dependencies": dependencies or {}, **kwargs})

    def make_project(label, react, dom, held="7.0.0"):
        project = out / label
        workspace_patterns = ["apps/team/*", "packages/*"]
        root_opts = {"packageManager": f"{manager}@{version}"}
        if manager == "yarn":
            root_opts["workspaces"] = workspace_patterns
            configuration = b"nodeLinker: pnp\n"
        else:
            root_opts["optionalDependencies"] = {"@esbuild/linux-x64": "0.24.2", "@esbuild/win32-x64": "0.24.2"}
            configuration = b"packages:\n  - apps/team/*\n  - packages/*\n"
        payload = {
            "package.json": manifest("native-root", **root_opts),
            config: configuration,
            f"{APP}/package.json": manifest("native-app", {"react": react, "react-dom": dom,
                "native-lib": "workspace:*", "digit-alias": "npm:is-number@7.0.0"}),
            f"{APP}/check.cjs": APP_CODE,
            f"{HELD}/package.json": manifest("native-held", {"is-number": held}),
            f"{HELD}/check.cjs": HELD_CODE,
            f"{LIB}/package.json": manifest("native-lib", main="index.cjs"),
            f"{LIB}/index.cjs": b"exports.tag = 17;\n",
            "operator.txt": b"original bytes\n",
        }
        generator = out / (label + "-generator")
        for base in (project, generator):
            for name, raw in payload.items():
                path = base / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(raw)
        if manager == "pnpm":
            argv = [entry, "install", "--ignore-scripts", "--no-frozen-lockfile",
                    "--config.manage-package-manager-versions=false", "--strict-peer-dependencies=false",
                    "--store-dir", cache, "--reporter=append-only", "--registry", REGISTRY]
        else:
            argv = [entry, "install", "--no-immutable", "--mode=skip-build"]
        invoke(label + "-generate", [npm[0], *argv], cwd=generator, runtime_env=manager_env)
        for name in payload:
            if name.endswith("package.json"):
                shutil.copyfile(generator / name, project / name)
        shutil.copyfile(generator / lockname, project / lockname)
        (out / f"{label}.lock.txt").write_bytes((project / lockname).read_bytes())
        return project

    before = make_project("baseline", "18.3.1", "18.3.1")
    after = make_project("replacement", "19.0.0", "19.0.0")
    bad_peer = make_project("peer-control", "18.3.1", "19.0.0")
    bad_held = make_project("held-control", "19.0.0", "19.0.0", held="6.0.0")
    before_files, after_files = files(before), files(after)
    options = ["--manager-bundle", bundle, "--cache", cache]

    def native(label, *argv, expected=0):
        return json.loads(invoke(label, [cli, "native-manager", *argv], expected=expected))

    def pin(label, project):
        return native(label, "fingerprint", project, "--manager", manager, *options)

    def build_plan(candidate, checks=None):
        return {"schemaVersion": 1, "manager": manager, "registry": REGISTRY,
                "platform": origin["platform"], "tools": origin["tools"],
                "cacheSha256": origin["cacheSha256"], "before": origin["source"],
                "after": candidate["source"], "heldOwners": [HELD],
                "checks": checks or [[f"{APP}/check.cjs", manager], [f"{HELD}/check.cjs"]]}

    def request(label, plan, candidate, *, active_cache=cache):
        record = out / (label + ".json")
        record.write_bytes(dump(plan))
        digest = sha256(record.read_bytes()).hexdigest()
        destination = out / label
        args = ["verify", before, candidate, destination, record, "--manager-bundle", bundle, "--cache", active_cache,
                "--expected-plan-sha256", digest]
        return destination, digest, args

    origin, target = pin("baseline-pin", before), pin("candidate-pin", after)
    plan = build_plan(target)
    evidence, approved, argv = request("approved", plan, after)
    receipt = native("approved-verify", *argv)
    assert receipt["status"] == "NATIVE_ISOLATED_PROFILE_OBSERVED" and receipt["networkAttempts"] == 0
    assert receipt["heldPathCount"] == 2 and receipt["appChildProcessesAuthorized"] is False
    assert receipt["runtimeLoader"] == ("YARN_PNP_CJS" if manager == "yarn" else "PNPM_ISOLATED_VIRTUAL_STORE")
    if manager == "yarn":
        assert receipt["loaderSha256"] == sha256((evidence / "after-trial/.pnp.cjs").read_bytes()).hexdigest()
    observations = receipt["operations"]
    assert [r["step"] for r in observations] == ["node-version", "manager-version", "clean-install", "clean-graph",
        "clean-install", "clean-graph", "clean-app-1", "clean-app-2", "clean-app-graph",
        "warm-install", "warm-graph", "warm-app-1", "warm-app-2", "warm-app-graph"]
    assert all(r["returnCode"] == 0 and r["networkPreloadReady"] and r["networkAttempts"] == 0 for r in observations)

    def release(label, mode, state=evidence, digest=approved, receipt_digest=receipt["receiptSha256"], expected=0):
        output = out / label
        args = ["--approve-receipt-sha256", receipt_digest] if mode == "apply" else []
        result = native(label, mode, state, output, "--expected-plan-sha256", digest, *args, expected=expected)
        if expected == 0:
            assert files(output) == (after_files if mode == "apply" else before_files)
        return result

    assert release("delivered", "apply")["status"] == "NATIVE_CHECKED_SOURCE_DELIVERED"
    release("wrong-receipt", "apply", receipt_digest="0" * 64, expected=1)
    (before / "operator.txt").write_bytes(b"later operator edit\n")
    assert release("recovered", "recover")["status"] == "NATIVE_EXACT_PREIMAGE_COPIED"
    assert (before / "operator.txt").read_bytes() == b"later operator edit\n" and files(after) == after_files
    (before / "operator.txt").write_bytes(b"original bytes\n")

    for label, project, allowed in (
        ("peer-rejected", bad_peer, {"NATIVE_FROZEN_INSTALL_FAILED", "NATIVE_PHYSICAL_PEER_MISMATCH"}),
        ("held-rejected", bad_held, {"NATIVE_HELD_OWNER_DRIFT"}),
    ):
        failed, failed_plan, args = request(label, build_plan(pin(label + "-pin", project)), project)
        refusal = native(label, *args, expected=1)
        assert refusal["status"] == "NATIVE_ISOLATED_PROFILE_UNPROVEN" and refusal["error"]["code"] in allowed, refusal
        assert not any("-app-" in operation["step"] for operation in refusal["operations"])
        release(label + "-recover", "recover", failed, failed_plan)

    _, _, args = request("stale-source", plan, after)
    original_config = (after / config).read_bytes()
    (after / config).write_bytes(original_config + b"# after approval\n")
    stale = native("stale-source", *args, expected=1)
    assert stale["error"]["code"] == "NATIVE_SOURCE_PREIMAGE_CHANGED" and not (out / "stale-source").exists()
    (after / config).write_bytes(original_config)

    foreign = after / (".pnp.cjs" if manager == "yarn" else ".pnpmfile.cjs")
    foreign.write_text("throw Error('input file must not run')\n", encoding="utf-8")
    _, _, args = request("foreign-config", plan, after)
    assert native("foreign-config", *args, expected=1)["error"]["code"] == "NATIVE_FOREIGN_MANAGER_CONFIG_OR_OUTPUT"
    assert not (out / "foreign-config").exists()
    foreign.unlink()

    member = after / "package.json"
    original = member.read_bytes()
    wrong = json.loads(original)
    wrong["packageManager"] = manager + "@0.0.0"
    member.write_bytes(dump(wrong))
    _, _, args = request("wrong-manager", plan, after)
    assert native("wrong-manager", *args, expected=1)["error"]["code"] == "NATIVE_MANAGER_VERSION_UNSUPPORTED"
    assert not (out / "wrong-manager").exists()
    member.write_bytes(original)

    empty = out / "empty-cache"
    empty.mkdir()
    _, _, args = request("empty-store", {**plan, "cacheSha256": tree_digest(empty, _Budget(60))}, after, active_cache=empty)
    denied = native("empty-store", *args, expected=1)
    assert denied["error"]["code"] == "NATIVE_FROZEN_INSTALL_FAILED"
    assert all(op["networkAttempts"] == 0 for op in denied["operations"])

    _, _, args = request("network-guard", build_plan(target, [[f"{APP}/check.cjs", manager, "network"]]), after)
    blocked_network = native("network-guard", *args, expected=1)
    assert blocked_network["error"]["code"] == "NATIVE_CACHE_ONLY_NETWORK_UNPROVEN"
    assert blocked_network["operations"][-1]["networkAttempts"] == 1

    interrupted, interrupted_plan, args = request("interrupted", build_plan(target, [[f"{APP}/check.cjs", manager, "wait"]]), after)
    with (out / "interrupted-process.stdout.txt").open("wb") as stdout, (out / "interrupted-process.stderr.txt").open("wb") as stderr:
        process = subprocess.Popen([sys.executable, "-m", "deploom_mcp.workspace_edits", "native-manager", *map(str, args)],
                                   cwd=out, env=env, stdout=stdout, stderr=stderr)
        try:
            deadline = time.monotonic() + 150
            marker = interrupted / "candidate/clean-app-1.network"
            while not marker.exists() and process.poll() is None and time.monotonic() < deadline:
                time.sleep(0.1)
            assert marker.exists() and process.poll() is None, "candidate app never entered"
        finally:
            if process.poll() is None:
                process.kill()
            process.wait(timeout=15)
    journal = native("interrupted-status", "status", interrupted, "--expected-plan-sha256", interrupted_plan)
    assert journal["status"] == "NATIVE_ATTEMPT_INCOMPLETE" and journal["processLiveness"] == "UNOBSERVED"
    failed_delivery = release("interrupted-delivery", "apply", interrupted, interrupted_plan, expected=1)
    assert failed_delivery["error"]["code"] == "NATIVE_DELIVERY_RECEIPT_UNPROVEN"
    release("interrupted-recovery", "recover", interrupted, interrupted_plan)
    assert files(before) == before_files and files(after) == after_files
    (out / "report.json").write_bytes(dump({"status": "P04_INSTALLED_PROFILE_PASS", "manager": manager,
        "managerVersion": version, "platform": receipt["platform"], "loader": receipt["runtimeLoader"],
        "networkAttempts": receipt["networkAttempts"], "verificationReceiptSha256": receipt["receiptSha256"],
        "peerNegative": True, "heldNegative": True, "cacheMissZeroAttempts": True, "interrupted": journal}))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--manager", choices=sorted(PROFILES), required=True)
    args = parser.parse_args()
    run(args.out.resolve(), args.manager)
