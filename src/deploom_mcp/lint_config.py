"""Bounded, local-only configuration proposals. The CLI never accepts external edits."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import tempfile

from deploom_mcp.goal_contract import GoalContractError
from deploom_mcp.migration_usage import _BUNDLED_PARSER, _BUNDLED_PARSER_SHA256
from deploom_mcp.process_errors import ProcessRunnerError
from deploom_mcp.process_runner import run_process
from deploom_mcp.workspace_campaign import _require, _sha
from deploom_mcp.workspace_inventory import _read_bytes

_RECIPES = {
    "perfectionist": ("eslint", "eslint-plugin-perfectionist", "2.10.0", "5.14.0"),
    "eslint": ("eslint", "eslint", "8.57.0", "9.39.5"),
    "stylelint": ("stylelint", "stylelint", "13.13.1", "14.16.1"),
}
_PATHS = {"eslint": r"(?:eslint\.config|eslint/[a-zA-Z0-9_-]+)\.[cm]?js",
          "stylelint": r"(?:\.stylelintrc|stylelint\.config)\.[cm]?js"}
_LIMIT = 64 * 1024


def _read(project, relative):
    file = project / relative
    _require(file.resolve(strict=True) == file and file.lstat().st_nlink == 1, "LINT_CONFIG_UNSAFE_PATH")
    return _read_bytes(file, _LIMIT, root=project)


def _edits(project, text, recipe, path, entry):
    parser = Path(os.environ.get("DEPLOOM_MCP_TYPESCRIPT_PATH", _BUNDLED_PARSER))
    helper = Path(__file__).with_suffix(".cjs")
    executable = shutil.which("node")
    _require(executable is not None, "LINT_CONFIG_NODE_REQUIRED")
    node = Path(executable).resolve(strict=True)
    _require(not node.is_relative_to(project.resolve()) and not helper.resolve().is_relative_to(project.resolve()),
             "LINT_CONFIG_UNTRUSTED_EXECUTABLE")
    _require(parser.is_absolute() and not parser.resolve().is_relative_to(project.resolve())
             and parser.is_file() and parser.stat().st_size <= 16 * 1024 * 1024
             and _sha(parser.read_bytes()) == _BUNDLED_PARSER_SHA256, "LINT_CONFIG_PARSER_REQUIRED")
    with tempfile.TemporaryDirectory(prefix="deploom-lint-") as temp:
        data = Path(temp).resolve() / "input.json"
        data.write_bytes(json.dumps({"text": text, "recipe": recipe, "path": path, "entry": entry}).encode())
        env = {k: v for k, v in os.environ.items() if k.upper() in {"PATH", "SYSTEMROOT", "WINDIR"}}
        args = [str(node), "--permission", *(f"--allow-fs-read={p}" for p in (helper, parser, data)),
                str(helper), str(parser), str(data)]
        try:
            proc = run_process(args, cwd=str(data.parent), env=env, timeout=12, max_output_bytes=65536)
        except ProcessRunnerError:
            raise GoalContractError("LINT_CONFIG_PARSER_FAILED") from None
        _require(not proc.timed_out and not proc.returncode and _sha(parser.read_bytes()) == _BUNDLED_PARSER_SHA256,
                 "LINT_CONFIG_PARSER_FAILED")
        result = json.loads(proc.stdout)
        if "error" in result:
            raise GoalContractError("LINT_CONFIG_" + result["error"])
        return result["edits"]


def _render(raw, edits):
    bound = len(raw)
    for edit in reversed(edits):
        start = edit["offset"]
        before = edit["before"].encode()
        end = start + len(before)
        _require(0 <= start <= end <= bound and raw[start:end] == before, "LINT_CONFIG_EDIT_MISMATCH")
        raw = raw[:start] + edit["after"].encode() + raw[end:]
        bound = start
    _require(len(raw) <= _LIMIT, "LINT_CONFIG_TOO_LARGE")
    return raw


def propose(project, path, recipe, *, lint=None, original=None, proposed=None, changes=None):
    tool, package, old, new = _RECIPES[recipe]
    _require(project.resolve(strict=True) == project and re.fullmatch(_PATHS[tool], path), "LINT_CONFIG_UNSAFE_PATH")
    if changes is not None:
        slot = "node_modules/" + package
        _require(lint == tool and any(c["name"] == package and c["toVersion"] == new for c in changes)
                 and all(lock["packages"].get(slot, {}).get("name", package) == package for lock in (original, proposed))
                 and original["packages"].get(slot, {}).get("version") == old
                 and proposed["packages"].get(slot, {}).get("version") == new, "LINT_CONFIG_TRANSITION_MISMATCH")
        if tool == "stylelint":
            for name, version in (("postcss-scss", "4.0.9"), ("stylelint-scss", "4.7.0"),
                                  ("stylelint-config-recommended", "9.0.0"), ("stylelint-config-css-modules", "2.3.0"),
                                  ("stylelint-config-prettier", "9.0.5")):
                row = proposed["packages"].get("node_modules/" + name, {})
                _require(row.get("version") == version and row.get("name", name) == name,
                         "LINT_CONFIG_SCSS_PACKAGES_REQUIRED")
    raw = _read(project, path)
    entry = "eslint.config.js" if path.startswith("eslint/") else path
    root = _read(project, entry) if entry != path else None
    edits = _edits(project, raw.decode("utf-8"), recipe, path, root.decode("utf-8") if root is not None else None)
    rendered = _render(raw, edits)
    _require(raw != rendered and _read(project, path) == raw, "LINT_CONFIG_INPUT_CHANGED")
    _require(root is None or _read(project, entry) == root, "LINT_CONFIG_INPUT_CHANGED")
    return {"recipe": recipe, "path": path, "entry": entry, "package": package, "from": old, "to": new,
            "entrySha256": _sha(root if root is not None else raw),
            "beforeSha256": _sha(raw), "afterSha256": _sha(rendered), "edits": edits}


def stage_config(folder, phase, repair):
    """Called only on a fresh materialized snapshot after review digest validation."""
    _require(_sha(_read(folder, repair["entry"])) == repair["entrySha256"], "LINT_CONFIG_INPUT_CHANGED")
    raw = _read(folder, repair["path"])
    _require(_sha(raw) == repair["beforeSha256"], "LINT_CONFIG_INPUT_CHANGED")
    if phase == "candidate":
        rendered = _render(raw, repair["edits"])
        _require(_sha(rendered) == repair["afterSha256"], "LINT_CONFIG_EDIT_MISMATCH")
        path = folder / repair["path"]
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
            stream.write(rendered)
        Path(stream.name).replace(path)
        _require(_read(folder, repair["path"]) == rendered, "LINT_CONFIG_WRITE_MISMATCH")


def add_options(commands, verify):
    preview = commands.add_parser("review-lint-config", help="inspect a hypothetical configuration migration only")
    preview.add_argument("project", type=Path)
    for parser in (preview, verify):
        parser.add_argument("--repair-config", metavar="PATH", required=parser is preview,
                            help="relative path to one supported JavaScript lint configuration")
        parser.add_argument("--recipe", choices=sorted(_RECIPES), required=parser is preview)


def preview_command(project, args):
    result = {"authority": "CONFIG_PREVIEW_ONLY", "applyAuthorized": False, "versionsVerified": False}
    try:
        result.update(status="REVIEW_ONLY", configRepair=propose(project, args.repair_config, args.recipe))
    except GoalContractError as exc:
        result.update(status="UNPROVEN", reason=exc.code)
    except (OSError, ValueError, RuntimeError):
        result.update(status="UNPROVEN", reason="LINT_CONFIG_INPUT_UNAVAILABLE")
    print(json.dumps(result, ensure_ascii=True))
    return int(result["status"] != "REVIEW_ONLY")
