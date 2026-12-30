"""DepLoom MCP server: planning plus read-only decision evidence follow-ups.

Stage 2 boundary, built on the official MCP SDK (`MCPServer`). It does NOT
reimplement or extend planning: it wraps the Stage 1/Stage B edge boundary
(`generate_upgrade_blueprint` / `generate_upgrade_blueprint_async` in
`deploom_mcp.blueprint`) and exposes it to MCP clients as a single
`get_upgrade_plan` tool per the Stage 1 document section H recommendations.

Hardening contract of this boundary:

* fail-closed inputs: every knob is validated before anything runs
  (NaN/Inf deadlines, policy ranges, registry URL form and no embedded
  credentials); misuse returns a machine-readable error, never a crash;
* cancellable planning: the tool is async and runs the planner through the
  async process runner, so asyncio/anyio task cancellation (including server
  shutdown and client disconnect) kills the whole child process tree;
* honestly bounded response: the compact protocol caps inlined dependency
  rows, groups and per-group package lists; the whole serialized payload --
  including the ``truncation`` block -- must fit the byte budget
  (``truncation.bytes`` is the exact final size, 512 KiB default). A larger
  plan stays fully on disk in the artifact files and the response says so
  explicitly, it never silently drops data; if even the minimal payload cannot
  fit, the tool fails closed with ``response-too-large``;
* applied policy is returned: the compact response carries the `policy` that
  was actually applied (targetLevel, minLagOkPct, exclusions, policyHash) from
  the produced blueprint, and a request-vs-applied mismatch is surfaced as
  ``policyDiscrepancy`` instead of being hidden;
* exclusions are real planning scope: `exclude` is passed to the planner as
  `--exclude-dependency` BEFORE planning (never filtered out afterwards);
* honest statuses: every response carries `authority=PLANNING_ONLY`, a
  `PROPOSED` verdict means "can be proposed", not "already updated", and
  `needsReview` items require inspecting evidence within existing authority;
* budget: default deadline 20 s (range 5..600), planning metadata cached in a
  managed directory shared between calls (`DEPLOOM_MCP_STATE_DIR`);
* artifacts and output always live outside the analysed project
  (`output-inside-project` guard, enforced again at the write boundary).
"""
from __future__ import annotations

import asyncio
import json
import math
import os
import re
from pathlib import Path
from typing import Annotated, Any, Dict, List, Literal, Optional, Tuple, TypedDict
from deploom_mcp.dependency_audit import AuditError
from deploom_mcp.host_evidence_policy import external_network_evidence_disabled
from deploom_mcp.planning_registry import planning_registry

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.context import Context
from mcp_types import CallToolResult, TextContent, ToolAnnotations
from pydantic import Field, WithJsonSchema

from deploom_mcp import __version__
from deploom_mcp.blueprint import (
    BlueprintError,
    BlueprintOptions,
    BlueprintPolicy,
    generate_upgrade_blueprint,
    generate_upgrade_blueprint_async,
    resolve_output_outside, temporary_output_roots,
)
from deploom_mcp.decisions import (
    MAX_DRAFT_CANDIDATES, OBJECTIVES, decision_evidence, malware_evidence, normalize_decision_contract,
)
from deploom_mcp.target_assessment import target_assessment, target_decision_evidence
from deploom_mcp.security_projection import current_security_coverage, malware_ids, project_current_security
from deploom_mcp.proxy_settings import ProxySettingError, resolve_system_proxy
from deploom_mcp.decision_followups import evaluate_assignment, explain_conflict
from deploom_mcp.registry_projection import (
    compact_registry_candidate, project_no_target_code, project_registry_aggregate,
)

from deploom_mcp.goal_tools import register_goal_tools
from deploom_mcp.goal_contract import GoalContractError
from deploom_mcp.workspace_inventory import SECTIONS as DECLARATION_SECTIONS, _read_bytes
from deploom_mcp.workspace_plan_details import get_workspace_plan_details
from deploom_mcp.workspace_tools import register_workspace_tools
from deploom_mcp.workspace_edits import plan_workspace_edits
from deploom_mcp.workspace_upgrade import get_workspace_upgrade_plan

SERVER_NAME = "deploom-mcp"
TOOL_NAME = "get_upgrade_plan"
KIND = "upgrade-blueprint"

DEFAULT_DEADLINE_SECONDS = 20.0
AUTO_FLAT_STANDARD_DEADLINE_SECONDS = 65.0
AUTO_FLAT_STANDARD_DECLARATIONS = 85
AUTO_FLAT_DEADLINE_MAX_SECONDS = 90.0
MIN_DEADLINE_SECONDS = 5.0
MAX_DEADLINE_SECONDS = 600.0

# Compact protocol: cap the number of inlined dependency rows. The complete
# plan is always on disk (artifacts), so this bounds context, never data.
DEFAULT_INLINE_ROWS = 100

# P2 (deterministic response size): display-priority groups and the packages
# inside each group are also bounded, and the whole serialized response must
# fit a byte budget before it is returned. All reductions are pure truncation
# of display lists. Aggregate target health, full counts and artifact paths stay
# visible; clipped project health is explicit in `truncation.limitsHit`.
DEFAULT_INLINE_GROUPS = 50
DEFAULT_PACKAGES_PER_GROUP = 50
DEFAULT_INLINE_EVIDENCE = 50
MAX_DETAIL_CHARS = 512
MAX_RESPONSE_BYTES = 512 * 1024  # 512 KiB deterministic cap on the JSON response

HONESTY_NOTE = (
    "Planning-only: authority=PLANNING_ONLY (nothing was installed or verified). "
    "A PROPOSED verdict means 'this upgrade can be proposed', NOT 'already updated'. "
    "Review needsReview evidence within the authority already granted by the user; "
    "request additional approval only when the intended action exceeds it."
)
PLANNING_BOUNDARY_NOTE = (
    "NOT_VERIFIED / PLANNING_ONLY / UNKNOWN / UNPROVEN: statuses are planning "
    "verdicts from the Draft planner; CONSTRAINT_SATISFIED / MATERIALIZED / "
    "PROJECT_VERIFIED are reserved for the verified pipeline and never produced here."
)

PILOT_TOOLS = frozenset({"get_project_capabilities", TOOL_NAME})


class DepLoomServer(MCPServer):
    pilot_project: Path | None = None
    pilot_input_digest: str | None = None

    async def list_tools(self):
        tools = await super().list_tools()
        return tools if self.pilot_project is None else [tool for tool in tools if tool.name in PILOT_TOOLS]

    async def call_tool(self, name, arguments, context=None):
        if self.pilot_project is not None:
            if name not in PILOT_TOOLS:
                return _result({"ok": False, "error": _error("pilot-tool-disabled", "Tool is disabled for this pilot")})
            path = arguments.get("project_path")
            if not isinstance(path, str) or Path(path) != self.pilot_project:
                return _result({"ok": False, "error": _error("pilot-project-denied", "Use the configured pilot project path")})
            if name == TOOL_NAME:
                ttl = arguments.get("registry_metadata_ttl", 3600)
                if type(ttl) not in (int, float) or not 0 <= ttl <= 3600:
                    return _result({"ok": False, "error": _error("pilot-options-denied", "Cache TTL must be between 0 and 3600 seconds")})
                managed = {"workspace_request", "registry", "output_dir", "use_system_proxy"}
                if any(arguments.get(key) is not None for key in managed):
                    return _result({"ok": False, "error": _error(
                        "pilot-options-denied", "Use flat planning with the pilot's registry, proxy and output settings",
                    )})
                from deploom_mcp.project_capabilities import get_project_capabilities

                observed = await asyncio.to_thread(get_project_capabilities, str(self.pilot_project))
                if not observed.get("ok") or observed.get("inputDigest") != self.pilot_input_digest:
                    return _result({"ok": False, "error": _error(
                        "pilot-input-changed", "The configured pilot inputs are unavailable or have changed",
                    )})
        return await super().call_tool(name, arguments, context)


server = DepLoomServer(name=SERVER_NAME, version=__version__)


def _state_dir() -> Path:
    env = os.environ.get("DEPLOOM_MCP_STATE_DIR")
    if env:
        # Lexical absolute path: symlink/junction components are preserved on
        # purpose so the filesystem guard can reject a state route that passes
        # THROUGH the analysed project (see resolve_output_outside).
        return Path(os.path.abspath(os.path.expanduser(env)))
    return Path.home() / ".deploom-mcp"


def _state_candidates(primary):
    yield primary
    if server.pilot_project is not None:
        return
    for candidate in temporary_output_roots():
        yield candidate / "deploom-mcp"


def _error(code: str, message: str, detail: Optional[Any] = None) -> Dict[str, Any]:
    return {"code": code, "message": message, "detail": detail}


def _default_flat_deadline(project: Path) -> float:
    if os.environ.get("DEPLOOM_MCP_AUTO_FLAT_DEADLINE") != "1":
        return DEFAULT_DEADLINE_SECONDS
    try:
        manifest = json.loads(_read_bytes(project / "package.json", 1024 * 1024, root=project))
    except (OSError, ValueError, GoalContractError):
        return DEFAULT_DEADLINE_SECONDS
    if not isinstance(manifest, dict):
        return DEFAULT_DEADLINE_SECONDS
    count = sum(len(declarations) for key in DECLARATION_SECTIONS
                if isinstance(declarations := manifest.get(key), dict))
    additional_declarations = max(0, count - AUTO_FLAT_STANDARD_DECLARATIONS)
    size_cap = AUTO_FLAT_STANDARD_DEADLINE_SECONDS + 1.5 * additional_declarations
    return min(AUTO_FLAT_DEADLINE_MAX_SECONDS, size_cap, DEFAULT_DEADLINE_SECONDS + count)


def _build_request(
    *,
    project_path: str,
    target_level: str,
    min_lag_ok_pct: int,
    deadline_seconds: Optional[float],
    include_prerelease: bool,
    registry: Optional[str],
    registry_metadata_ttl: float,
    output_dir: Optional[str],
    exclude: Optional[List[str]],
    target_mode: str = "pinned",
    objective: str = OBJECTIVES[0],
    mutable_packages: Optional[List[str]] = None,
    approved_version_lines: Optional[Dict[str, List[int]]] = None,
    required_packages: Optional[List[str]] = None,
    exact_targets: Optional[Dict[str, str]] = None,
    draft_max_candidates: int = 3,
    previous_evidence_digest: Optional[str] = None,
    use_system_proxy: Optional[bool] = None,
) -> Tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]]]:
    """Validate every input (fail-closed) and build the planner request."""
    try:
        effective_proxy, proxy_source = resolve_system_proxy(use_system_proxy)
    except ProxySettingError as exc:
        return _error("invalid-system-proxy", str(exc)), None
    if not project_path or not isinstance(project_path, str):
        return _error("invalid-args", "project_path must be a non-empty string"), None
    purl = Path(project_path).expanduser().resolve()
    try:
        contract = normalize_decision_contract({
            "targetMode": target_mode, "objective": objective,
            "mutablePackages": mutable_packages, "approvedVersionLines": approved_version_lines,
            "exactTargets": exact_targets or {},
        })
    except ValueError as exc:
        return _error("invalid-intent", str(exc)), None
    # Existing pinned Core supports the legacy 'required' policy in its
    # baseline intent. This means "must move", NOT "exact requested version".
    # Keep it separate from decisionContract V1 major-line bounds: embedding
    # it in approvedVersionLines would silently change its meaning.
    required: list[str] = []
    if required_packages is not None:
        if (not isinstance(required_packages, list)
            or len(required_packages) > 1024
            or any(not isinstance(x, str) or not x.strip()
                   for x in required_packages)):
            return _error("invalid-intent", "required_packages must be an array of at most 1024 non-empty names"), None
        required = sorted(set(x.strip() for x in required_packages))
        if (contract["mutablePackages"] is not None
                and any(x not in contract["mutablePackages"] for x in required)):
            return _error("invalid-intent", "required_packages must be inside mutable_packages"), None
    if exact_targets:
        if required_packages and any(name in exact_targets for name in required_packages):
            return _error("invalid-intent", "exact target must not also be a separate required movement"), None
    if isinstance(draft_max_candidates, bool) or not isinstance(draft_max_candidates, int) or not (1 <= draft_max_candidates <= MAX_DRAFT_CANDIDATES):
        return _error("invalid-candidate-cap", f"draft_max_candidates must be an integer in [1, {MAX_DRAFT_CANDIDATES}]"), None
    if previous_evidence_digest is not None and (not isinstance(previous_evidence_digest, str) or not re.fullmatch(r"[0-9a-f]{64}", previous_evidence_digest)):
        return _error("invalid-evidence-digest", "previous_evidence_digest must be a lowercase SHA-256 digest"), None

    if target_level not in ("yellow", "green"):
        return _error("invalid-goal", f"target_level must be 'yellow' or 'green', got {target_level!r}"), None

    if not isinstance(include_prerelease, bool):
        return _error("invalid-args", "include_prerelease must be a boolean"), None

    if isinstance(min_lag_ok_pct, bool) or not isinstance(min_lag_ok_pct, int) or not (0 <= min_lag_ok_pct <= 100):
        return _error("invalid-policy", "min_lag_ok_pct must be an integer in [0, 100]"), None

    try:
        deadline = _default_flat_deadline(purl) if deadline_seconds is None else float(deadline_seconds)
    except (TypeError, ValueError):
        return _error("invalid-deadline", "deadline_seconds must be a number"), None
    if not math.isfinite(deadline) or deadline <= 0:
        return _error("invalid-deadline", "deadline_seconds must be a finite positive number"), None
    deadline = max(MIN_DEADLINE_SECONDS, min(MAX_DEADLINE_SECONDS, deadline))

    try:
        registry = planning_registry(purl, registry)
    except AuditError as exc:
        return _error(exc.code, str(exc)), None

    try:
        ttl = float(registry_metadata_ttl)
    except (TypeError, ValueError):
        return _error("invalid-registry", "registry_metadata_ttl must be a number"), None
    if not math.isfinite(ttl) or ttl < 0:
        return _error("invalid-registry", "registry_metadata_ttl must be a finite non-negative number"), None

    exclusions: List[str] = []
    if exclude is not None:
        if not isinstance(exclude, list):
            return _error("invalid-exclude", "exclude must be an array of package name strings"), None
        for item in exclude:
            if not isinstance(item, str) or not item.strip():
                return _error("invalid-exclude", "exclude entries must be non-empty package name strings"), None
            name = item.strip()
            if name not in exclusions:
                exclusions.append(name)

    if any(name in exclusions for name in required):
        return _error("invalid-intent", "required_packages cannot also be excluded"), None
    if any(name in exclusions for name in (contract.get("exactTargets") or {})):
        return _error("invalid-intent", "exact_targets cannot also be excluded"), None
    if required:
        # The Core input is a trusted, normalized user-requested intent. Core
        # still owns candidate selection, compatibility and solver status.
        contract = {**contract, "policies": {name: "required" for name in required}}

    # Resolve (but do NOT create) the managed state location. Every write the
    # boundary performs -- run artifacts, registry metadata cache, exclusive
    # run dirs -- lives under here or under the explicit output_dir, so the
    # state root must not overlap the analysed project (which is read-only).
    state = _state_dir()
    if resolve_output_outside(purl, state) is None:
        return (
            _error(
                "state-inside-project",
                f"managed state dir {state} must not overlap the analysed project {purl}",
            ),
            None,
        )

    out: Optional[str] = None
    if output_dir:
        candidate = Path(os.path.abspath(os.path.expanduser(output_dir)))
        if resolve_output_outside(purl, candidate) is None:
            return (
                _error(
                    "output-inside-project",
                    f"output_dir {candidate} must not be inside the analysed project {purl}",
                ),
                None,
            )
        out = str(candidate)

    for selected in _state_candidates(state):
        cache_dir = selected / "registry-metadata-cache"
        if resolve_output_outside(purl, selected) is None or resolve_output_outside(purl, cache_dir) is None:
            return _error("state-inside-project", "Managed state or registry cache overlaps the analysed project"), None
        candidate = Path(out) if out else selected / "artifacts" / f"run-{os.urandom(6).hex()}"
        if resolve_output_outside(purl, candidate) is None:
            return _error("output-inside-project", "Managed output overlaps the analysed project"), None
        try:
            selected.mkdir(parents=True, exist_ok=True)
            if out is None:
                candidate.mkdir(parents=True, exist_ok=False)
        except OSError:
            continue
        try:
            cache_dir.mkdir(parents=True, exist_ok=True)
        except OSError:
            if selected != state:
                continue
            cache_dir = None
        out = str(candidate)
        break
    else:
        return _error("state-unavailable", "Could not create an isolated state directory"), None

    options = BlueprintOptions(
        registry=registry,
        include_prerelease=include_prerelease,
        use_system_proxy=effective_proxy,
        draft_deadline_seconds=deadline,
        draft_max_candidates=draft_max_candidates,
        previous_evidence_digest=previous_evidence_digest,
        registry_metadata_cache=str(cache_dir) if cache_dir else None,
        registry_metadata_ttl=ttl,
        output_dir=out,
        # Test/ops escape hatches: point the planner subprocess at a different
        # generator (or interpreter) without changing the tool's public
        # signature. Never populated by tool arguments, only by environment.
        generator_path=os.environ.get("DEPLOOM_MCP_GENERATOR_PATH") or None,
        python=os.environ.get("DEPLOOM_MCP_PYTHON") or None,
    )
    policy = BlueprintPolicy(
        target_level=target_level,
        min_lag_ok_pct=min_lag_ok_pct,
        exclusions=tuple(exclusions),
        intent=contract,
    )
    return None, {"purl": purl, "options": options, "policy": policy,
                  "systemProxySource": proxy_source}


def _policy_snapshot(requested: BlueprintPolicy) -> Dict[str, Any]:
    """The agent-facing policy knobs exactly as the caller requested them."""
    return {
        "targetLevel": requested.target_level,
        "minLagOkPct": requested.min_lag_ok_pct,
        "exclusions": list(requested.exclusions),
        "decisionContract": normalize_decision_contract(requested.intent),
    }


def _policy_discrepancy(
    requested: Dict[str, Any], applied: Dict[str, Any]
) -> Optional[Dict[str, Any]]:
    """Detect a mismatch between the REQUESTED policy and the policy the
    blueprint actually carries, instead of silently hiding it.

    Only the fields both sides define are compared; ``policyHash`` is
    planner-applied evidence and therefore excluded from the conflict check.
    """
    mismatched: List[str] = []
    for field in ("targetLevel", "minLagOkPct"):
        req = requested.get(field)
        applied_value = applied.get(field)
        if req is not None and applied_value is not None and req != applied_value:
            mismatched.append(field)
    if set(requested.get("exclusions") or []) != set(applied.get("exclusions") or []):
        mismatched.append("exclusions")
    if applied.get("decisionContract") is not None and requested.get("decisionContract") != applied.get("decisionContract"):
        mismatched.append("decisionContract")
    if not mismatched:
        return None
    return {
        "requested": dict(requested),
        "applied": {k: applied.get(k) for k in ("targetLevel", "minLagOkPct", "exclusions", "policyHash", "decisionContract")},
        "mismatchedFields": sorted(mismatched),
        "message": "the plan was produced under a policy that differs from the requested one "
        "(see policy.applied); do not act on rows expecting the requested policy",
    }


def _result_from_planning(result, requested: Optional[BlueprintPolicy] = None) -> Dict[str, Any]:
    if not result.ok:
        err = result.error or _error("internal-error", "planner failed without a machine-readable error")
        return {"ok": False, "runId": result.run_id, "error": err}
    try:
        payload = compact_blueprint(result.blueprint or {})
    except BlueprintError as exc:
        return {
            "ok": False,
            "runId": result.run_id,
            "error": {"code": exc.code, "message": str(exc), "detail": exc.detail},
        }
    response = {"ok": True, **payload}
    if requested is not None:
        applied = payload.get("policy") or {}
        discrepancy = _policy_discrepancy(_policy_snapshot(requested), applied)
        if discrepancy is not None:
            response["policyDiscrepancy"] = discrepancy
    if _finalize_byte_count(response) > MAX_RESPONSE_BYTES:
        return {"ok": False, "runId": result.run_id,
                "error": _error("response-too-large", "response including policy discrepancy exceeds the byte limit")}
    return response


def _exact_target_policy_summary(
    blueprint: Dict[str, Any], status: Dict[str, Any],
    assessment: Dict[str, Any], critical_evidence: List[Dict[str, Any]],
    *, max_inline_rows: int, max_inline_evidence: int,
) -> Optional[Dict[str, Any]]:
    """Link the EXISTING exact target and final health facts, never re-solve.

    This is a compact presentation of Core's published plan/targetAssessment,
    not a new policy, compatibility decision, or alternative recommendation.
    Row-specific lag minima/timestamps are NOT in the public Blueprint.
    """
    policy = blueprint.get("policy") or {}
    contract = policy.get("decisionContract") or {}
    if (contract.get("version") != 2
            or contract.get("objective") != "explicit-version-targets"
            or not isinstance(contract.get("exactTargets"), dict)
            or not contract["exactTargets"]):
        return None
    requested = contract["exactTargets"]
    selected = [r for r in (blueprint.get("dependencies") or [])
                if isinstance(r, dict) and r.get("package") in requested]
    matching = {
        package for package in requested
        if any(r.get("package") == package for r in selected)
        and all(r.get("target") == requested[package] and r.get("status") == "PROPOSED"
                for r in selected if r.get("package") == package)
    }
    visible_rows = [{
        "package": r.get("package"), "declarationId": r.get("declarationId"),
        "current": r.get("current"), "requestedExactTarget": requested[r["package"]],
        "publishedTarget": r.get("target"), "rowStatus": r.get("status"),
        "matchesExactTarget": (r.get("target") == requested[r["package"]]
                               and r.get("status") == "PROPOSED"),
        "evidenceRef": f"#/dependencies/{i}",
    } for i, r in enumerate(blueprint.get("dependencies") or [])
        if isinstance(r, dict) and r.get("package") in requested][:max_inline_rows]

    # Core's policy goal is authoritative. Never equate exact proposal
    # with final target health (nor a clean health goal with runtime verification).
    aggregate = assessment.get("aggregate") or {}
    facts = ("postPlanGoal", "postPlanTargetLevel", "postPlanLagOk",
             "postPlanScopeTotal", "postPlanLagOkPct", "postPlanPolicyRequired",
             "postPlanPolicyShortfall", "postPlanReserveRequired",
             "postPlanReserveShortfall", "postPlanSecurityUnknown")
    final_health = {key: aggregate.get(key) for key in facts}
    relevant = [e for e in critical_evidence
                if e.get("severity") == "BLOCKER"
                and e.get("lifecycle") in ("ACTIVE_FINAL", "CURRENT_ROW")]
    provenance = [{
        key: e.get(key) for key in ("code", "severity", "scope", "project",
                                   "package", "lifecycle", "evidenceRef")
    } for e in relevant[:max_inline_evidence]]
    complete_match = (
        status.get("draftStatus") == "DRAFT_READY"
        and len(matching) == len(requested)
    )
    goal = final_health["postPlanGoal"]
    scope = final_health["postPlanScopeTotal"]
    actual = final_health["postPlanLagOk"]
    required = final_health["postPlanPolicyRequired"]
    shortfall = final_health["postPlanPolicyShortfall"]
    def show(value: Any) -> str:
        return str(value) if type(value) in (int, float) else "unknown"
    readable = (
        ("Exact target(s) are PROPOSED in the published plan; "
         if complete_match else
         "Requested exact target(s) are not all PROPOSED in a complete plan; ")
        + f"projected {policy.get('targetLevel') or 'unknown'} health policy for direct declarations: "
        + f"{goal if goal in ('feasible', 'blocked', 'unknown') else 'unknown'}; "
        + f"lag-OK {show(actual)}/{show(scope)}, required {show(required)}, "
        + f"shortfall {show(shortfall)}. "
        + "PLANNING_ONLY / NOT_VERIFIED. Audit the final lockfile including transitive dependencies. "
        + "Peer/runtime compatibility is not proven. "
        + "Per-package lag thresholds are unavailable from the published Blueprint."
    )
    return {
        "requestedExactTargets": dict(sorted(requested.items())),
        "allRequestedTargetsProposed": complete_match,
        "matchedRequestedPackageCount": len(matching),
        "requestedPackageCount": len(requested),
        "publishedAssignments": visible_rows,
        "totalPublishedAssignments": len(selected),
        "assignmentsClipped": len(visible_rows) != len(selected),
        "finalHealthPolicy": {
            **final_health,
            "appliedMinLagOkPct": policy.get("minLagOkPct"),
            "evidenceRef": "#/targetAssessment/aggregate",
            "evidenceComplete": assessment.get("evidenceComplete") is True,
        },
        "blockers": provenance, "totalBlockers": len(relevant),
        "blockersClipped": len(provenance) != len(relevant),
        "perPackageLagEvidence": {"availability": "UNAVAILABLE_IN_PUBLISHED_BLUEPRINT"},
        "readout": readable,
    }


def _compact_payload(
    blueprint: Dict[str, Any],
    *,
    max_inline_rows: int,
    max_inline_groups: int,
    max_packages_per_group: int,
    max_inline_evidence: int = DEFAULT_INLINE_EVIDENCE,
) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """Build the compact payload for the given display caps.

    Returns ``(payload_without_truncation, metrics)`` where ``metrics`` carries
    the counts the caller needs to describe truncation honestly.
    """
    status = blueprint.get("status") or {}
    summary = blueprint.get("summary") or {}
    source = blueprint.get("source") or {}
    project = source.get("project") or {}
    run = blueprint.get("run") or {}

    all_groups = blueprint.get("recommendationGroups") or []
    total_groups = len(all_groups)
    total_packages = sum(len(list(g.get("packages") or [])) for g in all_groups)

    groups = []
    for group in all_groups[:max_inline_groups]:
        groups.append({
            "group": group.get("group"),
            "count": group.get("count"),
            "needsReview": bool(group.get("needsReview")),
            "packages": list((group.get("packages") or [])[:max_packages_per_group]),
        })
    inline_packages = sum(len(g["packages"]) for g in groups)

    # Re-read final-target facts even for a legacy/pre-enriched blueprint. A
    # stored empty reason list or stale completeness flag cannot hide them.
    assessment = target_assessment(blueprint)
    target_evidence = target_decision_evidence(assessment)
    all_evidence = blueprint.get("decisionEvidence")
    if all_evidence is None:
        all_evidence = decision_evidence(blueprint)
    all_evidence = [item for item in all_evidence
                    if not str(item.get("code") or "").startswith("TARGET_")]
    all_evidence.extend(target_evidence)
    malware = malware_evidence(blueprint)
    all_evidence = malware + [e for e in all_evidence if e.get("code") != "MALICIOUS_PACKAGE"]
    all_rows = []
    for original in blueprint.get("dependencies") or []:
        row = dict(original)
        if "targetMalwareIds" in (row.get("evidence") or {}):
            evidence = dict(row["evidence"])
            if ids := malware_ids(evidence.pop("targetMalwareIds")):
                evidence["targetMalwareIds"] = ids
            row["evidence"] = evidence
        if "currentSecurityEvidence" in (row.get("evidence") or {}):
            evidence = dict(row["evidence"])
            current = project_current_security(evidence.pop("currentSecurityEvidence"))
            if current is not None:
                evidence["currentSecurityEvidence"] = current
            row["evidence"] = evidence
        affected = [item for item in target_evidence
                    if item.get("scope") == "aggregate" or item.get("project") == row.get("project")]
        if affected and row.get("status") != "EXCLUDED":
            if not row.get("needsReview"):
                row["nextAction"] = affected[0]["nextAction"]
            row["needsReview"] = True
        all_rows.append(row)
    for group in groups:
        names = set(group["packages"])
        group["needsReview"] = bool(group["needsReview"] or any(
            row.get("needsReview") for row in all_rows if row.get("package") in names))
    critical_evidence = sorted(
        [e for e in all_evidence if e.get("severity") != "INFO"],
        key=lambda e: (e.get("code") != "MALICIOUS_PACKAGE", 0 if e.get("severity") == "BLOCKER" else 1,
                       str(e.get("package") or ""), str(e.get("evidenceRef") or ""), str(e.get("code") or "")),
    )
    details_clipped = bool((blueprint.get("registryDiagnostics") or {}).get("projectionTruncated"))

    def detail(value):
        nonlocal details_clipped
        if isinstance(value, str) and len(value) > MAX_DETAIL_CHARS:
            details_clipped = True
            return value[:MAX_DETAIL_CHARS] + "… [read evidenceRef]"
        return value

    visible_evidence = [{k: detail(item.get(k)) for k in ("code", "severity", "scope", "project", "package", "message", "nextAction", "evidenceRef", "lifecycle")}
                        for item in critical_evidence[:max_inline_evidence]]
    target_projects = assessment["projects"]
    visible_projects = dict(list(target_projects.items())[:max_inline_evidence])
    target_clipped = len(visible_projects) != len(target_projects)
    compact_assessment = {
        **assessment,
        # Keep the boundary next to the verdict even when all detail rows are clipped.
        "dependencyScope": "DIRECT_DECLARATIONS",
        "wholeTreeAudit": "NOT_PERFORMED",
        "aggregate": {key: detail(value) for key, value in assessment["aggregate"].items()},
        "projects": {name: {key: detail(value) for key, value in health.items()}
                     for name, health in visible_projects.items()},
        "totalProjects": len(target_projects),
        "inlineProjects": len(visible_projects),
        "evidenceRef": "#/targetAssessment",
    }
    total_rows = len(all_rows)
    security_coverage = current_security_coverage(all_rows)
    rows = all_rows[:max_inline_rows]
    dependencies = []
    for row in rows:
        dependencies.append({
            "package": row.get("package"),
            "declarationId": row.get("declarationId"),
            "status": row.get("status"),
            "current": row.get("current"),
            "target": row.get("target"),
            "group": row.get("group"),
            "needsReview": bool(row.get("needsReview")),
            "reason": detail(row.get("reason")),
            "evidence": row.get("evidence") or {},
            "nextAction": row.get("nextAction") or "READ_PLANNER_EVIDENCE",
            "evidenceRef": f"#/dependencies/{len(dependencies)}",
        })
        code = project_no_target_code(
            row.get("noTargetDiagnosticCode"), str(row.get("status") or "").lower().replace("_", "-"),
            row.get("registryCandidateDiagnostics"),
        )
        if code is not None:
            dependencies[-1]["noTargetDiagnosticCode"] = code
        diagnostic = compact_registry_candidate(
            row.get("registryCandidateDiagnostics"),
            f"#/dependencies/{len(dependencies) - 1}/registryCandidateDiagnostics",
        )
        if diagnostic is not None:
            dependencies[-1]["registryCandidateDiagnostics"] = diagnostic
            details_clipped = details_clipped or bool(diagnostic.get("projectionTruncated"))

    draft_status = status.get("draftStatus")
    is_partial = draft_status == "DRAFT_PARTIAL"
    processed = summary.get("processed")
    processed_total = summary.get("processedTotal")
    policy = blueprint.get("policy") or {}
    coverage = dict(blueprint.get("workspaceCoverage") or {
        "workspaceGraphCoverage": "UNKNOWN", "reconciliationRequired": True,
        "jointAssignment": "NOT_COMPUTED", "discoveryComplete": False,
        "nextAction": "INSPECT_WORKSPACE_COVERAGE",
    })
    coverage_clipped = False
    declarations = coverage.get("targetDeclarations")
    if isinstance(declarations, list):
        coverage["targetDeclarationCount"] = len(declarations)
        coverage["evaluatedTargetDeclarationCount"] = sum(d["evaluated"] is True for d in declarations)
        coverage["targetDeclarations"] = [{k: detail(v) for k, v in d.items()} for d in declarations[:max_inline_evidence]]
        coverage_clipped = len(declarations) > max_inline_evidence
    for field in ("discoveredManifests", "evaluatedManifests", "unevaluatedManifests", "discoveryErrors"):
        items = coverage.get(field)
        if isinstance(items, list):
            coverage[field + "Count"] = len(items)
            coverage[field] = [detail(x) for x in items[:max_inline_evidence]]
            coverage_clipped = coverage_clipped or len(items) > max_inline_evidence
    blocker_count = sum(x.get("severity") == "BLOCKER" for x in critical_evidence)
    unresolved = any(x.get("code") in {"CANDIDATE_CAP", "METADATA_UNKNOWN", "SECURITY_UNKNOWN", "PEER_UNRESOLVED", "UNRESOLVED_TARGET"}
                     or x.get("lifecycle") == "UNRESOLVED_LEGACY" for x in critical_evidence)
    coverage_known = all(isinstance(summary.get(k), int) and not isinstance(summary.get(k), bool)
                         for k in ("metadataKnown", "metadataTotal", "securityKnown", "securityTotal"))
    evidence_complete = (coverage_known and summary["metadataKnown"] == summary["metadataTotal"]
                         and summary["securityKnown"] == summary["securityTotal"]
                         and not summary.get("insufficientData") and not is_partial and not unresolved
                         and not coverage.get("reconciliationRequired") and not malware
                         and assessment["evidenceComplete"])
    projection_complete = (len(rows) == total_rows and len(visible_evidence) == len(critical_evidence)
                           and not details_clipped and not coverage_clipped and not target_clipped)
    next_action = ("STOP_BEFORE_INSTALL" if malware else
                   "READ_FULL_DECISION_EVIDENCE" if not projection_complete else
                   "RECONCILE_WORKSPACE_PLANS" if coverage.get("reconciliationRequired") else
                   "RESOLVE_PARTIAL_PLAN" if is_partial else
                   "RECONCILE_CONSTRAINTS" if blocker_count else
                   "FETCH_TARGET_SECURITY_EVIDENCE" if any(e["code"] == "TARGET_SECURITY_UNKNOWN" for e in target_evidence) else
                   "INSPECT_TARGET_ASSESSMENT" if target_evidence else
                   "REVIEW_WITHIN_EXISTING_AUTHORITY" if critical_evidence else "VERIFY_PROPOSED_ASSIGNMENT")
    exact_policy = _exact_target_policy_summary(
        blueprint, status, assessment, critical_evidence,
        max_inline_rows=max_inline_rows, max_inline_evidence=max_inline_evidence,
    )
    payload = {
        "ok": True,
        "protocol": KIND,
        "schemaVersion": blueprint.get("schemaVersion"),
        "run": {
            "runId": run.get("runId"),
            "projectId": run.get("projectId"),
            "project": project.get("name"),
        },
        "status": {
            "draftStatus": draft_status,
            "verificationStatus": status.get("verificationStatus", "NOT_VERIFIED"),
            "authority": status.get("authority", "PLANNING_ONLY"),
            "compatibility": status.get("compatibility", "UNKNOWN"),
            "parallelExecutionSafety": status.get("parallelExecutionSafety", "UNPROVEN"),
            "partialReason": status.get("partialReason"),
        },
        "partial": {
            "partial": is_partial,
            "partialReason": status.get("partialReason"),
            "processed": processed,
            "processedTotal": processed_total,
            "replanRequired": is_partial,
        },
        "policy": {
            # Literally the policy that was APPLIED, taken from the produced
            # blueprint -- never re-invented from the request arguments. Only
            # the agent-facing knobs are exposed; intent / acceptance policy /
            # registry internals stay out of the compact response.
            "targetLevel": policy.get("targetLevel"),
            "minLagOkPct": policy.get("minLagOkPct"),
            "exclusions": list(policy.get("exclusions") or []),
            "policyHash": policy.get("policyHash"),
            **{k: policy[k] for k in ("decisionContract", "coreContractSupport") if k in policy},
            # Requested legacy Core intent, not solver-proven version authority.
            **({"requestedRequiredPackages": sorted(
                k for k, v in ((policy.get("intent") or {}).get("policies") or {}).items()
                if v == "required"
            )} if ((policy.get("intent") or {}).get("policies") or {}) else {}),
        },
        "summary": {
            "totalDependencies": summary.get("totalDependencies"),
            "proposed": summary.get("proposed"),
            "needsReview": sum(bool(row.get("needsReview")) for row in all_rows),
            "statusCounts": summary.get("statusCounts") or {},
            **({"currentSecurityCoverage": security_coverage} if security_coverage is not None else {}),
            **({"exactTargetPolicy": exact_policy} if exact_policy is not None else {}),
        },
        "recommendationGroups": groups,
        "dependencies": dependencies,
        # Tiny typed aggregate, independently bounded even for very large
        # plans. Never expose registry URL identities in compact responses.
        **({"registryDiagnostics": project_registry_aggregate(blueprint["registryDiagnostics"])}
           if project_registry_aggregate(blueprint.get("registryDiagnostics")) is not None else {}),
        "decisionEvidence": visible_evidence,
        "targetAssessment": compact_assessment,
        "decisionCompleteness": {
            "projectionComplete": projection_complete,
            "requiresArtifactRead": not projection_complete,
            "planningComplete": not is_partial and draft_status == "DRAFT_READY",
            "evidenceComplete": evidence_complete,
            "criticalEvidenceCount": len(critical_evidence),
            "inlineCriticalEvidenceCount": len(visible_evidence),
            "blockerCount": blocker_count,
            "workspaceReconciliationRequired": bool(coverage.get("reconciliationRequired")),
            "nextAction": next_action,
        },
        "workspaceCoverage": coverage,
        "source": {
            "semanticInputHash": source.get("semanticInputHash"),
            "inputCoverage": {k: (source.get("inputCoverage") or {}).get(k)
                              for k in ("scope", "status", "jointSolver", "dependencyGraph")},
        },
        "objectiveEvidence": blueprint.get("objectiveEvidence") or {},
        "runtimeProvenance": blueprint.get("runtimeProvenance"),
        "identities": blueprint.get("identities") or {},
        "recovery": blueprint.get("recovery") or {},
        "planningOptions": blueprint.get("planningOptions") or {},
        "artifacts": {
            "blueprint": blueprint.get("blueprintFile"),
            **{k: v for k, v in (blueprint.get("artifacts") or {}).items()},
        },
        "honesty": HONESTY_NOTE,
        "boundaryNote": PLANNING_BOUNDARY_NOTE,
    }
    metrics = {
        "inlineRows": len(dependencies),
        "totalRows": total_rows,
        "inlineGroups": len(groups),
        "totalGroups": total_groups,
        "inlinePackages": inline_packages,
        "totalPackages": total_packages,
        "inlineEvidence": len(visible_evidence),
        "totalEvidence": len(critical_evidence),
        "detailsClipped": details_clipped,
        "coverageClipped": coverage_clipped,
        "targetAssessmentClipped": target_clipped,
    }
    return payload, metrics


def _wire_json(payload: Dict[str, Any]) -> str:
    """Lossless agent-facing JSON; artifacts remain human-readable."""
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))


def _serialized_bytes(payload: Dict[str, Any]) -> int:
    return len(_wire_json(payload).encode("utf-8"))


def _finalize_byte_count(payload: Dict[str, Any]) -> int:
    """Set ``payload.truncation.bytes`` to the exact size of the fully
    serialized payload and return it.

    ``bytes`` participates in the payload it measures, so the value is the
    fixed point of ``size = len(serialize(payload))``; the loop converges
    because only the digit count of ``bytes`` (and ``limitsHit``) influence the
    result once set. Terminates deterministically for realistic sizes (guard
    against pathological non-convergence)."""
    for _ in range(32):
        current = payload["truncation"]["bytes"]
        size = _serialized_bytes(payload)
        payload["truncation"]["bytes"] = size
        if size == current:
            return size
    return _serialized_bytes(payload)


def compact_blueprint(
    blueprint: Dict[str, Any],
    max_inline_rows: int = DEFAULT_INLINE_ROWS,
    max_inline_groups: int = DEFAULT_INLINE_GROUPS,
    max_packages_per_group: int = DEFAULT_PACKAGES_PER_GROUP,
    max_response_bytes: int = MAX_RESPONSE_BYTES,
    max_inline_evidence: int = DEFAULT_INLINE_EVIDENCE,
) -> Dict[str, Any]:
    """Project a full blueprint into the compact agent-facing protocol.

    Dependency rows, recommendation groups and per-group package lists are
    bounded (``max_inline_*``) and the WHOLE serialized response -- including
    the ``truncation`` block -- must fit ``max_response_bytes``: when it does
    not, the display caps are reduced deterministically (packages -> groups ->
    rows) until it does, and ``truncation.bytes`` always equals the exact size
    of the final JSON payload (``ensure_ascii=False, separators=(",", ":")``), never a
    pre-truncation estimate.

    The cap applies to the serialized **payload** (the text in the tool result
    content / the structuredContent object), not to the full MCP transport
    envelope that wraps it. The complete plan is always in the artifact files
    and the response recaps every reduction in ``truncation``, so a client
    never mistakes a clipped answer for the whole picture; the package ->
    verdict/status counts stay complete regardless.

    Raises ``BlueprintError("response-too-large", ...)`` when even the minimal
    required payload (protocol/status/summary/run/policy/artifacts/partial/
    truncation with zero display rows) physically cannot fit the budget --
    a fail-closed outcome rather than shipping a known-too-large answer.
    """
    rows_cap = max(0, int(max_inline_rows))
    groups_cap = max(0, int(max_inline_groups))
    packages_cap = max(0, int(max_packages_per_group))
    evidence_cap = max(0, int(max_inline_evidence))
    budget = max(1, int(max_response_bytes))

    # True once the byte budget ever forces content off the wire; persists for
    # the whole projection so `truncation.limitsHit` stays truthful even after
    # later shrink rounds bring the payload back under the budget.
    bytes_forced = False
    first_build = True

    while True:
        payload, metrics = _compact_payload(
            blueprint,
            max_inline_rows=rows_cap,
            max_inline_groups=groups_cap,
            max_packages_per_group=packages_cap,
            max_inline_evidence=evidence_cap,
        )
        limits_hit: List[str] = []
        if metrics["inlineRows"] < metrics["totalRows"]:
            limits_hit.append("rows")
        if metrics["inlineGroups"] < metrics["totalGroups"]:
            limits_hit.append("groups")
        if metrics["inlinePackages"] < metrics["totalPackages"]:
            limits_hit.append("packages")
        if metrics["inlineEvidence"] < metrics["totalEvidence"]:
            limits_hit.append("decisionEvidence")
        if metrics["detailsClipped"]:
            limits_hit.append("evidenceDetails")
        if metrics["coverageClipped"]:
            limits_hit.append("workspaceCoverage")
        if metrics["targetAssessmentClipped"]:
            limits_hit.append("targetAssessment")

        payload["truncation"] = {
            "truncated": True,  # finalized below once limitsHit is known
            "inlineDependencies": metrics["inlineRows"],
            "totalDependencies": metrics["totalRows"],
            "inlineGroups": metrics["inlineGroups"],
            "totalGroups": metrics["totalGroups"],
            "inlinePackages": metrics["inlinePackages"],
            "totalPackages": metrics["totalPackages"],
            "inlineDecisionEvidence": metrics["inlineEvidence"],
            "totalDecisionEvidence": metrics["totalEvidence"],
            "byteLimit": budget,
            "bytes": 0,
            "limitsHit": [],
        }
        base_size = _finalize_byte_count(payload)
        if first_build:
            bytes_forced = base_size > budget
            first_build = False
        if base_size > budget:
            bytes_forced = True
        if bytes_forced:
            limits_hit.append("bytes")
        payload["truncation"]["limitsHit"] = sorted(limits_hit)
        payload["truncation"]["truncated"] = bool(limits_hit)
        final_size = _finalize_byte_count(payload)
        if final_size <= budget:
            return payload

        if not (packages_cap or groups_cap or rows_cap or evidence_cap):
            # Nothing left to clip -- the minimal required payload does not fit.
            from deploom_mcp.blueprint import BlueprintError
            raise BlueprintError(
                "response-too-large",
                f"minimal required response ({final_size} bytes) exceeds the "
                f"{budget}-byte budget; cannot return a truthful compact plan",
            )
        if packages_cap > 0:
            packages_cap = max(0, packages_cap // 2)
        elif groups_cap > 0:
            groups_cap = max(0, groups_cap // 2)
        elif rows_cap > 0:
            rows_cap = max(0, rows_cap // 2)
        else:
            evidence_cap = max(0, evidence_cap // 2)


# Legacy arguments must not be reinterpreted as owner-qualified workspace intent.
_WORKSPACE_FLAT_DEFAULTS = {
    "target_level": "yellow", "min_lag_ok_pct": 80,
    "include_prerelease": False, "registry": None, "use_system_proxy": None,
    "registry_metadata_ttl": 3600.0, "output_dir": None, "exclude": None, "target_mode": "pinned",
    "objective": OBJECTIVES[0], "mutable_packages": None, "approved_version_lines": None,
    "required_packages": None, "exact_targets": None, "draft_max_candidates": 3,
    "previous_evidence_digest": None,
}


def _workspace_mixes_flat_options(arguments: dict) -> bool:
    return (arguments["deadline_seconds"] not in (None, DEFAULT_DEADLINE_SECONDS)
            or any(arguments[key] != value for key, value in _WORKSPACE_FLAT_DEFAULTS.items()))


def get_upgrade_plan(
    *,
    project_path: str,
    target_level: str = "yellow",
    min_lag_ok_pct: int = 80,
    deadline_seconds: Optional[float] = None,
    include_prerelease: bool = False,
    registry: Optional[str] = None,
    use_system_proxy: Optional[bool] = None,
    registry_metadata_ttl: float = 3600.0,
    output_dir: Optional[str] = None,
    exclude: Optional[List[str]] = None,
    target_mode: str = "pinned",
    objective: str = OBJECTIVES[0],
    mutable_packages: Optional[List[str]] = None,
    approved_version_lines: Optional[Dict[str, List[int]]] = None,
    required_packages: Optional[List[str]] = None,
    exact_targets: Optional[Dict[str, str]] = None,
    draft_max_candidates: int = 3,
    previous_evidence_digest: Optional[str] = None,
    workspace_request: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Synchronous variant: run the Stage 1 boundary and return the compact
    protocol. Used by embedding/CLI callers that run outside an event loop;
    the MCP tool itself uses the cancellable async path."""
    if workspace_request is not None:
        if _workspace_mixes_flat_options(locals()):
            return {"ok": False, "error": {"code": "WORKSPACE_MIXED_FLAT_OPTIONS"}}
        if isinstance(workspace_request, dict) and workspace_request.get("responseMode") == "EDITS":
            return asyncio.run(plan_workspace_edits(project_path, workspace_request))
        return asyncio.run(get_workspace_upgrade_plan(project_path, workspace_request))
    error, req = _build_request(
        project_path=project_path,
        target_level=target_level,
        min_lag_ok_pct=min_lag_ok_pct,
        deadline_seconds=deadline_seconds,
        include_prerelease=include_prerelease,
        registry=registry,
        use_system_proxy=use_system_proxy,
        registry_metadata_ttl=registry_metadata_ttl,
        output_dir=output_dir,
        exclude=exclude,
        target_mode=target_mode,
        objective=objective,
        mutable_packages=mutable_packages,
        approved_version_lines=approved_version_lines,
        required_packages=required_packages,
        exact_targets=exact_targets,
        draft_max_candidates=draft_max_candidates,
        previous_evidence_digest=previous_evidence_digest,
    )
    if error is not None:
        return {"ok": False, "error": error}
    assert req is not None
    result = generate_upgrade_blueprint(str(req["purl"]), policy=req["policy"], options=req["options"])
    return _result_from_planning(result, req["policy"])


@server.tool(
    name=TOOL_NAME,
    title="Upgrade plan",
    description=(
        "Plan Node upgrades using pinned Core; never edits the project. Output, state "
        "and metadata cache remain outside it. PLANNING_ONLY/NOT_VERIFIED: PROPOSED "
        "is not installed or runtime-verified. target_mode=pinned|advisory changes "
        "recommendations, never peer/engine guards. Set objective, mutable_packages, "
        "approved_version_lines explicitly. Omit registry to use a supported project route "
        "approved by the MCP host, or pass an explicit registry. Exclusions apply before "
        "planning; other packages remain constraints. required_packages means move, "
        "not exact. For exact stable assignments use objective=explicit-version-targets "
        "with exact_targets; summary.exactTargetPolicy separates feasibility from "
        "final health, shortfall and original blockers; per-row lag proof may be "
        "unavailable. Flat postPlanGoal covers direct declarations. Audit the final lockfile "
        "including transitives before claiming policy success. Use audit_upgrade for standalone Yarn Classic YELLOW. "
        "Inspect decisionCompleteness, decisionEvidence and workspaceCoverage; "
        "read artifacts for missing critical evidence. STOP_BEFORE_INSTALL blocks package "
        "installation and scripts. Reconcile all workspace owners before applying. Unknown security/runtime stays "
        "NOT_VERIFIED. draft_max_candidates bounds search. Omit deadline_seconds to use the host's default "
        "planning budget, or set it to a specific duration. "
        "Act only within existing authority. For bounded npm lock-v3 workspaces, "
        "workspace_request schemaVersion=3 accepts goalKind, scope and registry: each scope row "
        "has selector {name, optional owner/section}, approvedLines and optional exactTarget. "
        "TARGETED_UPGRADE requires at least one exactTarget; MONOREPO_TO_POLICY also needs policy. "
        "Inventory/topology and bounded stable candidates are server-owned. candidateLimit defaults "
        "to 8 (2..32); latest candidates plus an admitted baseline, no global optimality claim. "
        "For one local manifest patch and a short answer, set responseMode=EDITS on v3 "
        "TARGETED_UPGRADE and omit preflight. The patch is bound to the observed inventory. "
        "Optional compactEdits=true in EDITS returns a smaller response when a manifest patch is available. "
        "Optional inspectPackages (1-3 distinct npm names) in EDITS reads local sources for replacement impact "
        "only when authorized. Omit for routine plans. "
        "Optional migrationCard=true in EDITS includes project impact and signed local migration knowledge. "
        "migrationEvidenceMode defaults to CACHE_ONLY. ON_DEMAND can consult bounded official sources for a verified public npm route. "
        "For an explicitly authorized new companion in an existing dependency section, "
        "use operation=ADD on that exact scope row in NATIVE_INTENT with a real upgrade. "
        "If all external upgrades in scope have user-authorized exact pins and native verification is available, "
        "use editsStrategy=NATIVE_INTENT in the v3 TARGETED_UPGRADE EDITS request on a supported npm "
        "package-lock v3, including standalone projects. Each scope row needs selector {owner, section, name}, "
        'approvedLines [major] and exactTarget. Use owner "." for the root. '
        "The host-authorized registry is required. The result is MANIFEST_INTENT_ONLY, with no registry lookup "
        "by default. Native resolution and independent checks are required. "
        "Optional environment accepts node and npm string values. NATIVE_INTENT leaves environment unevaluated. "
        "For one root React or react-dom pin, peerReview={blockedVersions:{}} plus environment.node "
        "requests a read-only peer conflict review instead of a patch. Include known exact exclusions by name. "
        "Ask before expanding scope, including additionalSelectors and repinned ranges. "
        "Replan with reviewInventoryDigest from the review's inventoryDigest. "
        "An offlineReview hint names a host-only trial for grouped pins. Its report grants no consent or edits. "
        "Only after explicit approval of every binding in peerConsentRequest, repeat the same NATIVE_INTENT "
        "request with that object as peerConsent. This stages a manifest proposal only. Check the actual lock. "
        "Omit preflight for planning. Ambiguous modeled scope returns validSelectors. The model fixes held "
        "declarations and lock versions and reports unknown engine facts. "
        "Legacy workspace_request schemaVersion=2 and goalKind=TARGETED_UPGRADE select "
        "exact owner/section/name declarations and finite domains. Supply packuments for "
        "a caller snapshot, or assert the authorized project registry and omit packuments "
        "to collect metadata through Core. With workspace_request, send only project_path "
        "and workspace_request at the top level. Do not send flat objective, target_mode, "
        "exact_targets or registry. The v2 workspace object needs schemaVersion, "
        "goalKind, inventoryDigest, targets, environment and topology. Use topology=null "
        "for the observed lock layout; send observed environment versions when known. "
        "Omit preflight for a pure model; opt in only "
        "when authorized to run isolated lock-only npm. For MONOREPO_TO_POLICY, provide policy "
        "and omit packuments: evidence is collected by Core through the host-configured registry "
        "and permitted exact-version OSV queries. For policy collection or native preflight, "
        "workspace_request.registry may assert the expected HTTPS registry, but must match the "
        "authorized project and host settings. Workspace policy remains planning-only."
    ),
)
async def get_upgrade_plan_tool(
    project_path: str,
    target_level: str = "yellow",
    min_lag_ok_pct: int = 80,
    deadline_seconds: Optional[float] = None,
    include_prerelease: bool = False,
    registry: Optional[str] = None,
    use_system_proxy: Optional[bool] = None,
    registry_metadata_ttl: float = 3600.0,
    output_dir: Optional[str] = None,
    exclude: Optional[List[str]] = None,
    target_mode: str = "pinned",
    objective: str = OBJECTIVES[0],
    mutable_packages: Optional[List[str]] = None,
    approved_version_lines: Optional[Dict[str, List[int]]] = None,
    required_packages: Optional[List[str]] = None,
    exact_targets: Optional[Dict[str, str]] = None,
    draft_max_candidates: int = 3,
    previous_evidence_digest: Optional[str] = None,
    workspace_request: Optional[Dict[str, Any]] = None,
    ctx: Context = None,  # type: ignore[assignment]  # injected by MCPServer
) -> CallToolResult:
    if workspace_request is not None:
        if _workspace_mixes_flat_options(locals()):
            return _result({"ok": False, "error": {"code": "WORKSPACE_MIXED_FLAT_OPTIONS"}})
        if isinstance(workspace_request, dict) and workspace_request.get("responseMode") == "EDITS":
            return _result(await plan_workspace_edits(project_path, workspace_request))
        return _result(await get_workspace_upgrade_plan(project_path, workspace_request))
    error, req = _build_request(
        project_path=project_path,
        target_level=target_level,
        min_lag_ok_pct=min_lag_ok_pct,
        deadline_seconds=deadline_seconds,
        include_prerelease=include_prerelease,
        registry=registry,
        use_system_proxy=use_system_proxy,
        registry_metadata_ttl=registry_metadata_ttl,
        output_dir=output_dir,
        exclude=exclude,
        target_mode=target_mode,
        objective=objective,
        mutable_packages=mutable_packages,
        approved_version_lines=approved_version_lines,
        required_packages=required_packages,
        exact_targets=exact_targets,
        draft_max_candidates=draft_max_candidates,
        previous_evidence_digest=previous_evidence_digest,
    )
    if error is not None:
        return _result({"ok": False, "error": error})
    assert req is not None
    # Cancellable: server shutdown / client disconnect cancels this await, and
    # generate_upgrade_blueprint_async kills the whole child process tree first.
    result = await generate_upgrade_blueprint_async(
        str(req["purl"]), policy=req["policy"], options=req["options"]
    )
    return _result(_result_from_planning(result, req["policy"]))



@server.tool(
    name="audit_upgrade",
    title="Check Yarn Classic YELLOW and scope the next upgrade plan",
    description=(
        "After a lock refresh, check one standalone Yarn Classic project. Fixed YELLOW: 80% of "
        "direct declarations within 12 months, no Critical and at most one High package. "
        "source=live sends inventory and metadata requests to a host-approved registry. "
        "source=snapshot reads host-pinned Core evidence offline and retains its original age. "
        "Pass only previously authorized approved_version_lines. Set allow_latest_in_approved_lines=true "
        "only for packages authorized to move to the latest compatible version, never holds or exact pins. "
        "On FAIL prefer plan_parent_group for followup.sharedFindings. Otherwise inspect followup.nextCall "
        "and call get_upgrade_plan within existing authority. Use verify_parent_upgrade on an isolated "
        "single-parent trial before editing the project. Re-audit the resulting lockfile. "
        "Never install on STOP_BEFORE_INSTALL. UNKNOWN or a snapshot is not fresh live verification."
    ),
    annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=True),
)
async def audit_upgrade_tool(project_path: str, registry: str, source: Literal["live", "snapshot"],
                             approved_version_lines: Optional[Dict[str, List[int]]] = None,
                             deadline_seconds: float = 180,
                             allow_latest_in_approved_lines: bool = False) -> CallToolResult:
    from deploom_mcp.post_upgrade import audit_upgrade
    return _result(await audit_upgrade(project_path, registry, source, approved_version_lines, deadline_seconds,
                                       allow_latest_in_approved_lines=allow_latest_in_approved_lines))


@server.tool(
    name="plan_parent_group",
    title="Choose compatible versions for all parents of a shared Yarn Classic finding",
    description=(
        "Use an audited High/Critical package name as finding. Give actual node_version and approved "
        "major lines for its direct parents and permitted companions. Uses the last 24h of get_upgrade_plan "
        "metadata in the host cache. Unlisted packages stay fixed. Only explicitly approved dev removals "
        "and exact dev_additions are allowed. Z3 proposals are planning only. Use verify_parent_group "
        "on a separately resolved copy. Live audit sends inventory and metadata to the authorized registry."
    ),
    annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=True),
)
async def plan_parent_group_tool(project_path: str, finding: str, registry: str, source: Literal["live", "snapshot"],
                                 node_version: str, approved_version_lines: Dict[str, List[int]],
                                 approved_dev_removals: Optional[List[str]] = None,
                                 dev_additions: Optional[Dict[str, str]] = None,
                                 deadline_seconds: float = 180) -> CallToolResult:
    from deploom_mcp.parent_group import plan_parent_group
    return _result(await plan_parent_group(project_path, finding, registry, source, node_version,
                                           approved_version_lines, approved_dev_removals, dev_additions, deadline_seconds))


@server.tool(
    name="verify_parent_group",
    title="Verify a joint Yarn Classic parent upgrade in an isolated copy",
    description=(
        "Compare two audits after a group trial. Reuse the approved plan's finding, updates, removals "
        "and devAdditions (as dev_additions). Check targetStatus, remaining paths, new risks and candidate.status "
        "separately. Live sends both inventories. Snapshot requires two pinned reports. No edits or runtime proof."
    ),
    annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=True),
)
async def verify_parent_group_tool(project_path: str, candidate_project_path: str, finding: str,
                                   updates: Dict[str, str], removals: List[str], dev_additions: Dict[str, str],
                                   registry: str, source: Literal["live", "snapshot"],
                                   deadline_seconds: float = 180,
                                   expected_source_input_sha256: Optional[str] = None) -> CallToolResult:
    from deploom_mcp.parent_trial import verify_parent_group
    return _result(await verify_parent_group(project_path, candidate_project_path, finding, updates, removals,
                                             dev_additions, registry, source, deadline_seconds,
                                             expected_source_input_sha256))


@server.tool(
    name="verify_parent_upgrade",
    title="Compare transitive findings before applying a Yarn Classic parent upgrade",
    description=(
        "Compare two standalone Yarn Classic projects using independent YELLOW audits. "
        "In an isolated copy pin exactly one direct parent to target_version and refresh yarn.lock "
        "with the approved resolver and scripts disabled. Leave the source untouched. "
        "source=live sends both inventories and publish queries to the approved HTTPS registry. "
        "source=snapshot needs separate host-pinned baseline and candidate evidence. "
        "deadline_seconds applies per audit. Check each affected package, other parents, new risks "
        "and candidate.status separately. No installation, runtime proof or application authority."
    ),
    annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=True),
)
async def verify_parent_upgrade_tool(project_path: str, candidate_project_path: str, parent: str,
                                     target_version: str, registry: str, source: Literal["live", "snapshot"],
                                     deadline_seconds: float = 180) -> CallToolResult:
    from deploom_mcp.parent_trial import verify_parent_upgrade
    return _result(await verify_parent_upgrade(project_path, candidate_project_path, parent, target_version,
                                               registry, source, deadline_seconds))


@server.tool(
    name="evaluate_assignment",
    title="Evaluate alternative dependency assignment",
    description=(
        "Inspect an exact-version candidate assignment against a previously "
        "published full Upgrade Blueprint. Checks recorded decision authority, "
        "mutable/excluded declarations, approved major lines, source drift, "
        "known published blockers (including final health-policy failures even when a version is PROPOSED), and pinned replan requirements. "
        "Keys may be package names or declarationIds; unspecified rows keep the "
        "published selected/current version. This is NOT a fresh Z3 solver, "
        "peer registry check, installed-tree audit or security/policy certification. "
        "An alternative remains UNKNOWN until independently verified. "
        "Pass the absolute path from get_upgrade_plan.artifacts.blueprint."
    ),
    annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=False),
)
async def evaluate_assignment_tool(
    blueprint_path: str,
    assignment: Dict[str, str],
    expected_decision_digest: Optional[str] = None,
) -> CallToolResult:
    return _result(evaluate_assignment(
        blueprint_path=blueprint_path,
        assignment=assignment,
        expected_decision_digest=expected_decision_digest,
    ))


@server.tool(
    name="explain_conflict",
    title="Explain a published dependency constraint",
    description=(
        "Explain a known conflict, blocked target or missing evidence in a "
        "full published Upgrade Blueprint. Optionally filter by package; "
        "returns typed original reason, lifecycle, package/project scope, "
        "JSON evidence pointer, next action and recorded solver components. "
        "Does not reconstruct the solver model, invent an alternative, "
        "replan, install or verify runtime/security. No documented conflict "
        "does not imply compatibility. Pass the absolute path from "
        "get_upgrade_plan.artifacts.blueprint."
    ),
    annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=False),
)
async def explain_conflict_tool(
    blueprint_path: str,
    package: Optional[str] = None,
    expected_decision_digest: Optional[str] = None,
    max_items: int = 20,
) -> CallToolResult:
    return _result(explain_conflict(
        blueprint_path=blueprint_path,
        package=package,
        expected_decision_digest=expected_decision_digest,
        max_items=max_items,
    ))


# Validate in the handler. SDK validation errors can echo the original diagnostic.
_FailurePhase = Annotated[Any, WithJsonSchema({
    "type": "string", "enum": ["install", "build", "test", "lint", "typecheck"],
})]
_FailureSymptom = Annotated[Any, WithJsonSchema({"type": "string", "minLength": 1, "maxLength": 240})]
_TypecheckLogs = Annotated[Any, WithJsonSchema({
    "type": "object", "additionalProperties": False, "required": ["directory", "baselineExit", "candidateExit"],
    "properties": {"directory": {"type": "string", "maxLength": 1024},
                   "baselineRoot": {"type": "string", "maxLength": 1024},
                   "candidateRoot": {"type": "string", "maxLength": 1024},
                   "baselineExit": {"type": "integer", "enum": [0, 1, 2]},
                   "candidateExit": {"type": "integer", "enum": [0, 1, 2]}},
})]
_FailureTransitions = Annotated[Any, WithJsonSchema({
    "type": "array", "maxItems": 8, "items": {
        "type": "object", "additionalProperties": False,
        "required": ["package", "from_version", "to_version", "package_manager"],
        "properties": {key: {"type": "string", "maxLength": 180} for key in
                       ("package", "from_version", "to_version", "package_manager")},
    },
})]


@server.tool(
    name="diagnose_upgrade_failure",
    title="Check an upgrade failure against local migration knowledge",
    description=(
        "Provide phase and symptom (a diagnostic code or one sanitized line only, never raw logs, "
        "paths or credentials in symptom). For typecheck only, instead of symptom and transitions, "
        "use typecheck_logs with an authorized absolute local directory containing complete UTF-8 "
        "baseline.log and candidate.log (tsc --pretty false) and both exit codes for grouped changes. "
        "Optionally send up to eight exact transitions with symptom. Returns hypotheses, "
        "checks and possible plan adjustments with local evidence references. Does not grant approval, "
        "modify files, run checks or access the network."
    ),
    annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=False),
)
async def diagnose_upgrade_failure_tool(
    phase: _FailurePhase = None, symptom: _FailureSymptom = None, transitions: _FailureTransitions = None,
    typecheck_logs: _TypecheckLogs = None,
) -> CallToolResult:
    if typecheck_logs is not None:
        from deploom_mcp.typecheck_comparison import local_comparison

        if phase != "typecheck" or symptom is not None or transitions is not None:
            return _result({"ok": False, "error": {"code": "INVALID_TYPECHECK_COMBINATION"}})
        return _result(await asyncio.to_thread(local_comparison, typecheck_logs))
    from deploom_mcp.failure_diagnosis import diagnose_upgrade_failure
    from deploom_mcp.shared_records import directory

    return _result(await asyncio.to_thread(diagnose_upgrade_failure, directory(), phase, symptom,
                                           transitions=transitions))


@server.tool(
    name="get_shared_migration_knowledge_batch",
    title="Read signed migration knowledge for an approved batch",
    description=(
        "Read-only local lookup for 1-32 exact dependency transitions. "
        "Private scopes require a host-configured signed local snapshot. "
        "Returns source-backed breaking changes, codemod guidance, incompatibilities, "
        "playbooks and failure modes, with negative controls and exact-vs-candidate "
        "strength, distinct recommendation counts, ranking reasons and snapshot-bound evidence pages. "
        "Large batches include a summary for each match. Fetch a record by recordId, the row query, and its pinned "
        "snapshot (row override or batch schema/revision/sha256). Optional project_path observes manager and signed typed conditions "
        "with bounded local AST/config/lock inspection; missing and dynamic inputs remain UNKNOWN. "
        "No network, execution, solver changes, user-data upload or cache refresh. "
        "Provide each item with package, from_version, to_version and package_manager."
    ),
    annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=False),
)
async def get_shared_migration_knowledge_batch_tool(
    transitions: list[dict[str, str]],
    project_path: Optional[str] = None,
) -> CallToolResult:
    from deploom_mcp.shared_records import directory
    from deploom_mcp.shared_knowledge_batch import MAX_BATCH_BYTES, compact_tool_payload, lookup_batch

    payload = await asyncio.to_thread(lookup_batch, directory(), transitions, project_path=project_path)
    def fits(value):
        # Allow space for the JSON-RPC envelope around both MCP result representations.
        return len(_result(value).model_dump_json(by_alias=True, exclude_none=True).encode("utf-8")) <= MAX_BATCH_BYTES - 128
    return _result(compact_tool_payload(payload, fits))


@server.tool(
    name="get_shared_migration_evidence",
    title="Read source-backed collective migration knowledge",
    description=("Inspect locally verified migration records with their signed evidence and missing-data limits. "
                 "Copy evidenceRequest from the batch; select record_id or recommendation_id, or page with offset. "
                 "The schema/revision/SHA pin rejects a changed snapshot instead of silently switching editions. "
                 "No URL fetching, fixture execution, installation or refresh. All guidance remains ADVISORY_ONLY."),
    annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=False),
)
async def get_shared_migration_evidence_tool(
    package: str, from_version: str, to_version: str, package_manager: str = "npm",
    record_id: Optional[str] = None, recommendation_id: Optional[str] = None,
    snapshot_schema: Optional[int] = None, snapshot_revision: Optional[int] = None,
    snapshot_sha256: Optional[str] = None, offset: int = 0, limit: int = 4,
    project_path: Optional[str] = None,
) -> CallToolResult:
    from deploom_mcp.shared_records import directory
    from deploom_mcp.shared_knowledge_evidence import lookup_evidence
    return _result(await asyncio.to_thread(
        lookup_evidence, directory(), package, from_version, to_version,
        package_manager=package_manager, record_id=record_id, recommendation_id=recommendation_id,
        snapshot_schema=snapshot_schema, snapshot_revision=snapshot_revision,
        snapshot_sha256=snapshot_sha256, offset=offset, limit=limit, project_path=project_path))


@server.tool(
    name="get_installed_state",
    title="Inspect installed runtime and local data readiness",
    description=("Read actual MCP/Core/Skill provenance and reverify local OSV and signed knowledge. "
                 "Separate usable local snapshots, the last refresh attempt, and unobserved publisher state. "
                 "Optionally diagnose one exact package transition using the ordinary local batch reader. "
                 "No project-file input, network, installation, cache refresh or configuration changes."),
    annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=False),
)
async def get_installed_state_tool(package: Optional[str] = None, from_version: Optional[str] = None,
                                   to_version: Optional[str] = None, package_manager: str = "npm") -> CallToolResult:
    from deploom_mcp.installed_diagnostics import get_installed_state
    query = None if all(value is None for value in (package, from_version, to_version)) else {
        "package": package, "from_version": from_version, "to_version": to_version,
        "package_manager": package_manager}
    return _result(await asyncio.to_thread(get_installed_state, knowledge_query=query))


@server.tool(
    name="get_project_capabilities",
    title="Discover project planning and verification routes",
    description=("Read one explicit project root to identify npm/Yarn, lock and workspace support, "
                 "inventory binding and missing host configuration. No network, subprocess or project writes. "
                 "Configuration presence is not validated authorization; discovery grants no execution rights. "
                 "Use exactPinRoute when the user has authorized all exact pins and its other conditions apply. "
                 "Use nextAction for general planning."),
    annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=False),
)
async def get_project_capabilities_tool(project_path: str) -> CallToolResult:
    from deploom_mcp.project_capabilities import get_project_capabilities
    result = await asyncio.to_thread(get_project_capabilities, project_path)
    if server.pilot_project is not None and result.get("ok"):
        result.pop("installedState", None)
        result.pop("exactPinRoute", None)
        result.pop("exactPinBlocker", None)
        result["routes"] = [route for route in result["routes"] if route["tool"] == TOOL_NAME]
        result["supportedGoalKinds"] = ["DEPENDENCY_HEALTH_PLAN"]
    return _result(result)


class WorkspaceModelEnvironment(TypedDict, total=False):
    node: str
    npm: str


class WorkspaceModelSelector(TypedDict):
    owner: str
    section: Literal["dependencies", "devDependencies", "optionalDependencies"]
    name: str


class WorkspaceModelTarget(TypedDict):
    selector: WorkspaceModelSelector
    approvedLines: list[int]
    versions: list[str]
    exactTarget: str | None


@server.tool(
    name="model_workspace_upgrade_v1",
    title="Plan npm workspace versions without preflight",
    description=(
        "Read-only dependency modeling on the observed npm lock-v3 layout. Supply the current inventory digest "
        "and exact host-approved HTTPS registry. For MONOREPO_TO_POLICY supply a policy and use empty targets "
        "to review held versions. Security evidence for this tool is registry-only. For TARGETED_UPGRADE select "
        "owner, section and name and supply approved major lines, finite candidate versions and exactTarget "
        "or null for each target. Supply observed Node and npm versions when known. "
        "Does not run preflight, install, audit or edit the project. Only requests metadata or advisories "
        "from the configured registry. All results are PLANNING_ONLY and NOT_VERIFIED."
    ),
    annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=True),
)
async def model_workspace_upgrade_tool(
    project_path: str,
    goal_kind: Literal["MONOREPO_TO_POLICY", "TARGETED_UPGRADE"],
    inventory_digest: str,
    registry: str,
    environment: WorkspaceModelEnvironment,
    targets: list[WorkspaceModelTarget],
    policy: dict | None = None,
) -> CallToolResult:
    request = {"schemaVersion": 2, "goalKind": goal_kind, "inventoryDigest": inventory_digest,
               "registry": registry, "environment": environment, "topology": None, "targets": targets}
    if goal_kind == "MONOREPO_TO_POLICY" and policy is not None:
        request["policy"] = {"securityEvidenceMode": "REGISTRY_ONLY", **policy}
    elif policy is not None:
        return _result({"ok": False, "error": {"code": "WORKSPACE_MODEL_ONLY_TARGET_POLICY_UNSUPPORTED"}})
    return _result(await get_workspace_upgrade_plan(project_path, request, model_only=True))


@server.tool(
    name="get_workspace_plan_details",
    title="Read scoped workspace plan evidence",
    description=(
        "Read an owner/section page from an issued workspace plan capability. Supply the exact planId, "
        "requestId, candidateId (nullable) and snapshotSha256 from get_upgrade_plan. Reads only selected "
        "declarations in that scope. External rule endpoints are redacted. Native status and command "
        "digests are shared plan evidence. Handles expire or are evicted; no path reads, solver or npm run."
    ),
    annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=False),
)
async def get_workspace_plan_details_tool(
    plan_id: str, request_id: str, candidate_id: str | None, snapshot_sha256: str,
    owner: str, section: Literal["dependencies", "devDependencies", "optionalDependencies"],
    offset: Annotated[int, Field(strict=True, ge=0, le=64)] = 0,
    limit: Annotated[int, Field(strict=True, ge=1, le=16)] = 8,
) -> CallToolResult:
    return _result(get_workspace_plan_details(
        plan_id=plan_id, request_id=request_id, candidate_id=candidate_id, snapshot_sha256=snapshot_sha256,
        owner=owner, section=section, offset=offset, limit=limit,
    ))


def _result(payload: Dict[str, Any]) -> CallToolResult:
    is_error = not bool(payload.get("ok"))
    return CallToolResult(
        content=[TextContent(type="text", text=_wire_json(payload))],
        isError=is_error,
        structuredContent=payload,
    )


register_goal_tools(server, _result)
register_workspace_tools(server, _result)


def main() -> int:
    import argparse

    parser = argparse.ArgumentParser(description="DepLoom MCP server")
    parser.add_argument("--transport", choices=("stdio", "streamable-http"), default="stdio")
    parser.add_argument("--host", default="127.0.0.1", help="HTTP listen address")
    parser.add_argument("--port", type=int, default=8000, help="HTTP listen port")
    parser.add_argument("--allowed-host", action="append", default=[], help="Allowed HTTP Host header; repeat as needed")
    parser.add_argument("--allowed-origin", action="append", default=[], help="Allowed HTTP Origin header; repeat as needed")
    parser.add_argument("--pilot-project", type=Path, help="Serve flat planning for one standalone project over HTTP")
    args = parser.parse_args()
    if os.environ.get("DEPLOOM_MCP_LOCAL_CACHE_ONLY") == "1":
        os.environ["DEPLOOM_MCP_MIGRATION_OFFLINE"] = "1"
    if not 1 <= args.port <= 65535:
        parser.error("--port must be between 1 and 65535")
    if args.transport == "stdio":
        if args.allowed_host or args.allowed_origin or args.pilot_project is not None:
            parser.error("HTTP security options require --transport streamable-http")
        from deploom_mcp.shared_records import start_refresh
        start_refresh()
        server.run(transport="stdio")
    else:
        if args.allowed_origin and not args.allowed_host:
            parser.error("--allowed-origin requires at least one --allowed-host")
        if args.pilot_project is not None:
            from deploom_mcp.project_capabilities import get_project_capabilities

            if not args.pilot_project.is_absolute():
                parser.error("--pilot-project requires an absolute path")
            if not external_network_evidence_disabled():
                parser.error("--pilot-project requires DEPLOOM_MCP_DISABLE_EXTERNAL_EVIDENCE=1")
            try:
                project = args.pilot_project.resolve(strict=True)
                capabilities = get_project_capabilities(str(project))
                if capabilities.get("workspaceKind") != "STANDALONE":
                    parser.error("--pilot-project requires a supported standalone project with a lockfile")
                if planning_registry(project, None) is None:
                    parser.error("--pilot-project requires DEPLOOM_MCP_ALLOWED_PROJECT_REGISTRY")
                if not os.environ.get("DEPLOOM_MCP_STATE_DIR") or resolve_output_outside(project, _state_dir()) is None:
                    parser.error("--pilot-project requires a separate DEPLOOM_MCP_STATE_DIR")
                _state_dir().mkdir(parents=True, exist_ok=True)
            except (AuditError, OSError, ValueError):
                parser.error("--pilot-project could not bind the project, registry or state directory")
            server.pilot_project = project
            server.pilot_input_digest = capabilities["inputDigest"]

        from mcp.server.transport_security import TransportSecuritySettings
        security = TransportSecuritySettings(
            allowed_hosts=args.allowed_host or ["127.0.0.1:*", "localhost:*", "[::1]:*"],
            allowed_origins=args.allowed_origin if args.allowed_host else [
                "http://127.0.0.1:*", "http://localhost:*", "http://[::1]:*"
            ],
        )
        server.run(transport="streamable-http", host=args.host, port=args.port, transport_security=security)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
