"""Bounded observations for explicit refresh and one shared diagnostic vocabulary.

No error text, request headers, URL query, private path or corpus content is
retained. Observations explain an attempt; they never authorize cached data.
"""
from __future__ import annotations

from collections import Counter
from contextlib import contextmanager
from contextvars import ContextVar
import hashlib
from http.client import HTTPException
import re
import socket
import ssl
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit

from cryptography.exceptions import InvalidSignature

_CURRENT = ContextVar("deploom_refresh_observations", default=None)
MAX_EVENTS = 8
_SHA = re.compile(r"[a-f0-9]{64}\Z")
MECHANISMS = frozenset({"HTTP_ERROR", "DNS_FAILURE", "TLS_FAILURE", "TIMEOUT",
                        "CONNECTION_FAILURE", "HTTP_PROTOCOL_FAILURE", "UNCLASSIFIED"})
_POLICY_MECHANISMS = frozenset({
    "SIGNATURE_INVALID", "KNOWLEDGE_FRESHNESS_EXPIRED", "KNOWLEDGE_FRESHNESS_NOT_YET_VALID",
    "KNOWLEDGE_FRESHNESS_INVALID", "KNOWLEDGE_FRESHNESS_MISSING", "SNAPSHOT_STALE",
    "REFRESH_DISABLED_BY_POLICY",
})
_MAX_COUNT = (1 << 53) - 1


def resource_fingerprint(url):
    try:
        value = urlsplit(url)
        # A redirect's expiring token and a private user-info component must not
        # enter either the log or its fingerprint. The path remains opaque.
        resource = f"{value.scheme.lower()}://{value.hostname or ''}:{value.port or ''}{value.path}"
        return hashlib.sha256(resource.encode("utf-8")).hexdigest()
    except (ValueError, TypeError, UnicodeError):
        return None


def failure(exc):
    """Classify only known exception types, never guess from an error message."""
    if isinstance(exc, InvalidSignature):
        return {"category": "VERIFIER_REJECTED", "mechanism": "SIGNATURE_INVALID"}
    reason = getattr(exc, "reason", None)
    if isinstance(reason, str) and reason in {
        "KNOWLEDGE_FRESHNESS_EXPIRED", "KNOWLEDGE_FRESHNESS_NOT_YET_VALID",
        "KNOWLEDGE_FRESHNESS_INVALID", "KNOWLEDGE_FRESHNESS_MISSING", "SNAPSHOT_STALE",
        "REFRESH_DISABLED_BY_POLICY",
    }:
        return {"category": "POLICY" if reason == "REFRESH_DISABLED_BY_POLICY" else "VERIFIER_REJECTED",
                "mechanism": reason}
    if isinstance(exc, HTTPError):
        return {"category": "TRANSPORT_FAILURE", "mechanism": "HTTP_ERROR", "httpStatus": exc.code}
    underlying = exc.reason if isinstance(exc, URLError) else exc
    mechanism = ("DNS_FAILURE" if isinstance(underlying, socket.gaierror) else
                 "TLS_FAILURE" if isinstance(underlying, ssl.SSLError) else
                 "TIMEOUT" if isinstance(underlying, (TimeoutError, socket.timeout)) else
                 "CONNECTION_FAILURE" if isinstance(underlying, ConnectionError) else
                 "HTTP_PROTOCOL_FAILURE" if isinstance(underlying, HTTPException) else "UNCLASSIFIED")
    return {"category": "TRANSPORT_FAILURE" if mechanism != "UNCLASSIFIED" else "UNCLASSIFIED",
            "mechanism": mechanism}


@contextmanager
def capture(*, report=None):
    if report is None:
        report = {}
    report.update(events=[], truncated=False, total=0)
    token = _CURRENT.set(report)
    try:
        yield report
    finally:
        _CURRENT.reset(token)


def observe(url, *, http_status=None, error=None):
    report = _CURRENT.get()
    if report is None:
        return
    report["total"] += 1
    problem = failure(error) if error is not None else {}
    if problem:
        report.setdefault("failureCounts", Counter()).update([problem["mechanism"]])
    if len(report["events"]) == MAX_EVENTS:
        report["truncated"] = True
        return
    event = {"resourceSha256": resource_fingerprint(url)}
    if type(http_status) is int and 100 <= http_status <= 999:
        event["httpStatus"] = http_status
    report["events"].append({**event, **problem})


def merge_worker(worker):
    """Merge a completed worker in request order, retaining the shared sample cap."""
    report = _CURRENT.get()
    if report is None or not worker:
        return
    report["total"] += worker["total"]
    report["events"].extend(worker["events"][:MAX_EVENTS - len(report["events"])])
    report["truncated"] = report["total"] > len(report["events"])
    if counts := worker.get("failureCounts"):
        report.setdefault("failureCounts", Counter()).update(counts)
    if problem := worker.get("failure"):
        report.setdefault("workerFailureCounts", Counter()).update([problem["mechanism"]])


def record_failure(exc):
    report = _CURRENT.get()
    if report is not None:
        report["failure"] = failure(exc)


def projection(value):
    """Revalidate even on history reads; arbitrary saved fields are never echoed."""
    if not isinstance(value, dict):
        return None
    result = {"events": [], "truncated": value.get("truncated") is True,
              "authority": "OPERATIONAL_HISTORY_ONLY"}
    def safe(row):
        if not isinstance(row, dict):
            return {}
        out = {}
        digest = row.get("resourceSha256")
        if isinstance(digest, str) and _SHA.fullmatch(digest):
            out["resourceSha256"] = digest
        code = row.get("httpStatus")
        if type(code) is int and 100 <= code <= 999:
            out["httpStatus"] = code
        category, mechanism = row.get("category"), row.get("mechanism")
        if not isinstance(category, str) or not isinstance(mechanism, str):
            return out
        if category in {"TRANSPORT_FAILURE", "UNCLASSIFIED"} and mechanism in MECHANISMS:
            out.update(category=category, mechanism=mechanism)
        elif category in {"VERIFIER_REJECTED", "POLICY"} and mechanism in _POLICY_MECHANISMS:
            out.update(category=category, mechanism=mechanism)
        return out
    events = value.get("events", [])
    if isinstance(events, list):
        result["events"] = [safe(row) for row in events[:MAX_EVENTS]]
        result["truncated"] |= len(events) > MAX_EVENTS
    total = value.get("total")
    if type(total) is int and len(result["events"]) <= total <= _MAX_COUNT:
        result["total"] = total
        result["truncated"] |= total > len(result["events"])
    for key in ("failureCounts", "workerFailureCounts"):
        counts = value.get(key)
        if isinstance(counts, dict):
            recorded = {mechanism: count for mechanism in sorted(MECHANISMS | _POLICY_MECHANISMS)
                        if type(count := counts.get(mechanism)) is int and 0 < count <= _MAX_COUNT}
            if recorded:
                result[key] = recorded
    if isinstance(value.get("failure"), dict):
        result["failure"] = {"category": "UNCLASSIFIED", "mechanism": "UNCLASSIFIED",
                             **safe(value["failure"])}
    return result


_MESSAGES = {
    "TYPED_READER_NOT_ACTIVATED": ("The optional typed edition has not been activated locally.", "After publisher activation, set DEPLOOM_MCP_KNOWLEDGE_V4=1 for an explicit cache refresh."),
    "CORE_POLICY_UNVERIFIED": ("Private scope classification requires a verified Core inventory.", "Restore the intended runtime and verify Core pins before querying knowledge."),
    "READY": ("The local source passed its applicable checks.", "Use its declared evidence scope and verify the receiving project."),
    "EXPIRED": ("The authenticated publication window has expired.", "Run deploom cache refresh explicitly, then repeat deploom diagnose."),
    "MISSING_DATA": ("A usable local snapshot is missing.", "Run an explicit cache refresh or import the approved offline mirror, then repeat diagnostics."),
    "INVALID_SIGNATURE": ("The signature verifier rejected this source.", "Check the trusted publisher/key and reacquire the approved signed edition; do not bypass verification."),
    "INTEGRITY_REJECTED": ("The local index, shard or retained proof could not be verified.", "Retain the failure receipt and explicitly refresh this source from its trusted publisher or mirror."),
    "UNSUPPORTED_SCOPE": ("This source does not cover the requested scope.", "Select a supported scope or obtain evidence for the requested environment."),
    "VERIFIED_NO_MATCH": ("The verified queried edition contains no matching record.", "Inspect official migration guidance and verify the transition on the receiving project."),
    "MATCH_FOUND": ("The verified edition contains advisory evidence for this transition.", "Review applicability, missing observations and required project checks."),
    "BUSY": ("A local cache update is in progress.", "Wait for the active update to finish and repeat this read-only diagnostic."),
    "DISABLED_BY_POLICY": ("The host policy disables this knowledge route.", "Review the intended host policy before explicitly changing or refreshing it."),
    "UNCLASSIFIED": ("The available evidence does not establish a specific cause.", "Inspect the bounded diagnostic receipt and verify the source before retrying."),
}


def diagnosis(code):
    explanation, action = _MESSAGES.get(code, _MESSAGES["UNCLASSIFIED"])
    return {"code": code if code in _MESSAGES else "UNCLASSIFIED", "explanation": explanation, "nextAction": action}


def describe_source(name, row):
    reason = row.get("reason", "")
    freshness = row.get("freshness", "NOT_OBSERVED")
    signature = ("VERIFIED" if row.get("signatureVerified") is True else
                 "INVALID" if row.get("signatureVerified") is False else
                 "NOT_PROVIDED" if name == "osv" else "NOT_OBSERVED")
    completeness = row.get("completeness", "COMPLETE" if row.get("status") == "READY" else "NOT_CHECKED")
    code = ("READY" if row.get("status") == "READY" else
            "TYPED_READER_NOT_ACTIVATED" if reason == "TYPED_READER_NOT_ACTIVATED" else
            "CORE_POLICY_UNVERIFIED" if reason == "CORE_POLICY_UNVERIFIED" else
            "BUSY" if reason == "KNOWLEDGE_SNAPSHOT_BUSY" else
            "EXPIRED" if freshness in {"expired", "EXPIRED"} or reason == "SNAPSHOT_STALE" else
            "INVALID_SIGNATURE" if signature == "INVALID" else
            "UNSUPPORTED_SCOPE" if reason in {"UNSUPPORTED_SCOPE", "PRIVATE_SCOPE_NOT_ENABLED"} else
            "DISABLED_BY_POLICY" if row.get("status") == "DISABLED_BY_POLICY" else
            "MISSING_DATA" if reason in {"SNAPSHOT_UNAVAILABLE", "KNOWLEDGE_SNAPSHOT_UNAVAILABLE",
                                        "OSV_DIRECTORY_NOT_CONFIGURED", "PRIVATE_SNAPSHOT_NOT_CONFIGURED"} else
            "INTEGRITY_REJECTED" if reason in {"SNAPSHOT_INTEGRITY_INVALID", "KNOWLEDGE_INTEGRITY_INVALID",
                 "KNOWLEDGE_BOUNDED_INDEX_UNAVAILABLE", "KNOWLEDGE_BOUNDED_SHARD_UNAVAILABLE",
                 "KNOWLEDGE_FRESHNESS_INVALID", "KNOWLEDGE_FRESHNESS_MISSING", "PRIVATE_SNAPSHOT_INVALID"} else
            "UNCLASSIFIED")
    row["dimensions"] = {"signature": signature, "freshness": freshness,
                         "completeness": completeness, "scope": "ADVISORY_ONLY" if name != "osv" else "NPM_OSV",
                         "matching": "NOT_REQUESTED",
                         "signatureScope": "SIGNED_INDEX" if name in {"knowledgeV2", "knowledgeV3", "knowledgeV4"} else
                                           "NOT_PROVIDED" if name == "osv" else "SIGNED_CORPUS",
                         "publicationSignature": "VERIFIED" if row.get("publicationFreshness") in {
                             "VERIFIED_SIGNED_WINDOW", "VERIFIED_RETAINED_WINDOW"} else "NOT_VERIFIED"}
    row["diagnosis"] = diagnosis(code)
    attempt = row.get("lastRefresh", {})
    observations = projection(attempt.get("observations"))
    if observations is not None:
        attempt["observations"] = observations
        problem = observations.get("failure", {})
        if problem.get("category") == "TRANSPORT_FAILURE":
            attempt["explanation"] = "The refresh failed in transport; current local checks are reported separately."
            attempt["nextAction"] = "Check the network/proxy and publisher availability, then explicitly retry cache refresh."
        elif attempt.get("status") == "UNKNOWN":
            attempt["explanation"] = "The refresh did not produce an accepted source; its mechanism remains as recorded."
            attempt["nextAction"] = "Inspect the recorded mechanism and repeat diagnostics before an explicit retry."
    return row
