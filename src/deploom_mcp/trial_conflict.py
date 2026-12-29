"""Project a single npm fatal diagnostic. Never use resolver text to authorize edits."""
from __future__ import annotations

import re

from semantic_version import Version

from deploom_mcp.workspace_native_intent import _PACKAGE_NAME

_VERSION = r"[0-9]{1,9}(?:\.[0-9]{1,9}){2}(?:-[a-zA-Z0-9.-]{1,48})?"
_EDGE = re.compile(
    rf'(?:(peerOptional|peer|optional|dev) )?({_PACKAGE_NAME.pattern})@"({_VERSION}|[0-9xXv*~^<>=|. -]{{1,256}})" '
    rf'from (?:the root project|({_PACKAGE_NAME.pattern})@({_VERSION}))'
)
_SECTIONS = ("dependencies", "devDependencies", "optionalDependencies")


def _root(manifest, name):
    specs = [manifest[k][name] for k in _SECTIONS if name in manifest.get(k, {})]
    return specs[0] if len(specs) == 1 else None


def _path(lines, index, manifest, start=0):
    from deploom_mcp.workspace_replan_discovery import _matches

    # npm prints the requirement first, then its owner and the owner's parents.
    edges = []
    for depth in range(start, 8):
        indent = "  " * depth
        line = lines[index]
        match = _EDGE.fullmatch(line.removeprefix(indent))
        if not match or not line.startswith(indent):
            return
        kind, name, spec, parent, version = match.groups()
        if len(name) > 214 or (edges and name != edges[-1]["from"]):
            return
        if not parent:
            if (not edges or kind in ("peer", "peerOptional") or _root(manifest, name) != spec
                    or edges[-1]["fromVersion"] != spec):
                return
            return edges[::-1]
        if len(parent) > 214 or parent == name or any(e["name"] == parent for e in edges):
            return
        if edges and _matches(spec, edges[-1]["fromVersion"]) is not True:
            return
        Version(version)
        if lines[index + 1] != indent + "node_modules/" + parent:
            return
        edges.append({"from": parent, "fromVersion": version, "kind": kind or "dependency",
                      "name": name, "range": spec})
        index += 2


def _package(line, prefix):
    if not line.startswith(prefix):
        raise ValueError
    name, _, version = line[len(prefix):].rpartition("@")
    if len(name) > 214 or not _PACKAGE_NAME.fullmatch(name):
        raise ValueError
    if version == "undefined" and prefix == "Found: ":
        return name, None
    if not re.fullmatch(_VERSION, version):
        raise ValueError
    Version(version)
    return name, version


def missing_metadata(output, registry):
    if len(output) > 65536:
        return
    codes = list(re.finditer(r"^npm (?:error|ERR!) code (\S+)", output, re.M))
    urls = list(re.finditer(r"^npm (?:error|ERR!) request to (\S+) failed: cache mode is 'only-if-cached'", output, re.M))
    if (len(codes) != 1 or codes[0][1] != "ENOTCACHED" or len(urls) != 1
            or urls[0].start() < codes[0].end() or not urls[0][1].startswith(registry)):
        return
    name = urls[0][1][len(registry):].replace("%2f", "/").replace("%2F", "/")
    if len(name) <= 214 and _PACKAGE_NAME.fullmatch(name):
        return {"name": name, "kind": "REGISTRY_METADATA"}


def explain(output, manifest):
    """Only report connected paths anchored in exact staged root declarations."""
    from deploom_mcp.workspace_replan_discovery import _matches

    if len(output) > 65536:
        return
    lines = [re.sub(r"^npm (?:error|ERR!) ?", "", s) for s in output.splitlines()
             if s.startswith(("npm error ", "npm ERR! "))]
    try:
        if [s for s in lines if s.startswith("code ")] != ["code ERESOLVE"]:
            return
        found, = [i for i, s in enumerate(lines) if s.startswith("Found: ")]
        failed, = [i for i, s in enumerate(lines) if s == "Could not resolve dependency:"]
        name, version = _package(lines[found], "Found: ")
        if (not lines.index("code ERESOLVE") < found < failed
                or lines[found + 1] != "node_modules/" + name):
            return
        path = _path(lines, failed + 1, manifest)
        if not path:
            return
        result = {"source": "NPM_ERESOLVE", "authority": "DIAGNOSTIC_ONLY",
                  "found": {"name": name, "version": version}, "requirements": path}
        if version is None:
            provider = _path(lines[:failed], found + 2, manifest, start=1)
            if provider and provider[-1]["name"] == name == path[-1]["name"]:
                return {**result, "status": "PROVIDER_VERSION_UNKNOWN", "providerRequirements": provider}
            return
        if _root(manifest, name) != version:
            return
        direct = path[-1]["name"] == name
        if direct and _matches(path[-1]["range"], version) is not False:
            return
        peers = [i for i, s in enumerate(lines) if s.startswith("Conflicting peer dependency: ")]
        if len(peers) == 1 and peers[0] > failed:
            i = peers[0]
            peer, proposed = _package(lines[i], "Conflicting peer dependency: ")
            target = _root(manifest, peer)
            branch = _path(lines, i + 2, manifest, start=1)
            if (branch and len(branch) > len(path) and lines[i + 1] == "node_modules/" + peer
                    and branch[:len(path)] == path
                    and branch[-1]["name"] == peer and branch[-1]["kind"] in ("peer", "peerOptional")
                    and target and re.fullmatch(_VERSION, target)
                    and _matches(branch[-1]["range"], target) is False
                    and _matches(branch[-1]["range"], proposed) is True):
                if not direct and peer == name:
                    # npm named an intermediate dependency in the fatal block.
                    return {**result, "requirements": branch}
                if direct and branch[len(path)]["fromVersion"] != version:
                    result["peerConflict"] = {"name": peer, "requested": target, "npmCandidate": proposed,
                                              "requirements": branch[len(path):]}
        return result if direct else None
    except (ValueError, IndexError, TypeError, AttributeError, OverflowError):
        return
