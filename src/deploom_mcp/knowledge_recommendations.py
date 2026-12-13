"""Deterministic advisory recommendation identity and presentation.

Only verbatim signed facts participate in grouping. In particular, exact
conditions retain any joint migration graph; no language similarity or package
name heuristic merges recommendations. This identity is shared with the
publisher coverage-map metric (recommendation-identity.v1).
"""
from __future__ import annotations

import hashlib
import json

from .knowledge_recipient import source_condition

EVIDENCE_ORDER = {level: index for index, level in enumerate((
    "fixture-behavior", "typecheck", "module-load", "source-inspection", "source-pinned-metadata", "UNKNOWN"))}
MATCH_ORDER = {"verified-exact-transition": 0, "major-line-candidate": 1,
               "intermediate-transition-candidate": 2}


def recommendation_identity(record):
    return {"schema": 2 if "applicability" in record else 1,
            **({"predicateContract": record["applicability"]} if "applicability" in record else {}),
            "package": record["package"], "kind": record["kind"],
            "verifiedTransitions": sorted(record["verifiedTransitions"], key=lambda item: (item["from"], item["to"])),
            "packageManagers": sorted(record["packageManagers"]),
            "conditions": list(record["conditions"]) if "applicability" in record else sorted(record["conditions"]),
            "actions": record["actions"], "verification": record["verification"]}


def recommendation_id(record):
    raw = json.dumps(recommendation_identity(record), sort_keys=True,
                     separators=(",", ":"), ensure_ascii=True).encode("utf-8")
    return "rec-" + hashlib.sha256(raw).hexdigest()


def condition_id(text):
    return "condition-" + hashlib.sha256(text.encode("utf-8")).hexdigest()


def rank(card):
    tested = card["testedTransition"]
    return (MATCH_ORDER[card["matchStrength"]], card["applicability"]["status"] != "APPLICABLE",
            EVIDENCE_ORDER[card["evidenceScope"]["level"]],
            tuple(int(part) for part in tested["to"].split("-", 1)[0].split(".")),
            tested["from"], tested["to"], card["kind"], card["recommendationId"], card["recordId"])


def project_observation(project_path):
    if project_path is None:
        return {"status": "NOT_REQUESTED"}
    from .project_capabilities import get_project_capabilities
    observed = get_project_capabilities(project_path)
    if not observed.get("ok"):
        return {"status": "UNAVAILABLE", "reason": observed.get("error", {}).get("code", "UNKNOWN")}
    return {"status": "OBSERVED", "manager": "yarn" if observed["manager"].startswith("yarn-") else observed["manager"],
            "managerMode": observed["manager"],
            "inputDigest": observed["inputDigest"],
            "workspaceKind": observed["workspaceKind"],
            "continuity": observed["sourceContinuity"]}


def applicability(card, query, observation):
    # The query match is a retrieval fact, deliberately separate from the
    # evidence level and observations of the recipient's actual inputs.
    confirmed, contradicted = [], []
    unknown = [{"conditionIndex": index} for index in range(len(card["conditions"]))]
    manager = {"conditionId": "package-manager", "expected": card["packageManagers"]}
    observed_manager = observation.get("manager")
    if observation.get("status") == "OBSERVED" and isinstance(observed_manager, str) and observed_manager.strip():
        basis = observation.get("managerBasis", "LOCAL_PROJECT_CAPABILITIES")
        manager.update(observed=observed_manager, inputDigest=observation.get("inputDigest"), basis=basis)
        (confirmed if observed_manager in card["packageManagers"] else contradicted).append(manager)
        if observed_manager != query["package_manager"]:
            contradicted.append({"conditionId": "query-manager", "expected": query["package_manager"],
                                 "observed": observed_manager, "basis": basis})
    else:
        hint = observation.get("_lockHints", {}).get(query["package"])
        if hint and hint[0] != query["package_manager"]:
            contradicted.append({"conditionId": "query-manager", "expected": query["package_manager"],
                                 "observed": hint[0], "basis": "LOCAL_LOCK_SELECTOR_ONLY",
                                 "nextCheck": f"Repeat the query with {hint[0]} from the recipient lock."})
        else:
            unknown.append({**manager, "reason": "PROJECT_MANAGER_NOT_OBSERVED"})
    typed = []
    if card.get("predicateContract"):
        from .knowledge_predicates import evaluate
        typed = [evaluate(predicate, observation, card["package"])
                 for predicate in card["predicateContract"]["predicates"]]
        covered = {row["conditionIndex"] for row in typed}
        # Auxiliary observations (such as a missing recipient manager) are not
        # narrative conditions and cannot be discharged by a condition index.
        unknown = [row for row in unknown if row.get("conditionIndex") not in covered]
        for row in typed:
            {"APPLICABLE": confirmed, "NOT_APPLICABLE": contradicted, "UNKNOWN": unknown}[row["status"]].append(row)
        # A lexical import can establish a static fact without proving that its
        # file is the application's active setup/configuration entry point.
        # Even if another predicate shares that index, a signed partial marker
        # keeps the unmodelled remainder visible exactly once.
        for index in sorted({row["conditionIndex"] for row in typed if row.get("coverage") == "PARTIAL"}):
            unknown.append({"conditionIndex": index, "status": "UNKNOWN",
                            "reason": "PARTIAL_NARRATIVE_COVERAGE",
                            "nextCheck": f"Verify the remaining premise of condition {index + 1} in the receiving project: "
                                         + card["verification"][0]})
        if (card["matchStrength"] != "verified-exact-transition"
                or card["testedTransition"] != {"from": query["from_version"], "to": query["to_version"]}):
            unknown.append({"conditionId": "transition", "reason": "TYPED_PREDICATES_REQUIRE_EXACT_TESTED_TRANSITION",
                            "nextCheck": f"Verify {query['package']} {query['from_version']} to {query['to_version']} "
                                         "on the recipient before applying this donor recipe."})
        if (query["package_manager"] == "yarn"
                and card.get("evidence", {}).get("claim", {}).get("check") in {"install", "peer-compatibility"}
                and not any(rule["kind"] == "PACKAGE_MANAGER"
                            and set(rule.get("modes", ())) & {"yarn-classic", "yarn-berry-pnp", "yarn-berry-node-modules"}
                            and "yarn-berry" not in rule["modes"]
                            for rule in card["predicateContract"]["predicates"])):
            unknown.append({"conditionId": "install-profile", "reason": "SIGNED_YARN_INSTALL_PROFILE_UNOBSERVED",
                            "nextCheck": "Verify the exact Yarn Classic, Berry node-modules or Berry PnP profile "
                                         "in the donor fixture and receiving project."})
    if observation.get("status") == "OBSERVED" and "dependencies" in observation:
        source = source_condition(query, observation)
        if typed or source["status"] == "NOT_APPLICABLE":
            {"APPLICABLE": confirmed, "NOT_APPLICABLE": contradicted, "UNKNOWN": unknown}[source["status"]].append(source)
    status = "NOT_APPLICABLE" if contradicted else "UNKNOWN" if unknown or not typed else "APPLICABLE"
    next_check = next((row["nextCheck"] for row in contradicted + unknown if "nextCheck" in row), card["verification"][0])
    if status == "UNKNOWN" and observation.get("status") != "OBSERVED":
        next_check = next((row["nextCheck"] for row in typed if row["kind"] == "PACKAGE_MANAGER"), next_check)
    return {"status": status,
            "confirmedConditions": confirmed, "unknownConditions": unknown,
            "semanticConditionsReason": "DECLARATIVE_STATIC_PREDICATES_ONLY" if typed else "SEMANTIC_CONDITION_NOT_MACHINE_VERIFIED",
            **({"predicateResults": typed, "predicateAuthority": "SIGNED_RECORD_DECLARATION",
                "scope": "BOUNDED_HOST_OBSERVATIONS_NOT_RECIPIENT_ACCEPTANCE"} if typed else {}),
            "contradictedConditions": contradicted,
            "queryMatch": {"strength": card["matchStrength"],
                           "requested": {"from": query["from_version"], "to": query["to_version"]},
                           "tested": card["testedTransition"],
                           "manager": query["package_manager"]},
            "nextProjectCheck": next_check,
            "requiresProjectVerification": True}
