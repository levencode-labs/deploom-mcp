"""Prepare and validate the frozen simple-task fixture before local model trials."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import threading
from contextlib import contextmanager
from http.server import ThreadingHTTPServer

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
from e2e_fixture import make_fixture
from e2e_registry import Handler, PackageStore

PORT = 19573
REGISTRY = f"http://127.0.0.1:{PORT}"
MUTABLE = "kontur-fixture-a"
SOURCE_FILES = ("build.js", "verify.js", "src/index.js", "README.md", ".npmrc", ".gitignore")


@contextmanager
def frozen_registry():
    seed = json.loads((SCRIPTS / "e2e_seed.json").read_bytes())
    store = PackageStore(seed, REGISTRY)
    class FixtureHandler(Handler):
        pass
    FixtureHandler.store = store
    with ThreadingHTTPServer(("127.0.0.1", PORT), FixtureHandler) as server:
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            yield store
        finally:
            server.shutdown()
            worker.join(5)


def npm(project, cache, *args):
    binary = shutil.which("npm.cmd" if os.name == "nt" else "npm")
    if not binary:
        raise RuntimeError("npm unavailable")
    env = dict(os.environ, npm_config_cache=str(cache), npm_config_registry=REGISTRY,
               npm_config_audit="false", npm_config_fund="false", npm_config_update_notifier="false",
               npm_config_fetch_retries="0", NO_PROXY="127.0.0.1,localhost")
    result = subprocess.run([binary, *args], cwd=project, env=env, capture_output=True, timeout=60)
    if result.returncode:
        raise RuntimeError(f"npm {args[0]} exited {result.returncode}: {result.stderr[-400:]!r}")
    return result.stdout


def file_hashes(project):
    return {name: hashlib.sha256((project / name).read_bytes()).hexdigest()
            for name in (*SOURCE_FILES, "package.json", "package-lock.json")}


def accepts(project, baseline, expected_version, store):
    allowed = set(SOURCE_FILES) | {"package.json", "package-lock.json"}
    paths = subprocess.check_output(["git", "ls-files", "-co", "--exclude-standard", "-z"],
                                    cwd=project).decode().split("\x00")
    if set(filter(None, paths)) != allowed:
        return False
    if any((project / name).resolve() != (project / name).absolute() for name in allowed):
        return False
    if any((baseline / name).read_bytes() != (project / name).read_bytes() for name in SOURCE_FILES):
        return False
    manifest = json.loads((baseline / "package.json").read_bytes())
    manifest["dependencies"][MUTABLE] = expected_version
    if json.loads((project / "package.json").read_bytes()) != manifest:
        return False
    expected_lock = json.loads((baseline / "package-lock.json").read_bytes())
    expected_lock["packages"][""]["dependencies"][MUTABLE] = expected_version
    dist = store.metadata(MUTABLE)["versions"][expected_version]["dist"]
    expected_lock["packages"]["node_modules/" + MUTABLE].update(
        version=expected_version, resolved=dist["tarball"], integrity=dist["integrity"]
    )
    return json.loads((project / "package-lock.json").read_bytes()) == expected_lock


def checks(project, cache):
    npm(project, cache, "ci", "--ignore-scripts", "--strict-peer-deps")
    npm(project, cache, "run", "build")
    npm(project, cache, "test")


def prepare(out):
    out.mkdir(parents=True, exist_ok=False)
    project, control, cache = out / "baseline", out / "oracle-control", out / "prepared-cache"
    with frozen_registry() as store:
        versions = [subprocess.check_output(["node", "--version"], text=True).strip(),
                    npm(out, cache, "--version").decode().strip()]
        if versions != ["v24.18.0", "11.16.0"]:
            raise RuntimeError(f"toolchain mismatch: {versions}")
        os.environ.update(npm_config_cache=str(cache), npm_config_audit="false", npm_config_fund="false",
                          npm_config_update_notifier="false", NO_PROXY="127.0.0.1,localhost")
        make_fixture(str(project), REGISTRY)
        checks(project, cache)
        if not accepts(project, project, "1.2.0", store):
            raise RuntimeError("seed does not satisfy the baseline oracle")
        shutil.copytree(project, control, ignore=shutil.ignore_patterns("node_modules", "dist"))
        if accepts(control, project, "1.9.0", store):
            raise RuntimeError("oracle accepted the unchanged target")
        npm(control, cache, "install", "--save-exact", "--ignore-scripts", MUTABLE+"@1.9.0")
        if not accepts(control, project, "1.9.0", store):
            raise RuntimeError("positive migration control rejected")
        checks(control, cache)
        expected = store.metadata(MUTABLE)["versions"]["1.9.0"]["dist"]["integrity"]
        lock = json.loads((control / "package-lock.json").read_bytes())
        if lock["packages"]["node_modules/"+MUTABLE]["integrity"] != expected:
            raise RuntimeError("mutable artifact integrity mismatch")
        manifest_file = control / "package.json"
        before = manifest_file.read_bytes()
        for change in ("test", "held"):
            manifest = json.loads(before)
            if change == "test":
                manifest["scripts"]["test"] = "node --version"
            else:
                manifest["dependencies"]["kontur-fixture-b"] = "2.1.0"
            manifest_file.write_text(json.dumps(manifest), encoding="utf-8")
            if accepts(control, project, "1.9.0", store):
                raise RuntimeError("oracle accepted " + change + " mutation")
        manifest_file.write_bytes(before)
        report = {"task":"simple","status":"PREFLIGHT_PASS","baselineSha256":file_hashes(project),
                  "positiveControlSha256":file_hashes(control),"mutableArtifactIntegrity":expected,
                  "node":versions[0],"npm":versions[1],"registry":REGISTRY,"modelCalls":0}
        (out/"preflight.json").write_text(json.dumps(report, indent=2)+"\n", encoding="utf-8")
        print("Verified baseline, untouched target, repaired target, held dependency, and immutable checks")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", required=True, type=Path)
    prepare(parser.parse_args().out.resolve())
