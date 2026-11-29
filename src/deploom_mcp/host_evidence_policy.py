"""Host policy for network evidence, separate from cached knowledge eligibility."""

from functools import cache
from importlib.util import module_from_spec, spec_from_file_location
import os

from deploom_mcp.distribution import resolve_core_dir


def external_network_evidence_disabled() -> bool:
    return (os.environ.get("DEPLOOM_MCP_LOCAL_CACHE_ONLY") == "1"
            or os.environ.get("DEPLOOM_MCP_DISABLE_EXTERNAL_EVIDENCE") == "1")


def mirror_knowledge_only() -> bool:
    return os.environ.get("DEPLOOM_MCP_RECORDS_MIRROR_ONLY") == "1"


def cached_knowledge_disabled() -> bool:
    return (os.environ.get("DEPLOOM_MCP_KNOWLEDGE_DISABLED") == "1"
            or (os.environ.get("DEPLOOM_MCP_DISABLE_EXTERNAL_EVIDENCE") == "1"
                and not mirror_knowledge_only()))


@cache
def _scope_normalizer():
    path = resolve_core_dir() / "registry_privacy.py"
    spec = spec_from_file_location("deploom_bundled_registry_privacy", path)
    if spec is None or spec.loader is None:
        raise ValueError("Packaged private-scope policy unavailable")
    module = module_from_spec(spec)
    try:
        spec.loader.exec_module(module)
    except (ImportError, OSError, SyntaxError) as exc:
        raise ValueError("Packaged private-scope policy unavailable") from exc
    normalize = getattr(module, "normalize_private_scopes", None)
    if not callable(normalize):
        raise ValueError("Packaged private-scope policy unavailable")
    return normalize


def private_scopes() -> frozenset[str]:
    raw = os.environ.get("DEPLOOM_MCP_PRIVATE_SCOPES", "")
    return _scope_normalizer()(raw) if raw.strip() else frozenset()


def private_package(package: str) -> bool:
    """Restrict possible private packages when the host policy cannot be read."""
    try:
        return package.partition("/")[0].lower() in private_scopes()
    except ValueError:
        return True
