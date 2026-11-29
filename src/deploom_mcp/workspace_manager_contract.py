"""Exact admissions and lock constraints for the two native workspace profiles."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path, PurePosixPath
import re
import stat

from semantic_version import NpmSpec, Version
import yaml

from deploom_mcp.goal_contract import GoalContractError
from deploom_mcp.workspace_campaign import _json, _read, _require, _sha
from deploom_mcp.workspace_input_io import bound_directory, selected_root
from deploom_mcp.workspace_inventory import _read_bytes

REGISTRY = "https://registry.npmjs.org"
NODE_VERSION = "v24.18.0"
PROFILES = {
    "pnpm": ("10.24.0", "pnpm", "bin/pnpm.cjs", "pnpm-lock.yaml", "pnpm-workspace.yaml"),
    "yarn": ("4.12.0", "@yarnpkg/cli-dist", "bin/yarn.js", "yarn.lock", ".yarnrc.yml"),
}
SECTIONS = ("dependencies", "devDependencies", "optionalDependencies", "peerDependencies")
_SHA = re.compile(r"[0-9a-f]{64}")
_KEY = re.compile(r"[0-9a-f]{32}")
_NAME = r"(?:@[a-zA-Z0-9][a-zA-Z0-9._-]*/)?[a-zA-Z0-9][a-zA-Z0-9._-]*"
_PART = r"[A-Za-z0-9][A-Za-z0-9._-]*"
_PATH = re.compile(rf"{_PART}(?:/{_PART})*")
_VERSION = re.compile(r"(?:0|[1-9][0-9]*)(?:\.(?:0|[1-9][0-9]*)){2}")
_SRI = re.compile(r"sha512-[A-Za-z0-9+/]{86}==")
_GENERATED = {"node_modules", ".yarn", ".pnp.cjs", ".pnp.loader.mjs", ".pnp.data.json", ".pnp.js",
              ".pnpm-store", ".pnpmfile.cjs", "pnpmfile.cjs", ".npmrc", ".yarnrc", ".yarnrc.yml",
              "pnpm-workspace.yaml", "yarn.config.cjs", ".env.yarn", "package-lock.json", "npm-shrinkwrap.json",
              "pnpm-lock.yaml", "yarn.lock"}


class _StrictYaml(yaml.SafeLoader):
    def compose_node(self, parent, index):
        _require(not self.check_event(yaml.AliasEvent), "NATIVE_YAML_ALIAS_UNSUPPORTED")
        return super().compose_node(parent, index)

    def construct_mapping(self, node, deep=False):
        result = {}
        for key, value in node.value:
            name = self.construct_object(key, deep=deep)
            _require(isinstance(name, str) and name not in result, "NATIVE_YAML_KEY_UNSUPPORTED")
            result[name] = self.construct_object(value, deep=deep)
        return result


def _yaml(raw):
    try:
        return yaml.load(raw, Loader=_StrictYaml)
    except (yaml.YAMLError, RecursionError) as exc:
        raise GoalContractError("NATIVE_YAML_UNSUPPORTED") from exc


def _hex(value, pattern):
    return isinstance(value, str) and pattern.fullmatch(value)


def _relative(value):
    return isinstance(value, str) and _PATH.fullmatch(value) and not any(part.endswith(".") for part in value.split("/"))


def _owner(value):
    return value == "." or _relative(value)


def load_plan(raw):
    plan = _json(raw)
    bad = "NATIVE_PLAN_INVALID"
    _require(isinstance(plan, dict) and set(plan) == {"schemaVersion", "manager", "registry", "platform",
        "tools", "cacheSha256", "before", "after", "heldOwners", "checks"}
        and type(plan["schemaVersion"]) is int and plan["schemaVersion"] == 1, bad)
    _require(plan["manager"] in PROFILES and plan["registry"] == REGISTRY, "NATIVE_MANAGER_REGISTRY_UNSUPPORTED")
    _require(plan["platform"] in {"linux-x64", "win32-x64"}, "NATIVE_PLATFORM_UNSUPPORTED")
    _require(_hex(plan["cacheSha256"], _SHA), bad)
    tools = plan["tools"]
    _require(isinstance(tools, dict) and set(tools) == {"nodeSha256", "managerTreeSha256"}
             and all(_hex(value, _SHA) for value in tools.values()), bad)
    for key in ("before", "after"):
        row = plan[key]
        _require(isinstance(row, dict) and set(row) == {"sourceKey", "manifestSha256", "lockSha256", "configSha256"}
                 and _hex(row["sourceKey"], _KEY) and all(_hex(row[k], _SHA) for k in row if k != "sourceKey"), bad)
    _require(plan["before"]["sourceKey"] != plan["after"]["sourceKey"], "NATIVE_CANDIDATE_UNCHANGED")
    held = plan["heldOwners"]
    _require(isinstance(held, list) and 1 <= len(held) <= 32 and all(_owner(value) for value in held)
             and len(set(held)) == len(held), bad)
    checks = plan["checks"]
    _require(isinstance(checks, list) and 1 <= len(checks) <= 12, bad)
    for check in checks:
        _require(isinstance(check, list) and 1 <= len(check) <= 8 and _relative(check[0])
                 and check[0].endswith(".cjs") and all(isinstance(x, str) and 0 < len(x) <= 256
                     and not any(ord(c) < 32 for c in x) for x in check), bad)
    return plan


def tree_digest(root, budget):
    """Bind ordinary manager or cache files, including native package layout."""
    tree = hashlib.sha256()
    file_count = total = 0
    with selected_root(root, root.lstat()) as root_handle:
        for directory, subdirs, files in os.walk(root, followlinks=False):
            budget.remaining()
            parent = Path(directory)
            with bound_directory(root, parent, root_handle) as binding:
                for name in subdirs:
                    info = (parent / name).lstat()
                    _require(stat.S_ISDIR(info.st_mode) and not getattr(info, "st_file_attributes", 0) & 0x400,
                             "NATIVE_TOOL_OR_CACHE_LINK_UNSUPPORTED")
                subdirs.sort()
                for name in sorted(files):
                    path = parent / name
                    info = path.lstat()
                    file_count += 1
                    total += info.st_size
                    _require(stat.S_ISREG(info.st_mode) and file_count <= 16_384 and total <= 512 * 1024**2,
                             "NATIVE_TOOL_OR_CACHE_LIMIT")
                    raw = _read_bytes(path, info.st_size, parent_binding=binding)
                    rel = path.relative_to(root).as_posix()
                    tree.update(rel.encode() + b"\0" + _sha(raw).encode() + b"\n")
    return tree.hexdigest()


def tool_path(manager, bundle):
    version, package, entry, _, _ = PROFILES[manager]
    meta = _json(_read(bundle / "package.json", bundle, 1024 * 1024))
    _require((meta.get("name"), meta.get("version")) == (package, version), "NATIVE_MANAGER_VERSION_UNSUPPORTED")
    argv = bundle / entry
    _require(argv.is_file(), "NATIVE_MANAGER_ENTRYPOINT_UNPROVEN")
    return argv


def _manifest(raw):
    value = _json(raw)
    _require(isinstance(value, dict) and isinstance(value.get("name"), str)
             and re.fullmatch(_NAME, value["name"]) and _hex(value.get("version"), _VERSION)
             and not set(value) & {"resolutions", "pnpm", "overrides", "installConfig"},
             "NATIVE_WORKSPACE_MANIFEST_UNSUPPORTED")
    for part in SECTIONS:
        deps = value.get(part, {})
        _require(isinstance(deps, dict) and all(_declared(name, spec) for name, spec in deps.items()),
                 "NATIVE_WORKSPACE_DEPENDENCY_UNSUPPORTED")
    return value


def split_spec(name, spec):
    if spec.startswith("npm:"):
        alias = re.fullmatch(rf"npm:({_NAME})@(.+)", spec)
        if alias:
            return alias.groups()
        raise ValueError("invalid alias")
    return name, spec


def _declared(name, spec):
    if not re.fullmatch(_NAME, name) or not isinstance(spec, str) or not 1 <= len(spec) <= 160:
        return False
    if spec == "workspace:*":
        return True
    try:
        _, spec = split_spec(name, spec)
        NpmSpec(spec)
        return True
    except ValueError:
        return False


def _owners(project, patterns, manifests):
    _require(isinstance(patterns, list) and 1 <= len(patterns) <= 32, "NATIVE_WORKSPACE_LAYOUT_UNSUPPORTED")
    selected = {"."}
    for pattern in patterns:
        _require(isinstance(pattern, str) and _relative(pattern.removesuffix("/*")),
                 "NATIVE_WORKSPACE_LAYOUT_UNSUPPORTED")
        segment = pattern.removesuffix("/*")
        members = ([owner for owner in manifests if PurePosixPath(owner).parent.as_posix() == segment]
                   if pattern.endswith("/*") else [segment])
        _require(bool(members) and all(member in manifests for member in members), "NATIVE_WORKSPACE_LAYOUT_UNSUPPORTED")
        selected.update(members)
    _require(selected == set(manifests), "NATIVE_FOREIGN_WORKSPACE_MANIFEST")
    return selected


def _pnpm_lock(data, owners, manifests):
    bad = "NATIVE_PNPM_LOCK_UNSUPPORTED"
    _require(isinstance(data, dict) and str(data.get("lockfileVersion")) == "9.0"
             and set(data) <= {"lockfileVersion", "settings", "importers", "packages", "snapshots"}
             and set(data.get("importers", {})) == owners, bad)
    _require(data.get("settings", {}) == {"autoInstallPeers": True, "excludeLinksFromLockfile": False}, bad)
    for owner, sections in data["importers"].items():
        _require(isinstance(sections, dict) and set(sections) <= set(SECTIONS), bad)
        for section, records in sections.items():
            declared = manifests[owner].get(section, {})
            _require(set(records) == set(declared), bad)
            for name, record in records.items():
                _require(isinstance(record, dict) and set(record) == {"specifier", "version"}
                         and record["specifier"] == declared[name] and isinstance(record["version"], str), bad)
                reference = record["version"]
                if reference.startswith("link:"):
                    target = PurePosixPath(os.path.normpath(str(PurePosixPath(owner) / reference[5:]))
                                           .replace(os.sep, "/")).as_posix()
                    _require(target in owners and target != "." and manifests[target]["name"] == name
                             and declared[name] == "workspace:*", bad)
                else:
                    _require(declared[name] != "workspace:*" and _package_reference(reference), bad)
    packages, snapshots = data.get("packages", {}), data.get("snapshots", {})
    _require(len(packages) <= 512 and len(snapshots) <= 512, bad)
    for key, row in packages.items():
        _require(re.fullmatch(rf"{_NAME}@{_VERSION.pattern}", key) and isinstance(row, dict)
                 and set(row.get("resolution", {})) == {"integrity"}
                 and _hex(row["resolution"]["integrity"], _SRI), bad)
    for key, row in snapshots.items():
        _require(key.split("(", 1)[0] in packages and _package_reference(key) and isinstance(row, dict), bad)
        for section in ("dependencies", "optionalDependencies"):
            _require(all(_package_reference(value) for value in row.get(section, {}).values()), bad)
    return ({key: (row.get("os", []), row.get("cpu", [])) for key, row in packages.items()},
            {key: row["resolution"]["integrity"] for key, row in packages.items()})


def _package_reference(value):
    # Only registry package versions and pnpm's parenthesized peer context.
    return isinstance(value, str) and len(value) <= 2048 and re.fullmatch(r"[A-Za-z0-9@./_+()-]+", value) is not None \
        and not any(part == ".." for part in value.split("/"))


def _yarn_lock(data, owners):
    bad = "NATIVE_YARN_LOCK_UNSUPPORTED"
    _require(isinstance(data, dict) and str(data.get("__metadata", {}).get("version")) == "8"
             and len(data) <= 513, bad)
    allowed_owners = set()
    artifacts = {}
    for descriptor, row in data.items():
        if descriptor == "__metadata":
            continue
        _require(isinstance(row, dict) and "resolution" in row and isinstance(row["resolution"], str)
                 and all(_yarn_descriptor(part, owners) for part in descriptor.split(", ")), bad)
        resolution = row["resolution"]
        workspace = re.fullmatch(rf"({_NAME})@workspace:(.+)", resolution)
        if workspace:
            _require(workspace[2] in owners and "checksum" not in row, bad)
            allowed_owners.add(workspace[2])
        else:
            _require(re.fullmatch(rf"{_NAME}@npm:{_VERSION.pattern}", resolution)
                     and _hex(row.get("checksum"), re.compile(r"[0-9a-f]+/[0-9a-f]{128}")), bad)
            name, version = resolution.rsplit("@npm:", 1)
            key = f"{name}@{version}"
            _require(artifacts.setdefault(key, row["checksum"]) == row["checksum"], bad)
        _require(not set(row) & {"binPlatform", "link", "remote"} and all(
            all(_yarn_dependency(spec) for spec in row.get(section, {}).values())
            for section in (*SECTIONS,)), bad)
    _require(allowed_owners == owners, bad)
    return artifacts


def _yarn_descriptor(value, owners):
    selected = re.fullmatch(rf"{_NAME}@(.+)", value)
    if selected is None:
        return False
    spec = selected[1]
    if spec.startswith("workspace:"):
        return spec[10:] in owners or spec == "workspace:*"
    return spec.startswith("npm:") and _yarn_dependency(spec)


def _yarn_dependency(spec):
    if not isinstance(spec, str):
        return False
    if spec.startswith("npm:") and not re.match(rf"npm:{_NAME}@", spec):
        return _declared("package", spec[4:])
    return _declared("package", spec)


def inspect_source(project, manager):
    version, _, _, lock_name, config_name = PROFILES[manager]
    manifests = {}
    allow_root = {lock_name, config_name}
    for entry in project.rglob("*"):
        relative = entry.relative_to(project).as_posix()
        name = entry.name.casefold()
        if name in _GENERATED:
            _require(relative in allow_root, "NATIVE_FOREIGN_MANAGER_CONFIG_OR_OUTPUT")
        if name == "package.json":
            _require(entry.name == name, "NATIVE_FOREIGN_WORKSPACE_MANIFEST")
            owner = entry.parent.relative_to(project).as_posix()
            _require(_owner(owner) and len(manifests) < 32, "NATIVE_WORKSPACE_LAYOUT_UNSUPPORTED")
            manifests[owner] = _manifest(_read(entry, project, 1024 * 1024))
    root = manifests.get(".", {})
    _require(root.get("packageManager") == f"{manager}@{version}", "NATIVE_MANAGER_VERSION_UNSUPPORTED")
    _require(all(owner == "." or "packageManager" not in entry and "workspaces" not in entry
                 for owner, entry in manifests.items()), "NATIVE_NESTED_MANAGER_CONFIG_UNSUPPORTED")
    config = _read(project / config_name, project, 32 * 1024)
    body = _yaml(config)
    if manager == "pnpm":
        _require(isinstance(body, dict) and set(body) == {"packages"} and "workspaces" not in root,
                 "NATIVE_MANAGER_CONFIG_UNSUPPORTED")
        patterns = body["packages"]
    else:
        _require(body == {"nodeLinker": "pnp"}, "NATIVE_MANAGER_CONFIG_UNSUPPORTED")
        patterns = root.get("workspaces")
    owners = _owners(project, patterns, manifests)
    _require(len({row["name"] for row in manifests.values()}) == len(owners), "NATIVE_WORKSPACE_NAME_COLLISION")
    lock = _read(project / lock_name, project, 4 * 1024 * 1024)
    if manager == "pnpm":
        optional_platforms, artifacts = _pnpm_lock(_yaml(lock), owners, manifests)
    else:
        optional_platforms, artifacts = {}, _yarn_lock(_yaml(lock), owners)
    return {"lockSha256": _sha(lock), "configSha256": _sha(config),
            "manifestSha256": _sha(_read(project / "package.json", project)),
            "owners": sorted(owners), "optionalPlatforms": optional_platforms, "packageArtifacts": artifacts}


def _excluded_platform(constraints, actual):
    return f"!{actual}" in constraints or any(not value.startswith("!") for value in constraints) and actual not in constraints


def verify_graph(graph, owners, optional_platforms, package_artifacts, platform):
    nodes = graph["nodes"]
    _require(isinstance(nodes, dict) and 1 <= len(nodes) <= 512 and
             {key for key in nodes if key.startswith("workspace:")} == {"workspace:" + owner for owner in owners},
             "NATIVE_PHYSICAL_GRAPH_UNPROVEN")
    os_name, arch = platform.split("-")
    for key, node in nodes.items():
        _require(isinstance(node, dict) and _hex(node["version"], _VERSION)
                 and _hex(node["manifestSha256"], _SHA) and re.fullmatch(_NAME, node["name"]),
                 "NATIVE_PHYSICAL_GRAPH_UNPROVEN")
        if not key.startswith("workspace:"):
            artifact = package_artifacts.get(f"{node['name']}@{node['version']}")
            _require(artifact is not None, "NATIVE_PHYSICAL_ARTIFACT_UNPROVEN")
            node["lockArtifactIntegrity"] = artifact
        for section, name, spec, dest, optional_peer in node["edges"]:
            if dest is None and optional_peer:
                continue
            if dest is None and section == "optionalDependencies":
                wanted, version_range = split_spec(name, spec)
                matches = [(os_set, cpus) for key, (os_set, cpus) in optional_platforms.items()
                           if key.rsplit("@", 1)[0] == wanted
                           and NpmSpec(version_range).match(Version(key.rsplit("@", 1)[1]))]
                if matches and all(_excluded_platform(os_set, os_name) or _excluded_platform(cpus, arch)
                                   for os_set, cpus in matches):
                    continue
            error = "NATIVE_PHYSICAL_PEER_MISMATCH" if section == "peerDependencies" else "NATIVE_PHYSICAL_EDGE_MISMATCH"
            _require(dest in nodes and _declared(name, spec), error)
            target = nodes[dest]
            if spec == "workspace:*":
                _require(dest.startswith("workspace:") and target["name"] == name, error)
            else:
                wanted, version_range = split_spec(name, spec)
                _require(target["name"] == wanted and NpmSpec(version_range).match(Version(target["version"])), error)
    return nodes


def held_graph(graph, held):
    result = {}
    remaining = ["workspace:" + owner for owner in held]
    while remaining:
        key = remaining.pop()
        if key not in result:
            result[key] = graph[key]
            remaining.extend(edge[3] for edge in graph[key]["edges"] if edge[3] is not None)
    return result
