"""Non-authoritative watcher diagnostics for the public React CI fixture only.

The production functions are called exactly once and keep their original result
or exception. No watcher is drained, restarted, cleared or accepted by this code.
Only fixed public fixture names and hashes of other relative paths are retained.
"""
from __future__ import annotations

import contextvars
import hashlib
import os
from pathlib import Path, PureWindowsPath
import re
import stat

MAX_EVENTS = 16
PUBLIC_PATHS = {
    ".": "ROOT",
    "package.json": "ROOT_MANIFEST",
    "package-lock.json": "ROOT_LOCK",
    "packages": "WORKSPACE_PARENT",
    "packages/app": "APP_DIRECTORY",
    "packages/app/package.json": "APP_MANIFEST",
    "packages/app/main.cjs": "APP_SOURCE",
    "packages/legacy": "LEGACY_DIRECTORY",
    "packages/legacy/package.json": "LEGACY_MANIFEST",
    "packages/legacy/main.cjs": "LEGACY_SOURCE",
    "packages/ui": "UI_DIRECTORY",
    "packages/ui/package.json": "UI_MANIFEST",
    "packages/ui/index.cjs": "UI_SOURCE",
    "node_modules": "DEPENDENCY_DIRECTORY",
    ".dependency-roadmap": "DRAIN_DIRECTORY",
}


def path_digest(relative):
    return hashlib.sha256(relative.encode("utf-8", errors="surrogatepass")).hexdigest()


def public_path_catalog():
    return [{"fixturePathId": label, "relativePath": path, "relativePathSha256": path_digest(path)}
            for path, label in PUBLIC_PATHS.items()]


def describe_event(root, action, relative, excluded_names):
    result = {"actionCode": action if type(action) is int and 1 <= action <= 5 else 0,
              "kind": "UNCONFIRMED"}
    if not isinstance(relative, str):
        return result
    normalized = relative.replace("\\", "/")
    result.update(relativePathSha256=path_digest(normalized), pathLength=len(normalized),
                  shortNameShape=bool(re.search(r"~[0-9]+(?:[./]|$)", normalized)))
    parts = normalized.split("/")
    if (not normalized or PureWindowsPath(normalized).drive or normalized.startswith("/")
            or any(part in ("", ".", "..") for part in parts) or "\x00" in normalized or ":" in normalized):
        result["kind"] = "UNSAFE_RELATIVE_PATH"
        return result
    result["excludedComponent"] = any(part in excluded_names for part in parts)
    if normalized in PUBLIC_PATHS:
        result["fixturePathId"] = PUBLIC_PATHS[normalized]
    target = root.joinpath(*parts)
    try:
        observed = os.lstat(target)
        result["kind"] = ("SYMLINK" if stat.S_ISLNK(observed.st_mode)
                          else "REPARSE" if getattr(observed, "st_file_attributes", 0) & 0x400
                          else "DIRECTORY" if stat.S_ISDIR(observed.st_mode)
                          else "FILE" if stat.S_ISREG(observed.st_mode) else "OTHER")
        canonical = target.resolve(strict=True).relative_to(root.resolve(strict=True)).as_posix()
        result.update(canonicalPathSha256=path_digest(canonical),
                      canonicalExcludedComponent=any(part in excluded_names for part in canonical.split("/")))
        if canonical in PUBLIC_PATHS:
            result["canonicalFixturePathId"] = PUBLIC_PATHS[canonical]
    except FileNotFoundError:
        result["kind"] = "MISSING"
    except ValueError:
        result["canonicalScope"] = "OUTSIDE_ROOT"
    except OSError:
        result["canonicalScope"] = "UNCONFIRMED"
    return result


def install(source):
    """Instrument only this fixture process; return a restoration function."""
    original_retain = source._retain_live_source_watcher
    original_filter = source._content_relevant_events
    original_continuity = getattr(source, "source_snapshot_live_source_continuity", None)
    active = contextvars.ContextVar("react_ci_watcher_diagnostics", default=None)
    not_returned = object()

    def content_events(events):
        relevant = original_filter(events)
        frame = active.get()
        if frame is not None:
            # Capture the exact already-filtered list used by the guard, before
            # asynchronous delivery can append more entries to watcher.events.
            try:
                call = frame.get("filterCalls", 0)
                previous = frame.get("events", ())
                remaining = max(0, MAX_EVENTS - len(previous))
                frame.update(deliveredEventCount=len(events), relevantEventCount=len(relevant),
                             events=previous + tuple((call, action, relative) for action, relative in relevant[:remaining]),
                             observedRelevantEventCount=frame.get("observedRelevantEventCount", 0) + len(relevant),
                             filterCalls=call + 1)
            except Exception:
                pass
        return relevant

    def emit_capture(frame, result, live_root, phase):
        # Metadata is observed after the verdict. It cannot prove the kind or
        # content of a path at the earlier notification time.
        try:
            events = frame.get("events", ())
            source.emit_observability_event(
                "ci.fixture.watcher-retention" if phase == "RETENTION" else "ci.fixture.watcher-continuity",
                authority="DIAGNOSTIC_ONLY", guardPhase=phase,
                originalResult=("ACCEPTED" if result is True else "REFUSED" if result is False
                                else "RAISED" if result is not_returned else "OTHER"),
                capture="GUARD_FILTER_INPUT" if "events" in frame else "FILTER_NOT_CALLED",
                filterCalls=frame.get("filterCalls", 0), deliveredEventCount=frame.get("deliveredEventCount", 0),
                relevantEventCount=frame.get("relevantEventCount", 0), retainedEventCount=len(events),
                truncated=frame.get("observedRelevantEventCount", 0) > MAX_EVENTS,
            )
            for index, (call, action, relative) in enumerate(events):
                source.emit_observability_event(
                    "ci.fixture.watcher-event", authority="DIAGNOSTIC_ONLY", guardPhase=phase,
                    eventIndex=index, filterIndex=call,
                    **describe_event(Path(live_root), action, relative, source.DEFAULT_EXCLUDED_DIR_NAMES),
                )
        except Exception:
            # Losing diagnostics never changes acceptance or masks a refusal.
            pass

    def retain(snapshot, candidate, live_root, live_project, *args, **kwargs):
        frame = {}
        token = active.set(frame)
        result = not_returned
        try:
            result = original_retain(snapshot, candidate, live_root, live_project, *args, **kwargs)
            return result
        finally:
            active.reset(token)
            emit_capture(frame, result, live_root, "RETENTION")

    def continuity(snapshot, *args, **kwargs):
        # A nested retention guard owns a separate frame. Its empty filter
        # result must not overwrite the event that triggered live revalidation.
        frame = {}
        token = active.set(frame)
        result = not_returned
        try:
            result = original_continuity(snapshot, *args, **kwargs)
            return result
        finally:
            active.reset(token)
            try:
                live_root = snapshot.git_root or snapshot.original_project_path
                emit_capture(frame, result, live_root, "LIVE_CONTINUITY")
            except Exception:
                pass

    source._content_relevant_events = content_events
    source._retain_live_source_watcher = retain
    if callable(original_continuity):
        source.source_snapshot_live_source_continuity = continuity

    def restore():
        if source._content_relevant_events is content_events:
            source._content_relevant_events = original_filter
        if getattr(source, "source_snapshot_live_source_continuity", None) is continuity:
            source.source_snapshot_live_source_continuity = original_continuity
        if source._retain_live_source_watcher is retain:
            source._retain_live_source_watcher = original_retain
    return restore
