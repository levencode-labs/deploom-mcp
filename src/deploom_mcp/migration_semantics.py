"""Read-only, bounded comparison of isolated Less declarations across two snapshots."""
from __future__ import annotations

import difflib
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
from contextlib import ExitStack

from deploom_mcp.goal_contract import GoalContractError
from deploom_mcp.goal_report import _plain_under
from deploom_mcp.workspace_input_io import selected_root
from deploom_mcp.workspace_inventory import _read_bytes, _safe

_LESS_VERSION = "4.9.1"
_LESS_SHA256 = "950efe0275207b146aaa805eb4c5bb66373b774f1c6adbb8b549ab8c8211b340"
_MAX_FILES = 32
_MAX_BYTES = 64 * 1024
_MAX_LINES = 2048
_MAX_EDITS = 96
_PATH = re.compile(r"[A-Za-z0-9._ /@-]{1,260}\.less", re.ASCII | re.IGNORECASE)
_RESERVED = re.compile(r"(?:aux|con|nul|prn|com[1-9]|lpt[1-9])")
_DECLARATION = re.compile(r"\s*([a-z-]+):\s*([^;\r\n]{1,256});[ \t]*")
_CHANNELS = r"[0-9]{1,3}(?:[ \t]*,[ \t]*[0-9]{1,3}){2}"
_ALPHA = r"(?:[0-9]{1,3}(?:\.[0-9]{1,4})?|\.[0-9]{1,4})%?"
_HEX = r"#(?:[0-9a-f]{6}|[0-9a-f]{3})"
_COLOR = rf"(?:rgba?\([ \t]*{_CHANNELS}(?:[ \t]*,[ \t]*{_ALPHA})?[ \t]*\)|fade\([ \t]*{_HEX}[ \t]*,[ \t]*{_ALPHA}[ \t]*\)|{_HEX})"
_LENGTH = r"(?:-?[0-9]{1,4}(?:\.[0-9]{1,4})?(?:px|em|rem)|0)"
_LENGTHS = rf"{_LENGTH}(?:[ \t]+{_LENGTH}){{1,3}}"
_SHADOW = re.compile(rf"(?:{_COLOR}[ \t]+{_LENGTHS}|{_LENGTHS}[ \t]+{_COLOR})", re.IGNORECASE)
_COLOR_VALUE = re.compile(_COLOR, re.IGNORECASE)
_COLOR_PROPERTIES = {"color", "background-color", "border-color", "outline-color"}
_FONT_VARIABLE = re.compile(r"""@([A-Za-z][A-Za-z0-9_-]{0,40})|(['"])@\{([A-Za-z][A-Za-z0-9_-]{0,40})\}\2""")
_FONT_BINDING = re.compile(r"""\s*@([A-Za-z][A-Za-z0-9_-]{0,40}):[ \t]*(['"])[A-Za-z0-9 -]{1,80}\2;[ \t]*(?=\n|\Z)""")
_LEXICAL = re.compile(r"""/\*[\s\S]*?(?:\*/|\Z)|//[^\n]*|'(?:\\[\s\S]|[^'\\])*(?:'|\Z)|"(?:\\[\s\S]|[^"\\])*(?:"|\Z)|[{}\x60]|\n""")
_STATUS = ("EQUIVALENT", "DIFFERENT", "UNPROVEN")


def _safe_path(value: str) -> bool:
    return (
        isinstance(value, str) and _PATH.fullmatch(value) is not None
        and all(part not in {"", ".", "..", ".git", "node_modules"}
                and not part.endswith((".", " "))
                and not _RESERVED.fullmatch(part.partition(".")[0].rstrip())
                for part in value.lower().split("/"))
    )


def _line_contexts(source: str) -> list[str | None]:
    """Track only whether a line starts in code, in a block, or in a font face."""
    scopes = []
    contexts = [None]
    line_start = 0
    for token in _LEXICAL.finditer(source):
        value = token.group()
        if value == "{":
            scopes.append("font" if source[line_start:token.start()].strip() == "@font-face" else "block")
        elif value == "}":
            if not scopes:
                return []
            scopes.pop()
        elif value == "\x60":
            # Less inline JavaScript is outside the profile; do not infer following context.
            return []
        elif value == "\n":
            contexts.append(scopes[-1] if scopes else None)
            line_start = token.end()
        else:
            contexts.extend([None] * value.count("\n"))
    return contexts if not scopes else []


def _probe(source: str, declaration: str, context: str | None) -> tuple[str, str, str] | None:
    if context is None:
        return None
    match = _DECLARATION.fullmatch(declaration)
    if match is None:
        return None
    property, value = match.groups()
    if property == "box-shadow" and _SHADOW.fullmatch(value):
        return "color", property, f".probe {{ {property}: {value}; }}"
    if property in _COLOR_PROPERTIES and _COLOR_VALUE.fullmatch(value):
        return "color", property, f".probe {{ {property}: {value}; }}"
    if property != "font-family" or context != "font":
        return None
    name = _FONT_VARIABLE.fullmatch(value)
    binding = _FONT_BINDING.match(source)
    if not name or not binding or (name[1] or name[3]) != binding[1]:
        return None
    if re.search(r"@(?:import|plugin)\b", source, re.IGNORECASE) or len(re.findall(rf"@{re.escape(binding[1])}\s*:", source)) != 1:
        return None
    return "font", property, f"{binding[0].strip()}\n@font-face {{ {property}: {value}; }}"


def _host_path(key: str, roots: tuple[Path, Path]) -> Path | None:
    value = os.environ.get(key)
    if not value or not Path(value).is_absolute():
        return None
    path = Path(value)
    _plain_under(path, path)
    path = path.resolve(strict=True)
    if any(path.is_relative_to(root) for root in roots):
        return None
    _safe(path)
    return path


def _compile(cases: list[dict], roots: tuple[Path, Path]) -> tuple[list[dict | None], dict | None]:
    try:
        node = _host_path("DEPLOOM_MCP_LESS_NODE", roots)
        bundle = _host_path("DEPLOOM_MCP_LESS_BUNDLE", roots)
        if node is None or bundle is None or bundle.stat().st_size > 1024 * 1024:
            return [], None
        helper = Path(__file__).with_suffix(".cjs").resolve(strict=True)
        if any(helper.is_relative_to(root) for root in roots):
            return [], None
        env = {key: os.environ[key] for key in ("SystemRoot",) if key in os.environ}
        # Only the compiler and driver can be read by Node. Project inputs go in through stdin.
        run = subprocess.run(
            [str(node), "--permission", "--max-old-space-size=64",
             f"--allow-fs-read={helper}", f"--allow-fs-read={bundle}",
             str(helper), str(bundle), _LESS_SHA256],
            cwd=helper.parent, env=env, input=json.dumps(cases).encode("ascii"),
            capture_output=True, timeout=10, check=True,
        )
        result = json.loads(run.stdout)
        if not isinstance(result, list) or len(result) != len(cases):
            return [], None
        for row in result:
            if row is None:
                continue
            if type(row.get("equal")) is not bool or not set(row) <= {"equal", "beforeAlpha", "afterAlpha"}:
                return [], None
            if any(type(value) not in {int, float} or not 0 <= value <= 1
                   for key, value in row.items() if key != "equal"):
                return [], None
        return result, {"name": "less", "version": _LESS_VERSION, "sha256": _LESS_SHA256}
    except (GoalContractError, OSError, RuntimeError, subprocess.SubprocessError, ValueError, TypeError, AttributeError):
        return [], None


def compare_less_edits(before: Path, after: Path, paths: list[str]) -> dict:
    """Compare selected .less files. This is diagnostic evidence, with no apply authority."""
    report = {
        "schemaVersion": 1,
        "scope": "ISOLATED_LESS_DECLARATIONS",
        "applyAuthorized": False,
        "status": "UNPROVEN",
        "compiler": None,
        "files": [],
        "edits": [],
        "coverage": dict.fromkeys(_STATUS, 0),
        "excludedEffects": ["whole-stylesheet compilation", "Less project configuration and imports",
                            "CSS cascade, layout and browser rendering"],
    }
    if (not paths or len(paths) > _MAX_FILES or not all(_safe_path(path) for path in paths)
            or len(set(path.lower() for path in paths)) != len(paths)):
        return {**report, "reason": "LESS_PATHS_UNSUPPORTED"}
    edits = report["edits"]
    cases = []
    pending = []
    try:
        roots = tuple(_plain_under(Path(root), Path(root)).resolve(strict=True) for root in (before, after))
        if roots[0].is_relative_to(roots[1]) or roots[1].is_relative_to(roots[0]):
            return {**report, "reason": "LESS_SNAPSHOT_ROOTS_OVERLAP"}
        with ExitStack() as stack:
            handles = [stack.enter_context(selected_root(root, _safe(root, directory=True))) for root in roots]
            for path in paths:
                if len(edits) >= _MAX_EDITS:
                    break
                try:
                    raw = [_read_bytes(root / path, _MAX_BYTES, root=root, root_handle=handle)
                           for root, handle in zip(roots, handles)]
                    sources = [data.decode("utf-8-sig").replace("\r\n", "\n") for data in raw]
                except (GoalContractError, OSError, ValueError):
                    edits.append({"path": path, "status": "UNPROVEN", "reason": "LESS_INPUT_UNAVAILABLE"})
                    continue
                report["files"].append({"path": path, "beforeSha256": hashlib.sha256(raw[0]).hexdigest(),
                                        "afterSha256": hashlib.sha256(raw[1]).hexdigest()})
                if sources[0] == sources[1]:
                    continue
                lines = [source.split("\n") for source in sources]
                if max(map(len, lines)) > _MAX_LINES:
                    edits.append({"path": path, "status": "UNPROVEN", "reason": "LESS_LINE_LIMIT"})
                    continue
                contexts = [_line_contexts(source) for source in sources]
                for operation, i, j, k, l in difflib.SequenceMatcher(None, *lines).get_opcodes():
                    if operation == "equal":
                        continue
                    if len(edits) >= _MAX_EDITS:
                        break
                    edit = {"path": path, "beforeLine": i + 1, "afterLine": k + 1,
                            "beforeLines": j - i, "afterLines": l - k,
                            "status": "UNPROVEN", "reason": "LESS_EDIT_OUTSIDE_PROFILE"}
                    edits.append(edit)
                    if j - i != 1 or l - k != 1 or not all(contexts):
                        continue
                    a = _probe(sources[0], lines[0][i], contexts[0][i])
                    b = _probe(sources[1], lines[1][k], contexts[1][k])
                    if a is not None and b is not None and a[:2] == b[:2]:
                        edit["property"] = a[1]
                        edit["reason"] = "LESS_COMPILER_UNAVAILABLE"
                        cases.append({"kind": a[0], "before": a[2], "after": b[2]})
                        pending.append(edit)
    except (GoalContractError, OSError, RuntimeError, ValueError):
        return {**report, "edits": [], "files": [], "reason": "LESS_SNAPSHOT_ROOT_UNAVAILABLE"}

    if len(edits) >= _MAX_EDITS:
        report["limitReached"] = True
    if cases:
        observed, report["compiler"] = _compile(cases, roots)
        for edit, comparison in zip(pending, observed):
            if comparison is None:
                edit["reason"] = "LESS_PROBE_INCOMPLETE"
                continue
            edit["status"] = "EQUIVALENT" if comparison["equal"] else "DIFFERENT"
            edit["reason"] = "LESS_CSS_EQUAL" if comparison["equal"] else "LESS_CSS_DIFFERENT"
            for name in ("beforeAlpha", "afterAlpha"):
                if name in comparison:
                    edit[name] = comparison[name]
    counts = report["coverage"]
    for row in edits:
        counts[row["status"]] += 1
    if counts["DIFFERENT"]:
        report["status"] = "DIFFERENT"
    elif counts["EQUIVALENT"] and not counts["UNPROVEN"] and not report.get("limitReached"):
        report["status"] = "EQUIVALENT"
    elif not edits:
        report["reason"] = "LESS_NO_EDITS"
    return report
