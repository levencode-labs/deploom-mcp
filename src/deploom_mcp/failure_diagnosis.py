"""Local upgrade-failure triage. The symptom is transient and never returned."""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from semantic_version import Version

from . import shared_knowledge_batch as batch
from .goal_contract import GoalContractError
from .goal_report import _plain_under
from .migration_profiles import profile_for, requested_transitions
from .workspace_input_io import selected_root
from .workspace_inventory import _read_bytes, _relative, _safe

MAX_SYMPTOM_CHARS = 240
MAX_TRANSITIONS = 8
PHASES = frozenset({"install", "build", "test", "lint", "typecheck"})
INPUT_NOTICE = "Send only a diagnostic code or one short sanitized line. Do not send logs, paths or credentials."

_CODE = re.compile(
    r"(?:(?:npm (?:err!|error)(?: code)?|error:?|typeerror:?|syntaxerror:?) +)?"
    r"\[?(error:0308010c|[a-z][a-z0-9_]+)(?=$|[\s:\]])",
    re.IGNORECASE,
)
_STYLELINT = re.compile(r"stylelint: +unknown rule +\S", re.IGNORECASE)
_WEBPACK = re.compile(
    r"(?:webpack: +invalid configuration object\b|invalid configuration object\. +webpack\b)",
    re.IGNORECASE,
)
_ALIASES = {
    "ERR_PNPM_PEER_DEP_ISSUES": "ERESOLVE",
    "ERR_PNPM_UNSUPPORTED_ENGINE": "EBADENGINE",
    "ERROR:0308010C": "ERR_OSSL_EVP_UNSUPPORTED",
    "TS2724": "TS2305",
}
_COMPILER_PHASES = frozenset({"build", "test", "typecheck"})
_TS_LOCATION = re.compile(r"^.+(?:\(\d+,\s*\d+\):\s*|:\d+:\d+\s+-\s+)(?=error TS\d{4}\b)", re.IGNORECASE)
_COLOR = re.compile(r"\x1b\[[0-9;]*m")
_VITE_NODE = re.compile(r"\bVite requires Node\.js version 20\.19\+ or 22\.12\+", re.IGNORECASE)
_VITE_EXPORT = re.compile(r'\bis not exported by ["\x27][^"\x27]*node_modules[\\/]vite[\\/]', re.IGNORECASE)
_MAX_DIAGNOSTIC_BYTES = 512 * 1024
_MAX_DIAGNOSTICS = 12


@dataclass(frozen=True)
class Guidance:
    phases: frozenset[str]
    possible_cause: str
    next_check: str
    plan_adjustment: str
    condition: str


_GUIDANCE = {
    "ERESOLVE": Guidance(
        frozenset({"install"}),
        "The package manager could not resolve the dependency tree. An incompatible peer range is a common cause.",
        "Read the first conflict locally, identify the owning package and compare the selected versions with its peer ranges.",
        "Consider an authorized compatible peer set or defer the conflicting upgrade. Retry with strict peer checks intact.",
        "Check the actual conflicting edges and held versions before changing the candidate set.",
    ),
    "EBADENGINE": Guidance(
        frozenset({"install"}),
        "An engine constraint may exclude the Node.js or package-manager version used by the failing install.",
        "Compare the runtime and package-manager versions in the failing environment with the cited package's engine constraints.",
        "Consider a supported toolchain if authorized, or choose a candidate that supports the pinned toolchain.",
        "Local toolchain versions may differ from CI. Verify the failing job's pins and engine policy.",
    ),
    "ERR_REQUIRE_ESM": Guidance(
        PHASES,
        "An active CommonJS loader rejected an ES module.",
        "Find the first require site and the exact installed entry it resolves. Check the Node.js version and whether transforms emit require.",
        "Consider a supported import in the owning loader if its entry point permits it, or defer the ESM-only candidate.",
        "Dynamic import is asynchronous. Verify the actual runtime, config or test loader before changing the module boundary.",
    ),
    "ERR_PACKAGE_PATH_NOT_EXPORTED": Guidance(
        PHASES,
        "The importing code asked for a package subpath that is unavailable under the active export conditions.",
        "Compare the requested subpath and active import or require conditions with the target package's exports.",
        "Consider a documented public entry point and verify its behavior, or defer the candidate if no equivalent entry exists.",
        "A file's presence on disk does not establish that it is exported under the active loader conditions.",
    ),
    "ERR_OSSL_EVP_UNSUPPORTED": Guidance(
        frozenset({"build", "test"}),
        "A build dependency may request a cryptographic operation unavailable under the active Node.js and OpenSSL configuration.",
        "Locate the failing hash call and identify the active Webpack, plugin or loader version and the failing runtime.",
        "Consider a compatible build-tool or loader release and rerun with the normal runtime configuration.",
        "Webpack's default hashing is one possible source. Check explicit hash settings and loader calls separately.",
    ),
    "STYLELINT_UNKNOWN_RULE": Guidance(
        frozenset({"lint", "build"}),
        "The active Stylelint configuration references a rule that was not registered.",
        "Trace the effective rule through presets and plugins. Compare its name and plugin peers against the actual Stylelint version.",
        "Consider a compatible preset, plugin or rule replacement that preserves the policy. Verify passing and failing style examples.",
        "The rule may be renamed, removed or unregistered because a plugin failed to load.",
    ),
    "WEBPACK_INVALID_CONFIGURATION": Guidance(
        frozenset({"build", "test"}),
        "The configuration passed to Webpack may contain an option that the active version's schema rejects.",
        "Compare the first rejected option with the active Webpack version and check which preset or config merge supplies it.",
        "Consider updating the owning option or compatible preset and rerun the build under the same runtime.",
        "Check the effective configuration and preserve the behavior the rejected option was intended to provide.",
    ),
    "VITE_NODE_VERSION": Guidance(
        frozenset({"build", "test"}),
        "The active Node.js version may be below the Vite 7 engine floor.",
        "Compare the runtime used by the failing command with the selected Vite package's engine range.",
        "Stage an authorized compatible Node version, or keep the current Vite version for this environment.",
        "Check the Node version from the failing job, including local and CI version pins.",
    ),
    "VITE_BUILD_MISSING_EXPORT": Guidance(
        frozenset({"build", "test"}),
        "A build import expects an export unavailable from the active Vite entry point.",
        "Find the importer in the first missing-export diagnostic and compare the baseline and target Vite exports.",
        "Update the owning import or its plugin version, or hold the current Vite version if no replacement fits.",
        "Distinguish a project import from one in a build plugin before updating the dependency plan.",
    ),
    "TS2305": Guidance(
        _COMPILER_PHASES,
        "An imported symbol is missing from the module declarations selected by TypeScript.",
        "Compare the named import with the target declaration and runtime exports, then check its callers.",
        "Use the documented replacement if present or hold the transition until the owning import is updated.",
        "Inspect the resolved declaration before attributing the error to the proposed version.",
    ),
    "TS2339": Guidance(
        _COMPILER_PHASES,
        "The property is absent from the inferred or declared type.",
        "Compare the receiver type at the first access under the baseline and target declarations.",
        "Use the target API if the property was removed, or correct the receiver type if the API is still present.",
        "Project inference changes can produce this diagnostic even without a dependency API removal.",
    ),
    "TS2345": Guidance(
        _COMPILER_PHASES,
        "An argument is incompatible with the selected call signature.",
        "Compare the failing call and argument type with the baseline and target signatures.",
        "Adjust the call to satisfy the target contract or defer the change if the caller cannot supply it.",
        "Check overload selection and parameter semantics before changing the call.",
    ),
    "TS2554": Guidance(
        _COMPILER_PHASES,
        "The number of arguments differs from the selected TypeScript signature.",
        "Find the failing call and compare its required arguments under the baseline and target declarations.",
        "Supply the documented initial value or other missing argument if the target signature requires it.",
        "Check the resolved declaration and the intended initialization behavior before editing.",
    ),
    "TS2307": Guidance(
        _COMPILER_PHASES,
        "TypeScript could not resolve an imported module or its type declarations.",
        "Check the actual compiler config, module resolution and package exports. Compare resolution for the first import with the baseline.",
        "Consider a supported import or compatible declaration package if the failing resolution identifies one.",
        "Runtime resolution and TypeScript resolution can differ. Check the same project and workspace owner used by the failing check.",
    ),
    "TS2322": Guidance(
        _COMPILER_PHASES,
        "A value is not assignable to the expected TypeScript type.",
        "Compare the source and expected types at the first failing assignment with the unchanged baseline and target declarations.",
        "Consider updating the call site for the target contract or deferring the candidate if the type change cannot be accommodated.",
        "This code alone neither identifies the changed dependency nor establishes that its declarations are incorrect.",
    ),
    "TS7016": Guidance(
        _COMPILER_PHASES,
        "TypeScript resolved a module without usable declarations.",
        "Check whether the resolved entry includes declarations under the active resolution and whether a compatible types package exists.",
        "Consider restoring compatible declarations or using a typed public entry point, then rerun the owning typecheck.",
        "Verify that declarations describe the target runtime API and come from the same package version and entry tested by the project.",
    ),
}


def _signature(phase, line):
    match = _CODE.match(line)
    signature = match[1].upper() if match else None
    if phase in _GUIDANCE["STYLELINT_UNKNOWN_RULE"].phases and _STYLELINT.match(line):
        signature = "STYLELINT_UNKNOWN_RULE"
    if _WEBPACK.match(line):
        signature = "WEBPACK_INVALID_CONFIGURATION"
    if _VITE_NODE.search(line):
        signature = "VITE_NODE_VERSION"
    if _VITE_EXPORT.search(line):
        signature = "VITE_BUILD_MISSING_EXPORT"
    guidance = _GUIDANCE.get(_ALIASES.get(signature, signature))
    return (signature, guidance) if guidance and phase in guidance.phases else (None, None)


def _signed_knowledge(root, transitions, signature):
    if not transitions:
        return {"status": "not-requested", "results": []}
    response = batch.lookup_batch(root, transitions)
    if not response["ok"]:
        return {"status": response["status"], "results": []}
    canonical = _ALIASES.get(signature, signature)
    markers = {code for code, target in _ALIASES.items() if target == canonical}
    if canonical:
        markers.add(canonical)
    marker = re.compile(r"\b(?:" + "|".join(re.escape(code) for code in sorted(markers)) + r")\b",
                        re.IGNORECASE) if markers else None
    results = []
    for row in response["results"]:
        result = {"transitionIndex": row["index"], "status": row["status"]}
        if "duplicateOf" in row:
            result["duplicateOf"] = row["duplicateOf"]
        if row["knowledge"]:
            pin = row.get("evidenceRequest")
            if pin is None:
                pin = response["evidencePins"][row["evidencePin"]]
            result["snapshotPin"] = {key: pin[key] for key in ("snapshot_schema", "snapshot_revision", "snapshot_sha256")}
            references = []
            for card in row["knowledge"]:
                relationship = "TRANSITION_ONLY"
                if marker is not None:
                    if marker.search(card["title"]) or marker.search(card.get("summary", "")):
                        relationship = "DIAGNOSTIC_MARKER"
                    elif any(marker.search(part) for part in card.get("conditions", [])):
                        relationship = "CONDITION_MARKER"
                    elif any(marker.search(c["fixtureAssertion"]) for c in card.get("negativeControls", [])):
                        relationship = "CONTROL_MARKER"
                references.append({
                    "recordId": card["recordId"],
                    "matchStrength": card["matchStrength"],
                    "recipientApplicability": card["applicability"]["status"],
                    "relationship": relationship,
                })
            order = ("DIAGNOSTIC_MARKER", "CONDITION_MARKER", "CONTROL_MARKER", "TRANSITION_ONLY")
            references.sort(key=lambda card: order.index(card["relationship"]))
            result["records"] = references[:2]
            result["omittedCount"] = row["matchingCount"] - len(result["records"])
        results.append(result)
    return {"status": response["status"], "results": results}


def _profile_hints(transitions, signature, line):
    """Match only known public marker pairs from a diagnostic; preserve caller indices."""
    hints = []
    for index, row in enumerate(transitions):
        profile = profile_for(row["package"], Version(row["from_version"]), Version(row["to_version"]))
        if profile is None:
            continue
        if signature == "VITE_NODE_VERSION" and profile.id == "vite-6-to-7":
            hints.append({"transitionIndex": index, "profile": profile.id, "status": "CHECK_PREREQUISITE",
                          "source": profile.source + "#nodejs-support", "planAdjustment": profile.replan})
        if signature not in {"TS2305", "TS2724", "TS2339", "TS2307", "VITE_BUILD_MISSING_EXPORT"}:
            continue
        for change in profile.changes:
            if not change.specifier:
                continue
            specifier = re.escape(change.specifier)
            module = (r"(?<![\w@./-])" + specifier + r"(?![\w./-])|"
                      r"(?:node_modules|@types)[\\/](?:@types[\\/])?" + specifier + r"(?=[\\/])")
            if not re.search(module, line):
                continue
            if change.symbols and not any(re.search(rf"(?<![\w.-]){re.escape(symbol)}(?![\w.-])", line)
                                          for symbol in change.symbols):
                continue
            hints.append({
                "transitionIndex": index, "profile": profile.id, "repairId": change.id,
                "status": "REVIEW_DIAGNOSTIC_MATCH", "source": change.source,
                "planAdjustment": change.action,
                "check": {"status": "NOT_RUN", "instruction": change.check},
            })
    return hints


def diagnose_local_upgrade_failures(project: Path, phase: str, diagnostic_path: str, *, transitions=None):
    """Read a project-relative UTF-8 diagnostic file locally and return only known codes and advice."""
    response = {"authority": "ADVISORY_ONLY", "requiresProjectVerification": True}
    try:
        queries = [] if transitions is None else requested_transitions(transitions)
        if not isinstance(phase, str) or phase not in PHASES:
            raise GoalContractError("INVALID_PHASE")
        if (not isinstance(diagnostic_path, str) or len(diagnostic_path) > 512
                or not diagnostic_path.isprintable() or not _relative(diagnostic_path)):
            raise GoalContractError("INVALID_DIAGNOSTIC_PATH")
        project = Path(project).absolute()
        _plain_under(project, project)
        with selected_root(project, _safe(project, directory=True)) as handle:
            raw = _read_bytes(project / diagnostic_path, _MAX_DIAGNOSTIC_BYTES, root=project, root_handle=handle)
        log = raw.decode("utf-8-sig")
    except GoalContractError as error:
        return {**response, "ok": False, "error": {"code": error.code}}
    except (OSError, ValueError, RuntimeError):
        return {**response, "ok": False, "error": {"code": "LOCAL_DIAGNOSTIC_UNAVAILABLE"}}

    diagnostics = []
    matched_count = 0
    for index, line in enumerate(log.splitlines(), start=1):
        if len(line) > 2048:
            continue
        normalized = _TS_LOCATION.sub("", _COLOR.sub("", line.strip()))
        signature, guidance = _signature(phase, normalized)
        if not guidance:
            continue
        matched_count += 1
        if len(diagnostics) == _MAX_DIAGNOSTICS:
            continue
        diagnostics.append({
            "logLine": index, "signature": signature, "evidenceBasis": "HEURISTIC_SIGNATURE",
            "possibleCause": guidance.possible_cause, "nextCheck": guidance.next_check,
            "planAdjustment": guidance.plan_adjustment, "condition": guidance.condition,
            "transitionHints": _profile_hints(queries, signature, normalized),
        })
    return {
        **response, "ok": True, "phase": phase, "status": "MATCHED" if diagnostics else "UNKNOWN",
        "diagnostics": diagnostics, "omittedDiagnostics": matched_count - len(diagnostics),
        "replan": {
            "instruction": "Compare the earliest specific failure with the unchanged baseline under the same toolchain. "
                           "Recheck the implicated repair or prerequisite before changing the selected transition.",
            "verification": "NOT_RUN",
        },
    }


def diagnose_upgrade_failure(root, phase, symptom, *, transitions=None):
    """Classify a sanitized symptom and look up exact requested transitions locally."""
    response = {"ok": True, "authority": "ADVISORY_ONLY", "requiresProjectVerification": True,
                "inputNotice": INPUT_NOTICE}
    reason = None
    if not isinstance(phase, str) or phase not in PHASES:
        reason = "INVALID_PHASE"
    elif (not isinstance(symptom, str) or not 1 <= len(symptom) <= MAX_SYMPTOM_CHARS
          or not symptom.isprintable() or not symptom.strip()):
        reason = "EXPECTED_SHORT_SANITIZED_LINE"
    elif transitions is not None and (
        not isinstance(transitions, list) or len(transitions) > MAX_TRANSITIONS
        or any(not isinstance(row, dict) or row.keys() != batch.REQUIRED
               or any(not isinstance(value, str) or len(value) > 180 for value in row.values())
               for row in transitions)
    ):
        reason = "INVALID_TRANSITIONS"
    else:
        signature, guidance = _signature(phase, symptom.strip())
        knowledge = _signed_knowledge(root, transitions, signature)
        if knowledge["status"] == "invalid-request":
            reason = "INVALID_TRANSITIONS"
    if reason:
        return {**response, "ok": False, "status": "INVALID_REQUEST",
                "error": {"code": "INVALID_FAILURE_DIAGNOSIS", "reason": reason}}

    response.update(phase=phase, knowledge=knowledge)
    if guidance is None:
        return {**response, "status": "UNKNOWN",
                "nextChecks": ["Compare the first failure with the unchanged baseline under the same toolchain. "
                               "Inspect the earliest specific diagnostic locally and retry with its code."]}
    try:
        hints = _profile_hints(transitions or [], signature, symptom.strip())
    except ValueError:
        # The signed lookup accepts some npm identifiers outside the advisory profiles' semver domain.
        hints = []
    return {**response, "status": "MATCHED", "evidenceBasis": "HEURISTIC_SIGNATURE", "signature": signature,
            "possibleCause": guidance.possible_cause, "nextChecks": [guidance.next_check],
            "planAdjustments": [guidance.plan_adjustment], "conditions": [guidance.condition],
            **({"transitionHints": hints} if hints else {})}
