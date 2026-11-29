"""Prepare the two registered public scenarios and exercise their independent acceptance controls."""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess

from local_agent_registry import REGISTRY, registry


def dump(value):
    return json.dumps(value, indent=2) + "\n"


def write(project, name, value):
    path = project / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(value.encode())


def command(project, cache, args, expected=0):
    npm = shutil.which("npm.cmd" if os.name == "nt" else "npm")
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("NPM_CONFIG_")}
    env.update(npm_config_registry=REGISTRY, npm_config_cache=str(cache), npm_config_fetch_retries="0",
               npm_config_maxsockets="4", npm_config_audit="false", npm_config_fund="false", CI="true", NO_PROXY="127.0.0.1,localhost")
    result = subprocess.run([npm, *args], cwd=project, env=env, capture_output=True, timeout=90)
    if (result.returncode == 0) != (expected == 0):
        raise RuntimeError(f"{args} returned {result.returncode}: {result.stderr[-1200:]!r}")
    return result


def lock(project, cache):
    command(project, cache, ["install", "--package-lock-only", "--ignore-scripts", "--strict-peer-deps"])


def check(project, cache, scripts):
    command(project, cache, ["ci", "--ignore-scripts", "--strict-peer-deps"])
    for script in scripts:
        command(project, cache, ["run", script])


def copy_inputs(source, target):
    shutil.copytree(source, target, ignore=shutil.ignore_patterns("node_modules", ".git"))


def set_version(project, relative, names, version, section="dependencies"):
    path = project / relative
    doc = json.loads(path.read_bytes())
    for name in names:
        doc[section][name] = version
    write(project, relative, dump(doc))


def assert_integrities(project, packs):
    packages = json.loads((project / "package-lock.json").read_bytes())["packages"]
    for path, row in packages.items():
        if "node_modules/" not in path or row.get("link"):
            continue
        name = row.get("name", path.rsplit("node_modules/", 1)[1])
        expected = packs[name]["versions"][row["version"]]["dist"]
        if row["integrity"] != expected["integrity"] or row["resolved"] != expected["tarball"]:
            raise ValueError("unregistered installed artifact")


def coupled(out, fixture, packs, cache):
    baseline, repair = out / "coupled-baseline", out / "coupled-control"
    for name, source in fixture["source"].items():
        write(baseline, name, source)
    legacy_lock = dump(fixture["baselineLock"]).replace("https://registry.npmjs.org/", REGISTRY + "/")
    write(baseline, "package-lock.json", legacy_lock)
    check(baseline, cache, ["test"])
    assert_integrities(baseline, packs)
    copy_inputs(baseline, repair)
    set_version(repair, "package.json", ["react"], "19.0.0")
    set_version(repair, "packages/app/package.json", ["react", "react-dom"], "19.0.0")
    # Use a separately generated control lock so npm can place both React versions.
    # The agent receives the original lock, and the oracle below tests actual placement.
    without_lock = out / "coupled-control-clean-lock"
    without_lock.mkdir()
    (repair / "package-lock.json").rename(without_lock / "original-lock.json")
    lock(repair, cache)
    command(repair, cache, ["ci", "--ignore-scripts", "--strict-peer-deps"])
    result = command(repair, cache, ["test"], expected=1)
    if b"18.3.1" not in result.stderr or b"19.0.0" not in result.stderr:
        raise ValueError("unexpected negative SSR control")
    app = fixture["source"]["packages/app/main.cjs"]
    if app.count('"18.3.1"') != 2:
        raise ValueError("unregistered app identity assertions")
    write(repair, "packages/app/main.cjs", app.replace('"18.3.1"', '"19.0.0"'))
    check(repair, cache, ["test"])
    command(repair, cache, ["ls", "--all"])
    assert_integrities(repair, packs)
    return {"baseline": "PASS", "staleVersionAssertions": "REJECTED", "repair": "PASS",
            "appReact": "19.0.0", "legacyReact": "18.3.1", "checks": ["npm ci", "npm test", "npm ls --all"]}


PROBE = """const assert = require('node:assert/strict');
const { ESLint } = require('eslint');
(async () => {
  const lint = new ESLint({cwd: process.cwd()});
  const paths = ['coverage/report.js', 'test/coverage/report.js', 'src/covered.js'];
  assert.deepEqual(await Promise.all(paths.map(p => lint.isPathIgnored(p))), [true, true, false]);
})().catch(error => { console.error(error); process.exitCode = 1; });
"""


def config(out, donor, packs, cache):
    source, baseline, repair = out / "config-donor", out / "config-baseline", out / "config-control"
    copy_inputs(donor, source)
    original_lock = (source / "package-lock.json").read_text(encoding="utf-8")
    write(source, "package-lock.json", original_lock.replace("https://registry.npmjs.org/", REGISTRY + "/"))
    command(source, cache, ["ci", "--ignore-scripts", "--strict-peer-deps"])
    assert_integrities(source, packs)
    subprocess.run(["node", "check.cjs"], cwd=source, timeout=30, check=True)
    manifest = {"name": "deploom-recipient-ignore-control", "version": "1.0.0", "private": True,
                "scripts": {"lint": "eslint src/covered.js", "test": "node verify.cjs"},
                "devDependencies": {"eslint": "8.57.1"}}
    for name, value in {"package.json": dump(manifest), ".eslintignore": "coverage\nnode_modules\n",
                        ".eslintrc.json": '{"root":true,"env":{"node":true}}\n',
                        "src/covered.js": "module.exports = 1;\n", "coverage/report.js": "generated\n",
                        "test/coverage/report.js": "generated\n", "verify.cjs": PROBE}.items():
        write(baseline, name, value)
    lock(baseline, cache)
    check(baseline, cache, ["lint", "test"])
    copy_inputs(baseline, repair)
    set_version(repair, "package.json", ["eslint"], "9.0.0", "devDependencies")
    lock(repair, cache)
    command(repair, cache, ["ci", "--ignore-scripts", "--strict-peer-deps"])
    legacy = command(repair, cache, ["test"], expected=1)
    if b"config" not in legacy.stderr.lower():
        raise ValueError("expected ESLint flat config failure")
    wrong = "module.exports = [{ ignores: ['coverage/'] }];\n"
    write(repair, "eslint.config.cjs", wrong)
    partial = command(repair, cache, ["test"], expected=1)
    if b"AssertionError" not in partial.stderr:
        raise ValueError("expected nested path classification failure")
    write(repair, "eslint.config.cjs", wrong.replace("'coverage/'", "'**/coverage/'"))
    check(repair, cache, ["lint", "test"])
    assert_integrities(repair, packs)
    return {"originalDonor": "PASS", "recipientBaseline": "PASS", "missingFlatConfig": "REJECTED",
            "rootOnlyIgnore": "REJECTED", "recipientRepair": "PASS", "checks": ["npm ci", "npm run lint", "npm test"]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("archive", "donor", "out"):
        parser.add_argument(arg, type=Path)
    args = parser.parse_args()
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=False)
    fixture = Path(__file__).resolve().parents[1] / "tests/fixtures/react_workspace.json"
    cache = out / "cache"
    report = {"modelCalls": 0, "registry": REGISTRY, "profiles": {}}
    with registry(args.archive, fixture, args.donor / "package-lock.json") as packs:
        for task, fn, source in (("coupled", coupled, json.loads(fixture.read_bytes())), ("config", config, args.donor)):
            try:
                report["profiles"][task] = fn(out, source, packs, cache)
            except (RuntimeError, ValueError, subprocess.SubprocessError) as exc:
                report["profiles"][task] = {"error": str(exc)}
            (out / "preflight.json").write_text(dump(report), encoding="utf-8")
    print(dump(report))
    return int(any("error" in r for r in report["profiles"].values()))


if __name__ == "__main__":
    raise SystemExit(main())
