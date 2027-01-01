"""Local checks for user-supplied transitions. No network, scripts or inferred installs."""
from __future__ import annotations

import hashlib
import re

from semantic_version import NpmSpec, Version

from .knowledge_contract_v2 import VERSION
from .knowledge_lock_identity import pnpm_peer_conflicts, pnpm_registry_entry, registry_archive
from .workspace_inventory import SECTIONS


def _spec(manifest, name):
    entries = [(key, items[name]) for key in SECTIONS
               if isinstance(items := manifest.get(key), dict) and name in items]
    if len(entries) == 1 and isinstance(entries[0][1], str) and 0 < len(entries[0][1]) <= 240:
        return entries[0]
    return None, None


def _matches(version, spec):
    try:
        return NpmSpec(spec).match(Version(version))
    except (ValueError, TypeError):
        return None


def _classic(raw):
    """Parse only ordinary v1 descriptors. No alias, Git, duplicate or linked resolution."""
    if not re.search(rb"(?m)^# yarn lockfile v1\r?$", raw[:512]):
        raise ValueError("Missing Yarn Classic header")
    entries = {}
    current = None
    for line in raw.decode("utf-8-sig").splitlines():
        if not line or line.startswith("#"):
            continue
        if not line.startswith(" "):
            current = {}
            if not line.endswith(":"):
                raise ValueError("Invalid Classic entry")
            for selector in line[:-1].split(", "):
                if selector.startswith('"') and selector.endswith('"'):
                    selector = selector[1:-1]
                if selector in entries:
                    raise ValueError("Conflicting Classic descriptors")
                entries[selector] = current
        elif current is not None and (match := re.fullmatch(r'  (version|resolved) "([^"]+)"', line)):
            if match[1] in current:
                raise ValueError("Ambiguous Classic field")
            current[match[1]] = match[2]
    return entries


def _berry(raw):
    from .workspace_manager_contract import _yaml
    data = _yaml(raw)
    if (not isinstance(data, dict) or not isinstance(data.get("__metadata"), dict)
            or type(data["__metadata"].get("version")) is not int
            or not 4 <= data["__metadata"]["version"] <= 10):
        raise ValueError("Invalid Berry metadata")
    entries = {}
    for group, item in data.items():
        for selector in group.split(", "):
            if selector in entries:
                raise ValueError("Conflicting Berry descriptors")
            entries[selector] = item
    return entries


def native_dependencies(mode, raw, manifest, needed, lock=None):
    """Observe an unambiguous direct registry selector in one selected root."""
    if "workspaces" in manifest or not needed:
        return {}
    filename = "pnpm-lock.yaml" if mode == "pnpm" else "yarn.lock"
    digest = hashlib.sha256(raw).hexdigest()
    if mode == "pnpm":
        entries = lock["importers"]["."]
    elif mode == "yarn-classic":
        entries = _classic(raw)
    else:
        entries = _berry(raw)
    dependencies, bindings = {}, []
    for name in sorted(needed):
        section, spec = _spec(manifest, name)
        if spec is None or _matches("0.0.0", spec) is None:
            continue
        if mode == "pnpm":
            section_rows = entries.get(section)
            item = section_rows.get(name) if isinstance(section_rows, dict) else None
            if not isinstance(item, dict) or item.get("specifier") != spec:
                continue
            resolution = item.get("version")
            if not isinstance(resolution, str):
                continue
            version = resolution.partition("(")[0]
            if (not isinstance(lock.get("packages"), dict) or not isinstance(lock.get("snapshots"), dict)
                    or not pnpm_registry_entry(lock["packages"].get(f"{name}@{version}"), name, version)
                    or not isinstance(lock["snapshots"].get(f"{name}@{resolution}"), dict)):
                continue
            bindings.append((resolution, lock["snapshots"][f"{name}@{resolution}"]))
        else:
            classic = mode == "yarn-classic"
            descriptor = name + ("@" if classic else "@npm:") + spec
            item = entries.get(descriptor)
            if not isinstance(item, dict):
                continue
            version = item.get("version")
            if classic:
                url = item.get("resolved")
                if not registry_archive(url, name, version):
                    continue
            elif item.get("resolution") != f"{name}@npm:{version}":
                continue
        if isinstance(version, str) and VERSION.fullmatch(version) and _matches(version, spec):
            dependencies[name] = [{"version": version, "path": filename, "beforeSha256": digest,
                                   "workspace": ".", "lockEntry": f"{section}/{name}"}]
    for name in pnpm_peer_conflicts(bindings, dependencies):
        dependencies.pop(name, None)
    return dependencies


def _override(entries, name):
    if not isinstance(entries, dict):
        return False
    for key, value in entries.items():
        if not isinstance(key, str):
            return True
        if re.search(r"(?:^|/|>)" + re.escape(name) + r"(?:$|@|>)", key) or _override(value, name):
            return True
    return False


def observe_declarations(result, manifest, needed):
    """Never include a registry URL, Git locator, token or raw resolution in the response."""
    specs, policy = {}, {}
    for name in needed:
        section, spec = _spec(manifest, name)
        if section:
            specs[name] = (section, spec)
            if _matches("0.0.0", spec) is None:
                policy[name] = "NON_REGISTRY_OR_UNSUPPORTED_SPEC"
        pnpm = manifest.get("pnpm")
        if (_override(manifest.get("resolutions"), name) or _override(manifest.get("overrides"), name)
                or isinstance(pnpm, dict) and _override(pnpm.get("overrides"), name)):
            policy[name] = "RESOLUTION_OVERRIDE"
    result.update(_declarations=specs, _resolutionPolicy=policy)


def source_condition(query, observation):
    """A requested version is not an observation of the receiving lock."""
    name, start = query["package"], query["from_version"]
    entries = observation.get("dependencies", {}).get(name, ())
    result = {"conditionId": "locked-source", "expected": start,
              "nextCheck": f"Locate the owning lock entry for {name}@{start} and repeat the query with its exact version."}
    policy = observation.get("_resolutionPolicy", {}).get(name)
    if policy:
        check = ("Inspect the owning resolutions/overrides selector and its effective lock version"
                 if policy == "RESOLUTION_OVERRIDE" else "Verify the resolved commit or protocol and package identity")
        return dict(result, status="UNKNOWN", reason=policy, nextCheck=f"{check} for {name} before using registry guidance.")
    if not entries or any(not row.get("version") for row in entries):
        reason = next((row["reason"] for row in entries if row.get("reason")), "SOURCE_LOCK_UNOBSERVED")
        return dict(result, status="UNKNOWN", reason=reason)
    if any(row.get("selectorMismatch") for row in entries):
        return dict(result, status="UNKNOWN", reason="DECLARATION_LOCK_MISMATCH")
    versions = {row["version"] for row in entries}
    if len(versions) != 1 or not VERSION.fullmatch(next(iter(versions))):
        return dict(result, status="UNKNOWN", reason="SOURCE_OWNER_AMBIGUOUS")
    version = next(iter(versions))
    if version != start:
        return dict(result, status="NOT_APPLICABLE", reason="LOCKED_SOURCE_MISMATCH", observed=version)
    if any(row.get("workspace") == "." for row in entries):
        section, spec = observation.get("_declarations", {}).get(name, (None, None))
        if not section or _matches(version, spec) is not True:
            return dict(result, status="UNKNOWN", reason="DECLARATION_LOCK_MISMATCH",
                        nextCheck=f"Reconcile the root package.json declaration of {name} with its lock entry {version}.")
    return dict(result, status="APPLICABLE", reason="LOCKED_SOURCE_OBSERVED", observed=version)


_CHECKS = {
    "npm": ("Verify the owning node_modules entry in package-lock.json or npm-shrinkwrap.json",
            "npm ci --strict-peer-deps"),
    "pnpm": ("Check the pnpm-lock.yaml importer and peer suffix",
             "pnpm install --frozen-lockfile --strict-peer-dependencies"),
    "yarn": ("Identify Classic or Berry and the nodeLinker before checking the owning yarn.lock descriptor", None),
    "yarn-classic": ("Check the yarn.lock v1 descriptor and peer warnings", "yarn install --frozen-lockfile"),
    "yarn-berry": ("Confirm nodeLinker in .yarnrc.yml and verify yarn.lock", "yarn install --immutable"),
    "yarn-berry-node-modules": ("Check the node-modules linker",
                               "yarn install --immutable and yarn explain peer-requirements"),
    "yarn-berry-pnp": ("Check the PnP issuer", "yarn install --immutable and yarn explain peer-requirements"),
}


def _manager_check(mode, manager):
    scope, command = _CHECKS.get(mode, _CHECKS[manager])
    return f"{scope} with {command}." if command else f"{scope}."


def compact_diagnostic(row, mode):
    detail = row["diagnostic"]
    summary = {key: detail[key] for key in ("status", "reason", "observedVersion", "declarationSection",
               "declarationBasis", "targetInDeclaredRange", "selectorBasis", "sourceReason") if key in detail}
    if "targetInDeclaredRange" not in detail:
        summary["nextProjectCheck"] = detail["nextProjectCheck"]
        return summary
    action = "Verify lock-only update" if detail["targetInDeclaredRange"] else "Review excluded target"
    section = detail.get("declarationSection")
    scope = f" in package.json {section}" if section else ""
    if section and detail.get("declarationBasis") == "ROOT_MANIFEST":
        scope = f" in root package.json {section}"
    if detail.get("selectorBasis") == "PNPM_CATALOG":
        scope += " and pnpm-workspace.yaml"
    note, command = _CHECKS.get(mode, _CHECKS[row["package_manager"]])
    if mode in {"yarn-berry-node-modules", "yarn-berry-pnp"}:
        check = f"{note} with {command}."
    else:
        check = f"Run {command}." if command else f"{note}."
    summary["nextProjectCheck"] = f"{action}{scope} for {row['package']}@{row['to_version']}. {check}"
    return summary


def diagnostic(query, records, observation, cards=()):
    """Keep local selector checks independent from donor coverage and conditions."""
    name, before, target = query["package"], query["from_version"], query["to_version"]
    manager = query["package_manager"]
    hint = observation.get("_lockHints", {}).get(name)
    if hint and hint[0] != manager:
        return {"status": "NOT_APPLICABLE", "reason": "QUERY_MANAGER_MISMATCH",
                "basis": "LOCAL_LOCK_SELECTOR_ONLY",
                "nextProjectCheck": f"Repeat the {name} query with {hint[0]} from the recipient lock."}
    exact = [record for record in records if record["package"] == name
             and {"from": before, "to": target} in record["verifiedTransitions"]]
    supported = any(manager in record["packageManagers"] for record in exact)
    states = {card["applicability"]["status"] for card in cards
              if card["matchStrength"] == "verified-exact-transition"}
    if supported and not (hint or name in observation.get("_declarations", {})
            or name in observation.get("_resolutionPolicy", {}) or name in observation.get("dependencies", {})):
        return None
    reason = ("MANAGER_PROFILE_NOT_VERIFIED" if exact else
              "TRANSITION_NOT_VERIFIED" if any(row["package"] == name for row in records) else "PACKAGE_NOT_COVERED")
    answer = {"status": "UNKNOWN", "reason": reason, "basis": "LOCAL_COVERAGE_DIAGNOSTIC"}
    if supported:
        if "APPLICABLE" in states:
            answer["reason"] = "LOCAL_DECLARATION_CHECK"
        elif states == {"NOT_APPLICABLE"}:
            answer["reason"] = "APPLICABILITY_CONTRADICTED"
        else:
            answer["reason"] = "APPLICABILITY_UNCONFIRMED"
    elif exact:
        answer["investigationOnly"] = {"managers": sorted({m for row in exact for m in row["packageManagers"]}),
                                       "recordId": min(row["id"] for row in exact)}
    observed_manager = observation.get("manager")
    if observed_manager and observed_manager != manager:
        return dict(answer, status="NOT_APPLICABLE", reason="QUERY_MANAGER_MISMATCH",
                    nextProjectCheck=f"Repeat the {name} query with {observed_manager} from the recipient lock.")
    source = source_condition(query, observation)
    if source["status"] == "NOT_APPLICABLE":
        return dict(answer, status=source["status"], reason=source["reason"],
                    observedVersion=source["observed"], nextProjectCheck=source["nextCheck"])
    if observation.get("_lockHints"):
        from .knowledge_lock_diagnostics import selector_check
        hint = selector_check(query, observation)
        if hint:
            mode = observation.get("managerMode") or manager
            hint["nextProjectCheck"] += _manager_check(mode, manager)
            return dict(answer, **hint)
    if source["reason"] in {"RESOLUTION_OVERRIDE", "NON_REGISTRY_OR_UNSUPPORTED_SPEC", "DECLARATION_LOCK_MISMATCH"}:
        return dict(answer, sourceReason=source["reason"], nextProjectCheck=source["nextCheck"])
    mode = observation.get("managerMode") or manager
    check = _manager_check(mode, manager)
    section, spec = observation.get("_declarations", {}).get(name, (None, None))
    if section:
        answer["declarationSection"] = section
        compatible = _matches(target, spec)
        if compatible is not None:
            answer["targetInDeclaredRange"] = compatible
        if compatible is False:
            check = f"Review package.json {section}.{name} to admit {target} before regenerating the lock. " + check
        elif compatible is True:
            check = f"Check whether updating only the lock for {name} preserves package.json {section}. " + check
    if source["status"] == "APPLICABLE":
        answer["observedVersion"] = before
    else:
        answer["sourceReason"] = source["reason"]
        check = f"Confirm the owning {name}@{before} entry. " + check
    if "APPLICABLE" in states and not {"observedVersion", "targetInDeclaredRange"} <= answer.keys():
        return None
    answer["nextProjectCheck"] = f"Compare {name}@{target} peerDependencies and engines.node with the recipient. " + check
    return answer
