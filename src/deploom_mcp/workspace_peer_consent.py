"""Review held peer bindings for a root-only manifest proposal, never a lock waiver."""
from __future__ import annotations

import re

from semantic_version import NpmSpec, Version

from deploom_mcp.goal_contract import GoalContractError, canonical_digest

_SLOT = re.compile(r"(?:node_modules/(?:@[a-z0-9][a-z0-9_.-]*/)?[a-z0-9][a-z0-9_.-]*/)*"
                   r"node_modules/(?:@[a-z0-9][a-z0-9_.-]*/)?[a-z0-9][a-z0-9_.-]*")
_CARET = re.compile(r"\^(?:0|[1-9]\d{0,8})\.(?:0|[1-9]\d{0,8})\.(?:0|[1-9]\d{0,8})(?:-0)?", re.ASCII)


def _stable_branch(spec, version):
    # A stable caret disjunct can prove a match without interpreting a prerelease comparator.
    if not isinstance(spec, str) or len(spec) > 256 or re.search(r"\d{16}", version):
        return False
    parts = [s.strip(" \t") for s in spec.split("||")]
    return (len(parts) > 1 and all(_CARET.fullmatch(s) for s in parts)
            and any("-" not in s and NpmSpec(s).match(Version(version)) for s in parts))


def review_bindings(packages, targets, direct, edges, evidence, inventory, request):
    """Include nested consumers using the existing Core lock resolver and peer semantics."""
    updated = {"node_modules/" + n for n in targets}
    required = {(r["path"], r["dependency"]): r for r in direct}
    counts = {"compatible": 0, "incompatible": 0, "unknown": 0}
    bindings = []
    examples = []
    for path, record in sorted(packages.items()):
        if not path or path in updated:
            continue
        peers = record.get("peerDependencies", {})
        if not isinstance(peers, dict):
            raise GoalContractError("WORKSPACE_INVALID_LOCK")
        if not peers.keys() & targets.keys():
            continue
        if (len(path) > 1024 or not _SLOT.fullmatch(path)
                or any(not isinstance(record.get(k, {}), dict)
                       for k in ("dependencies", "devDependencies", "optionalDependencies"))):
            raise GoalContractError("NATIVE_INTENT_PEER_INPUT_UNPROVEN")
        for (section, name), (spec, provider) in sorted(edges(packages, path).items()):
            if section != "peerDependencies" or name not in targets:
                continue
            if provider is None:
                raise GoalContractError("NATIVE_INTENT_PEER_INPUT_UNPROVEN")
            if provider[0] != "node_modules/" + name or provider[1] == targets[name]:
                continue
            current = evidence(spec, record.get("version"), [targets[name]])
            status = current["candidateCompatibility"][0]["status"]
            if status == "RANGE_UNKNOWN" and _stable_branch(spec, targets[name]):
                status = "RANGE_COMPATIBLE_BUT_HELD"
            if not current["consumerVersion"]:
                status = "RANGE_UNKNOWN"
            kind = {"RANGE_COMPATIBLE_BUT_HELD": "compatible",
                    "RANGE_INCOMPATIBLE": "incompatible"}.get(status, "unknown")
            counts[kind] += 1
            item = required.pop((path, name), None)
            if item is not None:
                item.update(peerRange=spec if kind != "unknown" else None,
                            candidateCompatibility=[{"version": targets[name], "status": status}])
            binding = {"consumerSlot": path, "consumerVersion": current["consumerVersion"],
                       "provider": name, "from": provider[1], "to": targets[name],
                       "peerRange": spec if kind != "unknown" else None, "status": status}
            if len(bindings) < 32:
                bindings.append(binding)
            if kind != "compatible" and len(examples) < 8:
                examples.append(binding)
    count = sum(counts.values())
    if required:
        raise GoalContractError("NATIVE_INTENT_PEER_INPUT_UNPROVEN")
    if not count:
        return None, None
    summary = {**counts, "omittedCount": count - len(bindings)}
    if counts["incompatible"] or counts["unknown"] or summary["omittedCount"]:
        summary["bindings"] = examples or bindings[:8]
        summary["omittedCount"] = count - len(summary["bindings"])
        return summary, None
    proposal = {"inventoryDigest": inventory, "requestDigest": canonical_digest(
        {k: v for k, v in request.items() if k != "peerConsent"}), "bindings": bindings}
    return summary, proposal
