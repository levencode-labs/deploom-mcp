"""Read the current runtime and reverify local caches without network or writes.

Local validity, a previous refresh attempt, and what the publisher currently
serves are deliberately separate observations. This module never opens a URL,
imports Core code, executes project commands, or repairs an installation.
"""
from __future__ import annotations

import argparse
import hashlib
from importlib import metadata
import json
import os
from pathlib import Path
import re
import sys
from urllib.parse import unquote, urlsplit
from urllib.request import url2pathname

from . import __version__, cache_status, distribution, refresh_history, shared_records
from .host_evidence_policy import cached_knowledge_disabled, mirror_knowledge_only

_VERSION = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+(?:[-+][a-zA-Z0-9.-]+)?\Z")
_SHA = re.compile(r"[a-f0-9]{40}\Z")
_DIGEST = re.compile(r"[a-f0-9]{64}\Z")


def _json(path, limit=262_144):
    with Path(path).open("rb") as stream:
        raw = stream.read(limit + 1)
    if len(raw) > limit:
        raise ValueError("Local metadata exceeds bound")
    return json.loads(raw)


def _version(value):
    return value if isinstance(value, str) and _VERSION.fullmatch(value) else None


def _local_editable_path(value):
    """Decode a local absolute file URI without probing its filesystem target."""
    if not isinstance(value, str) or len(value) > 8192 or any(ord(c) < 32 for c in value):
        return None
    try:
        origin = urlsplit(value)
        if (origin.scheme != "file" or origin.netloc not in ("", "localhost")
                or origin.query or origin.fragment):
            return None
        decoded = unquote(origin.path)
        # An empty authority does not make UNC, device or encoded network paths
        # local. Reject those before resolving anything or touching a filesystem.
        if (not decoded.startswith("/") or decoded.startswith("//") or "\\" in decoded
                or any(ord(c) < 32 for c in decoded)):
            return None
        native = Path(url2pathname(origin.path))
        if not native.is_absolute():
            return None
        if os.name == "nt":
            if not re.fullmatch(r"[a-zA-Z]:", native.drive):
                return None
        elif re.match(r"/[a-zA-Z][:|]", decoded):
            return None  # A foreign Windows drive URI is not a POSIX checkout.
        return native
    except (OSError, ValueError, TypeError):
        return None


def _install_origin(direct):
    """Classify installer metadata without echoing arbitrary URLs or local paths."""
    result = {"kind": "UNKNOWN", "assurance": "INSTALLER_METADATA_ONLY", "publication": "NOT_CHECKED"}
    if not isinstance(direct, dict):
        return result
    archive = direct.get("archive_info")
    if isinstance(archive, dict):
        hashes = archive.get("hashes")
        digest = hashes.get("sha256") if isinstance(hashes, dict) else None
        legacy = archive.get("hash")
        if digest is None and isinstance(legacy, str) and legacy.startswith("sha256="):
            digest = legacy[7:]
        if isinstance(digest, str) and _DIGEST.fullmatch(digest):
            result["archiveSha256"] = digest
    url = direct.get("url")
    if not isinstance(url, str) or len(url) > 8192:
        return result
    parsed = urlsplit(url)
    official = re.fullmatch(
        r"https://github\.com/levencode-labs/deploom-mcp/releases/download/v([0-9]+\.[0-9]+\.[0-9]+)/"
        r"deploom_mcp-\1-py3-none-any\.whl", url)
    if official and not parsed.username and not parsed.password and not parsed.query and not parsed.fragment:
        result.update(kind="OFFICIAL_RELEASE_URL", url=url, version=official.group(1))
    elif (parsed.scheme == "file" and parsed.netloc in ("", "localhost")
          and not parsed.query and not parsed.fragment and parsed.path.lower().endswith(".whl")):
        result["kind"] = "LOCAL_WHEEL"
    elif isinstance(direct.get("dir_info"), dict) and direct["dir_info"].get("editable") is True:
        result["kind"] = "EDITABLE_SOURCE"
    elif isinstance(direct.get("vcs_info"), dict):
        result["kind"] = "VCS_SOURCE"
        revision = direct["vcs_info"].get("commit_id")
        if isinstance(revision, str) and _SHA.fullmatch(revision):
            result["revision"] = revision
    return result


def _runtime():
    package = Path(__file__).resolve().parent
    core = distribution.resolve_core_dir().resolve()
    bundled = package / "resources" / "release-manifest.json"
    source = "SOURCE_CHECKOUT" if not bundled.is_file() else "UNCLASSIFIED_BUNDLE"
    imported_version = _version(__version__)
    report = {"status": "UNKNOWN", "loadingSource": source,
              "pythonVersion": ".".join(map(str, sys.version_info[:3])),
              "pythonExecutable": sys.executable, "packageDirectory": str(package),
              "coreDirectory": str(core), "mcpVersion": imported_version,
              "distributionVersion": None, "coreVersion": None, "coreRevision": None,
              "coreIntegrity": "NOT_VERIFIED", "supportedKnowledgeSchemas": [1, 2, 3],
              "installedWheel": False, "installOrigin": _install_origin(None)}
    try:
        dist = metadata.distribution("deploom-mcp")
        installed_file = Path(dist.locate_file("deploom_mcp/__init__.py")).resolve()
        direct_raw = dist.read_text("direct_url.json")
        direct = json.loads(direct_raw) if direct_raw and len(direct_raw) < 16384 else {}
        editable = isinstance(direct, dict) and isinstance(direct.get("dir_info"), dict) and direct["dir_info"].get("editable") is True
        if editable and source == "SOURCE_CHECKOUT":
            origin = _local_editable_path(direct.get("url"))
            if origin is not None and package.is_relative_to(origin.resolve()):
                report["loadingSource"] = "EDITABLE_CHECKOUT"
                report["installOrigin"] = _install_origin(direct)
        elif installed_file == package / "__init__.py" and bundled.is_file():
            report["distributionVersion"] = _version(dist.version)
            report["installOrigin"] = _install_origin(direct)
            report["installedWheel"] = bool(dist.read_text("WHEEL")) and not editable
            report["loadingSource"] = "INSTALLED_WHEEL" if report["installedWheel"] else "INSTALLED_DISTRIBUTION"
        # Deliberately omit direct_url URLs, credentials, local input paths,
        # arbitrary installer metadata and unrelated environment variables.
    except (metadata.PackageNotFoundError, OSError, ValueError, TypeError):
        pass
    reasons = []
    if report["installOrigin"].get("version") not in (None, imported_version):
        reasons.append("MCP_INSTALL_ORIGIN_VERSION_MISMATCH")
    if report["loadingSource"] in ("INSTALLED_WHEEL", "INSTALLED_DISTRIBUTION"):
        if core != package / "_core":
            reasons.append("BUNDLED_CORE_MISSING")
        if distribution.release_manifest_path().resolve() != bundled:
            reasons.append("UNEXPECTED_RESOURCE_ORIGIN")
    if not distribution.supported_host_python(sys.version_info[:2]):
        reasons.append("UNSUPPORTED_PYTHON_RUNTIME")
    try:
        manifest = _json(distribution.release_manifest_path())
        spec = manifest["core"]
        files = spec["files"]
        if (not isinstance(files, dict) or not {"VERSION", "dependency_live_roadmap_generator.py"} <= set(files) or len(files) > 4096
                or not isinstance(spec.get("revision"), str) or not _SHA.fullmatch(spec["revision"])
                or not _version(spec.get("version")) or not _version(manifest.get("mcpVersion"))):
            raise ValueError("Invalid release inventory")
        inventory = json.dumps(files, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
        if hashlib.sha256(inventory).hexdigest() != spec.get("contentSha256"):
            raise ValueError("Invalid inventory hash")
        report.update(coreRevision=spec["revision"], coreVersion=spec["version"],
                      coreInventorySha256=spec["contentSha256"], manifestMcpVersion=manifest["mcpVersion"])
        if manifest["mcpVersion"] != imported_version or (report["distributionVersion"] is not None
                and report["distributionVersion"] != imported_version):
            reasons.append("MCP_VERSION_MISMATCH")
        for name, expected in files.items():
            if (not isinstance(name, str) or "\\" in name or ":" in name
                    or any(part in ("", ".", "..") for part in name.split("/"))
                    or not isinstance(expected, str) or not _DIGEST.fullmatch(expected)):
                raise ValueError("Invalid inventory entry")
            path = core / name
            if path.is_symlink() or not path.resolve().is_relative_to(core) or not path.is_file():
                raise ValueError("Missing Core resource")
            with path.open("rb") as stream:
                if hashlib.file_digest(stream, "sha256").hexdigest() != expected:
                    raise ValueError("Core hash mismatch")
        report["coreIntegrity"] = "MATCHES_RELEASE_INVENTORY"
        report["corePinAuthority"] = "RELEASE_MANIFEST_WITH_VERIFIED_FILES"
        # VERSION is the desktop/product line, not the headless Python package
        # version. Both are hash-bound, but their values are intentionally different.
        report["coreProductVersion"] = _version((core / "VERSION").read_text(encoding="ascii").strip())
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        reasons.append("CORE_RELEASE_INVENTORY_INVALID")
    if reasons:
        report.update(status="INCOMPATIBLE", reasons=sorted(set(reasons)))
    elif report["loadingSource"] in ("SOURCE_CHECKOUT", "EDITABLE_CHECKOUT"):
        report.update(status="SOURCE_RUNTIME", reasons=["INSTALLED_WHEEL_NOT_IN_USE"])
    elif report["installedWheel"]:
        report.update(status="READY", reasons=[])
    else:
        report.update(status="UNKNOWN", reasons=["INSTALLATION_ORIGIN_UNCONFIRMED"])
    return report


def _osv_directory():
    configured = os.environ.get("DEPLOOM_MCP_OSV_DIR")
    return Path(configured) if configured else None


def get_installed_state(*, osv_root=None, records_root=None, cli_version=None,
                        expected_mcp_version=None, expected_core_revision=None):
    """Compose existing status functions. No directory is created, even if absent."""
    runtime = _runtime()
    runtime["expectedPins"] = {"mcp": "NOT_SUPPLIED", "core": "NOT_SUPPLIED"}
    if expected_mcp_version is not None:
        expected = _version(expected_mcp_version)
        runtime["expectedPins"]["mcp"] = "MATCH" if expected is not None and expected == runtime["mcpVersion"] else "MISMATCH"
        if expected is None or expected != runtime["mcpVersion"]:
            runtime["status"] = "INCOMPATIBLE"
            runtime["reasons"].append("CLI_MCP_VERSION_MISMATCH")
    if expected_core_revision is not None:
        expected = expected_core_revision if isinstance(expected_core_revision, str) and _SHA.fullmatch(expected_core_revision) else None
        runtime["expectedPins"]["core"] = "MATCH" if expected is not None and expected == runtime["coreRevision"] else "MISMATCH"
        if expected is None or expected != runtime["coreRevision"]:
            runtime["status"] = "INCOMPATIBLE"
            runtime["reasons"].append("CLI_CORE_REVISION_MISMATCH")
    osv = Path(osv_root) if osv_root is not None else _osv_directory()
    records = Path(records_root) if records_root is not None else shared_records.directory()
    if osv is None:
        # The MCP Core route does not select an implicit OSV directory.
        sources = {"osv": cache_status.unknown("OSV_DIRECTORY_NOT_CONFIGURED"),
                   "knowledgeV1": cache_status.knowledge_status(records, legacy=True),
                   "knowledgeV2": cache_status.knowledge_status(records),
                   "knowledgeV3": cache_status.knowledge_status(records, scoped=True)}
        preferred = next((n for n in (3, 2) if sources[f"knowledgeV{n}"]["status"] == "READY"), None)
        state = {"status": "PARTIAL" if preferred else "UNKNOWN", "sources": sources,
                 "preferredKnowledgeSchema": preferred}
    else:
        state = cache_status.status_all(osv, records)
    history = refresh_history.read(osv, records) if osv is not None else {"status": "NOT_RECORDED"}
    for name, row in state["sources"].items():
        row["scope"] = "LOCAL_CACHE"
        row["lastRefresh"] = (history["sources"][name] | {"attemptedAt": history["attemptedAt"]}
                              if history["status"] == "RECORDED" else {"status": history["status"]})
    disabled = cached_knowledge_disabled()
    selected = None if disabled else state["preferredKnowledgeSchema"]
    snapshot = (dict(state["sources"][f"knowledgeV{selected}"]) | {"schema": selected}
                if selected else None)
    actions = []
    if disabled:
        actions.append({"code": "KNOWLEDGE_DISABLED_BY_POLICY",
                        "action": "Review host evidence policy; this diagnostic does not change it."})
    if runtime["status"] != "READY":
        actions.append({"code": "CHECK_INSTALLED_RUNTIME", "action": "Use the intended installed wheel and compare MCP/Core pins before release acceptance."})
    for name, row in state["sources"].items():
        if row.get("reason") == "KNOWLEDGE_SNAPSHOT_BUSY":
            actions.append({"code": "RETRY_AFTER_CACHE_UPDATE", "source": name,
                            "action": "Wait for the active cache update to finish, then repeat this diagnostic."})
        elif row["status"] != "READY":
            actions.append({"code": "REFRESH_SOURCE_EXPLICITLY", "source": name,
                            "reason": row.get("reason", "SNAPSHOT_UNAVAILABLE"),
                            "action": "Run an explicitly authorized cache refresh, then repeat this read-only diagnostic."})
        elif row["lastRefresh"].get("status") == "UNKNOWN":
            actions.append({"code": "REVIEW_LAST_REFRESH_FAILURE", "source": name,
                            "action": "The verified local snapshot is usable; inspect the failed refresh before retrying."})
    version = _version(cli_version if cli_version is not None else os.environ.get("DEPLOOM_CLI_VERSION"))
    return {"ok": runtime["status"] == "READY" and state["status"] == "READY" and not disabled, "schemaVersion": 1,
            "kind": "installed-state", "authority": "DIAGNOSTIC_ONLY", "readOnly": True,
            "status": ("INCOMPATIBLE" if runtime["status"] == "INCOMPATIBLE" else
                       state["status"] if runtime["status"] == "READY" else
                       "PARTIAL" if state["status"] != "UNKNOWN" else "UNKNOWN"),
            "cli": {"version": version, "source": "CALLER_CONTEXT" if version else "NOT_OBSERVED"},
            "runtime": runtime, "sources": state["sources"], "selectedKnowledgeSnapshot": snapshot,
            "knowledgePolicy": {"cachedKnowledgeEnabled": not disabled,
                                "mirrorOnly": mirror_knowledge_only(),
                                "privateSnapshot": "CONFIGURED_NOT_INSPECTED" if os.environ.get("DEPLOOM_MCP_PRIVATE_KNOWLEDGE_DIR") else "NOT_CONFIGURED"},
            "knowledgeStates": {"prepared": {"status": "NOT_OBSERVED"},
                                "published": {"status": "NOT_CHECKED", "reason": "LOCAL_READ_ONLY_DIAGNOSTIC"},
                                "local": {"status": "DISABLED_BY_POLICY" if disabled else "READY" if selected else "UNKNOWN", "schema": selected}},
            "refreshHistory": {k: v for k, v in history.items() if k != "sources"},
            "nextActions": actions, "requiresProjectVerification": True,
            "projectCheck": "Check recommendation conditions and run the recipient project's existing build, tests and affected user flows."}


def human_readable(report):
    runtime = report["runtime"]
    lines = [f"DepLoom installed state: {report['status']}",
             f"CLI {report['cli']['version'] or 'unknown'}; MCP {runtime['mcpVersion'] or 'unknown'}; Core {runtime['coreVersion'] or 'unknown'}",
             f"Runtime: {runtime['loadingSource']} / {runtime['status']}",
             f"Install origin: {runtime.get('installOrigin', {}).get('kind', 'UNKNOWN')} (installer metadata; publication not checked)",
             f"Core pin: {runtime['coreRevision'] or 'unknown'} ({runtime['coreIntegrity']})"]
    for name, row in report["sources"].items():
        identity = f" revision {row['revision']}" if "revision" in row else f" {row['edition']}" if "edition" in row else ""
        last = row["lastRefresh"]["status"]
        lines.append(f"{name}: {row['status']}{identity}; {row.get('freshness', row.get('reason', 'unknown'))}; last refresh {last}")
    lines.append("Publisher current edition: not checked. Prepared corpus: not observed.")
    lines.extend("Next: " + item["action"] for item in report["nextActions"])
    lines.append("Project verification: " + report["projectCheck"])
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--osv-directory", type=Path)
    parser.add_argument("--records-directory", type=Path)
    parser.add_argument("--cli-version")
    parser.add_argument("--expected-mcp-version")
    parser.add_argument("--expected-core-revision")
    args = parser.parse_args(argv)
    report = get_installed_state(osv_root=args.osv_directory, records_root=args.records_directory,
                                cli_version=args.cli_version, expected_mcp_version=args.expected_mcp_version,
                                expected_core_revision=args.expected_core_revision)
    print(json.dumps(report, sort_keys=True) if args.json else human_readable(report))
    return 0 if report["ok"] else 2 if report["status"] == "INCOMPATIBLE" else 1


if __name__ == "__main__":
    raise SystemExit(main())
