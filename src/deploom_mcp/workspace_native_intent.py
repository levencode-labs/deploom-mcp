"""Snapshot-bound manifest intent for explicitly authorized npm upgrades."""
from __future__ import annotations

import base64
import binascii
from hashlib import sha256
import json
import os
import re
import sys
from pathlib import Path

from semantic_version import NpmSpec, Version

from deploom_mcp.dependency_audit import AuditError
from deploom_mcp.goal_contract import GoalContractError, canonical_digest
from deploom_mcp.migration_release import public_npm_integrity
from deploom_mcp.workspace_goal_request import validate_goal_request
from deploom_mcp.workspace_inventory import ManifestBlocker, observe_npm_workspace
from deploom_mcp.workspace_overrides import classify_overrides
from deploom_mcp.workspace_peer_consent import review_bindings
from deploom_mcp.workspace_plan_details import root_peer_evidence
from deploom_mcp.workspace_plan_snapshot import _requested_registry, _workspace_registry


_PUBLIC_REGISTRY = "https://registry.npmjs.org"
_PACKAGE_NAME = re.compile(r"(?:@[a-z0-9][a-z0-9._-]*/)?[a-z0-9][a-z0-9._-]*")


def _baseline_version(record, name, declared, target, registry):
    if (record.get("link") or record.get("optional") or record.get("name", name) != name):
        raise GoalContractError("NATIVE_INTENT_BASELINE_UNPROVEN")
    version = record.get("version")
    try:
        current = Version(version)
        if current.prerelease or current.build or not NpmSpec(declared).match(current):
            raise ValueError
    except (TypeError, ValueError):
        raise GoalContractError("NATIVE_INTENT_BASELINE_UNPROVEN") from None
    if Version(target) < current or declared == target:
        raise GoalContractError("NATIVE_INTENT_REQUIRES_UPGRADE")
    integrity = record.get("integrity")
    filename = f"{name.rsplit('/', 1)[-1]}-{version}.tgz"
    registries = (registry, _PUBLIC_REGISTRY)
    resolved = record.get("resolved")
    if (not isinstance(integrity, str) or not integrity.startswith("sha512-")
            or not isinstance(resolved, str)
            or resolved not in {f"{base}/{name}/-/{filename}" for base in registries}):
        raise GoalContractError("NATIVE_INTENT_BASELINE_ARTIFACT_UNPROVEN")
    try:
        if len(base64.b64decode(integrity[7:], validate=True)) != 64:
            raise ValueError
    except (ValueError, binascii.Error):
        raise GoalContractError("NATIVE_INTENT_BASELINE_ARTIFACT_UNPROVEN") from None
    return version


def prepare_native_intent(project, request, resolution_slots, *, render, save, root_peer_checker=None,
                          lock_edges=None, peer_evidence=None, trial=None, prepare_trial=None):
    goal = {key: value for key, value in request.items()
            if key not in {"responseMode", "migrationCard", "compactEdits", "editsStrategy", "migrationEvidenceMode",
                           "peerReview", "reviewInventoryDigest", "peerConsent"}}
    validate_goal_request(goal, allow_additions=True)
    if "candidateLimit" in goal:
        raise GoalContractError("NATIVE_INTENT_REQUIRES_EXACT_TARGETS")
    if "environment" in goal:
        environment = goal["environment"]
        if (not isinstance(environment, dict) or environment.keys() - {"node", "npm"}
                or any(not isinstance(value, str) for value in environment.values())):
            return {"ok": False, "error": {
                "code": "INVALID_WORKSPACE_PLAN_REQUEST",
                "field": "workspace_request.environment",
                "message": "Use only node and npm string values, or omit environment for NATIVE_INTENT.",
            }}
    if "peerReview" in request and ("reviewInventoryDigest" in request or request.get("migrationCard")):
        raise GoalContractError("PEER_REVIEW_REQUIRES_SEPARATE_REQUEST")
    if "peerConsent" in request and ("peerReview" in request or not isinstance(request["peerConsent"], dict)):
        raise GoalContractError("INVALID_PEER_CONSENT")
    targets = {}
    for index, row in enumerate(goal["scope"]):
        selector = row["selector"]
        if "owner" not in selector:
            return {"ok": False, "error": {
                "code": "NATIVE_INTENT_REQUIRES_EXACT_TARGETS",
                "field": f"workspace_request.scope[{index}].selector.owner",
                "message": 'Use owner "." for the root or a workspace-relative owner path.',
            }}
        version = row.get("exactTarget")
        if selector.get("section") not in {"dependencies", "devDependencies"} or version is None:
            raise GoalContractError("NATIVE_INTENT_REQUIRES_EXACT_TARGETS")
        key = tuple(selector[field] for field in ("owner", "section", "name"))
        if key in targets:
            raise GoalContractError("DUPLICATE_WORKSPACE_SELECTOR")
        adding = row.get("operation") == "ADD"
        if adding and not _PACKAGE_NAME.fullmatch(selector["name"]):
            raise GoalContractError("INVALID_WORKSPACE_SELECTOR")
        targets[key] = (version, adding)
    requested = _requested_registry(goal, online_metadata=True)
    configured = os.environ.get("DEPLOOM_WORKSPACE_NPM_REGISTRY")
    # Baseline binding is local. Optional reference retrieval follows the completed proposal.
    if configured is None and requested == _PUBLIC_REGISTRY:
        configured = _PUBLIC_REGISTRY
    if not configured:
        raise GoalContractError("WORKSPACE_REQUEST_REGISTRY_NOT_AUTHORIZED")
    def bind(digest, declarations, packages, inputs):
        if "reviewInventoryDigest" in request and request["reviewInventoryDigest"] != digest:
            raise GoalContractError("STALE_WORKSPACE_INVENTORY")
        lock_sha = sha256(inputs["package-lock.json"]).hexdigest() if request.get("migrationCard") else None
        try:
            registry = _workspace_registry(configured, inputs, requested, native_intent=True)
        except AuditError:
            raise GoalContractError("WORKSPACE_REQUEST_REGISTRY_NOT_AUTHORIZED") from None
        manifests = {path: json.loads(raw.decode("utf-8-sig"))
                     for path, raw in inputs.items() if path.endswith("package.json")}
        standalone = "workspaces" not in manifests["package.json"]
        names = {name for _, _, name in targets}
        # Only one install slot exists for each root name, across all install sections.
        root_names = [name for owner, _, name in targets if owner == "."]
        for name in root_names:
            if (root_names.count(name) != 1
                    or sum(name in manifests["package.json"].get(section, {}) for section in
                           ("dependencies", "devDependencies", "optionalDependencies")) > 1):
                raise ManifestBlocker("NATIVE_INTENT_AMBIGUOUS_ROOT_TARGET", package=name[:214])
        context = {}
        baseline_manifest = manifests["package.json"]
        if trial is not None and prepare_trial is not None:
            if not standalone:
                raise GoalContractError("TRIAL_STANDALONE_REQUIRED")
            packages, baseline_manifest = prepare_trial(inputs, packages, baseline_manifest, names, registry)
        if standalone:
            overrides = classify_overrides(baseline_manifest, names)
            if overrides and overrides["status"] == "BLOCKED":
                raise ManifestBlocker("NATIVE_INTENT_OVERRIDES_UNSUPPORTED", overrideReview=overrides)
            if overrides:
                context["overrideReview"] = overrides
            held_inputs = []
            for entry in declarations:
                if "heldKind" not in entry:
                    continue
                if entry["name"] in names:
                    raise ManifestBlocker("NATIVE_INTENT_HELD_SPEC", package=entry["name"],
                                          section=entry["section"], kind=entry["heldKind"])
                held_inputs.append({"package": entry["name"], "kind": entry["heldKind"]})
            if held_inputs:
                context.update(heldInputs=held_inputs[:16], heldInputCount=len(held_inputs))
            if context and "peerReview" in request:
                raise GoalContractError("PEER_REVIEW_UNSUPPORTED_HELD_INPUTS")
        elif trial is None and any(manifest.get("overrides") not in (None, {}) for manifest in manifests.values()):
            raise GoalContractError("NATIVE_INTENT_OVERRIDES_UNSUPPORTED")
        declared_specs = {(entry["owner"], entry["section"], entry["name"]): entry["declaredSpec"]
                          for entry in declarations}
        changes, card_targets, grouped = [], [], {}
        has_upgrade = False
        replacements = {}
        updated_count = 0
        declared_names = {(owner, name) for owner, _, name in declared_specs}
        for (owner, section, name), (version, adding) in sorted(targets.items()):
            key = (owner, section, name)
            manifest = "package.json" if owner == "." else f"{owner}/package.json"
            if adding:
                if (owner, name) in declared_names:
                    raise GoalContractError("NATIVE_INTENT_ADD_ALREADY_DECLARED")
                if not isinstance(manifests.get(manifest, {}).get(section), dict):
                    raise GoalContractError("NATIVE_INTENT_ADD_SECTION_NOT_FOUND")
                declared = None
                declared_names.add((owner, name))
                if standalone and "node_modules/" + name in packages:
                    current = packages["node_modules/" + name]
                    if ("link" in current or current.get("name", name) != name
                            or not isinstance(current.get("version"), str)
                            or not re.fullmatch(r"(?:0|[1-9][0-9]{0,14})(?:\.(?:0|[1-9][0-9]{0,14})){2}",
                                                current["version"])):
                        raise GoalContractError("NATIVE_INTENT_ADD_SLOT_UNPROVEN")
                    if current["version"] != version:
                        replacements[name] = version
            else:
                if key not in declared_specs:
                    raise GoalContractError("WORKSPACE_SCOPE_NOT_FOUND")
                slot = next((slot for slot in resolution_slots(name, "" if owner == "." else owner)
                             if slot in packages), None)
                declared = declared_specs[key]
                try:
                    baseline = _baseline_version(packages.get(slot, {}), name, declared, version, registry)
                except GoalContractError as exc:
                    raise ManifestBlocker(exc.code, owner=owner, section=section, package=name) from None
                has_upgrade |= baseline != version
                if owner == "." and baseline != version:
                    replacements[name] = version
                updated_count += 1
                if request.get("migrationCard") and baseline != version:
                    from deploom_mcp.workspace_migration_card import snapshot_script_patterns
                    from deploom_mcp.workspace_recipes import snapshot_recipe_peer

                    record = packages[slot]
                    card_targets.append({"declaration": list(key), "baselineLock": [slot, baseline],
                                         "selectedVersion": version,
                                         "publicNpmIntegrity": public_npm_integrity(name, baseline, record),
                                         **snapshot_script_patterns(name, baseline, record, manifests[manifest]),
                                         **snapshot_recipe_peer(name, str(baseline), version, owner, packages,
                                                                resolution_slots, lock_sha)})
            change = {"owner": owner, "section": section, "name": name,
                      "fromSpec": declared, "toVersion": version}
            grouped.setdefault(manifest, []).append(change)
            changes.append(change)
        if not has_upgrade:
            raise GoalContractError("NATIVE_INTENT_REQUIRES_UPGRADE")
        if trial is not None:
            # Host-only callback. Never save a patch or grant consent from a trial.
            if standalone and ".npmrc" in inputs:
                # The isolated resolver only reproduces a registry and exact save formatting.
                for raw in inputs[".npmrc"].decode("utf-8-sig").splitlines():
                    if raw.strip() and not raw.strip().startswith(("#", ";")) and raw.partition("=")[0].strip() not in {
                            "registry", "save-prefix", "save-exact"}:
                        raise GoalContractError("TRIAL_NPMRC_UNSUPPORTED")
            if (standalone and set(inputs) - {"package.json", "package-lock.json", ".npmrc"}
                    or any(adding for _, adding in targets.values())
                    or request.keys() & {"peerConsent", "peerReview", "migrationCard", "migrationEvidenceMode"}):
                raise GoalContractError("TRIAL_REQUIRES_BOUND_UPDATES")
            return trial(digest, inputs, declarations, changes, registry)
        if root_peer_checker is None:
            raise GoalContractError("WORKSPACE_PLANNING_CORE_UNAVAILABLE")
        root_targets = {name: version for (owner, _, name), (version, _) in targets.items() if owner == "."}
        # A declaration repinned to its locked version is still the same peer consumer.
        conflicts = root_peer_checker(packages, replacements if standalone else root_targets)
        if "peerReview" in request:
            from deploom_mcp.workspace_peer_review import review_pair

            review = review_pair(goal, request["peerReview"], declared_specs, packages, registry, changes,
                                 manifests["package.json"], inputs, lock_edges)
            details = root_peer_evidence({"phase": "BASELINE_ROOT_PEER_CHECK",
                                          "conflictCount": len(conflicts), "heldConflicts": conflicts}) if conflicts else {}
            return {"ok": False, "error": {"code": "HELD_LOCK_PROVIDER_CHANGED" if conflicts
                                          else "PEER_REVIEW_" + review["status"], **details},
                    "peerReview": review, "authority": "ROOT_PEER_MODEL_ONLY",
                    "security": "NOT_EVALUATED", "packageManagerValidation": {"status": "NOT_RUN"},
                    "inventoryDigest": digest, "requestDigest": canonical_digest(request),
                    "executionReady": False, "applyAuthorized": False}
        consent = None
        if standalone:
            if not lock_edges or not peer_evidence:
                raise GoalContractError("WORKSPACE_PLANNING_CORE_UNAVAILABLE")
            assessment, consent = review_bindings(
                packages, replacements, conflicts, lock_edges, peer_evidence, digest, request)
            if assessment:
                if consent and any(adding for _, adding in targets.values()):
                    assessment["bindings"] = consent["bindings"]
                    consent = None
                context["peerAssessment"] = assessment
        if "peerConsent" in request:
            if consent is None or request["peerConsent"] != consent:
                raise GoalContractError("INVALID_OR_STALE_PEER_CONSENT")
            context["peerConsent"] = {"status": "ACKNOWLEDGED_FOR_MANIFEST_ONLY",
                                      "bindingCount": len(consent["bindings"]),
                                      "requiresLockReview": True}
        elif conflicts or "peerAssessment" in context:
            diagnostics = root_peer_evidence({"phase": "BASELINE_ROOT_PEER_CHECK",
                                              "conflictCount": len(conflicts), "heldConflicts": conflicts})
            if consent:
                context["peerConsentRequest"] = consent
                context["nextAction"] = "REQUEST_EXPLICIT_PEER_CONSENT"
                for peer in diagnostics["heldRootPeers"]["conflicts"]:
                    peer["replan"] = "Keep the provider or obtain approval for the listed bindings before staging."
            elif "peerAssessment" in context:
                context["nextAction"] = "REVIEW_LOCKED_CONSUMERS"
                if len(replacements) > 1 and not any(adding for _, adding in targets.values()):
                    context["offlineReview"] = "deploom-workspace trial-lock PROJECT REQUEST --cache ISOLATED_CACHE"
            return {"ok": False, "error": {"code": "HELD_LOCK_PROVIDER_CHANGED", **diagnostics},
                    **context, "inventoryDigest": digest, "requestDigest": canonical_digest(request),
                    "executionReady": False, "applyAuthorized": False}
        patch = b"".join(render(path, inputs[path], rows) for path, rows in sorted(grouped.items()))
        owners = [path[:-len("/package.json")] for path in manifests if path != "package.json"]
        return digest, len(declarations) - updated_count, changes, card_targets, patch, context, owners

    bound = observe_npm_workspace(project, plan_snapshot=bind, allow_root_only=True, native_intent=True)
    if isinstance(bound, dict):
        return bound
    digest, held, changes, card_targets, patch, context, owners = bound
    request_digest = canonical_digest(request)
    artifact = save(project, patch)
    executable = Path(sys.executable)
    portable = os.name == "posix" and (executable.parent.parent / ".deploom-install.json").is_file()
    command = str(executable.with_name("deploom-workspace")) if portable else "deploom-workspace"
    response = {
        "ok": True, "schemaVersion": 1, "kind": "npm-workspace-native-manifest-proposal",
        "inventoryDigest": digest, "requestDigest": request_digest,
        "authority": "MANIFEST_INTENT_ONLY", "verification": "NOT_VERIFIED", "executionReady": False,
        "jointAssignment": "NOT_COMPUTED", "packageManagerValidation": {"status": "REQUIRED"},
        "action": {
            "kind": "STAGE_MANIFEST_PATCH_FOR_NATIVE_VERIFICATION",
            "argv": [command, "apply", str(project), digest, artifact["path"], artifact["sha256"]],
        },
        "heldDeclarationCount": held, "patch": artifact, **context,
    }
    if "environment" in goal:
        response["environmentEvidence"] = {"status": "NOT_EVALUATED", "usedFields": []}
    if len(changes) == 1:
        response["target"] = changes[0]
    else:
        response["targets"] = changes
    if request.get("migrationCard"):
        from deploom_mcp.workspace_migration_card import describe_exact_migrations

        response["migrationCard"] = describe_exact_migrations(
            project, card_targets, owners=owners, inventory_digest=digest, registry=requested,
            evidence_mode=request.get("migrationEvidenceMode", "CACHE_ONLY"),
        )
    return response
