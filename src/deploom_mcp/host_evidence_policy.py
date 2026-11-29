"""Host policy for network evidence, separate from cached knowledge eligibility."""

import os
import re


def external_network_evidence_disabled() -> bool:
    return (os.environ.get("DEPLOOM_MCP_LOCAL_CACHE_ONLY") == "1"
            or os.environ.get("DEPLOOM_MCP_DISABLE_EXTERNAL_EVIDENCE") == "1")


def mirror_knowledge_only() -> bool:
    return os.environ.get("DEPLOOM_MCP_RECORDS_MIRROR_ONLY") == "1"


def cached_knowledge_disabled() -> bool:
    return (os.environ.get("DEPLOOM_MCP_KNOWLEDGE_DISABLED") == "1"
            or (os.environ.get("DEPLOOM_MCP_DISABLE_EXTERNAL_EVIDENCE") == "1"
                and not mirror_knowledge_only()))


def private_scopes() -> frozenset[str]:
    raw = os.environ.get("DEPLOOM_MCP_PRIVATE_SCOPES", "")
    if not raw.strip():
        return frozenset()
    scopes = set()
    for item in raw.split(","):
        scope = item.strip()
        name = scope.removeprefix("@")
        if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.~-]{0,213}", name):
            raise ValueError("Invalid host private scope configuration")
        scopes.add("@" + name.lower())
        if not scope.startswith("@"):
            scopes.add(name.lower())
    return frozenset(scopes)


def private_package(package: str) -> bool:
    """Host-declared private scopes take precedence over public-name matches."""
    try:
        return package.partition("/")[0].lower() in private_scopes()
    except ValueError:
        return True
