"""Read-only, platform-specific evidence for a single npm OSV advisory."""
from __future__ import annotations

import json
from pathlib import Path
import re
import sqlite3
import sys

from deploom_mcp.distribution import resolve_core_dir
from deploom_mcp.goal_contract import GoalContractError, canonical_digest
from deploom_mcp.trial_paths import compare_paths
from deploom_mcp.workspace_campaign import _json, _require
from deploom_mcp.workspace_inventory import _read_bytes, _safe
from deploom_mcp.workspace_lock_drift import _LIMIT, _SLOT, _PACKAGE, _standalone_row, _registry_artifact


def selectors(parser):
    parser.add_argument("--advisory", required=True, help="exact OSV identifier in the selected npm edition")
    parser.add_argument("--package", required=True, help="actual package name, including for aliases")
    parser.add_argument("--osv-dir", required=True, type=Path, help="trusted local DepLoom OSV cache")


def _edition(directory, package, advisory, trees):
    from osv_offline import open_edition

    _require(re.fullmatch(_PACKAGE, package) and len(package) <= 214
             and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{1,127}", advisory), "ADVISORY_INVALID_SELECTOR")
    _require(directory.is_absolute() and not directory.drive.startswith("\\")
             and directory.resolve(strict=True) == directory, "ADVISORY_LOCAL_CACHE_REQUIRED")
    for tree in trees:
        _require(not (directory.is_relative_to(tree) or tree.is_relative_to(directory)),
                 "ADVISORY_SEPARATE_CACHE_REQUIRED")
    active = _json(_read_bytes(directory / "active.json", 65536))
    _require(re.fullmatch("[0-9a-f]{64}", active["sha256"]) is not None, "ADVISORY_INVALID_EDITION")
    _safe(directory / (active["sha256"] + ".sqlite"))
    with open_edition(directory) as edition:
        _require(not edition.error and edition.info()["status"] == "ready", "ADVISORY_FRESH_EDITION_REQUIRED")
        _require(edition.digest == active["sha256"] and edition.published == active["published"]
                 and _json(_read_bytes(directory / "active.json", 65536)) == active,
                 "ADVISORY_EDITION_CHANGED")
        rows = [r for r in edition._read_records(package) if r[0] == advisory]
        _require(rows, "ADVISORY_NOT_FOUND_FOR_PACKAGE")
        evidence = {"package": package, "advisory": advisory, "edition": edition.info(),
                    "databaseSha256": active.get("databaseSha256", edition.digest),
                    "recordDigest": canonical_digest(rows)}
        return evidence, rows


def _assessment(before, after, selection, rows, members=()):
    from osv_offline import matches, parse

    package = selection["package"]
    versions = {row["version"] for tree in (before, after) for slot, row in tree.items()
                if slot and not row.get("link") and row.get("name", slot.rsplit("node_modules/", 1)[-1]) == package}
    affected = {}
    for version in versions:
        try:
            affected[version] = any(matches(parse(version), exact, ranges, raw_version=version)
                                    for _, _, exact, ranges in rows)
        except (ValueError, KeyError, TypeError, AttributeError):
            affected[version] = None
    return {**selection, **compare_paths(before, after, package, affected, members=members)}


def review_target(project, options):
    try:
        return _edition(options.osv_dir.absolute(), options.package, options.advisory, [project])
    except GoalContractError:
        raise
    except (OSError, sqlite3.Error, TypeError, KeyError, ValueError, AttributeError, OverflowError) as exc:
        raise GoalContractError("ADVISORY_INVALID_EDITION") from exc


def review_result(root, original, proposed, review, result, rows):
    from deploom_mcp.trial_verification import _physical

    def checked(phase, lock):
        folder = root / phase
        receipt = _physical(folder, lock, review["changes"], review["bindings"], review["nodeHost"])
        _require(receipt == result[phase + "Tree"], "ADVISORY_TREE_CHANGED")
        return installed_rows(folder, lock, receipt)

    return _assessment(checked("baseline", original), checked("candidate", proposed),
                       review["advisory"], rows)


def check_root(manifest, lock):
    for section in ("dependencies", "devDependencies", "optionalDependencies", "peerDependencies",
                    "peerDependenciesMeta"):
        _require(canonical_digest(manifest.get(section, {})) == canonical_digest(lock["packages"][""].get(section, {})),
                 "ADVISORY_UNSYNCHRONIZED_ROOT")


def _members(project, manifest, packages, package):
    """Match npm workspaces to the physical member manifests, never to link-supplied paths."""
    from deploom_mcp.workspace_inventory import _discover, _patterns

    root = packages[""]
    _require(not root.get("link") and manifest.get("workspaces") == root.get("workspaces"),
             "ADVISORY_UNSYNCHRONIZED_ROOT")
    if "workspaces" not in manifest:
        return {}
    members = {}
    for path in _discover(project, _patterns(manifest), 2048, 256):
        if path == "package.json":
            continue
        slot = path.removesuffix("/package.json")
        _require(len(slot) <= 512 and all(re.fullmatch(r"[a-zA-Z0-9_@~-][a-zA-Z0-9_.@~-]*", part)
                                          for part in slot.split("/")), "ADVISORY_UNSUPPORTED_MEMBER")
        member = _json(_read_bytes(project / path, 2 * 1024 * 1024, root=project))
        row = packages[slot]
        name = member["name"]
        parent, _, leaf = slot.rpartition("/")
        scope = parent.rsplit("/", 1)[-1]
        inferred = scope + "/" + leaf if scope.startswith("@") else leaf
        _require(re.fullmatch(_PACKAGE, name) and name != package
                 and name == row.get("name", inferred)
                 and ("version" not in member or isinstance(member["version"], str))
                 and member.get("version") == row.get("version") and ("version" in row) == ("version" in member)
                 and "link" not in row
                 and "workspaces" not in member and "workspaces" not in row
                 and packages.get("node_modules/" + name) == {"link": True, "resolved": slot},
                 "ADVISORY_MEMBER_IDENTITY_UNPROVEN")
        check_root(member, {"packages": {"": row}})
        members[slot] = name
    _require(members, "ADVISORY_UNSUPPORTED_MEMBER")
    _require(not any(parent.as_posix() in members for slot in members for parent in Path(slot).parents),
             "ADVISORY_NESTED_WORKSPACES")
    return members


def _installed(project, host, package):
    """Match the visible directories and package manifests to both npm lockfiles."""
    from deploom_mcp.trial_verification import _physical

    _safe(project, directory=True)
    manifest = _json(_read_bytes(project / "package.json", 2 * 1024 * 1024))
    lock = _json(_read_bytes(project / "package-lock.json", _LIMIT))
    packages = lock["packages"]
    _require(isinstance(manifest, dict) and type(lock["lockfileVersion"]) is int
             and lock["lockfileVersion"] == 3 and isinstance(packages, dict) and "" in packages
             and len(packages) <= 20000, "ADVISORY_STANDALONE_NPM_V3_REQUIRED")
    members = _members(project, manifest, packages, package)
    for slot, row in packages.items():
        if members and (not slot or slot in members):
            continue
        if members and row.get("link"):
            target = row.get("resolved")
            _require(target in members and slot == "node_modules/" + members[target] and row["link"] is True,
                     "ADVISORY_UNSUPPORTED_LINK")
            continue
        owner, sep, suffix = slot.partition("/node_modules/")
        relative = "node_modules/" + suffix if sep and owner in members else slot
        _require((not slot or (len(slot) <= 1024 and _SLOT.fullmatch(relative)))
                 and _standalone_row(slot, row), "ADVISORY_UNSUPPORTED_SLOT")
        if "workspaces" in row:
            _registry_artifact(relative, row)
    check_root(manifest, lock)
    receipt = _physical(project, lock, [], [], host, members=members)
    installed = installed_rows(project, lock, receipt)
    identity = {"manifestDigest": canonical_digest(manifest), "lockDigest": canonical_digest(lock),
                "tree": receipt}
    if members:
        identity["workspaceMembers"] = members
    return manifest, installed, identity


def installed_rows(project, lock, receipt):
    _safe(project / "node_modules", directory=True)
    actual = _json(_read_bytes(project / "node_modules/.package-lock.json", _LIMIT, root=project))["packages"]
    _require(canonical_digest(actual) == receipt["installedLockDigest"], "ADVISORY_TREE_CHANGED")
    return {"": lock["packages"][""], **actual}


def _direct_delta(original, candidate):
    sections = {"dependencies", "devDependencies", "optionalDependencies"}
    if ({k: v for k, v in original.items() if k not in sections}
            != {k: v for k, v in candidate.items() if k not in sections}):
        return None
    result = []
    for section in sorted(sections):
        left, right = original.get(section, {}), candidate.get(section, {})
        if left.keys() != right.keys():
            return None
        for name in sorted(left):
            if left[name] != right[name]:
                result.append({"section": section, "name": name})
    return result


def compare_installed(project, candidates, directory, package, advisory):
    """Rank observed candidates only. No package commands, mutation or delivery authority."""
    core = str(resolve_core_dir())
    sys.path.insert(0, core)
    result = {"schemaVersion": 1, "authority": "INSTALLED_ADVISORY_ONLY", "fullAcceptance": False,
              "applyAuthorized": False, "status": "UNPROVEN", "comparisons": []}
    try:
        from npm_platform_obligations import observe_node_host
        from deploom_mcp.trial_verification import _external_tools

        _require(1 <= len(candidates) <= 4, "ADVISORY_CANDIDATE_LIMIT")
        trees = [project, *candidates]
        for i, tree in enumerate(trees):
            _require(tree.is_absolute() and not tree.drive.startswith("\\")
                     and tree.resolve(strict=True) == tree
                     and all(not tree.is_relative_to(p) and not p.is_relative_to(tree) for p in trees[:i]),
                     "ADVISORY_SEPARATE_INSTALLS_REQUIRED")
            _external_tools(tree)
        selection, rows = _edition(directory, package, advisory, trees)
        host = result["nodeHost"] = observe_node_host()
        original, before, result["baseline"] = _installed(project, host, package)
        checked = []
        receipts = []
        for index, tree in enumerate(candidates):
            manifest, after, receipt = _installed(tree, host, package)
            _require(receipt.get("workspaceMembers") == result["baseline"].get("workspaceMembers"),
                     "ADVISORY_WORKSPACE_SET_CHANGED")
            # A root-only delta would undercount changes to member manifests and overrides.
            delta = None if "workspaceMembers" in receipt else _direct_delta(original, manifest)
            assessment = _assessment(before, after, selection, rows, receipt.get("workspaceMembers", ()))
            result["comparisons"].append({"index": index, "candidate": receipt,
                                          "directChanges": delta, "assessment": assessment})
            receipts.append(receipt)
            if assessment["status"] == "REMOVED" and delta is not None:
                owners = {(edge["section"], edge["dependency"])
                          for item in assessment["before"]["instances"] if item["affected"]
                          for edge in item["rootOwners"]}
                if all((r["section"], r["name"]) in owners for r in delta):
                    checked.append((len({r["name"] for r in delta}), index))
        for tree, expected in zip(trees, [result["baseline"], *receipts], strict=True):
            _require(_installed(tree, host, package)[2] == expected, "ADVISORY_TREE_CHANGED")
        _require(_edition(directory, package, advisory, trees)[0] == selection, "ADVISORY_EDITION_CHANGED")
        if checked:
            result["fewestDirectChangesAmongVerifiedCandidates"] = min(checked)[1]
        result["status"] = ("UNPROVEN" if any(r["assessment"]["status"] == "UNPROVEN"
                                               for r in result["comparisons"]) else "COMPARED")
    except GoalContractError as exc:
        result.update(reason=exc.code, comparisons=[])
    except (OSError, RuntimeError, TypeError, ValueError, KeyError, AttributeError, OverflowError, sqlite3.Error):
        result.update(reason="ADVISORY_UNPROVEN", comparisons=[])
    finally:
        sys.path.remove(core)
    return result


def command(args):
    result = compare_installed(args.project.absolute(), [p.absolute() for p in args.candidate],
                               args.osv_dir.absolute(), args.package, args.advisory)
    print(json.dumps(result, ensure_ascii=True, separators=(",", ":")))
    return 0 if result["status"] == "COMPARED" and all(
        r["assessment"]["status"] == "REMOVED" for r in result["comparisons"]) else 1
