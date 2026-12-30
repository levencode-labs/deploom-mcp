"""Compare complete, plain tsc captures. Never return compiler text."""
from collections import Counter, defaultdict
import os
from pathlib import Path
import re

from .goal_contract import GoalContractError, canonical_digest
from .workspace_input_io import bound_directory
from .workspace_inventory import _read, _read_bytes

LIMIT = 4 * 1024 * 1024
_HEADER = re.compile(r"(?:(.{1,1024})\(([0-9]{1,8}),([0-9]{1,8})\): )?error (TS[0-9]{3,6}): (.+)")
_GUIDE = {
    "CONFIG": "Restore the same compiler, project and inputs before reviewing source changes.",
    "DOM_ROOT": "Check the React DOM version. Pair createRoot and root.unmount per container, preserving lifecycle callbacks.",
    "REACT_CHILD": "Review children contracts. Use ReactNode only where the broader input is intended.",
    "RESIZE_IMPORT": "Check the installed hook exports. Test the named useResizeObserver import and callback types.",
    "EXPORT": "Compare the installed exports and declaration files. Fix imports before dependent call sites.",
    "REF_NULLABILITY": "Review ref declarations and receivers together. Handle null at use sites and test unmount.",
    "ARITY": "Compare the resolved overloads. Check required arguments and hook initializers before editing.",
    "DECLARATION_CONFLICT": "Compare global declarations in the compiler libraries and installed types. Review compatible type versions.",
    "OTHER": "Inspect the first new occurrence of this code and rerun after upstream fixes.",
}


def _group(code, message):
    if code == "TS2339" and "react-dom" in message and (
            "Property 'render'" in message or "Property 'unmountComponentAtNode'" in message):
        return "DOM_ROOT"
    if code == "TS2694" and "'ReactChild'" in message:
        return "REACT_CHILD"
    if code in ("TS2613", "TS1192") and "use-resize-observer" in message and "no default export" in message:
        return "RESIZE_IMPORT"
    if code in ("TS2305", "TS2307", "TS2613", "TS1192", "TS2724"):
        return "EXPORT"
    if "RefObject<" in message and re.search(r"\bnull\b", message):
        return "REF_NULLABILITY"
    if code == "TS2403":
        return "DECLARATION_CONFLICT"
    if code == "TS2554":
        return "ARITY"
    return "OTHER"


def _parse(text, exit_code, root=None):
    if (type(exit_code) is not int or exit_code not in (0, 1, 2) or len(text) > LIMIT
            or any(c in text for c in ("\x00", "\x1b", "\ufffd"))):
        raise ValueError
    rows = []
    for index, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        if len(line) > 16384:
            raise ValueError
        match = _HEADER.fullmatch(line)
        if match:
            name, row, col, code, message = match.groups()
            rows.append((index, (name or "", row, col, code), [message]))
            if len(rows) > 10000:
                raise ValueError
        elif rows and line.startswith("  ") and "error TS" not in line:
            rows[-1][2].append(line)
        else:
            raise ValueError
    if bool(rows) != bool(exit_code):
        raise ValueError
    for index, (name, row, col, code), lines in rows:
        message = "\n".join(lines)
        name = name.replace("\\", "/")
        if root:
            prefix = root.as_posix() + "/"
            name = name.removeprefix(prefix)
            message = message.replace(prefix, "").replace(str(root) + "\\", "")
        yield index, (name, row, col, code, message)


def compare(before, after, *, locations=False):
    """Match exact occurrences as a multiset. A moved error may look removed and added."""
    base = list(_parse(*before))
    target = list(_parse(*after))
    remaining = Counter(key for _, key in base)
    groups = defaultdict(list)
    files = set()
    for index, key in target:
        if remaining[key]:
            remaining[key] -= 1
            continue
        name, row, col, code, message = key
        if name:
            files.add(name)
        kind = _group(code, message) if name else "CONFIG"
        groups[kind, code if kind == "OTHER" else ""].append((index, code, name, row, col))
    order = list(_GUIDE)
    plan = []
    for (kind, _), items in sorted(groups.items(), key=lambda p: (order.index(p[0][0]), -len(p[1]), p[0])):
        plan.append({"hypothesis": kind, "codes": sorted({item[1] for item in items})[:8],
                     "count": len(items), "candidateLogLines": [item[0] for item in items[:6]], "action": _GUIDE[kind]})
        if locations:
            plan[-1]["examples"] = [{"file": name, "line": int(row), "column": int(col)}
                                    for _, _, name, row, col in items[:6]
                                    if re.fullmatch(r"[a-zA-Z0-9_@.-][a-zA-Z0-9_@./ -]{0,239}", name)
                                    and not set(name.split("/")) & {"", ".", "..", ".git"}]
    removed = sum(remaining.values())
    kept = len(base) - removed
    return {"status": "OBSERVED", "authority": "ADVISORY_ONLY", "baseline": len(base), "candidate": len(target),
            "baselineDigest": canonical_digest(sorted(canonical_digest(k) for _, k in base)),
            "unchanged": kept, "removed": removed, "added": len(target) - kept, "affectedFiles": len(files),
            "groups": len(plan), "repairPlan": plan[:12], "omittedGroups": max(0, len(plan)-12),
            "review": "Exact locations and messages only. Check moved lines and coverage. Rerun the same check after each group."}


def _local_parent(path):
    if (not path.is_absolute() or ".." in path.parts or path.anchor.startswith(("//", "\\\\"))
            or not str(path).isprintable()):
        raise ValueError
    if os.name == "nt":
        import ctypes
        if (not re.fullmatch("[a-zA-Z]:", path.drive)
                or ctypes.windll.kernel32.GetDriveTypeW(path.anchor) != 3):
            raise ValueError
    return bound_directory(Path(path.anchor), path)


def local_comparison(spec):
    """The caller supplies a dedicated local directory, never log bodies."""
    error = {"ok": False, "authority": "ADVISORY_ONLY", "status": "UNKNOWN",
             "error": {"code": "TYPECHECK_COMPARISON_UNAVAILABLE"}}
    try:
        required = {"directory", "baselineExit", "candidateExit"}
        if not isinstance(spec, dict) or set(spec) not in (required, required | {"baselineRoot", "candidateRoot"}):
            return error
        name = spec["directory"]
        if not isinstance(name, str) or not name.isprintable() or len(name) > 1024 or name.startswith(("//", "\\\\")):
            return error
        root = Path(name)
        with _local_parent(root) as parent:
            def capture(side):
                raw = _read_bytes(root / (side + ".log"), LIMIT, parent_binding=parent)
                prefix = None
                if side + "Root" in spec:
                    value = spec[side + "Root"]
                    if not isinstance(value, str) or not value.isprintable() or len(value) > 1024:
                        raise ValueError
                    prefix = Path(value)
                    if not prefix.is_absolute() or not prefix.name or ".." in prefix.parts:
                        raise ValueError
                return raw.decode("utf-8-sig"), spec[side + "Exit"], prefix

            report = compare(capture("baseline"), capture("candidate"))
        report.pop("baselineDigest")
        return {"ok": True, **report, "basis": "CALLER_SUPPLIED_LOGS", "verification": "NOT_RUN"}
    except (GoalContractError, ValueError, OSError, RuntimeError):
        return error


def prioritize(candidates, reports):
    """Rank caller-owned trial reports for review, never authorize a preferred request."""
    invalid = "REPLAN_INVALID_TYPECHECK_EVIDENCE"
    if len(reports) > 8:
        raise GoalContractError(invalid)
    available = {item["reviewDigest"]: item for item in candidates}
    measured = {}
    baseline = None
    for path in reports:
        if not path.anchor:
            path = Path.cwd() / path
        if not path.name or ":" in path.name or not path.name.isprintable():
            raise GoalContractError(invalid)
        with _local_parent(path.parent) as parent:
            _, record = _read(path, LIMIT, root=path.parent, root_handle=parent.fd)
        review = record.get("review")
        key = canonical_digest(review)
        data = record.get("typecheckComparison")
        if (not isinstance(review, dict) or review.get("compareTypescript") is not True
                or key not in available or key in measured or record.get("reviewDigest") != key
                or not isinstance(data, dict) or data.get("status") != "OBSERVED"
                or record.get("installation") != "OFFLINE_CI_PASSED"
                or not isinstance(data.get("baselineDigest"), str)
                or not re.fullmatch("[0-9a-f]{64}", data["baselineDigest"])):
            raise GoalContractError(invalid)
        metrics = ("added", "affectedFiles", "groups", "candidate", "baseline", "removed", "unchanged")
        if any(type(data.get(k)) is not int or not 0 <= data[k] <= 10000 for k in metrics):
            raise GoalContractError(invalid)
        if (data["candidate"] != data["added"] + data["unchanged"]
                or data["baseline"] != data["removed"] + data["unchanged"]
                or max(data["affectedFiles"], data["groups"]) > data["added"]
                or bool(data["groups"]) != bool(data["added"])):
            raise GoalContractError(invalid)
        reason = ("TRIAL_COMPILE_FAILED" if data["candidate"] else
                  "TRIAL_BASELINE_COMPILE_FAILED" if data["baseline"] else None)
        if record.get("reason") != reason or record.get("status") != ("STOPPED" if reason else "REQUESTED_CHECKS_PASSED"):
            raise GoalContractError(invalid)
        for side, field in (("baseline", "baselineCompilation"), ("candidate", "compilation")):
            run = record.get(field)
            if (not isinstance(run, dict) or type(run.get("exit")) is not int
                    or run["exit"] not in (0, 1, 2) or bool(run["exit"]) != bool(data[side])
                    or type(run.get("emittedJavaScript")) is not int
                    or (not run["exit"] and run["emittedJavaScript"] <= 0)):
                raise GoalContractError(invalid)
        identity = (data["baselineDigest"], data["baseline"], review["sourceKey"], review["toolHashes"],
                    review["projectDigest"], review["tsconfig"])
        if baseline is not None and baseline != identity:
            raise GoalContractError(invalid)
        baseline = identity
        measured[key] = {k: data[k] for k in metrics[:4]}
    for item in candidates:
        if item["reviewDigest"] in measured:
            item["typecheckCost"] = measured[item["reviewDigest"]]
    pending = [a["requestDigest"] for a in candidates if "typecheckCost" not in a]
    complete = bool(candidates) and not pending
    if complete:
        # Stable sort keeps the existing scope/lock preference for equal observed cost.
        candidates.sort(key=lambda a: tuple(a["typecheckCost"][k] for k in
                                            ("candidate", "added", "affectedFiles", "groups")))
    return {"basis": "CALLER_SUPPLIED_TRIALS", "measured": len(measured),
            "status": "RANKED" if complete else "INCOMPLETE" if candidates else "NO_REVIEWABLE_OPTION",
            "nextReview": pending[0] if pending else None,
            "instruction": "Review each unmeasured option separately. Check scope, coverage, policy and runtime before choosing."}
