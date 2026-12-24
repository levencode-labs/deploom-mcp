"""Isolated audit worker; invokes package managers only in disposable inputs.

Never runs install, audit fix, scripts or project-provided Yarn plugins. The
parent owns the process group and kills all descendants on deadline/cancel.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from deploom_mcp.audit_evidence import AuditError, normalize_audit
from deploom_mcp.dependency_audit import LOCKS, audit_private_scopes, checked_registry, is_corporate_registry_url
from deploom_mcp.proxy_settings import native_proxy_environment

MAX_FILE = 16 * 1024 * 1024
MAX_STREAM = 4 * 1024 * 1024
CONFIG_NAMES = (".npmrc", ".yarnrc", ".yarnrc.yml", "lerna.json")
PRUNE = {"node_modules", ".git", ".yarn", ".deploom", ".dependency-roadmap", ".venv", "dist", "build"}


def digest_bytes(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def read_bytes(path: Path) -> bytes:
    if path.is_symlink() or (hasattr(path, "is_junction") and path.is_junction()):
        raise AuditError("unsafe-input", "dependency input is a symlink/junction")
    if path.stat().st_size > MAX_FILE:
        raise AuditError("input-too-large", "dependency input exceeds 16 MiB")
    return path.read_bytes()


def load_json(raw: bytes) -> dict:
    value = json.loads(raw.decode("utf-8-sig"))
    if not isinstance(value, dict):
        raise AuditError("invalid-input", "package/lock configuration must be an object")
    return value


def collect_inputs(root: Path, requested: Path, *, standalone: bool = False) -> tuple[dict[str, bytes], list[str], list[str]]:
    from workspace_glob import match_workspace_pattern, unsupported_workspace_pattern
    if standalone:
        from deploom_mcp.post_upgrade import standalone_inputs
        inputs = standalone_inputs(root)
        if "workspaces" in load_json(inputs["package.json"]) or "lerna.json" in inputs:
            raise AuditError("audit-upgrade-scope", "Requires a standalone Yarn Classic lock owner")
        return inputs, ["package.json"], []
    inputs = {"package.json": read_bytes(root / "package.json")}
    package = load_json(inputs["package.json"])
    for name in (*LOCKS, *CONFIG_NAMES):
        if (root / name).exists():
            inputs[name] = read_bytes(root / name)
    patterns = package.get("workspaces", [])
    if isinstance(patterns, dict):
        patterns = patterns.get("packages", [])
    issues: list[str] = []
    if not patterns and "lerna.json" in inputs:
        patterns = load_json(inputs["lerna.json"]).get("packages", [])
        if patterns:
            issues.append("LERNA_ONLY_WORKSPACES: native audit may not cover Lerna-only members")
    if not isinstance(patterns, list) or any(not isinstance(p, str) for p in patterns):
        raise AuditError("workspace-config-invalid", "workspace patterns must be strings")
    for pattern in patterns:
        if unsupported_workspace_pattern(pattern) or ".." in pattern.split("/") or pattern.startswith("/"):
            raise AuditError("workspace-config-unsupported", "unsupported workspace pattern")
    manifests = ["package.json"]
    errors: list[OSError] = []
    if patterns:
        visited = 0
        for folder, dirs, files in os.walk(root, followlinks=False, onerror=errors.append):
            visited += 1
            if visited > 2048:
                raise AuditError("workspace-limit", "workspace traversal exceeds 2048 directories")
            for name in list(dirs):
                child = Path(folder) / name
                if name in PRUNE:
                    dirs.remove(name)
                elif child.is_symlink() or (hasattr(child, "is_junction") and child.is_junction()):
                    dirs.remove(name)
                    issues.append("WORKSPACE_LINK_SKIPPED:" + child.relative_to(root).as_posix())
            relative = Path(folder).relative_to(root).as_posix()
            if relative == "." or "package.json" not in files:
                continue
            included = any(match_workspace_pattern(relative, p) for p in patterns if not p.startswith("!"))
            excluded = any(match_workspace_pattern(relative, p[1:]) for p in patterns if p.startswith("!"))
            if included and not excluded:
                name = relative + "/package.json"
                inputs[name] = read_bytes(root / name)
                manifests.append(name)
                if len(manifests) > 256:
                    raise AuditError("workspace-limit", "workspace exceeds 256 manifests")
        if errors:
            raise AuditError("workspace-unreadable", "workspace discovery could not read all paths")
    requested_manifest = (requested / "package.json").relative_to(root).as_posix()
    if requested_manifest not in manifests:
        raise AuditError("workspace-not-member", "requested project is not a member of the lockfile owner")
    if sum(map(len, inputs.values())) > 64 * 1024 * 1024:
        raise AuditError("input-too-large", "combined audit inputs exceed 64 MiB")
    return inputs, sorted(manifests), issues


def detect_manager(inputs: dict[str, bytes], requested: str) -> str:
    package = load_json(inputs["package.json"])
    declared = str(package.get("packageManager") or "")
    if "pnpm-lock.yaml" in inputs or declared.startswith("pnpm@"):
        raise AuditError("unsupported-manager", "pnpm is not supported by this audit tool")
    npm = any(name in inputs for name in ("npm-shrinkwrap.json", "package-lock.json"))
    yarn = "yarn.lock" in inputs
    if npm and yarn:
        raise AuditError("ambiguous-lockfiles", "both npm and Yarn lockfiles are present; select one canonical project")
    if yarn:
        berry = bool(re.search(rb"(?m)^__metadata:\s*$", inputs["yarn.lock"]))
        detected = "yarn-berry" if berry else "yarn-classic"
        if declared.startswith("npm@"):
            raise AuditError("manager-lock-mismatch", "npm declaration conflicts with yarn.lock")
        if declared.startswith("yarn@"):
            match = re.match(r"yarn@(\d+)", declared)
            if not match or (int(match[1]) >= 2) != berry:
                raise AuditError("manager-lock-mismatch", "Yarn version conflicts with lockfile format")
    elif npm:
        detected = "npm"
        if declared.startswith("yarn@"):
            raise AuditError("manager-lock-mismatch", "Yarn declaration conflicts with npm lock")
    else:
        raise AuditError("lockfile-missing", "a supported lockfile is required")
    if requested not in ("auto", detected):
        raise AuditError("manager-lock-mismatch", "requested manager disagrees with canonical inputs")
    return detected



def validate_lock_paths(inputs: dict[str, bytes], manager: str, manifests: list[str]) -> None:
    """Reject native lockfile links that could read outside the input snapshot.

    Workspace links must name a copied member. Non-registry Berry locators can
    invoke resolvers even during install-state restoration; don't execute them.
    Classic uses only its parsed inventory, never the native Yarn resolver.
    """
    from pathlib import PurePosixPath
    def safe_relative(value: str) -> bool:
        path = PurePosixPath(value.replace("\\", "/"))
        return not path.is_absolute() and ".." not in path.parts and ":" not in value
    if manager == "npm":
        filename = "npm-shrinkwrap.json" if "npm-shrinkwrap.json" in inputs else "package-lock.json"
        lock = load_json(inputs[filename])
        if type(lock.get("lockfileVersion")) is not int or lock["lockfileVersion"] not in (1, 2, 3):
            raise AuditError("unsupported-lock-format", "npm lockfile version must be 1, 2 or 3")
        for name, item in (lock.get("packages") or {}).items():
            if not isinstance(name, str) or not safe_relative(name) or not isinstance(item, dict):
                raise AuditError("unsafe-lock-path", "npm lock contains an unsafe package path")
            if item.get("link"):
                target = str(item.get("resolved") or "")
                if not target or not safe_relative(target) or target.rstrip("/") + "/package.json" not in manifests:
                    raise AuditError("unsafe-lock-link", "npm link must resolve to a captured workspace member")
    elif manager == "yarn-berry":
        import yaml
        lock = yaml.safe_load(inputs["yarn.lock"].decode("utf-8-sig"))
        if not isinstance(lock, dict):
            raise AuditError("unsupported-lock-format", "Berry lock must be a mapping")
        for key, item in lock.items():
            if key == "__metadata":
                continue
            if not isinstance(item, dict) or not isinstance(item.get("resolution"), str):
                raise AuditError("unsupported-lock-format", "Berry locator is missing its resolution")
            resolution = item["resolution"]
            if "@npm:" in resolution:
                continue
            if "@workspace:" in resolution:
                target = resolution.split("@workspace:", 1)[1]
                expected = "package.json" if target == "." else target.rstrip("/") + "/package.json"
                if safe_relative(target) and expected in manifests:
                    continue
            raise AuditError("unsupported-lock-protocol", "Berry audit supports registry and captured workspace locators only")


def selected_private_scopes(inputs, manager, manifests, scopes, manual) -> set[str]:
    """Classify names from the captured inputs before the native CLI can read them."""
    selected: set[str] = set()
    if not scopes:
        return selected

    def package(name, spec=""):
        if not isinstance(name, str) or not isinstance(spec, str):
            raise AuditError("invalid-audit-inventory", "dependency names and version selectors must be strings")
        for identity in (name, manual._npm_alias_target(name, spec)):
            scope = identity.partition("/")[0].lower()
            if scope in scopes:
                selected.add(scope)

    def declarations(document):
        if not isinstance(document, dict):
            raise AuditError("invalid-audit-inventory", "dependency inventory must be a mapping")
        if "name" in document:
            package(document["name"])
        for section in (*manual.AUDIT_ROOT_SECTIONS, "peerDependencies", "requires"):
            if section in document:
                dependencies = document[section]
                if section == "requires" and isinstance(dependencies, bool):
                    continue  # npm lockfile root marker
                if not isinstance(dependencies, dict):
                    raise AuditError("invalid-audit-inventory", "dependency section must be a mapping")
                for name, spec in dependencies.items():
                    if section == "dependencies" and isinstance(spec, dict):
                        package(name, spec.get("version", ""))
                        pending.append(spec)
                    else:
                        package(name, spec)

    pending = [load_json(inputs[name]) for name in manifests]
    if manager == "npm":
        filename = "npm-shrinkwrap.json" if "npm-shrinkwrap.json" in inputs else "package-lock.json"
        lock = load_json(inputs[filename])
        pending.append(lock)
        packages = lock.get("packages", {})
        if not isinstance(packages, dict) or (lock["lockfileVersion"] != 1 and "packages" not in lock):
            raise AuditError("invalid-audit-inventory", "npm lockfile package inventory must be a mapping")
        for path, details in packages.items():
            path = path.replace("\\", "/")
            if "node_modules/" in path:
                package(path.rsplit("node_modules/", 1)[1], details.get("version", ""))
            pending.append(details)
    elif manager == "yarn-berry":
        # Check the actual package resolution as well as selectors and edges.
        import yaml

        for key, details in yaml.safe_load(inputs["yarn.lock"].decode("utf-8-sig")).items():
            if key == "__metadata":
                continue
            package(*manual._yarn_selector_name_and_spec(details["resolution"]))
            for selector in key.split(", "):
                package(*manual._yarn_selector_name_and_spec(selector))
            pending.append(details)

    while pending:
        declarations(pending.pop())
    return selected


def _digest(inputs: dict[str, bytes]) -> str:
    inventory = {name: digest_bytes(raw) for name, raw in sorted(inputs.items())}
    return digest_bytes(json.dumps(inventory, sort_keys=True, separators=(",", ":")).encode())


GUARDED_PROXY_ENV = frozenset({
    "http_proxy", "https_proxy", "all_proxy", "ftp_proxy",
    "npm_config_proxy", "npm_config_https_proxy", "yarn_http_proxy", "yarn_https_proxy",
})


class Runner:
    def __init__(self, private: Path, env: dict[str, str]):
        self.env, self.private = env, private
        self.commands: list[dict] = []
        self.yarn_candidate_launcher: list[str] | None = None
        self.scoped_audit_status: Path | None = None
        self._command_count = 0
        self.view_denied = threading.Event()
        self.secrets = {v for k, v in env.items() if re.search(r"token|password|secret|auth", k, re.I) and len(v) >= 4}
        self._lock = threading.Lock()

    def redact(self, value: Any) -> Any:
        if isinstance(value, dict):
            return {str(k): self.redact(v) for k, v in value.items()}
        if isinstance(value, list):
            return [self.redact(v) for v in value]
        if not isinstance(value, str):
            return value
        for secret in sorted(self.secrets, key=len, reverse=True):
            value = value.replace(secret, "[REDACTED]")
        value = re.sub(r"(https?://)[^\s/@]+:[^\s/@]+@", r"\1[REDACTED]@", value)
        value = re.sub(r"(?i)(bearer\s+|(?:_authToken|npmAuthToken|password)\s*[:=]\s*)[^\s,\"']+", r"\1[REDACTED]", value)
        return value

    def run(self, command: list[str], cwd: Path, env=None, timeout=None) -> tuple[int, str, str]:
        # No shell and no arbitrary commands. Core.check_lag is permitted to
        # use npm view; the security paths use audit only, never fix/install.
        if self.yarn_candidate_launcher is not None:
            allowed = command[:2] == self.yarn_candidate_launcher and command[2:] in (
                ["--version"], ["npm", "audit", "--all", "--recursive", "--json", "--no-deprecations"],
            )
        else:
            if len(command) < 2 or command[0] not in ("npm", "yarn"):
                raise AuditError("command-not-allowed", "unexpected audit subprocess")
            allowed = (command[1] == "--version"
                       or (command[0] == "npm" and command[1] in ("audit", "view"))
                       or command[:3] == ["yarn", "npm", "audit"])
        if not allowed or "fix" in command or "install" in command:
            raise AuditError("command-not-allowed", "audit may not install or repair dependencies")
        if not cwd.resolve().is_relative_to(self.private.resolve()):
            raise AuditError("unsafe-cwd", "subprocess directory is not isolated")
        with self._lock:
            self._command_count += 1
            sequence = self._command_count
            if self._command_count > 512:
                raise AuditError("command-budget-exceeded", "audit exceeded 512 native requests")
        executable = shutil.which(command[0], path=self.env.get("PATH"))
        if not executable:
            raise AuditError("executable-missing", f"{command[0]} is not available on PATH")
        argv = [executable, *command[1:]]
        if os.name == "nt" and any(re.search(r'[&|<>^%!\r\n"]', arg) for arg in argv):
            raise AuditError("unsafe-argument", "command contains unsafe Windows launcher characters")
        started = time.monotonic()
        # The worker inherits its parent's process group. Do NOT detach native
        # children into new groups: parent cancellation must kill them as well.
        native_env = self.env
        view_status = None
        if command[:2] == ["npm", "view"] and "DEPLOOM_AUDIT_GUARD_STATUS" in self.env:
            # check_lag can issue concurrent requests. Each must attest its own route.
            view_status = self.private / f"view-{sequence}.status"
            native_env = {**self.env, "DEPLOOM_AUDIT_GUARD_STATUS": str(view_status),
                          "DEPLOOM_AUDIT_GUARD_VIEW": "1"}
        proc = subprocess.Popen(argv, cwd=cwd, env=native_env, stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        output = [bytearray(), bytearray()]
        overflow = [False, False]
        def drain(stream, index):
            try:
                while chunk := stream.read(65536):
                    room = MAX_STREAM - len(output[index])
                    output[index].extend(chunk[:max(0, room)])
                    if len(chunk) > room:
                        overflow[index] = True
            finally:
                stream.close()
        threads = [threading.Thread(target=drain, args=(stream, i), daemon=True)
                   for i, stream in enumerate((proc.stdout, proc.stderr))]
        for thread in threads:
            thread.start()
        code = proc.wait()  # bounded by parent's whole-worker deadline
        for thread in threads:
            thread.join()
        if view_status is not None and (not view_status.is_file() or view_status.read_text("ascii") != "observed"):
            self.view_denied.set()
            raise AuditError("standalone-audit-egress-denied", "Metadata route could not be verified")
        out, err = (bytes(raw).decode("utf-8", errors="replace") for raw in output)
        with self._lock:
            self.commands.append({"argv": self.redact(command), "exitCode": code,
                "durationSeconds": round(time.monotonic() - started, 4),
                "stdout": self.redact(out[:4096]), "stderr": self.redact(err[:2048]),
                "captureTruncated": len(out) > 4096 or len(err) > 2048, "outputTruncated": any(overflow)})
        if any(overflow):
            raise AuditError("audit-output-too-large", "native output exceeded the evidence capture limit")
        return code, out, err


def configure(
    snapshot: Path, inputs: dict[str, bytes], runner: Runner, requested_registry: str | None, manager: str,
    *, exact_candidate: bool = False, private_scopes: frozenset[str] = frozenset(),
) -> tuple[str, str]:
    """Copy only declarative registry/TLS/auth settings; never Yarn code/plugins."""
    if exact_candidate and manager == "yarn-berry":
        registry = checked_registry(requested_registry)
        if registry is None:
            raise AuditError("candidate-audit-registry-mismatch", "Yarn candidate requires the explicit audit registry")
        for key in list(runner.env):
            if key.upper().startswith("YARN_"):
                del runner.env[key]
        rc_name = f".{runner.private.name}.yarnrc.yml"
        (snapshot / rc_name).write_text("{}\n", encoding="utf-8")
        runner.env.update({
            "HOME": str(runner.private), "USERPROFILE": str(runner.private), "YARN_RC_FILENAME": rc_name,
            "YARN_IGNORE_PATH": "1", "YARN_ENABLE_SCRIPTS": "0", "YARN_ENABLE_TELEMETRY": "0",
            "YARN_ENABLE_COLORS": "0", "YARN_HTTP_RETRY": "0",
            "YARN_NPM_REGISTRY_SERVER": registry, "YARN_NPM_AUDIT_REGISTRY": registry,
            "YARN_ENABLE_GLOBAL_CACHE": "0", "YARN_GLOBAL_FOLDER": str(runner.private / "yarn-global"),
            "YARN_CACHE_FOLDER": str(runner.private / "yarn-cache"),
            "COREPACK_ENABLE_NETWORK": "0", "COREPACK_ENABLE_DOWNLOAD_PROMPT": "0",
        })
        return registry, registry
    if exact_candidate:
        registry = checked_registry(requested_registry)
        if manager != "npm" or registry is None:
            raise AuditError("candidate-audit-registry-mismatch", "candidate audit requires the explicit npm registry")
        from deploom_mcp.goal_contract import GoalContractError
        from deploom_mcp.workspace_plan_snapshot import _project_registry

        try:
            project_registry = _project_registry(inputs)
        except GoalContractError:
            raise AuditError("candidate-audit-project-config-unsupported",
                             "candidate npmrc must use the resolver's supported settings") from None
        if any(name in inputs for name in (".yarnrc", ".yarnrc.yml")):
            raise AuditError("candidate-audit-project-config-unsupported",
                             "npm candidate cannot bind Yarn configuration")
        if project_registry and project_registry != registry:
            raise AuditError("candidate-audit-registry-mismatch", "project npmrc disagrees with the resolver registry")
        for key in list(runner.env):
            if key.lower().startswith("npm_config_") and key.lower() not in {
                "npm_config_cache", "npm_config_ignore_scripts", "npm_config_fetch_retries", "npm_config_update_notifier",
            }:
                del runner.env[key]
        (snapshot / ".npmrc").write_text("", encoding="utf-8")
        for kind in ("user", "global"):
            empty = runner.private / f"empty-{kind}-npmrc"
            empty.write_text("", encoding="utf-8")
            runner.env[f"npm_config_{kind}config"] = str(empty)
        return registry, registry

    import yaml
    npm_lines: list[str] = []
    has_npm_scopes = False
    npm_registry = runner.env.get("npm_config_registry") or runner.env.get("NPM_CONFIG_REGISTRY")
    for key, value in runner.env.items():
        route_key = key.lower().removeprefix("npm_config_")
        if (key.lower().startswith("npm_config_") and route_key.endswith(":registry")
                and route_key.removesuffix(":registry") in private_scopes
                and checked_registry(value) != requested_registry):
            raise AuditError("private-audit-registry-conflict", "Private scope route differs from the selected audit registry")
    paths = [Path.home() / ".npmrc"]
    configured_user = os.environ.get("NPM_CONFIG_USERCONFIG") or os.environ.get("npm_config_userconfig")
    if configured_user:
        paths = [Path(configured_user).expanduser()]
    npm_sources = [p.read_bytes() for p in paths if p.is_file()]
    if ".npmrc" in inputs:
        npm_sources.append(inputs[".npmrc"])
    def expand(text):
        return re.sub(r"\$\{([^}]+)\}", lambda m: runner.env.get(m[1], m[0]), str(text))
    for raw in npm_sources:
        for line in raw.decode("utf-8-sig").splitlines():
            if not line.strip() or line.lstrip().startswith((";", "#")) or "=" not in line:
                continue
            key, value = (v.strip() for v in line.split("=", 1))
            key = key.lower() if not key.startswith("//") else key
            scoped = key.startswith("@") and key.endswith(":registry")
            has_npm_scopes |= scoped
            if scoped and key.removesuffix(":registry") in private_scopes:
                route = expand(value)
                if route[:1] in {'"', "'"} and route[-1:] == route[:1]:
                    route = route[1:-1]
                if checked_registry(route) != requested_registry:
                    raise AuditError("private-audit-registry-conflict", "Private scope route differs from the selected audit registry")
            permitted = key in ("registry", "always-auth", "cafile", "strict-ssl", "proxy", "https-proxy") or scoped or (key.startswith("//") and re.search(r":(_authToken|_auth|_password|username|always-auth)$", key))
            if permitted:
                npm_lines.append(f"{key}={value}")
                if key == "registry":
                    npm_registry = expand(value)
                if re.search(r"auth|password", key, re.I) and len(expand(value)) >= 4:
                    runner.secrets.add(expand(value))
    (snapshot / ".npmrc").write_text("\n".join(npm_lines) + "\n", encoding="utf-8")
    empty_user = runner.private / "empty-user-npmrc"
    empty_global = runner.private / "empty-global-npmrc"
    empty_user.write_text("", encoding="utf-8")
    empty_global.write_text("", encoding="utf-8")
    runner.env.update({"NPM_CONFIG_USERCONFIG": str(empty_user), "NPM_CONFIG_GLOBALCONFIG": str(empty_global),
        "npm_config_userconfig": str(empty_user), "npm_config_globalconfig": str(empty_global)})
    yarn_config: dict = {}
    allowed = {"npmRegistryServer", "npmAuditRegistry", "npmScopes", "npmRegistries", "npmAlwaysAuth", "npmAuthIdent", "npmAuthToken", "enableStrictSsl", "httpsCaFilePath", "httpsCertFilePath", "httpsKeyFilePath", "httpProxy", "httpsProxy", "unsafeHttpWhitelist"}
    yarn_sources = []
    global_yarn = Path.home() / ".yarnrc.yml"
    if global_yarn.is_file():
        yarn_sources.append(global_yarn.read_bytes())
    if ".yarnrc.yml" in inputs:
        yarn_sources.append(inputs[".yarnrc.yml"])
    for raw in yarn_sources:
        data = yaml.safe_load(raw.decode("utf-8-sig")) or {}
        if not isinstance(data, dict):
            raise AuditError("invalid-yarn-config", "Yarn configuration must be a mapping")
        if manager == "yarn-berry" and private_scopes and "npmScopes" in data:
            configured = data["npmScopes"]
            if not isinstance(configured, dict):
                raise AuditError("private-audit-registry-conflict", "Yarn private scope routes must be a mapping")
            for name, settings in configured.items():
                if not isinstance(name, str) or not isinstance(settings, dict):
                    raise AuditError("private-audit-registry-conflict", "Yarn private scope routes must be a mapping")
                if ("@" + name.removeprefix("@").lower() in private_scopes and "npmRegistryServer" in settings
                        and checked_registry(expand(settings["npmRegistryServer"])) != requested_registry):
                    raise AuditError("private-audit-registry-conflict", "Private scope route differs from the selected audit registry")
        for key in allowed & data.keys():
            yarn_config[key] = data[key]
    def auth_values(value, key=""):
        if isinstance(value, dict):
            for k, v in value.items():
                auth_values(v, str(k))
        elif isinstance(value, str) and re.search(r"token|auth|password", key, re.I) and len(expand(value)) >= 4:
            runner.secrets.add(expand(value))
    auth_values(yarn_config)
    default = "https://registry.npmjs.org"
    if manager == "yarn-berry":
        metadata_registry = requested_registry or runner.env.get("YARN_NPM_REGISTRY_SERVER") or yarn_config.get("npmRegistryServer") or npm_registry or default
        registry = requested_registry or runner.env.get("YARN_NPM_AUDIT_REGISTRY") or yarn_config.get("npmAuditRegistry") or metadata_registry
    else:
        registry = metadata_registry = requested_registry or npm_registry or default
        # Classic registry can also live in .yarnrc. Do not silently send its
        # dependency inventory to the public fallback instead.
        if not requested_registry and ".yarnrc" in inputs:
            match = re.search(r'(?m)^\s*registry\s+[\"\']?([^\s\"\']+)', inputs[".yarnrc"].decode("utf-8-sig"))
            if match:
                registry = metadata_registry = expand(match[1])
    scoped_audit = bool(private_scopes) or has_npm_scopes or (manager == "yarn-berry" and bool(yarn_config.get("npmScopes")))
    if scoped_audit or runner.env.get("DEPLOOM_AUDIT_COVERAGE_REGISTRY"):
        if scoped_audit:
            approved = checked_registry(runner.env.get("DEPLOOM_STANDALONE_AUDIT_EGRESS_REGISTRY"))
            if requested_registry is None or requested_registry != approved:
                raise AuditError("standalone-audit-registry-not-approved",
                                 "scoped audit requires an explicit registry matching host approval")
            runner.scoped_audit_status = runner.private / "scoped-audit-status"
            registry = metadata_registry = approved
        # Guarded audit uses a direct connection to the approved endpoint.
        if (any(value for key, value in runner.env.items() if key.lower() in GUARDED_PROXY_ENV)
                or any(line.startswith(("proxy=", "https-proxy=")) for line in npm_lines)
                or any(yarn_config.get(key) for key in ("httpProxy", "httpsProxy"))):
            code = "standalone-audit-proxy-unsupported" if scoped_audit else "advisory-coverage-proxy-unsupported"
            raise AuditError(code, "native guarded audit requires a direct registry connection")
    registry, metadata_registry = checked_registry(expand(registry)), checked_registry(expand(metadata_registry))
    yarn_config.update({"npmRegistryServer": metadata_registry, "npmAuditRegistry": registry,
        "enableScripts": False, "enableTelemetry": False, "enableColors": False,
        "enableProgressBars": False, "ignorePath": True, "httpRetry": 0,
        "enableGlobalCache": False, "globalFolder": str(runner.private / "yarn-global"),
        "cacheFolder": str(runner.private / "yarn-cache")})
    # Isolated RC filename prevents inherited ancestor/global Yarn plugins.
    rc_name = ".deploom-audit.yarnrc.yml"
    (snapshot / rc_name).write_text(yaml.safe_dump(yarn_config), encoding="utf-8")
    runner.env.update({"YARN_RC_FILENAME": rc_name, "YARN_IGNORE_PATH": "1", "YARN_ENABLE_SCRIPTS": "0",
        "YARN_ENABLE_TELEMETRY": "0", "YARN_ENABLE_COLORS": "0", "YARN_ENABLE_PROGRESS_BARS": "0",
        "YARN_NPM_REGISTRY_SERVER": metadata_registry, "YARN_NPM_AUDIT_REGISTRY": registry,
        "YARN_ENABLE_GLOBAL_CACHE": "0", "YARN_GLOBAL_FOLDER": str(runner.private / "yarn-global"),
        "YARN_CACHE_FOLDER": str(runner.private / "yarn-cache"),
        "COREPACK_ENABLE_NETWORK": "0", "COREPACK_ENABLE_DOWNLOAD_PROMPT": "0"})
    return registry, metadata_registry


def arm_audit_guard(runner: Runner, registry: str, status: Path, coverage_registry: str | None) -> None:
    guard = Path(__file__).with_name("standalone_audit_guard.cjs").resolve(strict=True)
    runner.env.update({
        "NODE_OPTIONS": "--require=" + json.dumps(str(guard), ensure_ascii=False),
        "DEPLOOM_AUDIT_GUARD_REGISTRY": registry,
        "DEPLOOM_AUDIT_GUARD_STATUS": str(status),
        "DEPLOOM_AUDIT_GUARD_VIEW": "0",
        "DEPLOOM_AUDIT_GUARD_COVERAGE": "1" if coverage_registry is not None else "0",
    })


def execute(request: dict) -> dict:
    started = time.monotonic()
    private, root, project = (Path(request[k]) for k in ("privateDir", "root", "project"))
    sys.path.insert(0, request["coreDir"])
    import manual_dependency_audit as manual
    env = native_proxy_environment(
        os.environ, use_system_proxy=request.get("useSystemProxy", False)
    )
    for key in list(env):
        lower = key.lower()
        if key in ("NODE_OPTIONS", "NODE_ENV") or (key.startswith("YARN_") and not any(word in key for word in ("AUTH", "REGISTRY"))) or lower.startswith("npm_config_") and not any(word in lower for word in ("token", "auth", "registry", "proxy", "cafile")):
            env.pop(key, None)
    env.update({"npm_config_ignore_scripts": "true", "NPM_CONFIG_IGNORE_SCRIPTS": "true",
                "npm_config_cache": str(private / "npm-cache"), "NPM_CONFIG_CACHE": str(private / "npm-cache"),
                "npm_config_update_notifier": "false", "npm_config_fetch_retries": "0", "CI": "1"})
    runner = Runner(private, env)
    report: dict[str, Any] = {"ok": False, "protocol": "dependency-audit", "schemaVersion": 1,
        "runId": request["runId"], "status": "ERROR", "generatedAt": datetime.now(timezone.utc).isoformat(),
        "scope": {"kind": "LOCKFILE_ROOT", "requestedProject": str(project), "root": str(root)},
        "provenance": request["provenance"], "projectModified": False, "runtimeVerified": False,
        "security": {"complete": False, "verdict": "UNKNOWN", "counts": None},
        "lag": {"requested": request["includeLag"], "complete": False, "status": "NOT_RUN"},
        "network": {"useSystemProxy": request.get("useSystemProxy", False),
                    "source": request.get("systemProxySource", "default")}}
    candidate = request.get("candidateBinding")
    candidate_policy = candidate.get("policy") if candidate is not None else None
    yarn_candidate = candidate is not None and request["packageManager"] == "yarn-berry"
    candidate_lock = "yarn.lock" if yarn_candidate else "package-lock.json"
    if candidate is not None:
        report["candidateAudit"] = {"status": "UNKNOWN", "basis": "EXACT_RESOLVER_CANDIDATE",
            "resolverIdentitySha256": candidate["resolverIdentitySha256"],
            "lockSha256": candidate["lockSha256"], "registrySha256": candidate["registrySha256"],
            "finalPolicy": "UNKNOWN" if candidate_policy is not None else "NOT_ASSESSED"}
        if "candidateAuditEgressConfiguration" in request:
            report["candidateAudit"]["egressConfiguration"] = request["candidateAuditEgressConfiguration"]
    try:
        if request.get("upgradeSource") == "snapshot":
            from deploom_mcp.post_upgrade import read_snapshot
            return runner.redact(read_snapshot(request))
        scopes = audit_private_scopes(candidate=candidate is not None)
        inputs, manifests, issues = collect_inputs(root, project, standalone=bool(request.get("upgradeSource")))
        report["sourceFiles"] = {k: digest_bytes(v) for k, v in inputs.items()}
        report["sourceInputSha256"] = _digest(inputs)
        if candidate is not None and (issues or report["sourceFiles"] != candidate["files"]
                                      or report["sourceFiles"].get(candidate_lock) != candidate["lockSha256"]):
            raise AuditError("candidate-audit-input-mismatch", "candidate files changed or audit coverage differs")
        manager = detect_manager(inputs, request["packageManager"])
        report["packageManager"] = manager
        if request.get("upgradeSource") == "live":
            from deploom_mcp.post_upgrade import check_project, assess
            check_project(inputs, manifests, project, root)
            if (manager != "yarn-classic" or issues or not request["registry"]
                    or request["registry"] != checked_registry(env.get("DEPLOOM_STANDALONE_AUDIT_EGRESS_REGISTRY"))):
                raise AuditError("audit-upgrade-scope", "Expected approved Yarn Classic audit")
        validate_lock_paths(inputs, manager, manifests)
        snapshot = private / "project"
        snapshot.mkdir()
        for name, raw in inputs.items():
            path = snapshot / name
            path.parent.mkdir(parents=True, exist_ok=True)
            # Config is rebuilt from declarative allowlists below.
            if yarn_candidate or name not in (".npmrc", ".yarnrc", ".yarnrc.yml"):
                path.write_bytes(raw)
        trial = request.get("parentTrial")
        change = None
        if trial:
            from deploom_mcp.parent_trial import prepare_trial
            change = prepare_trial(manual, request, inputs, snapshot)
        private_scopes = selected_private_scopes(inputs, manager, manifests, scopes, manual)
        classic_inventories = []
        if manager == "yarn-classic" and scopes:
            classic_lock = snapshot / "yarn.lock"
            classic_inventories = [manual.canonical_yarn_inventory((snapshot / name).parent, lock_path=classic_lock)
                                   for name in manifests]
            private_scopes.update(
                name.partition("/")[0].lower() for inventory in classic_inventories
                for name, _ in inventory["pairs"] if name.partition("/")[0].lower() in scopes
            )
        if private_scopes:
            approval = "DEPLOOM_STANDALONE_AUDIT_EGRESS_REGISTRY"
            if candidate is not None:
                approval = ("DEPLOOM_WORKSPACE_YARN_AUDIT_EGRESS_REGISTRY" if yarn_candidate
                            else "DEPLOOM_WORKSPACE_NPM_AUDIT_EGRESS_REGISTRY")
            approved = checked_registry(runner.env.get(approval))
            if not approved or request["registry"] != approved or not is_corporate_registry_url(approved):
                raise AuditError("private-audit-registry-not-approved",
                                 "Private inventory requires an explicit, host-approved corporate HTTPS audit registry")
            if candidate_policy is not None:
                raise AuditError("private-audit-candidate-policy-unsupported",
                                 "Private inventory cannot use separate candidate lag metadata requests")
        registry, metadata_registry = configure(
            snapshot, inputs, runner, request["registry"], manager, exact_candidate=candidate is not None,
            private_scopes=frozenset(private_scopes),
        )
        if private_scopes and candidate is not None:
            if any(value for key, value in runner.env.items() if key.lower() in GUARDED_PROXY_ENV):
                raise AuditError("standalone-audit-proxy-unsupported", "Native guarded audit requires a direct registry connection")
            runner.scoped_audit_status = runner.private / "scoped-audit-status"
        if candidate is not None and (manager != request["packageManager"] or
                digest_bytes(registry.encode("utf-8")) != candidate["registrySha256"]):
            raise AuditError("candidate-audit-registry-mismatch", "native audit must use the resolver registry")
        def check_candidate_snapshot():
            if candidate is None:
                return
            expected = {snapshot / name: digest for name, digest in candidate["files"].items()}
            if manager == "npm":
                # Source npmrc bytes are bound separately; only the empty,
                # isolated files may influence the native audit.
                empty = digest_bytes(b"")
                expected[snapshot / ".npmrc"] = empty
                for kind in ("user", "global"):
                    expected[Path(runner.env[f"npm_config_{kind}config"])] = empty
            try:
                unchanged = all(digest_bytes(read_bytes(path)) == digest for path, digest in expected.items())
            except FileNotFoundError:
                unchanged = False
            if not unchanged:
                raise AuditError("candidate-audit-snapshot-changed", "audit modified the isolated candidate inputs")

        check_candidate_snapshot()
        report["registry"] = {"audit": registry, "metadata": metadata_registry, "fallbackUsed": False}
        if runner.scoped_audit_status is not None:
            report["registry"]["auditSource"] = "HOST_APPROVED_EXPLICIT"
            if request["includeLag"]:
                raise AuditError("standalone-scoped-audit-lag-unsupported",
                                 "scoped audit does not authorize separate lag metadata requests")
        report["coverage"] = {"manifests": manifests, "complete": not issues, "unresolvedEdges": issues,
            "basis": "CANONICAL_LOCKFILE", "installedNodeModulesExamined": False,
            "manifestLockConsistency": "NOT_VERIFIED"}
        coverage_registry = checked_registry(runner.env.get("DEPLOOM_AUDIT_COVERAGE_REGISTRY"))
        audit_guard_status = runner.scoped_audit_status
        if request.get("upgradeSource") == "live":
            if (registry != request["registry"] or metadata_registry != registry
                    or any(value for k, value in runner.env.items() if k.lower() in GUARDED_PROXY_ENV)
                    or re.search(r"(?im)^(?:https-)?proxy=", (snapshot / ".npmrc").read_text("utf-8"))):
                raise AuditError("audit-upgrade-route", "Live audit needs a direct connection to the approved registry")
            audit_guard_status = private / "upgrade-audit-status"
        if coverage_registry is not None:
            report["coverage"]["advisoryFeed"] = "UNPROVEN"
            if request["registry"] != coverage_registry or registry != coverage_registry:
                raise AuditError("advisory-coverage-registry-mismatch",
                                 "advisory coverage requires the host's explicit audit registry")
            if request["includeLag"]:
                raise AuditError("advisory-coverage-lag-unsupported",
                                 "guarded audit does not authorize separate lag metadata requests")
            if candidate is not None and any(
                value for key, value in runner.env.items() if key.lower() in GUARDED_PROXY_ENV
            ):
                raise AuditError("advisory-coverage-proxy-unsupported", "guarded audit requires a direct connection")
            audit_guard_status = runner.private / "coverage-audit-status"
        # Never materialize external local packages/links or run any package
        # code. Report a capability limit rather than an apparently clean tree.
        for name in manifests:
            manifest = load_json(inputs[name])
            for section in manual.AUDIT_ROOT_SECTIONS:
                for package, spec in (manifest.get(section) or {}).items():
                    if not re.fullmatch(r"(?:@[A-Za-z0-9_.~-]+/)?[A-Za-z0-9_.~-]+", package):
                        raise AuditError("invalid-package-name", "unsupported package identifier")
                    if str(spec).startswith(("file:", "link:", "portal:", "git:", "git+", "http:", "https:")):
                        issues.append(f"NON_REGISTRY_DEPENDENCY:{name}:{package}")
        manual.run = runner.run
        inventory = None
        path_map = {}
        if manager == "yarn-classic":
            # collect_inputs has already validated membership. The disposable
            # snapshot has no Git root from which Core could rediscover ownership.
            classic_lock = snapshot / "yarn.lock"
            missing_exact = [name for name in manifests
                             if not manual.yarn_classic_finding_roots(
                                 (snapshot / name).parent, set(), lock_path=classic_lock,
                             )["complete"]]
            if missing_exact:
                report["coverage"].update({
                    "complete": False,
                    "unresolvedEdges": [f"CLASSIC_EXACT_SELECTOR_COVERAGE:{name}" for name in missing_exact],
                })
                raise AuditError("classic-audit-selector-incomplete",
                                 "Yarn lock does not cover every captured declaration by exact selector")
            inventories = classic_inventories or [
                manual.canonical_yarn_inventory((snapshot / name).parent, lock_path=classic_lock)
                for name in manifests
            ]
            inventory = {"pairs": sorted(set(tuple(p) for data in inventories for p in data["pairs"])),
                "directPackages": sorted(set(p for data in inventories for p in data["directPackages"])),
                "unresolvedEdges": sorted(set(p for data in inventories for p in data["unresolvedEdges"])),
                "complete": all(data["complete"] for data in inventories)}
            issues.extend(inventory["unresolvedEdges"])
            report["coverage"]["basis"] = "YARN_LOCK_EXACT_PACKAGE_VERSION_INVENTORY"
            report["coverage"]["packageVersionPairs"] = len(inventory["pairs"])
            audit_cwd = private / "inventory"
            audit_cwd.mkdir()
            path_map = manual._write_yarn_inventory_lock(audit_cwd, inventory)
            shutil.copyfile(snapshot / ".npmrc", audit_cwd / ".npmrc")
        else:
            audit_cwd = snapshot
        executable = "yarn" if manager == "yarn-berry" else "npm"
        launcher = [executable]
        if yarn_candidate:
            launcher = [candidate["nodePath"], candidate["yarnCliPath"]]
            for path, expected in zip(launcher, (candidate["nodeSha256"], candidate["yarnCliSha256"])):
                binary = Path(path)
                if not binary.is_file() or binary.resolve() != binary:
                    raise AuditError("candidate-audit-cli-mismatch", "native executable is absent or not resolved")
                with binary.open("rb") as stream:
                    if hashlib.file_digest(stream, "sha256").hexdigest() != expected:
                        raise AuditError("candidate-audit-cli-mismatch", "native executable differs from the resolver receipt")
            runner.yarn_candidate_launcher = launcher
        if private_scopes and audit_guard_status is not None:
            arm_audit_guard(runner, registry, audit_guard_status, coverage_registry)
        code, version, _ = runner.run([*launcher, "--version"], audit_cwd)
        if (private_scopes and audit_guard_status is not None and audit_guard_status.is_file()
                and audit_guard_status.read_text(encoding="ascii") == "denied"):
            raise AuditError("standalone-audit-egress-denied", "Native executable attempted unapproved egress")
        check_candidate_snapshot()
        match = re.fullmatch(r"(\d+)\.\d+\.\d+(?:[-+][\w.-]+)?", version.strip())
        if code != 0 or not match or (executable == "npm" and int(match[1]) < 7) or (executable == "yarn" and int(match[1]) < 2):
            raise AuditError("unsupported-cli-version", "require npm >= 7 or a prepared Yarn Berry >= 2; no CLI will be downloaded")
        if yarn_candidate and (int(match[1]) < 4 or version.strip() != candidate["yarnVersion"]):
            raise AuditError("candidate-audit-cli-mismatch", "native Yarn CLI differs from the resolver receipt")
        report["provenance"]["auditCli"] = {"name": executable, "version": version.strip()}
        if manager == "yarn-berry":
            command = [*launcher, "npm", "audit", "--all", "--recursive", "--json"]
            if int(match[1]) >= 4:
                command.append("--no-deprecations")
        else:
            command = ["npm", "audit", "--json", "--package-lock-only", "--ignore-scripts", "--audit-level=info",
                       "--include=dev", "--include=optional", "--include=peer", "--registry", registry]
            if manager == "yarn-classic":
                command.append("--legacy-peer-deps")
            if candidate is not None:
                command.extend(("--workspaces=true", "--include-workspace-root=true", "--include=prod"))
        if audit_guard_status is not None and not private_scopes:
            arm_audit_guard(runner, registry, audit_guard_status, coverage_registry)
        code, stdout, stderr = runner.run(command, audit_cwd)
        if audit_guard_status is not None:
            observed = audit_guard_status.read_text(encoding="ascii") if audit_guard_status.is_file() else ""
            if coverage_registry is not None and observed != "denied":
                if observed == "observed":
                    report["coverage"]["advisoryFeed"] = "HOST_GATEWAY_ATTESTED"
                else:
                    issues.append("ADVISORY_FEED_COVERAGE_UNPROVEN")
            elif observed != "observed":
                raise AuditError("standalone-audit-egress-denied",
                                 "native guarded audit did not complete on the approved endpoint")
        check_candidate_snapshot()
        # Yarn 4.9.x's --json --no-deprecations emits no JSON when the audit
        # endpoint returned an empty advisory map. Accept the documented CLI
        # success signal only for native Yarn 4+, never npm or an error/stderr.
        # The native integration gate covers both clean and registry-503 cases.
        berry_empty_success = (
            manager == "yarn-berry" and int(match[1]) >= 4
            and code == 0 and not stdout.strip() and not stderr.strip()
        )
        security = normalize_audit(
            stdout, code, manager, confirmed_empty_success=berry_empty_success
        )
        security["auditExitCode"] = code
        if inventory is not None:
            for item in security["packages"]:
                mapped = [path_map[path] for path in item["nodes"] if path in path_map]
                item["versions"] = sorted({p["version"] for p in mapped})
                item["nodes"] = [f'yarn.lock:{p["name"]}@{p["version"]}' for p in mapped]
                item["fixAvailable"] = "NOT_EVALUATED"
            security["counts"]["reportedNodesBySeverity"] = None
            security["nodeUnit"] = "PACKAGE_VERSION_PAIRS_NOT_INSTALL_PATHS"
            high_priority = [item for item in security["packages"] if item["severity"] in {"critical", "high"}]
            affected = {(item["name"], version) for item in high_priority for version in item["versions"]}
            trace_roots = getattr(manual, "yarn_classic_finding_roots", None)
            if affected and trace_roots is not None:
                traces = [(name, trace_roots((snapshot / name).parent, affected, lock_path=classic_lock))
                          for name in manifests]
                complete = all(trace["complete"] for _, trace in traces)
                for item in high_priority:
                    versions = []
                    for version in item["versions"]:
                        pair = (item["name"], version)
                        root_count = sum(trace["findings"][pair]["rootCount"] for _, trace in traces)
                        paths = []
                        for manifest_name, trace in traces:
                            paths.extend(
                                {**path, "manifest": manifest_name}
                                for path in trace["findings"][pair]["paths"][:4 - len(paths)]
                            )
                        versions.append({"version": version, "rootCount": root_count,
                                         "paths": paths, "pathsTruncated": root_count > len(paths)})
                    item["lockfileRootAttribution"] = {
                        "basis": "YARN_CLASSIC_EXACT_LOCKFILE_SELECTORS",
                        "complete": complete and bool(versions) and all(v["rootCount"] > 0 for v in versions),
                        "versions": versions,
                    }
        else:
            security["nodeUnit"] = "LOCKFILE_PATHS" if manager == "npm" else "NOT_REPORTED"
        report["security"] = security
        policy_result = None
        if candidate_policy is not None:
            from deploom_mcp.workspace_candidate_policy import audit_candidate_policy

            report["lag"], policy_result = audit_candidate_policy(
                inputs, manifests, metadata_registry, stdout, candidate_policy,
                seconds=max(0.0, request["deadlineSeconds"] - (time.monotonic() - started)),
                use_system_proxy=request.get("useSystemProxy", False),
            )
        elif request["includeLag"]:
            rows = []
            for name in manifests:
                directory = (snapshot / name).parent
                found = manual.check_lag(directory, manual.direct_dependencies(directory), metadata_registry,
                                         request["lagMonths"], {}, None)
                rows.extend({**row, "manifest": name} for row in found)
            known = sum(row.get("status") in ("ok", "lagging") for row in rows)
            report["lag"] = {"requested": True, "status": "COMPLETE" if known == len(rows) else "INCOMPLETE",
                "complete": known == len(rows), "basis": "MANIFEST_DECLARED_VERSION_NOT_INSTALLED",
                "months": request["lagMonths"], "totalDeclarations": len(rows), "unknownDeclarations": len(rows) - known,
                "okDeclarations": sum(row.get("status") == "ok" for row in rows), "rows": rows,
                "policyAttainment": "NOT_ASSESSED"}
        if request.get("upgradeSource") == "live":
            if runner.view_denied.is_set():
                raise AuditError("standalone-audit-egress-denied", "The metadata route was not verified")
            result = assess(manual, snapshot, registry, inventory, path_map, stdout, code, rows, report["generatedAt"],
                            trial=trial, change=change, group=request.get("parentGroup"))
            report["lag"].update(complete=result["freshness"]["unknown"] == 0,
                                 unknownDeclarations=result["freshness"]["unknown"],
                                 okDeclarations=result["freshness"]["confirmed"])
            report["lag"]["status"] = "COMPLETE" if report["lag"]["complete"] else "INCOMPLETE"
        after, _, after_issues = collect_inputs(root, project, standalone=bool(request.get("upgradeSource")))
        report["inputIntegrity"] = "UNCHANGED" if _digest(after) == report["sourceInputSha256"] else "CHANGED"
        if report["inputIntegrity"] != "UNCHANGED":
            issues.append("SOURCE_CHANGED_DURING_AUDIT")
        issues.extend(after_issues)
        report["coverage"]["unresolvedEdges"] = sorted(set(issues))
        report["coverage"]["complete"] = not issues
        if issues:
            security["complete"], security["verdict"] = False, "UNKNOWN"
            security["observedFindingsRetained"] = True
        if request.get("upgradeSource") == "live" and security["complete"]:
            report["postUpgradeAssessment"] = result
        if candidate is not None and security["complete"]:
            report["candidateAudit"]["status"] = "BOUND_SECURITY_AUDIT_COMPLETE"
            report["candidateAudit"]["sourceInputSha256"] = report["sourceInputSha256"]
        if policy_result is not None:
            if not security["complete"]:
                policy_result["verdict"] = "UNKNOWN"
                report["lag"]["policyAttainment"] = "UNKNOWN"
            report["candidateAudit"]["finalPolicy"] = policy_result["verdict"]
            report["candidateAudit"]["policyAssessment"] = policy_result
        report["ok"] = True
        lag_required = request["includeLag"] or candidate_policy is not None
        report["status"] = "COMPLETE" if security["complete"] and (not lag_required or report["lag"]["complete"]) else "INCOMPLETE"
    except AuditError as exc:
        report["error"] = {"code": exc.code, "message": str(exc)}
    except Exception as exc:
        report["error"] = {"code": "audit-worker-error", "message": type(exc).__name__}
    report["commands"] = runner.commands
    report["durationSeconds"] = round(time.monotonic() - started, 4)
    report["limitations"] = ["Known-advisory evidence; exploitability and runtime are outside this audit.",
                             "The audit runs without installation, audit fix or automatic upgrades."]
    if candidate_policy is not None:
        report["limitations"].append("Policy evidence applies only to the exact candidate lock and policy digest.")
    return runner.redact(report)


def main() -> int:
    request = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    report = execute(request)
    Path(sys.argv[2]).write_text(json.dumps(report, ensure_ascii=False), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
