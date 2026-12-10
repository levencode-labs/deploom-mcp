"""Exact donor recipes. Local matches and patch previews grant no write authority."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
import hashlib
from pathlib import PurePosixPath
import re
import time
from typing import Literal

from deploom_mcp.goal_contract import GoalContractError
from deploom_mcp.workspace_inventory import _read_bytes

_DONOR = "https://github.com/levencode-labs/deploom-npm/tree/f347055ce49c8a1adf591880655f3e7aba3a37f2/fixtures/"
_DONOR_RUN = "https://github.com/levencode-labs/deploom-npm/actions/runs/46244454745"
_LOAD = {"DEFAULT_IMPORT", "MODULE_IMPORT", "MODULE_REEXPORT", "REQUIRE_LITERAL",
         "IMPORT_EQUALS_REQUIRE", "DYNAMIC_IMPORT_LITERAL"}
_COMMONJS = {"REQUIRE_LITERAL", "IMPORT_EQUALS_REQUIRE"}
_DATE_IMPORTS = ("date-fns/differenceInMinutes", "date-fns/format", "date-fns/formatDistanceStrict")
_JEST_DOM_LEGACY = "@testing-library/jest-dom/extend-expect"
_SSR_PACKAGE = "vue-server-renderer"
_SOURCE = re.compile(r"\.(?:[cm]?[jt]s|[jt]sx)$", re.I)
_IDENTIFIER = re.compile(rb"[A-Za-z_$][A-Za-z0-9_$]*")


@dataclass(frozen=True)
class Recipe:
    id: str
    transition: tuple[str, str, str]
    kind: Literal["IMPORT", "SYMBOL", "CONFIG", "MODULE", "PEER", "SSR"]
    selectors: tuple[str, ...]
    symptom: str
    action: str
    check: str


_RECIPES = (
    Recipe("jest-dom6-entrypoint", ("@testing-library/jest-dom", "5.17.0", "6.1.5"),
           "IMPORT", (_JEST_DOM_LEGACY,),
           "The legacy subpath can fail with ERR_PACKAGE_PATH_NOT_EXPORTED.",
           "Use the root registration entry when the test runner provides global expect.extend.",
           "Run the existing test setup and a DOM matcher under the configured runner."),
    Recipe("date-fns3-named-imports", ("date-fns", "2.30.0", "3.6.0"),
           "IMPORT", _DATE_IMPORTS,
           "The declarations for these subpaths can fail type checking for a default import.",
           "Use named root imports and preserve local names.",
           "Run the owning typecheck and build and compare generated date labels."),
    Recipe("msw2-http-response", ("msw", "1.3.0", "2.13.4"), "SYMBOL", ("rest",),
           "Legacy rest handlers can fail while registering mocks.",
           "Move handlers to http and preserve status, headers, body and request parameters.",
           "Run handler tests for successful, rejected and unhandled requests."),
    Recipe("prettier3-await-format", ("prettier", "2.8.8", "3.0.0"), "SYMBOL", ("format",),
           "format returns a Promise that a synchronous consumer cannot treat as text.",
           "Inspect whether callers already await format before changing the call site.",
           "Verify formatting of valid JS and the rejected parse path under the existing integration."),
    Recipe("typescript6-baseurl-alias", ("typescript", "5.9.2", "6.0.3"),
           "CONFIG", ("compilerOptions.baseUrl",),
           "The configured baseUrl can produce TS5101. Removing it can expose unresolved imports.",
           "Inspect inherited configuration and preserve both explicit aliases and bare local lookups.",
           "Run the existing typecheck and build and verify runtime alias resolution."),
    Recipe("chalk5-commonjs-loader", ("chalk", "4.1.2", "5.6.2"), "MODULE", ("chalk",),
           "A require site can receive ERR_REQUIRE_ESM or a namespace instead of the default color helper.",
           "Check the CommonJS call sites and emitted interop before using native dynamic import and its default export.",
           "Check plain and colored CLI output under the supported Node profiles."),
    Recipe("jest28-explicit-jsdom", ("jest", "27.5.1", "28.1.3"),
           "CONFIG", ("testEnvironment", "jsdom"),
           "Jest can fail configuration validation when it cannot resolve jest-environment-jsdom.",
           "Check the effective environment and include a compatible direct jsdom environment if needed.",
           "Run the configured suite and a representative DOM event test."),
    Recipe("vue-router4-ssr-ready", ("vue-router", "3.6.5", "4.5.1"),
           "SSR", ("vue-router", _SSR_PACKAGE),
           "The server can render an unmatched route or fail at router.onReady.",
           "Follow the server navigation and readiness gate and inspect direct currentRoute reads.",
           "Verify deep-link SSR HTML, navigation failures and client hydration in the owning project."),
    Recipe("vite8-vue-peer", ("vite", "5.0.10", "8.3.8"),
           "PEER", ("@vitejs/plugin-vue", "4.5.0", "6.0.7"),
           "Holding Vue plugin 4.5.0 can produce ERESOLVE on its Vite peer.",
           "Review the affected owner's compatible Vue plugin and the selected Vite engine together.",
           "Run strict resolution and the existing build of a representative Vue component."),
    Recipe("apollo4-react-entrypoints", ("@apollo/client", "3.9.5", "4.2.10"),
           "SYMBOL", ("ApolloProvider", "useQuery"),
           "React can report an invalid element type when importing the v4 React provider from the root entry.",
           "Use the React entry for the observed providers and hooks. Retain the core imports and check the RxJS peer.",
           "Run the project's existing query tests and verify representative cached SSR markup."),
)


def related_recipe_packages(transitions):
    return {_SSR_PACKAGE for package, before, after in transitions
            if (package, str(before), str(after)) == ("vue-router", "3.6.5", "4.5.1")}


def snapshot_recipe_peer(package, before, after, owner, packages, slots, lock_sha):
    """Only these recipe pairs inspect an already bound npm lock record."""
    for recipe in _RECIPES:
        if recipe.kind == "PEER" and recipe.transition == (package, before, after):
            peer = recipe.selectors[0]
            slot = next((key for key in slots(peer, "" if owner == "." else owner) if key in packages), None)
            record = packages.get(slot)
            if (isinstance(record, dict) and not record.get("link") and record.get("name", peer) == peer
                    and isinstance(record.get("version"), str)):
                return {"recipePeer": {"package": peer, "version": record["version"], "lockEntry": slot,
                                       "beforeSha256": lock_sha}}
            break
    return {}


def _syntax_predicate(recipe):
    kind, selectors = recipe.kind, recipe.selectors
    if kind == "SYMBOL":
        return {"specifiers": [recipe.transition[0]], "symbols": list(selectors)}
    if kind == "CONFIG":
        return {"forms": ["CONFIG_KEY"], "key": selectors[0], "configShape": "DIRECT_OBJECT",
                **({"value": selectors[1]} if len(selectors) == 2 else {})}
    if kind == "SSR":
        return {"forms": sorted(_LOAD), "specifiers": [selectors[0]], "sameFileSpecifier": selectors[1]}
    forms = _COMMONJS if kind == "MODULE" else {"DEFAULT_IMPORT"} if selectors == _DATE_IMPORTS else _LOAD
    return {"forms": sorted(forms), "specifiers": list(selectors)}


def _matches(predicate, finding, ssr_paths):
    if finding.get("typeOnly"):
        return False
    if "forms" in predicate and finding["form"] not in predicate["forms"]:
        return False
    if "specifiers" in predicate and finding.get("specifier") not in predicate["specifiers"]:
        return False
    if "symbols" in predicate:
        return any(symbol in predicate["symbols"] for symbol in finding.get("knownImportedSymbols", ()))
    if "key" in predicate:
        return all(finding.get(key) == predicate[key] for key in ("key", "configShape", "value")
                   if key in predicate)
    return "sameFileSpecifier" not in predicate or finding["path"] in ssr_paths


@dataclass(frozen=True)
class Edit:
    start: int
    end: int
    before: str
    after: str


def _sha(raw):
    return hashlib.sha256(raw).hexdigest()


def patch_preview(raw, before_sha, edits, after_sha=None):
    """Validate exact byte edits in memory. A different preimage never falls back to fuzzy matching."""
    current = _sha(raw)
    if after_sha is not None and current == after_sha:
        return {"status": "ALREADY_APPLIED", "afterSha256": current}
    if current != before_sha:
        return {"status": "STALE"}
    previous, parts = 0, []
    for edit in sorted(edits, key=lambda row: (row.start, row.end)):
        if not previous <= edit.start < edit.end <= len(raw):
            return {"status": "CONFLICT"}
        if raw[edit.start:edit.end] != edit.before.encode("utf-8"):
            return {"status": "CONFLICT"}
        parts.extend((raw[previous:edit.start], edit.after.encode("utf-8")))
        previous = edit.end
    final = _sha(b"".join((*parts, raw[previous:])))
    if after_sha is not None and final != after_sha:
        return {"status": "CONFLICT"}
    if current == final:
        return {"status": "NO_CHANGE"}
    return {"status": "PREVIEW_ONLY", "afterSha256": final}


def _edits(raw, finding):
    editable = finding["editable"]
    offset = 3 if raw.startswith(b"\xef\xbb\xbf") else 0
    start, end = (offset + value for value in editable["specifierSpan"])
    specifier = finding["specifier"]
    token = raw[start:end]
    if not token or token[:1] not in {b"'", b'"', b"\x60"} or token[-1:] != token[:1] or token[1:-1] != specifier.encode():
        return []
    quote = chr(token[0])
    if "defaultSpan" not in editable:
        return [Edit(start, end, quote + specifier + quote, quote + "@testing-library/jest-dom" + quote)]
    first, last = (offset + value for value in editable["defaultSpan"])
    name = raw[first:last]
    if not _IDENTIFIER.fullmatch(name):
        return []
    exported = specifier.rsplit("/", 1)[1]
    alias = name.decode()
    binding = exported if alias == exported else f"{exported} as {alias}"
    return [Edit(first, last, alias, f"{{ {binding} }}"),
            Edit(start, end, quote + specifier + quote, quote + "date-fns" + quote)]


def localize_recipes(transition, rows, omitted, coverage, related, peers, patch_inputs, *, aliases_unresolved=False):
    cards = []
    for recipe in _RECIPES:
        if recipe.transition != transition:
            continue
        if recipe.kind == "PEER":
            package, version, donor_after = recipe.selectors
            observed = [{**record, "workspace": owner, "path": "package-lock.json"}
                        for owner, record in sorted(peers.items()) if record and record["package"] == package]
            locations = [row for row in observed if row["version"] == version]
            status = ("APPLICABLE" if locations else "NOT_APPLICABLE"
                      if len(observed) == len(peers) and peers else "UNKNOWN")
            condition = {"package": package, "baselineVersion": version, "donorCompanionVersion": donor_after,
                         "observed": observed, "basis": "BOUND_BASELINE_NPM_LOCK"}
            reason = "EXACT_DONOR_BASELINE_PEER" if locations else (
                "BASELINE_PEER_VERSION_DIFFERS" if status == "NOT_APPLICABLE" else "BASELINE_PEER_UNOBSERVED")
        else:
            condition = {"basis": "BOUNDED_LOCAL_SYNTAX", **_syntax_predicate(recipe)}
            marker = {row["path"] for row in related if not row.get("typeOnly")
                      and row.get("specifier") == condition.get("sameFileSpecifier") and row["form"] in _LOAD}
            matched = [row for row in rows if _matches(condition, row, marker)]
            locations = [{key: row[key] for key in ("path", "workspace", "line", "column", "beforeSha256")
                          if key in row} for row in matched]
            # A config spread, factory, or missing scan cannot prove an effective config.
            complete = not omitted and coverage in {"OBSERVED_SYNTAX_ONLY", "NOT_OBSERVED_SCOPED"}
            if aliases_unresolved and recipe.kind != "CONFIG":
                complete = False
                locations = []
            if recipe.kind == "CONFIG" and not complete:
                locations = []
            status = "APPLICABLE" if locations else "NOT_APPLICABLE" if complete else "UNKNOWN"
            reason = ("LOCAL_SELECTOR_MATCH" if locations else
                      "SELECTOR_ABSENT_IN_SCANNED_SCOPE" if complete else "LOCAL_OBSERVATION_INCOMPLETE")
            if locations:
                for row in matched:
                    if "editable" in row and "beforeSha256" in row and (
                            row["specifier"] in _DATE_IMPORTS or row["specifier"] == _JEST_DOM_LEGACY):
                        patch_inputs[row["path"]].append((recipe.id, row))
        cards.append({"id": recipe.id, "status": status, "reason": reason,
                      "predicate": {"kind": recipe.kind, **condition},
                      "failureLocalization": {"locations": locations, "symptomToCheck": recipe.symptom},
                      "donorFixture": _DONOR + recipe.id, "donorWorkflow": _DONOR_RUN,
                      "verificationScope": "DONOR_ONLY",
                      "recipientVerification": "RECIPIENT_PROBE_REQUIRED", "authority": "RECOMMENDATION_ONLY",
                      "suggestedAction": recipe.action, "checks": [{"status": "NOT_RUN", "instruction": recipe.check}]})
    return cards


def preview_recipe_patches(project, patch_inputs, deadline):
    previews = []
    for path, candidates in sorted(patch_inputs.items())[:8]:
        if time.monotonic() >= deadline:
            break
        ids = sorted({recipe for recipe, _ in candidates})
        result = {"path": path, "recipeIds": ids, "authority": "PREVIEW_ONLY"}
        expected = {row["beforeSha256"] for _, row in candidates}
        relative = PurePosixPath(path)
        if (len(expected) != 1 or relative.is_absolute() or ".." in relative.parts
                or any(char in path for char in "\\:") or not _SOURCE.search(relative.name)):
            previews.append({**result, "status": "CONFLICT"})
            continue
        before = next(iter(expected))
        try:
            raw = _read_bytes(project / path, 131072, root=project)
        except (OSError, ValueError, GoalContractError):
            previews.append({**result, "status": "UNAVAILABLE"})
            continue
        if _sha(raw) != before:
            previews.append({**result, "status": "STALE"})
            continue
        per_match = [_edits(raw, row) for _, row in candidates]
        if not all(per_match):
            previews.append({**result, "status": "UNSUPPORTED_SYNTAX"})
            continue
        edits = [edit for match in per_match for edit in match]
        checked = patch_preview(raw, before, edits)
        if checked["status"] == "PREVIEW_ONLY":
            checked.update(beforeSha256=before, edits=[
                {"startByte": edit.start, "endByte": edit.end, "before": edit.before, "after": edit.after}
                for edit in sorted(edits, key=lambda row: row.start)])
        previews.append({**result, **checked})
    return previews
