"""Reproduce incidental npm changes without substituting a new baseline."""
from __future__ import annotations

import re

from deploom_mcp.goal_contract import canonical_digest
from deploom_mcp.workspace_campaign import _json, _require
from deploom_mcp.workspace_lock_drift import _changes


def review_metadata(project, inputs, proposed, manifest, cache, registry, held, changes, trial, *, review_patch=False):
    from deploom_mcp.workspace_trial import _compare, _offline

    raw = inputs["package-lock.json"]
    original = _json(raw)
    baseline = _json(inputs["package.json"])

    def resolve():
        doc, npm = _offline(project, cache, baseline, raw, registry, held, None)
        _require(npm == trial["npm"], "TRIAL_NPM_VERSION_CHANGED")
        return doc

    control = resolve()
    digest = canonical_digest(control)
    _require(digest == canonical_digest(resolve()), "LOCK_DRIFT_UNSTABLE_CONTROL")
    report = {"controlDigest": digest, "changes": _changes(original, control, proposed),
              "status": "UNEXPLAINED", "nextAction": "REVIEW_ORIGINAL_LOCK_SEPARATELY"}
    left, middle, right = (doc["packages"] for doc in (original, control, proposed))
    if (canonical_digest({k: v for k, v in original.items() if k != "packages"})
            != canonical_digest({k: v for k, v in control.items() if k != "packages"})
            or left.keys() != middle.keys() or canonical_digest(left[""]) != canonical_digest(middle[""])):
        return report, None

    # Compare against an annotated copy. Never replace the reviewed candidate or release
    # a version, dependency, peer, optional flag or placement change through this path.
    annotated = dict(left)
    details = []
    for slot in sorted(left.keys() - {""}):
        old, same, new = left[slot], middle[slot], right.get(slot)
        repeated = canonical_digest(old) != canonical_digest(same)
        if repeated and canonical_digest(same) != canonical_digest(new):
            return report, None
        if not new or old.get("link") or canonical_digest(old) == canonical_digest(new):
            continue
        fields = {k for k in old.keys() | new.keys()
                  if k not in old or k not in new or canonical_digest(old[k]) != canonical_digest(new[k])}
        if fields == {"license"} and "license" not in old and isinstance(new.get("license"), str) and re.fullmatch(
                r"[a-zA-Z0-9().+ -]{1,128}", new["license"]):
            item = {"field": "license", "added": new["license"]}
        elif (fields == {"dev"} and repeated and old.get("optional") is True
              and old.get("dev") is True and "dev" not in new):
            item = {"field": "dev", "from": True, "to": "ABSENT", "risk": "PRODUCTION_CLASSIFICATION"}
        elif repeated:
            return report, None
        else:
            continue
        details.append({"slot": slot, "alsoInControl": repeated, **item})
        if len(details) > 64:
            return report, None
        annotated[slot] = new

    if not details:
        return report, None
    checked = _compare({**original, "packages": annotated}, proposed, changes, manifest.get("overrides", {}),
                       review_patch=review_patch)
    remaining = checked.get("lockCheck", {})
    report.update(entries=details, remainingCode=remaining.get("code"))
    if remaining.get("code") == "HELD_LOCK_PROVIDER_CHANGED":
        report["nextAction"] = "REVIEW_HELD_CONSUMERS_SEPARATELY"
        report["heldBindings"] = [{k: row[k] for k in ("path", "dependency", "section") if k in row}
                                  for row in remaining.get("heldConflicts", [remaining])]
        report["heldCount"] = remaining.get("heldConflictCount", len(report["heldBindings"]))
    return report, checked
