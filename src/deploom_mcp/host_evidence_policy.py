"""Host policy for network evidence, separate from cached knowledge eligibility."""

import os


def external_network_evidence_disabled() -> bool:
    return (os.environ.get("DEPLOOM_MCP_LOCAL_CACHE_ONLY") == "1"
            or os.environ.get("DEPLOOM_MCP_DISABLE_EXTERNAL_EVIDENCE") == "1")


def mirror_knowledge_only() -> bool:
    return os.environ.get("DEPLOOM_MCP_RECORDS_MIRROR_ONLY") == "1"


def cached_knowledge_disabled() -> bool:
    return (os.environ.get("DEPLOOM_MCP_KNOWLEDGE_DISABLED") == "1"
            or (os.environ.get("DEPLOOM_MCP_DISABLE_EXTERNAL_EVIDENCE") == "1"
                and not mirror_knowledge_only()))


def private_package(package: str) -> bool:
    """Host-declared private scopes take precedence over public-name matches."""
    for item in os.environ.get("DEPLOOM_MCP_PRIVATE_SCOPES", "").split(","):
        scope = item.strip().lower()
        if not scope:
            continue
        if not scope.startswith("@"):
            scope = "@" + scope
        if package == scope or package.startswith(scope.rstrip("/") + "/"):
            return True
    return False
