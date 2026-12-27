"""Small reviewed npm archive catalog and conservative root peer closure."""
from __future__ import annotations

from dataclasses import dataclass, field
import re

from semantic_version import NpmSpec, Version

from deploom_mcp.migration_release import public_npm_integrity


@dataclass(frozen=True)
class Release:
    version: str
    integrity: str
    node: str
    peers: dict[str, str] = field(default_factory=dict)
    deps: dict[str, str] = field(default_factory=dict)
    optional: tuple[str, ...] = ()


def _testing(version, integrity, react):
    return Release(version, integrity, ">=18", {
        "react": react, "react-dom": react, "@testing-library/dom": "^10.0.0",
        "@types/react": react, "@types/react-dom": react,
    }, {"@babel/runtime": "^7.12.5"}, ("@types/react", "@types/react-dom"))


def _router(version, integrity, remix, *, dom=False):
    peers, deps = {"react": ">=16.8"}, {"@remix-run/router": remix}
    if dom:
        peers["react-dom"] = ">=16.8"
        deps["react-router"] = version
    return Release(version, integrity, ">=14.0.0", peers, deps)


# Old and candidate archive facts, verified against package/package.json.
# These are a finite domain, never a 'latest' lookup.
RELEASES = {
    "@testing-library/react": (
        _testing("16.0.1", "sha512-dSmwJVtJXmku+iocRhWOUFbrERC76TX2Mnf0ATODz8brzAZrMBbzLwQixlBSanZxR6LddK3eiwpSFZgDET1URg==",
                 "^18.0.0"),
        _testing("16.3.2", "sha512-XU5/SytQM+ykqMnAnvB2umaJNIOsLF3PVv//1Ew4CTcpz0/BRyy/af40qqrt7SjKpDdT1saBMc42CUok5gaw+g==",
                 "^18.0.0 || ^19.0.0"),
    ),
    "react-router-dom": (
        _router("6.26.2", "sha512-z7YkaEW0Dy35T3/QKPYB1LjMK2R1fxnHO8kWpUMTBdfVzZrWOiY9a7CtN8HqdWtDUWd5FY6Dl8HFsqVwH4uOtQ==",
                "1.19.2", dom=True),
        _router("6.30.3", "sha512-pxPcv1AczD4vso7G4Z3TKcvlxK7g7TNt3/FNGMhfqyntocvYKj+GCatfigGDjbLozC4baguJ0ReCigoDJXb0ag==",
                "1.23.2", dom=True),
    ),
    "react-router": (
        _router("6.26.2", "sha512-tvN1iuT03kHgOFnLPfLJ8V95eijteveqdOSk+srqfePtQvqCExB8eHOYnlilbOcyJyKnYkr1vJvf7YqotAJu1A==",
                "1.19.2"),
        _router("6.30.3", "sha512-XRnlbKMTmktBkjCLE8/XcZFlnHvr2Ltdr1eJX4idL55/9BbORzyZEaIkBFDhFGCEWBBItsVrDxwx3gnisMitdw==",
                "1.23.2"),
    ),
    "@remix-run/router": (
        Release("1.19.2", "sha512-baiMx18+IMuD1yyvOGaHM9QrVUPGGG0jC+z+IPHnRJWUAUvaKuWKyE8gjDj2rzv3sz9zOGoRSPgeBVHRhZnBlA==",
                ">=14.0.0"),
        Release("1.23.2", "sha512-Ic6m2U/rMjTkhERIa/0ZtXJP17QUi2CbWE7cqx4J58M8aA3QTfW+2UlQ4psvTX9IO1RfNVhK3pcpdjej7L+t2w==",
                ">=14.0.0"),
    ),
}
_DIRECT = {"@testing-library/react", "react-router-dom"}
_EDGES = ("dependencies", "devDependencies", "optionalDependencies", "peerDependencies")


def _matches(name, row, release):
    return (row.get("version") == release.version
            and public_npm_integrity(name, release.version, row) == release.integrity
            and row.get("peerDependencies", {}) == release.peers
            and row.get("peerDependenciesMeta", {}) == {n: {"optional": True} for n in release.optional}
            and row.get("dependencies", {}) == release.deps
            and row.get("engines") == {"node": release.node}
            and not any(row.get(k) for k in ("devDependencies", "optionalDependencies", "optional",
                                            "inBundle", "os", "cpu", "libc")))


def collect_group(packages, declarations, keys, node, lock_edges):
    """Prove the entire connected consumer group before allowing any options.

    Return the modeled releases and fixed provider versions. Never discard an
    unrecognized consumer or a competing placement to obtain a smaller group.
    """
    if lock_edges is None:
        raise ValueError("lock resolver unavailable")
    group = {n: RELEASES[n] for n in sorted(_DIRECT) if "node_modules/" + n in packages}
    if "react-router-dom" in group:
        for n in ("react-router", "@remix-run/router"):
            group[n] = RELEASES[n]
    changed = set(keys) | set(group)
    fixed = {n for versions in group.values() for release in versions
             for n in (*release.peers, *release.deps) if n not in changed}
    for path, entry in packages.items():
        name = path.rsplit("node_modules/", 1)[-1]
        if ("\\" in path or "/../" in path or "/./" in path
                or (name in changed | fixed or entry.get("name") in changed | fixed)
                and path != "node_modules/" + name):
            raise ValueError("unproven placement")
        if entry.get("name") in changed | fixed and entry["name"] != name:
            raise ValueError("alias")
        if any(not isinstance(entry.get(k, {}), dict) for k in (*_EDGES, "peerDependenciesMeta")):
            raise ValueError("invalid edge")
        # A missing consumer would disappear together with all of its peer
        # constraints. Use Core's lock lookup, including peer context and links.
        for (field, dep), (_, provider) in lock_edges(packages, path).items():
            if provider is not None or dep in entry.get("optionalDependencies", {}):
                continue
            if (field == "peerDependencies"
                    and entry.get("peerDependenciesMeta", {}).get(dep, {}).get("optional") is True):
                continue
            raise ValueError("unresolved required edge")
        for field in _EDGES:
            edges = entry.get(field, {})
            if not path or name in group:
                continue
            # A peer optional to one consumer may be required by another.
            for dep in fixed.intersection(edges):
                locked = packages.get("node_modules/" + dep, {}).get("version")
                spec = edges[dep]
                if (not isinstance(spec, str) or not isinstance(locked, str)
                        or not NpmSpec(spec).match(Version(locked))):
                    raise ValueError("unproven shared provider")
            if (RELEASES.keys() - group.keys()).intersection(edges):
                raise ValueError("unmodeled companion reference")
            if name in keys and field == "peerDependencies" and name == "react-dom" and set(edges) == {"react"}:
                continue
            if changed.intersection(edges):
                raise ValueError("additional consumer")

    for name, (release, _) in group.items():
        row = packages.get("node_modules/" + name, {})
        if not _matches(name, row, release):
            raise ValueError("release mismatch")
        matches = [key for key in declarations if key[2] == name]
        if name in _DIRECT:
            if len(matches) != 1 or matches[0][:2] not in ((".", "dependencies"), (".", "devDependencies")):
                raise ValueError("owner mismatch")
            key = matches[0]
            if not NpmSpec(declarations[key]).match(Version(release.version)):
                raise ValueError("unbound baseline")
            keys[name] = key
        elif matches:
            raise ValueError("transitive dependency is also declared")
        else:
            keys[name] = (".", "transitive", name)

    providers = {}
    for name in sorted(fixed):
        row = packages.get("node_modules/" + name)
        if row is None:
            if (not any(k[2] == name for k in declarations)
                    and all(name in r.optional for versions in group.values() for r in versions
                            if name in r.peers or name in r.deps)):
                providers[name] = None
                continue
            raise ValueError("missing provider")
        version = row.get("version")
        if (not isinstance(version, str) or not re.fullmatch(r"[0-9]{1,9}\.[0-9]{1,9}\.[0-9]{1,9}", version)
                or not public_npm_integrity(name, version, row)
                or any(row.get(k) for k in ("optional", "os", "cpu", "libc", "inBundle", "peerDependencies"))):
            raise ValueError("unverified provider")
        engines = row.get("engines", {})
        if engines != {}:
            spec = engines.get("node") if isinstance(engines, dict) else None
            if (not isinstance(spec, str) or set(engines) != {"node"}
                    or not re.fullmatch(r"[0-9xX*~^<>=|. ]{1,128}", spec)
                    or not NpmSpec(spec).match(Version(node))):
                raise ValueError("provider engine unproven")
        for key, spec in declarations.items():
            if key[2] == name and (key[0] != "." or not NpmSpec(spec).match(Version(version))):
                raise ValueError("unbound provider")
        providers[name] = version
    return group, providers
