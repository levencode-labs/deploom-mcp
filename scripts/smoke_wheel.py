#!/usr/bin/env python3
"""Check an installed wheel outside the source checkout, without a registry.

Runtime dependencies must already be installed in the invoking interpreter.
The isolated venv shares only those dependencies; the project itself is
installed from the wheel. All fixtures and outputs live in a temporary dir.
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
import sysconfig
import tempfile
import venv
from pathlib import Path
from runtime_guard import verify_runtime


def dependency_directories(library_paths, import_paths):
    """Retain installed dependency paths without replaying parent .pth code.

    Packages such as pywin32 activate subdirectories of site-packages at startup.
    Those paths are already present in the invoking interpreter. Copy only real
    directories contained in its installed-library roots; editable/source paths,
    path hooks, archives, missing paths and links escaping those roots stay out.
    """
    roots = []
    for value in library_paths:
        if not isinstance(value, str) or value != value.strip() or any(ord(c) < 32 for c in value):
            continue
        path = Path(value)
        if path.is_absolute():
            path = path.resolve(strict=True)
            if path.is_dir() and path not in roots:
                roots.append(path)
    if not roots:
        raise RuntimeError("No installed dependency directories available")
    result = list(roots)
    for value in import_paths:
        if not isinstance(value, str) or value != value.strip() or any(ord(c) < 32 for c in value):
            continue
        path = Path(value)
        if not path.is_absolute() or not any(path.is_relative_to(root) for root in roots):
            continue
        try:
            path = path.resolve(strict=True)
        except (OSError, ValueError):
            continue
        if any(path.is_relative_to(root) for root in roots) and path.is_dir() and path not in result:
            result.append(path)
    return result


def write_dependency_bridge(site, library_paths, import_paths):
    paths = dependency_directories(library_paths, import_paths)
    # Path-only entries are deliberate: never use site.addsitedir on a parent
    # root, copy its .pth files, or execute editable/bootstrap import hooks.
    (Path(site) / "smoke_runtime_dependencies.pth").write_text(
        "\n".join(map(str, paths)) + "\n", encoding="utf-8")
    return paths


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("wheel", type=Path, nargs="?", help="wheel file; defaults to the single wheel in dist/")
    args = parser.parse_args()
    if args.wheel is None:
        candidates = sorted(Path("dist").glob("*.whl"))
        if len(candidates) != 1:
            parser.error("pass one wheel explicitly, or leave exactly one wheel in dist/")
        args.wheel = candidates[0]
    wheel = args.wheel.resolve()
    if not wheel.is_file():
        parser.error("wheel does not exist")
    checkout = Path(__file__).resolve().parents[1]
    with tempfile.TemporaryDirectory(prefix="deploom-wheel-") as tmp:
        root = Path(tmp).resolve()
        env_path = root / "venv"
        venv.EnvBuilder(with_pip=True).create(env_path)
        python = env_path / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
        env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH" and not k.startswith("DEPLOOM_")}
        env["DEPLOOM_MCP_STATE_DIR"] = str(root / "state")
        # A nested venv's system_site_packages flag refers to the base Python,
        # not necessarily the calling venv that holds our runtime dependencies.
        # Add only explicit installed-library directories, never source paths.
        site = subprocess.check_output([str(python), "-I", "-c", "import sysconfig; print(sysconfig.get_path('purelib'))"],
                                       cwd=root, env=env, text=True).strip()
        write_dependency_bridge(site, [sysconfig.get_path("purelib"), sysconfig.get_path("platlib")], sys.path)
        subprocess.run([str(python), "-m", "pip", "install", "--no-deps", "--no-index", "--ignore-installed", str(wheel)],
                       cwd=root, env=env, check=True)
        verify_runtime(python, wheel, Path(site), cwd=root, env=env)
        # No fake Core override: the real bundled generator must import and run
        # its CLI in a directory that has no source checkout or Git metadata.
        code = '''
import json, pathlib, subprocess, sys
import deploom_mcp
from deploom_mcp.distribution import resolve_core_dir, blueprint_schema_path, release_manifest_path, skill_root
from deploom_mcp.blueprint import BlueprintOptions, generate_upgrade_blueprint
root=pathlib.Path.cwd().resolve()
assert pathlib.Path(deploom_mcp.__file__).resolve().is_relative_to(root / "venv"), deploom_mcp.__file__
core=resolve_core_dir()
assert core.name == "_core" and core.is_relative_to(root / "venv"), core
assert blueprint_schema_path().is_file() and release_manifest_path().is_file()
assert (skill_root()/"contract.json").is_file()
parser=release_manifest_path().parent/"typescript"
for name in ("LICENSE.txt", "ThirdPartyNoticeText.txt", "package.json", "lib/typescript.js"):
    assert (parser/name).is_file(), name
# Core repin regression: the installed wheel must carry the newly pinned
# diagnostics module. Import it from the wheel's private _core directory,
# never from the source checkout or a globally installed Core.
release=json.loads(release_manifest_path().read_text(encoding="utf-8"))
import hashlib
from deploom_mcp.installed_diagnostics import get_installed_state
runtime=get_installed_state(osv_root=root/"osv", records_root=root/"records")["runtime"]
assert runtime["loadingSource"]=="INSTALLED_WHEEL" and runtime["status"]=="READY"
assert runtime["mcpVersion"]==runtime["distributionVersion"]==release["mcpVersion"]
assert runtime["coreRevision"]==release["core"]["revision"]
assert runtime["coreIntegrity"]=="MATCHES_RELEASE_INVENTORY"
assert runtime["skill"]["status"]=="MATCHES_RELEASE_INVENTORY"
assert runtime["skill"]["loadedByClient"]=="NOT_OBSERVED"
assert runtime["skill"]["bundleSha256"]==release["skill"]["bundleSha256"]
assert runtime["skill"]["contractVersion"]==release["skill"]["contractVersion"]
assert runtime["skill"]["manifestSha256"]==release["skillManifestSha256"]
registry_module=core/"registry_candidate_diagnostics.py"
assert registry_module.is_file() and "registry_candidate_diagnostics.py" in release["core"]["files"]
assert hashlib.sha256(registry_module.read_bytes()).hexdigest()==release["core"]["files"]["registry_candidate_diagnostics.py"]
sys.path.insert(0, str(core))
import registry_request_context, registry_transport_policy, transport_download, transport_response
for module in (registry_request_context, registry_transport_policy, transport_download, transport_response):
    source=pathlib.Path(module.__file__).resolve()
    assert source.parent==core and source.name==module.__name__+".py", source
    assert hashlib.sha256(source.read_bytes()).hexdigest()==release["core"]["files"][source.name]
import registry_candidate_diagnostics as registry_evidence
assert registry_evidence.safe_registry_artifact_url is registry_transport_policy.safe_registry_artifact_url
assert registry_evidence.no_target_diagnostic_code("no-target", {"allUpgradeCandidatesRejected": True}) is None
complete={"examined":2, "accepted":0, "rejected":2, "upgradeCandidates":1,
          "acceptedUpgradeCandidates":0, "rejectedUpgradeCandidates":1,
          "allUpgradeCandidatesRejected":True, "rejectionCounts":{"BAD_REGISTRY_PATH":2}}
assert registry_evidence.no_target_diagnostic_code("no-target", complete)=="NO_INSTALLABLE_ARTIFACT"
assert registry_evidence.safe_registry_artifact_url("https://nexus.invalid/npm", "https://nexus.invalid/npm/a.tgz")
assert not registry_evidence.safe_registry_artifact_url("https://nexus.invalid/npm", "https://nexus.invalid/npm/../private/a.tgz")
assert not registry_evidence.safe_registry_artifact_url("https://nexus.invalid/npm", "https://" + "user:password@nexus.invalid/npm/a.tgz")
assert not registry_evidence.safe_registry_artifact_url("https://nexus.invalid/npm", "https://nexus.invalid:bad/npm/a.tgz")
assert "lockfile_consistency.py" in release["core"]["files"]
assert hashlib.sha256((core/"lockfile_consistency.py").read_bytes()).hexdigest()==release["core"]["files"]["lockfile_consistency.py"]
import lockfile_consistency as lock_policy
assert lock_policy.registry_artifact_url_allowed("https://nexus.invalid/npm", "git+ssh://git@github.com/org/repo.git")
assert lock_policy.registry_artifact_url_allowed("https://nexus.invalid/npm", "file:///tmp/local-package")
assert not lock_policy.registry_artifact_url_allowed("https://nexus.invalid/npm", "random://evil.invalid/archive")
assert not (core/"desktop").exists() and not (core/".git").exists()
print("installed wheel: runtime identity, Skill and private Core transport modules PASS", flush=True)
from deploom_mcp import eslint_rules, lint_config
assert eslint_rules.HELPER.is_file()
assert eslint_rules.HELPER.with_name("lint_config.cjs").is_file()
from deploom_mcp.migration_usage import inspect_usage
import time
source=root/"syntax-project"
source.mkdir()
(source/"app.ts").write_text('import {render} from "react-dom"; render(App, root);', encoding="utf-8")
impact=inspect_usage(source, ["react-dom"], root/"state", deadline=time.monotonic()+15, source_identity="packaged-smoke")
assert impact["status"]=="OBSERVED_SYNTAX_ONLY", impact
assert any(row["path"]=="app.ts" for row in impact["observations"]), impact
subprocess.run([sys.executable, str(core/"dependency_live_roadmap_generator.py"), "--help"], check=True, capture_output=True)
project=root/"project"
project.mkdir()
manifest=project/"package.json"
original='{"name":"empty-headless-smoke","version":"1.0.0","private":true,"dependencies":{}}'
manifest.write_text(original, encoding="utf-8")
result=generate_upgrade_blueprint(str(project), options=BlueprintOptions(output_dir=str(root/"output"), draft_deadline_seconds=5.0))
assert result.ok, (result.error, result.stderr[-1500:])
assert result.blueprint["status"]["authority"] == "PLANNING_ONLY"
assert manifest.read_text(encoding="utf-8") == original
print("installed wheel: bundled Core, schema, Skill and read-only empty-project planning PASS")
'''
        subprocess.run([str(python), "-I", "-c", code], cwd=root, env=env, check=True)
        install_code = "from deploom_mcp.distribution import install_skill_main; raise SystemExit(install_skill_main())"
        subprocess.run([str(python), "-I", "-c", install_code, "--target", str(root / "installed-skill"), "--verify"],
                       cwd=root, env=env, check=True)
        # Exercise the real MCP user path from this same installed wheel. The
        # absolute script/fixture paths are test inputs, never import paths;
        # -I and the cleaned environment exclude the source/editable package.
        # The retained receipt explicitly identifies its ephemeral TEST signer
        # and does not claim release-A or production-signature acceptance.
        subprocess.run([
            str(python), "-I", "-B", str(checkout / "scripts" / "check_knowledge_user_path.py"),
            "--records", str(checkout / "tests" / "fixtures" / "stage_b_knowledge.json"),
            "--output", str(checkout / "dist" / "stage-c-installed-user-path.json"),
        ], cwd=root, env=env, check=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
