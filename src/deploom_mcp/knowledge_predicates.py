"""Closed declarative applicability predicates over bounded host observations.

APPLICABLE describes a static condition, never a successful recipient migration.
No expression, source text, command, regular expression or URL is evaluated.
"""
from __future__ import annotations

import re

from semantic_version import NpmSpec, Version

FORMS = frozenset({"DEFAULT_IMPORT", "MODULE_IMPORT", "MODULE_REEXPORT", "REQUIRE_LITERAL",
                   "IMPORT_EQUALS_REQUIRE", "DYNAMIC_IMPORT_LITERAL", "IMPORTED_MEMBER_ACCESS",
                   "REQUIRED_MEMBER_ACCESS", "REQUIRED_DESTRUCTURE", "IMPORTED_DESTRUCTURE", "API_CALL"})
KINDS = {
    "IMPORT_EXPORT": ({"specifiers", "forms"}, {"symbols"}),
    "API_USAGE": ({"specifiers", "symbols"}, set()),
    "MODULE_LOADING": ({"forms"}, set()),
    "CONFIG_USAGE": ({"package", "key", "shape"}, {"value"}),
    "NODE_VERSION": ({"range"}, set()),
    "TOOLCHAIN_VERSION": ({"package", "range", "state"}, set()),
    "PEER_VERSION": ({"package", "range", "state"}, set()),
    "WORKSPACE": ({"mode"}, set()),
    "PACKAGE_MANAGER": ({"names"}, {"modes", "range"}),
    "PLATFORM": ({"os", "architectures"}, set()),
    "BROWSER": ({"engines"}, set()),
}
_PACKAGE = re.compile(r"(?:@[a-z0-9][a-z0-9._~-]{0,79}/)?[a-z0-9][a-z0-9._~-]{0,99}\Z")
_IDENTIFIER = re.compile(r"[a-z0-9][a-z0-9._-]{3,95}\Z")
_MODES = {"npm", "pnpm", "yarn-classic", "yarn-berry", "yarn-berry-node-modules", "yarn-berry-pnp"}


def _require(value, reason):
    if not value:
        raise ValueError("Invalid knowledge predicate: " + reason)


def _text(value, limit=240):
    _require(isinstance(value, str) and 0 < len(value) <= limit and value == value.strip()
             and all(32 <= ord(char) != 127 for char in value), "text")


def _strings(value, allowed=None):
    _require(isinstance(value, list) and 1 <= len(value) <= 16, "list cardinality")
    for item in value:
        _text(item)
    _require(len(set(value)) == len(value) and (allowed is None or set(value) <= allowed), "list values")


def validate(value, condition_count):
    _require(isinstance(value, dict) and set(value) == {"schema", "predicates"}
             and type(value["schema"]) is int and value["schema"] == 1, "schema")
    predicates = value["predicates"]
    _require(isinstance(predicates, list) and 1 <= len(predicates) <= 24, "predicate count")
    seen = set()
    for predicate in predicates:
        _require(isinstance(predicate, dict) and isinstance(predicate.get("kind"), str)
                 and predicate["kind"] in KINDS, "kind")
        required, optional = KINDS[predicate["kind"]]
        required = required | {"id", "kind", "conditionIndex"}
        _require(required <= predicate.keys() <= required | optional | {"coverage"}, "fields")
        if "coverage" in predicate:
            _require(predicate["coverage"] == "PARTIAL", "narrative coverage")
        identifier = predicate["id"]
        _require(isinstance(identifier, str) and _IDENTIFIER.fullmatch(identifier)
                 and identifier not in seen, "identity")
        seen.add(identifier)
        _require(type(predicate["conditionIndex"]) is int
                 and 0 <= predicate["conditionIndex"] < condition_count, "condition index")
        for field in ("specifiers", "symbols"):
            if field in predicate:
                _strings(predicate[field])
        for field, allowed in (("forms", FORMS), ("names", {"npm", "pnpm", "yarn"}), ("modes", _MODES),
                               ("os", {"linux", "win32", "darwin"}),
                               ("architectures", {"x64", "arm64", "ia32", "arm"}),
                               ("engines", {"chromium", "firefox", "webkit"})):
            if field in predicate:
                _strings(predicate[field], allowed)
        if "package" in predicate:
            _require(isinstance(predicate["package"], str) and _PACKAGE.fullmatch(predicate["package"]), "package")
        if "range" in predicate:
            _text(predicate["range"], 120)
            NpmSpec(predicate["range"])
        if "state" in predicate:
            _require(isinstance(predicate["state"], str) and predicate["state"] in {"ANY", "HELD", "SELECTED"}, "dependency state")
        if "mode" in predicate:
            _require(isinstance(predicate["mode"], str) and predicate["mode"] in {"WORKSPACE", "STANDALONE"}, "workspace mode")
        if "key" in predicate:
            _text(predicate["key"], 160)
            _require(bool(re.fullmatch(r"[A-Za-z_$][\w$-]*(?:\.[A-Za-z_$][\w$-]*)*", predicate["key"])), "config key")
            _require(isinstance(predicate["shape"], str) and predicate["shape"] in {"DIRECT_OBJECT", "CALL_ARGUMENT"}, "config shape")
        if "value" in predicate:
            _text(predicate["value"], 120)
    return value


def _version_matches(version, spec):
    try:
        return NpmSpec(spec).match(Version(version))
    except (ValueError, TypeError):
        return None


def evaluate(predicate, observation, package):
    """Use explicit provenance; incomplete absence and dynamic config stay UNKNOWN."""
    kind = predicate["kind"]
    result = {"predicateId": predicate["id"], "conditionIndex": predicate["conditionIndex"],
              "kind": kind, "status": "UNKNOWN", "reason": "PROJECT_OBSERVATION_UNAVAILABLE",
              "observations": [], "nextCheck": "Inspect the missing recipient input and rerun the project check."}
    if predicate.get("coverage") == "PARTIAL":
        result["coverage"] = "PARTIAL"

    def finish(state, reason, rows=(), check=None):
        result.update(status=state, reason=reason, observations=list(rows)[:4])
        if check:
            result["nextCheck"] = check
        return result

    def boolean(value, reason, rows=(), check=None):
        return finish("UNKNOWN" if value is None else "APPLICABLE" if value else "NOT_APPLICABLE",
                      reason, rows, check)

    if observation.get("status") != "OBSERVED":
        if kind == "PACKAGE_MANAGER":
            locks = {"npm": "package-lock.json or npm-shrinkwrap.json", "pnpm": "pnpm-lock.yaml", "yarn": "yarn.lock"}
            lock = " or ".join(locks[name] for name in predicate["names"])
            result["nextCheck"] = (
                "Retry with project_path set to the project root. Check packageManager in package.json "
                f"against the owning lockfile ({lock}).")
            if "yarn" in predicate["names"]:
                result["nextCheck"] += (
                    " Identify Yarn Classic or Berry. For Berry, check nodeLinker in .yarnrc.yml (node-modules or pnp).")
        return result
    if kind in {"IMPORT_EXPORT", "API_USAGE", "MODULE_LOADING", "CONFIG_USAGE"}:
        syntax = observation.get("syntax", {})
        if kind != "CONFIG_USAGE" and observation.get("unresolvedAliases"):
            return finish("UNKNOWN", "PROJECT_ALIAS_RESOLUTION_UNESTABLISHED", (),
                          "Resolve tsconfig paths/baseUrl/extends before attributing these lexical specifiers to a package.")
        relevant = [row for row in syntax.get("observations", []) if row.get("package") ==
                    predicate.get("package", package) and not row.get("typeOnly")]
        matches = []
        for row in relevant:
            if kind == "CONFIG_USAGE":
                matched = (row.get("form") == "CONFIG_KEY" and row.get("key") == predicate["key"]
                           and row.get("configShape") == predicate["shape"]
                           and ("value" not in predicate or row.get("value") == predicate["value"]))
            else:
                matched = (kind != "API_USAGE" or row.get("form") == "API_CALL")
                matched &= "forms" not in predicate or row.get("form") in predicate["forms"]
                matched &= "specifiers" not in predicate or row.get("specifier") in predicate["specifiers"]
                matched &= "symbols" not in predicate or bool(set(predicate["symbols"]) & set(row.get("knownImportedSymbols", ())))
            if matched:
                matches.append({key: row[key] for key in ("path", "line", "column", "workspace", "beforeSha256", "form", "key") if key in row})
        complete = (syntax.get("status") in {"OBSERVED_SYNTAX_ONLY", "NOT_OBSERVED_SCOPED"}
                    and not syntax.get("omittedPatterns"))
        inspected = (syntax.get("localCoverage") or {}).get("scanned", 0)
        coverage = [{"basis": "INSPECTED_SYNTAX_SCOPE", "scanned": inspected,
                     "inputDigest": observation.get("inputDigest")}]
        if kind == "CONFIG_USAGE" and not matches:
            scanned_keys = syntax.get("configSelectors", {}).get(predicate["package"], [])
            if predicate["key"] not in scanned_keys:
                return finish("UNKNOWN", "CONFIG_SELECTOR_NOT_INSPECTED", (),
                              "Repeat pinned knowledge inspection with this card's requested configuration selector.")
            files = [row for row in relevant if row.get("form") == "CONFIG_FILE"]
            if not files:
                return finish("UNKNOWN", "CONFIG_FILE_UNOBSERVED", coverage,
                              "Provide the owning configuration file and repeat bounded inspection of this key.")
            coverage.extend({key: row[key] for key in ("path", "workspace", "beforeSha256") if key in row}
                            for row in files[:3])
            if "value" in predicate and any(row.get("key") == predicate["key"]
                    and row.get("value") in (None, "UNCONFIRMED") for row in relevant):
                return finish("UNKNOWN", "CONFIG_LITERAL_VALUE_UNOBSERVED", (),
                              "Inspect the effective literal value of this configuration key.")
        if kind == "CONFIG_USAGE" and not complete:
            return finish("UNKNOWN", "DYNAMIC_OR_INCOMPLETE_CONFIG", matches,
                          "Resolve inherited, computed or dynamic configuration and run the owning configuration check.")
        if matches:
            return finish("APPLICABLE", "BOUNDED_SYNTAX_MATCH", matches,
                          "Review these exact source locations and run the recipe's recipient verification.")
        if not complete or not inspected:
            return finish("UNKNOWN", "SYNTAX_ABSENCE_NOT_ESTABLISHED", (),
                          "Provide the missing JS/TS/config files or resolve aliases and dynamic loads, then repeat inspection.")
        return finish("NOT_APPLICABLE", "ABSENT_IN_COMPLETE_INSPECTED_SCOPE", coverage,
                      "Keep this recipe inactive for the inspected files; inspect generated or external code separately if relevant.")
    if kind == "NODE_VERSION":
        version = observation.get("nodeVersion")
        return boolean(_version_matches(version, predicate["range"]), "OBSERVED_NODE_VERSION" if version else "NODE_VERSION_UNOBSERVED",
                       [{"version": version, "basis": "HOST_PARSER_RUNTIME"}] if version else (),
                       f"Check Node {predicate['range']} in the recipient build and deployment jobs.")
    if kind in {"TOOLCHAIN_VERSION", "PEER_VERSION"}:
        dependencies = observation.get("dependencies", {})
        versions = dependencies.get(predicate["package"], [])
        states = observation.get("selectedPackages")
        if predicate["state"] != "ANY" and states is None:
            return finish("UNKNOWN", "SELECTION_CONTEXT_UNAVAILABLE", (), "Inspect the bound plan to determine held and selected dependencies.")
        policy = observation.get("_resolutionPolicy", {}).get(predicate["package"])
        if policy:
            return finish("UNKNOWN", policy, (),
                          f"Verify the effective selector, protocol and owning version for {predicate['package']}.")
        if not versions:
            return finish("UNKNOWN", "LOCKED_DEPENDENCY_UNOBSERVED", (),
                          f"Check the owning lock entry for {predicate['package']} against {predicate['range']}.")
        if any(row.get("reason") == "LOCKED_DEPENDENCY_OWNER_AMBIGUOUS" for row in versions):
            return finish("UNKNOWN", "LOCKED_DEPENDENCY_OWNER_AMBIGUOUS", (),
                          "Identify the owning package and inspect its exact lock entry.")
        if (predicate["state"] != "ANY" and predicate["package"] in states
                and predicate["package"] in observation.get("_ambiguousDependencySelections", ())):
            return finish("UNKNOWN", "DEPENDENCY_SELECTION_OWNER_UNOBSERVED", (),
                          "Identify the owning package and its selected or held declaration in the plan.")
        matches = [_version_matches(row.get("version"), predicate["range"]) for row in versions]
        state_matches = (predicate["state"] == "ANY" or
                         (predicate["package"] in states) == (predicate["state"] == "SELECTED"))
        valid = False if not state_matches or False in matches else None if None in matches else True
        if valid and any(row.get("selectorMismatch") for row in versions):
            return finish("UNKNOWN", "DECLARATION_LOCK_MISMATCH", (),
                          f"Reconcile the {predicate['package']} declaration with the owning lock version.")
        return boolean(valid, "BOUND_LOCK_VERSION_AND_SELECTION", versions,
                       f"Check {predicate['package']} against {predicate['range']} in the owning lock and verify "
                       f"{predicate['state']} selection with the recipient resolver.")
    if kind == "WORKSPACE":
        observed = observation.get("workspaceMode")
        return boolean(observed == predicate["mode"] if observed else None,
                       "OBSERVED_WORKSPACE_CONTEXT" if observed else "WORKSPACE_CONTEXT_UNOBSERVED",
                       [{"mode": observed, "inputDigest": observation.get("inputDigest")} ] if observed else ())
    if kind == "PACKAGE_MANAGER":
        manager, mode = observation.get("manager"), observation.get("managerMode")
        if not isinstance(manager, str) or not manager.strip():
            return finish("UNKNOWN", "PROJECT_MANAGER_NOT_OBSERVED", (),
                          "Confirm the recipient's package manager from its canonical lockfile.")
        matches = manager in predicate["names"]
        if "modes" in predicate:
            unspecific = mode == "yarn-berry" and any(item.startswith("yarn-berry-") for item in predicate["modes"])
            family = mode in ("yarn-berry-node-modules", "yarn-berry-pnp") and "yarn-berry" in predicate["modes"]
            matches = None if matches and (not mode or unspecific) else matches and (mode in predicate["modes"] or family)
        if "range" in predicate and matches is not False:
            version = _version_matches(observation.get("managerVersion"), predicate["range"])
            matches = False if version is False else None if version is None else matches
        return boolean(matches, "OBSERVED_MANAGER_CONTEXT" if matches is not None else "MANAGER_VERSION_OR_MODE_UNOBSERVED",
                       [{"name": manager, "mode": mode, "version": observation.get("managerVersion"),
                         "versionBasis": "DECLARED_PACKAGE_MANAGER"}],
                       "Confirm the exact manager version and linker mode used by the recipient.")
    if kind == "PLATFORM":
        platform = observation.get("platform", {})
        os_name, arch = platform.get("os"), platform.get("arch")
        return boolean(None if not os_name or not arch else os_name in predicate["os"] and arch in predicate["architectures"],
                       "HOST_PLATFORM_SCOPE" if os_name and arch else "PLATFORM_UNOBSERVED", [platform] if platform else (),
                       "Run the recipient checks on every deployment platform required by this recipe.")
    if kind == "BROWSER":
        browser = observation.get("browser")
        return boolean(browser in predicate["engines"] if browser else None,
                       "OBSERVED_BROWSER_SCOPE" if browser else "BROWSER_UNOBSERVED", [{"engine": browser}] if browser else (),
                       "Run the recipient browser scenario with an explicitly selected Chromium, Firefox or WebKit engine.")
    return result
