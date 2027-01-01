"""Read selector hints for coverage gaps only.

No result enters typed predicates, project capabilities, installation authority
or a verification receipt. Workspace owner strings never become file paths.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
from typing import NamedTuple
from urllib.parse import quote, unquote

from .goal_contract import canonical_digest
from .knowledge_contract_v2 import VERSION
from .knowledge_lock_identity import npm_slot, registry_archive
from .knowledge_recipient import _classic, _matches, _override, _spec, observe_declarations
from .workspace_input_io import selected_root
from .workspace_inventory import _pairs, _read, _read_bytes, _safe
import yaml
from .workspace_manager_contract import _StrictYaml, _yaml as _safe_yaml

_LOCKS = {"package-lock.json": "npm", "npm-shrinkwrap.json": "npm", "yarn.lock": "yarn",
          "pnpm-lock.yaml": "pnpm", "bun.lock": None, "bun.lockb": None, "deno.lock": None}
_LIMIT = 8 * 1024 * 1024
_YAML_LIMIT = 1024 * 1024


class _Hint(NamedTuple):
    manager: str
    digest: str
    selectors: set
    profile: dict
    peer: str | None


def _yaml(raw):
    if not hasattr(yaml, "CSafeLoader"):
        return _safe_yaml(raw)

    class Loader(yaml.CSafeLoader):
        construct_mapping = _StrictYaml.construct_mapping

    # The C loader bypasses compose_node. Reject aliases and bounded-depth
    # violations in the event stream before constructing any Python objects.
    try:
        depth = 0
        for event in yaml.parse(raw, Loader=Loader):
            if isinstance(event, (yaml.MappingStartEvent, yaml.SequenceStartEvent)):
                depth += 1
            if isinstance(event, (yaml.MappingEndEvent, yaml.SequenceEndEvent)):
                depth -= 1
            if depth > 32 or isinstance(event, yaml.AliasEvent):
                raise ValueError("Unsupported diagnostic YAML")
        return yaml.load(raw, Loader=Loader)
    except yaml.YAMLError as exc:
        raise ValueError("Invalid diagnostic YAML") from exc


def _canonical(root):
    names = []
    for name in _LOCKS:
        try:
            _safe(root / name)
        except FileNotFoundError:
            continue
        names.append(name)
    if len(names) != 1 or not _LOCKS[names[0]]:
        raise ValueError("Choose one canonical lock")
    return names[0]


def _owner(name):
    return (isinstance(name, str) and 0 < len(name) <= 240 and
            (name == "." or all(re.fullmatch(r"[\w@. -]+", part) and part == part.strip()
                                and part not in (".", "..")
                                for part in name.split("/"))))


def _root_spec(manifest, name):
    """The dev install and published peer contract are separate questions."""
    section, spec = _spec(manifest, name)
    if section:
        return section, spec
    dev, peers = manifest.get("devDependencies"), manifest.get("peerDependencies")
    if (isinstance(dev, dict) and isinstance(peers, dict) and name in dev and name in peers
            and all(isinstance(d[name], str) and 0 < len(d[name]) <= 240 for d in (dev, peers))
            and all(isinstance(manifest.get(k, {}), dict) and name not in manifest.get(k, {})
                    for k in ("dependencies", "optionalDependencies"))):
        return "devDependencies", dev[name]
    return None, None


def _berry_locator(resolution, name, version):
    """Permit only the exact locator or one canonical public npm archive."""
    expected = f"{name}@npm:{version}"
    if resolution == expected:
        return True
    if not isinstance(resolution, str) or len(resolution) > 2048:
        return False
    locator, sep, encoded = resolution.partition("::__archiveUrl=")
    if not sep or locator != expected:
        return False
    url = unquote(encoded)
    return (quote(url, safe="") == encoded and
            url == f"https://registry.npmjs.org/{name}/-/{name.rpartition('/')[2]}-{version}.tgz")


def _pnpm(raw, manifest, needed):
    # Newer pnpm writes an additional, separate manager dependency document.
    docs = raw.replace(b"\r\n", b"\n").split(b"\n---\n")
    if len(docs) > 2 or len(docs) == 2 and b"\n    packageManagerDependencies:" not in docs[0]:
        return
    prefix = docs[-1].partition(b"\npackages:\n")[0]
    if len(prefix) > _YAML_LIMIT:
        return
    header = _yaml(prefix)
    if not isinstance(header, dict) or str(header.get("lockfileVersion")) not in {"6.0", "9.0"}:
        return
    importers = header.get("importers", {".": header})
    if not isinstance(importers, dict) or len(importers) > 2048 or not all(map(_owner, importers)):
        return
    for owner, importer in importers.items():
        if not isinstance(importer, dict):
            continue
        for section in ("dependencies", "devDependencies", "optionalDependencies"):
            rows = importer.get(section)
            if not isinstance(rows, dict):
                continue
            for name in rows.keys() & needed:
                if _override(header.get("overrides"), name):
                    continue
                item = rows[name]
                if not isinstance(item, dict) or not isinstance(item.get("version"), str):
                    continue
                spec = item.get("specifier")
                if not isinstance(spec, str) or owner == "." and _root_spec(manifest, name) != (section, spec):
                    continue
                version = item["version"].partition("(")[0]
                basis = "PNPM_IMPORTER"
                if spec.startswith("catalog:"):
                    catalog = spec.partition(":")[2] or "default"
                    entry = header.get("catalogs", {}).get(catalog, {}).get(name)
                    if not isinstance(entry, dict) or entry.get("version") != version:
                        continue
                    basis, spec = "PNPM_CATALOG", entry.get("specifier")
                yield name, version, spec, section, basis, owner


def _yarn(raw, manifest, needed):
    classic = b"# yarn lockfile v1" in raw[:512]
    if classic:
        descriptors = _classic(raw)
    else:
        # Parse only relevant npm descriptors and workspace declarations.
        # A descriptor is a lead for its issuer, never a verified PnP binding.
        if not re.search(rb"(?m)^__metadata:\s*$", raw[:512]):
            return
        groups = []
        size = 0
        for block in re.split(rb'(?m)(?=^")', raw):
            title = block.partition(b"\n")[0]
            if not title.startswith(b'"') or not (b"@workspace:" in title or
                    any(name.encode() + b"@npm:" in title for name in needed)):
                continue
            size += len(block)
            if size > _YAML_LIMIT:
                return
            groups.append(block)
        if not groups:
            return
        descriptors = {}
        for group, item in _yaml(b"\n".join(groups)).items():
            for selector in group.split(", "):
                if selector in descriptors:
                    raise ValueError("Ambiguous Berry descriptor")
                descriptors[selector] = item
    for name in needed:
        section, spec = _root_spec(manifest, name)
        owners = [(".", section, spec)] if section else []
        if not classic:
            for key, item in descriptors.items():
                if "@workspace:" not in key or not isinstance(item, dict):
                    continue
                owner = key.partition("@workspace:")[2]
                if owner == "." or not _owner(owner):
                    continue
                deps = item.get("dependencies")
                ref = deps.get(name) if isinstance(deps, dict) else None
                if isinstance(ref, str) and ref.startswith("npm:"):
                    owners.append((owner, "dependencies", ref[4:]))
        for owner, section, selector in owners:
            key = name + ("@" if classic else "@npm:") + selector
            item = descriptors.get(key)
            if not isinstance(item, dict):
                continue
            version = item.get("version")
            if classic:
                resolved = item.get("resolved")
                if not registry_archive(resolved, name, version):
                    continue
            elif not _berry_locator(item.get("resolution"), name, version):
                continue
            yield name, version, selector, section, "YARN_DESCRIPTOR", owner


def _npm(raw, manifest, needed):
    lock = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_pairs)
    if type(lock.get("lockfileVersion")) is not int or lock["lockfileVersion"] not in (2, 3):
        return
    packages = lock["packages"]
    for name in needed:
        section, spec = _root_spec(manifest, name)
        item = packages.get("node_modules/" + name)
        root = packages[""]
        if (section and _root_spec(root, name) == (section, spec) and npm_slot(item, name)
                and root.get("peerDependencies", {}).get(name) == manifest.get("peerDependencies", {}).get(name)):
            yield name, item["version"], spec, section, "NPM_ROOT_SLOT", "."


def lock_hints(project, needed, *, npm_context=None):
    if not isinstance(project, str):
        return {}
    root = Path(project)
    if not root.is_absolute() or ".." in root.parts:
        return {}
    try:
        with selected_root(root, _safe(root, directory=True)) as handle:
            name = _canonical(root)
            manager = _LOCKS[name]
            manifest_raw, manifest = _read(root / "package.json", 2 * 1024 * 1024, root=root, root_handle=handle)
            declared = manifest.get("packageManager")
            if declared and (not isinstance(declared, str) or declared.partition("@")[0] != manager):
                return {}
            raw = _read_bytes(root / name, _LIMIT, root=root, root_handle=handle)
            if npm_context is not None:
                # Do not combine previously observed npm owners with a fresh root slot.
                digest = canonical_digest({k: hashlib.sha256(v).hexdigest()
                                           for k, v in (("package.json", manifest_raw), (name, raw))})
                if manager != "npm" or digest != npm_context:
                    return {}
            parser = {"npm": _npm, "yarn": _yarn, "pnpm": _pnpm}[manager]
            result, declarations = {}, {}
            observe_declarations(declarations, manifest, needed)
            for package, version, spec, section, basis, owner in parser(raw, manifest, needed):
                policy = declarations["_resolutionPolicy"].get(package)
                if policy and not (policy == "NON_REGISTRY_OR_UNSUPPORTED_SPEC" and basis == "PNPM_CATALOG"):
                    continue
                if (not isinstance(version, str) or not VERSION.fullmatch(version)
                        or not isinstance(spec, str) or not 0 < len(spec) <= 240 or not _matches(version, spec)):
                    continue
                result.setdefault(package, set()).add((version, spec, section, basis, owner))
            for path, before in (("package.json", manifest_raw), (name, raw)):
                if _read_bytes(root / path, len(before), root=root, root_handle=handle) != before:
                    return {}
            if _canonical(root) != name:
                return {}
        digest = hashlib.sha256(raw).hexdigest()
        profile = {"status": "OBSERVED", "manager": manager, "managerMode": manager,
                   "managerBasis": "LOCAL_LOCK_SELECTOR_ONLY", "typedContextStatus": "UNAVAILABLE",
                   "inputDigest": canonical_digest({"package.json": hashlib.sha256(manifest_raw).hexdigest(), name: digest}),
                   "continuity": "READ_TWICE_ONLY_NOT_AN_EXECUTION_BINDING"}
        if declared:
            version = declared.partition("@")[2].partition("+")[0]
            if VERSION.fullmatch(version):
                profile["managerVersion"] = version
        peers = manifest.get("peerDependencies", {})
        return {package: _Hint(manager, digest, values, profile, peers.get(package))
                for package, values in result.items()}
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError):
        return {}


def selector_check(query, observation):
    name = query["package"]
    hint = observation.get("_lockHints", {}).get(name)
    if not hint or hint.manager != query["package_manager"]:
        return None
    before, target = query["from_version"], query["to_version"]
    matches = [row for row in hint.selectors if row[0] == before]
    if not matches:
        return None
    # Scope the advice to the root when other issuers share its exact version.
    # A member selector must never determine the root declaration section.
    roots = [row for row in matches if row[4] == "."]
    if roots:
        matches = roots
        if roots[0][2] == "devDependencies" and hint.peer is not None:
            if not all(_matches(v, hint.peer) is True for v in (before, target)):
                return None
    compatible = {_matches(target, spec) for _, spec, _, _, _ in matches}
    bases = {row[3] for row in matches}
    if len(bases) != 1 or len(compatible) != 1 or None in compatible:
        return None
    basis = bases.pop()
    allowed = compatible.pop()
    where = {"YARN_DESCRIPTOR": "yarn.lock descriptor", "PNPM_IMPORTER": "pnpm-lock.yaml importer",
             "PNPM_CATALOG": "pnpm-lock.yaml catalog and its importers", "NPM_ROOT_SLOT": "npm root lock entry"}[basis]
    owners = {row[4] for row in matches}
    sections = {row[2] for row in matches}
    result = {"observedVersion": before, "targetInDeclaredRange": allowed, "selectorBasis": basis,
              "matchingOwnerCount": len(owners), "lockSha256": hint.digest}
    # Berry workspace descriptors merge production and development dependencies.
    # Only root package.json and section-preserving pnpm importers establish a section.
    owner = "the root package.json" if roots else "the owning package.json"
    if len(sections) == 1 and (owners == {"."} or basis.startswith("PNPM_")):
        section = sections.pop()
        result.update(declarationSection=section,
                      declarationBasis="ROOT_MANIFEST" if owners == {"."} else "LOCK_IMPORTER")
        owner += f" {section}.{name}"
    if basis == "PNPM_CATALOG":
        owner += " and its catalog in pnpm-workspace.yaml"
    check = f"Compare the {where} for {name}@{before} against {target}. "
    check += (f"The observed range admits the target. Check if a lock-only update preserves {owner}. "
              if allowed else f"The observed range excludes the target. Review {owner} before relocking. ")
    result["nextProjectCheck"] = check
    return result
