"""Bounded native Windows observation series; every assigned attempt is retained."""
from __future__ import annotations

import argparse
import dataclasses
import hashlib
import importlib.metadata
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import tomllib
import zipfile

ROOT = Path(__file__).resolve().parents[1]
ATTEMPTS = 12
INPUTS = ("scripts/repeat_react_workspace.py", "scripts/smoke_react_workspace.py",
          "scripts/react_workspace_watcher_diagnostics.py", "tests/fixtures/react_workspace.json")
RECEIPTS = ("report.json", "verification.json", "verification-diagnostics.json")


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def write(path, value):
    path.write_text(json.dumps(value, sort_keys=True, indent=2) + "\n", encoding="utf-8")


def planned():
    return [{"id": f"attempt-{index:02d}", "status": "NOT_RUN"} for index in range(1, ATTEMPTS + 1)]


def completed(rows):
    expected = [row["id"] for row in planned()]
    return (len(rows) == ATTEMPTS and [row.get("id") for row in rows] == expected
            and all(row.get("status") == "PASS" for row in rows))


def receipt_files(directory):
    result = {}
    for name in RECEIPTS:
        path = directory / name
        if path.is_file() and not path.is_symlink():
            with path.open("rb") as stream:
                raw = stream.read(2 * 1024 * 1024 + 1)
            if len(raw) > 2 * 1024 * 1024:
                raise ValueError("Observation receipt exceeds its bound")
            json.loads(raw)
            result[name] = {"sha256": sha(raw), "bytes": len(raw)}
    return result


def validate_success(directory, core_revision):
    files = receipt_files(directory)
    if set(files) != set(RECEIPTS):
        raise ValueError("A successful attempt requires every native observation receipt")
    result = json.loads((directory / "report.json").read_bytes())
    expected = {"coreRevision": core_revision, "node": "24.18.0", "npm": "11.16.0",
                "independentVector": "ERESOLVE", "nativeLock": "RESOLUTION_PASSED",
                "install": "FRESH_COLD_FROZEN_INSTALL_OBSERVED", "physicalLinks": 3,
                "npmLs": "PASS", "appSsr": "PASS", "legacySsr": "PASS", "isolatedApply": "APPLIED"}
    if any(result.get(key) != value for key, value in expected.items()):
        raise ValueError("Existing installed workspace acceptance is incomplete")
    if result.get("verificationSha256") != files["verification.json"]["sha256"]:
        raise ValueError("The verification receipt is not the observed one")
    return files


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--wheel", type=Path, required=True)
    args = parser.parse_args()
    if sys.platform != "win32":
        parser.error("This qualification requires native Windows")
    from deploom_mcp.distribution import release_manifest_path, resolve_core_dir
    import deploom_mcp
    from smoke_react_workspace import verification_diagnostics

    def git(*arguments):
        return subprocess.check_output(["git", "-C", str(ROOT), *arguments], text=True, timeout=15).strip()

    if git("status", "--porcelain", "--untracked-files=no"):
        raise ValueError("Qualification requires unchanged tracked source")
    source = git("rev-parse", "HEAD")
    core_revision = git("rev-parse", "HEAD:upstream/deploom")
    manifest_raw = release_manifest_path().read_bytes()
    manifest = json.loads(manifest_raw)
    core = resolve_core_dir()
    if (core.name != "_core" or not core.is_dir()
            or Path(deploom_mcp.__file__).resolve().is_relative_to(ROOT)
            or manifest["core"]["revision"] != core_revision):
        raise ValueError("Use the installed wheel of the exact source and Core revision")
    version = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["version"]
    if importlib.metadata.version("deploom-mcp") != version:
        raise ValueError("Installed MCP version differs from source")
    with zipfile.ZipFile(args.wheel) as wheel:
        if wheel.read("deploom_mcp/resources/release-manifest.json") != manifest_raw:
            raise ValueError("Installed manifest differs from the retained built wheel")
        if wheel.read("deploom_mcp/__init__.py") != Path(deploom_mcp.__file__).read_bytes():
            raise ValueError("Installed MCP module differs from the retained built wheel")
    sys.path.insert(0, str(core))
    from verification_process_supervisor import run_supervised
    inputs = {name: sha((ROOT / name).read_bytes()) for name in INPUTS}
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=False)
    aggregate = {"schema": 1, "status": "RUNNING", "sourceCommit": source, "coreRevision": core_revision,
                 "mcpVersion": version, "wheelSha256": sha(args.wheel.read_bytes()), "inputs": inputs,
                 "platform": sys.platform, "python": sys.version.split()[0],
                 "imageOS": os.environ.get("ImageOS"), "imageVersion": os.environ.get("ImageVersion"),
                 "runId": os.environ.get("GITHUB_RUN_ID"), "runAttempt": os.environ.get("GITHUB_RUN_ATTEMPT"),
                 "policy": {"plannedAttempts": ATTEMPTS, "perAttemptSeconds": 180, "totalSeconds": 900,
                            "freshWorkspaceAndCache": True, "automaticRetries": False, "modelCalls": 0},
                 "attempts": planned(), "authority": "BOUNDED_NATIVE_OBSERVATION_ONLY"}
    summary = out / "aggregate.json"
    write(summary, aggregate)
    started = time.monotonic()
    for row in aggregate["attempts"]:
        if time.monotonic() - started > 720:
            row["reason"] = "SERIES_TIME_BUDGET_EXHAUSTED"
            write(summary, aggregate)
            continue
        directory = out / row["id"]
        row["status"] = "RUNNING"
        write(summary, aggregate)
        attempt_started = time.monotonic()
        try:
            result = run_supervised(
                [sys.executable, str(ROOT / "scripts/smoke_react_workspace.py"), "--out", str(directory)],
                ROOT, timeout_seconds=180, require_guaranteed_tree=True, max_output_bytes=512 * 1024)
            row["exitCode"] = result.returncode
            row["supervision"] = dataclasses.asdict(result.supervision)
            row["outputSha256"] = sha((result.stdout or "").encode("utf-8"))
            if (result.returncode != 0 or result.supervision.quality != "guaranteed-tree"
                    or result.supervision.descendants_remaining != 0 or not result.supervision.attach_before_execution
                    or result.supervision.output_truncated):
                raise ValueError("Native smoke or guaranteed process-tree closure did not pass")
            row["receipts"] = validate_success(directory, core_revision)
            row["status"] = "PASS"
        except Exception as error:
            row.update(status="FAIL", errorType=type(error).__name__,
                       errorSha256=sha(str(error).encode("utf-8", errors="replace")))
            if getattr(error, "supervision", None) is not None:
                row["supervision"] = dataclasses.asdict(error.supervision)
        finally:
            row["elapsedSeconds"] = round(time.monotonic() - attempt_started, 3)
            if directory.is_dir():
                try:
                    verification_diagnostics(directory)
                    row["receipts"] = receipt_files(directory)
                except Exception as error:
                    row.update(status="FAIL", diagnosticErrorType=type(error).__name__)
            write(summary, aggregate)
            print(json.dumps({"attempt": row["id"], "status": row["status"]}), flush=True)
    unchanged = inputs == {name: sha((ROOT / name).read_bytes()) for name in INPUTS}
    aggregate.update(status="PASS" if completed(aggregate["attempts"]) and unchanged else "FAIL",
                     sourceInputsUnchanged=unchanged, elapsedSeconds=round(time.monotonic() - started, 3))
    write(summary, aggregate)
    if aggregate["status"] != "PASS":
        raise SystemExit(1)


if __name__ == "__main__":
    main()
