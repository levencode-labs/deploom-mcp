"""Two exact local repair checks. These add no signed predicates or execution authority."""
from hashlib import sha256
from pathlib import PurePosixPath

from deploom_mcp.goal_contract import GoalContractError
from deploom_mcp.workspace_inventory import observe_npm_workspace

RENDER = ("react-dom", "18.3.1", "19.0.0")
BUFFER = ("typescript", "5.8.3", "5.9.2")


def current_inputs(project, targets, inventory_digest):
    """Match the original request snapshot again after scanning source files."""
    def bind(digest, declarations, packages, inputs):
        if digest != inventory_digest:
            return {}
        owners = {(row["owner"], row["section"], row["name"]) for row in declarations}
        matched = {}
        for target in targets:
            key = tuple(target["declaration"])
            lock = target["baselineLock"]
            if not lock or key not in owners:
                continue
            slot, before = lock
            pair = (key[2], before, target["selectedVersion"])
            if pair == BUFFER and (any("/node_modules/@typescript/lib-" in "/" + path for path in packages)
                                   or any(name.startswith("@typescript/lib-") for _, _, name in owners)):
                continue
            owner = PurePosixPath(key[0])
            nearest = next((path for parent in (owner, *owner.parents)
                            if (path := (parent / "node_modules" / key[2]).as_posix()) in packages), None)
            if slot != nearest:
                continue
            record = packages[slot]
            if (pair in (RENDER, BUFFER) and not record.get("link") and record.get("name", key[2]) == key[2]
                    and record.get("version") == before and not record.get("optional")):
                matched[pair, key[0]] = {"path": slot, "lockSha256": sha256(inputs["package-lock.json"]).hexdigest()}
        return matched

    try:
        return observe_npm_workspace(project, plan_snapshot=bind, allow_root_only=True)
    except (GoalContractError, OSError, ValueError):
        return {}


def repair_review(pair, owners, bindings, rows, coverage, omitted):
    render = pair == RENDER
    result = {
        "id": "react-dom-render" if render else "typescript-dom-buffer",
        "authority": "RECOMMENDATION_ONLY", "required": False, "status": "UNKNOWN",
        "source": ("https://react.dev/blog/2024/04/25/react-19-upgrade-guide#removed-reactdomrender" if render else
                   "https://www.typescriptlang.org/docs/handbook/release-notes/typescript-5-9.html"),
        "locations": [], "verification": "NOT_RUN",
    }
    if len(owners) != 1:
        return dict(result, reason="AMBIGUOUS_OWNER")
    owner, = owners
    lock = bindings.get((pair, owner))
    if not lock:
        return dict(result, reason="BASELINE_UNPROVEN")
    result.update(owner=owner, baseline=lock)
    if (omitted or coverage["status"] not in {"OBSERVED_SYNTAX_ONLY", "NOT_OBSERVED_SCOPED"}
            or not coverage.get("fileManifestDigest") or (coverage.get("localCoverage") or {}).get("unresolvedAliases")):
        return dict(result, reason="PARTIAL_SCAN_OR_ALIAS")
    if render:
        if any(row.get("localReexport") or (row["form"] == "MODULE_REEXPORT" and row.get("specifier") == "react-dom")
               for row in rows):
            return dict(result, reason="UNRESOLVED_REEXPORT")
        matches = [row for row in rows if row["form"] == "API_CALL" and row.get("directImport")
                   and row.get("specifier") == "react-dom" and row["knownImportedSymbols"] == ["render"]]
        # A binding in a different file can escape through a variable or a default export.
        # shortcut: only local calls, follow aliases across files before expanding this scope.
        direct_files = {row["path"] for row in matches}
        if any(row.get("specifier") == "react-dom" and "render" in row.get("knownImportedSymbols", ())
               and not row.get("typeOnly") and row["path"] not in direct_files for row in rows):
            return dict(result, reason="UNRESOLVED_RENDER_BINDING")
        result["basis"] = "LEXICAL_IMPORT_AND_CALL"
        repair = ("For a client mount, create one root per container with createRoot from react-dom/client "
                  "and reuse root.render. Review callbacks, return values and hydration separately.")
        check = "Run the owning UI test for initial mount, rerender and unmount. Confirm the DOM and callbacks."
    else:
        probe = coverage.get("bufferProbe") or {}
        if owner != "." or probe.get("reason") != "DOM_TYPES_CHECKED":
            return dict(result, reason=probe.get("reason") if owner == "." and probe else "DOM_PROFILE_UNAVAILABLE")
        matches = probe["locations"]
        result.update(basis="TS2345_UINT8ARRAY_ARRAYBUFFERLIKE_TO_DOM_BUFFERSOURCE",
                      configSha256=probe["configSha256"], declarations="5.9.2 ES2022 + DOM",
                      checker=coverage["parser"]["version"])
        repair = ("If a copy is appropriate, pass new Uint8Array(bytes) using the actual argument name. "
                  "Preserve the visible slice. Narrow to ArrayBuffer only if the caller guarantees that backing.")
        check = ("Rerun the same tsconfig with TypeScript 5.9.2. Check the bytes for a nonzero offset and "
                 "review whether copying changes shared-memory or mutation semantics.")
    if not matches:
        return dict(result, status="NOT_OBSERVED_IN_SCOPE", reason="NO_MATCHING_SITE")
    locations = [{key: row[key] for key in ("path", "line", "column", "endLine", "beforeSha256")} for row in matches]
    return dict(result, status="REVIEW_REQUIRED", reason="LOCAL_SITE_MATCH", locations=locations,
                suggestedAction=repair, suggestedCheck=check)
