"""Read-only inventory and host-pinned recovery for incomplete npm v3 locks."""
from __future__ import annotations

import base64
import hashlib
import json
import re

from semantic_version import Version

from deploom_mcp.goal_contract import GoalContractError
from deploom_mcp.workspace_inventory import _pairs, _read_bytes
from deploom_mcp.workspace_lock_drift import _LIMIT, _SLOT, _registry_artifact
from deploom_mcp.workspace_overrides import _package_name


def _gaps(data, *, inventory=False):
    rows = data.get("packages")
    if data.get("lockfileVersion") != 3 or not isinstance(rows, dict) or "" not in rows or len(rows) > 20000:
        raise GoalContractError("TRIAL_ARTIFACT_LOCK_UNSUPPORTED")
    for slot, row in sorted(rows.items()):
        if not slot or row.get("link") or ("resolved" in row and "integrity" in row):
            continue
        path = slot
        if inventory and not slot.startswith("node_modules/"):
            prefix, sep, suffix = slot.partition("/node_modules/")
            if prefix not in rows or len(slot) > 1024 or any(
                    not re.fullmatch(r"[a-zA-Z0-9_@~-][a-zA-Z0-9_.@~-]*", p) for p in prefix.split("/")):
                raise GoalContractError("TRIAL_ARTIFACT_IDENTITY_UNPROVEN")
            if not sep:
                continue  # Local workspace, never a tarball.
            path = "node_modules/" + suffix
        match = _SLOT.fullmatch(path) if len(path) <= 1024 else None
        version = row.get("version")
        if (not match or not _package_name(match[1]) or not _package_name(row.get("name", match[1]))
                or (not inventory and row.get("name", match[1]) != match[1])
                or not isinstance(version, str) or len(version) > 128 or str(Version(version)) != version):
            raise GoalContractError("TRIAL_ARTIFACT_IDENTITY_UNPROVEN")
        yield {"slot": slot, "name": row.get("name", match[1]), "version": version,
               "missing": [field for field in ("resolved", "integrity") if field not in row]}


def artifact_gaps(project, offset):
    result = {"authority": "INVENTORY_ONLY", "executionReady": False, "applyAuthorized": False}
    try:
        raw = _read_bytes(project / "package-lock.json", _LIMIT, root=project)
        gaps = list(_gaps(json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_pairs), inventory=True))
        if not 0 <= offset <= len(gaps):
            raise GoalContractError("TRIAL_GAP_OFFSET_INVALID")
        return {**result, "status": "OBSERVED", "lockSha256": hashlib.sha256(raw).hexdigest(),
                "gapCount": len(gaps), "distinctArtifacts": len({(g["name"], g["version"]) for g in gaps}),
                "gaps": gaps[offset:offset + 64], "nextOffset": offset + 64 if len(gaps) > offset + 64 else None}
    except (OSError, ValueError, RuntimeError, TypeError, AttributeError, GoalContractError) as exc:
        return {**result, "status": "UNPROVEN", "reason": getattr(exc, "code", "TRIAL_GAP_INPUT_INVALID")}


def recover(project, cache, path, digest, raw, registry):
    # A project may never supply its own trust anchor. No registry is contacted here.
    if (not path or not digest or any(not p.is_absolute() or p.drive.startswith("\\") or
            p.resolve(strict=True) != p or p.is_relative_to(project) for p in (path, cache))
            or project.is_relative_to(cache) or path.is_relative_to(cache) or not cache.is_dir()):
        raise GoalContractError("TRIAL_EXTERNAL_ARTIFACT_EVIDENCE_REQUIRED")
    evidence = _read_bytes(path, 8 * 1024 * 1024)
    if hashlib.sha256(evidence).hexdigest() != digest:
        raise GoalContractError("TRIAL_ARTIFACT_SNAPSHOT_CHANGED")
    snapshot = json.loads(evidence.decode("utf-8-sig"), object_pairs_hook=_pairs)
    artifacts = snapshot.get("artifacts")
    if (snapshot != {"schemaVersion": 1, "lockSha256": hashlib.sha256(raw).hexdigest(),
                     "registry": registry, "artifacts": artifacts} or type(snapshot["schemaVersion"]) is not int
            or not isinstance(artifacts, dict) or not 0 < len(artifacts) <= 20000):
        raise GoalContractError("TRIAL_ARTIFACT_SNAPSHOT_MISMATCH")
    data = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_pairs)
    gaps = list(_gaps(data))
    seen = set()
    total = 0
    for gap in gaps:
        slot, name, version = gap["slot"], gap["name"], gap["version"]
        url = f"{registry}{name}/-/{name.split('/')[-1]}-{version}.tgz"
        sri = artifacts.get(url)
        row = data["packages"][slot]
        if not sri or row.get("resolved", url) != url or row.get("integrity", sri) != sri:
            raise GoalContractError("TRIAL_ARTIFACT_EVIDENCE_CONFLICT")
        row.update(resolved=url, integrity=sri)
        _registry_artifact(slot, row, registry)
        if url in seen:
            continue
        key = base64.b64decode(sri[7:], validate=True).hex()
        blob = cache / "_cacache" / "content-v2" / "sha512" / key[:2] / key[2:4] / key[4:]
        try:
            content = _read_bytes(blob, min(64 * 1024**2, 1024**3 - total), root=cache)
        except (OSError, GoalContractError):
            raise GoalContractError("TRIAL_ARTIFACT_BYTES_UNAVAILABLE") from None
        if not content or "sha512-" + base64.b64encode(hashlib.sha512(content).digest()).decode() != sri:
            raise GoalContractError("TRIAL_ARTIFACT_BYTES_MISMATCH")
        seen.add(url)
        total += len(content)
    if seen != artifacts.keys() or any(row.get("resolved") in seen and row.get("integrity") != artifacts[row["resolved"]]
                                       for row in data["packages"].values()):
        raise GoalContractError("TRIAL_ARTIFACT_EVIDENCE_CONFLICT")
    return data, {"snapshotSha256": digest, "verifiedArchives": len(seen), "recoveredSlots": len(gaps),
                  "verifiedBytes": total, "scope": "DISPOSABLE_COPY_ONLY"}
