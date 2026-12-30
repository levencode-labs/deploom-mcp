"""Bounded local candidate discovery for explicit migration requests."""
from collections import Counter
from dataclasses import dataclass
from itertools import groupby, islice
import json
import os
from pathlib import Path
import re
import stat
import time
import uuid

from .goal_contract import GoalContractError
from .goal_report import _plain_under
from .migration_sources import digest, encoded
from .workspace_input_io import bound_directory
from .workspace_inventory import _read_bytes

SUFFIXES = {'.js', '.jsx', '.mjs', '.cjs', '.ts', '.tsx', '.mts', '.cts'}
EXCLUDED = {'node_modules', '.git', '.dependency-roadmap', '.idea', '.vs', '.vscode', '.fleet', '.claude', '.codex'}
_UNSUPPORTED = {'.vue', '.svelte', '.astro'}
_TS_CONFIG = re.compile(r'tsconfig(?:\.[A-Za-z0-9_-]+)*\.json')
# Each request has separate limits for local candidate discovery and TypeScript.
_MAX_ENTRIES = 32768
_MAX_DIRECTORY_ENTRIES = 8192
_MAX_FILES = 16384
_MAX_DISCOVERY_BYTES = 48 * 1024 * 1024
_MAX_FILE_BYTES = 131072
_MAX_AST_FILES = 96
_MAX_AST_BYTES = 1048576
_MAX_PAYLOAD_BYTES = 2 * 1024 * 1024
_MAX_DEPTH = 64
_TOKEN = re.compile(r'[a-f0-9]{32}')
_SHA = re.compile(r'[a-f0-9]{64}')
_RECEIPT_TTL = 15 * 60
_MAX_RECEIPTS = 256
_RECEIPT_BYTES = 32768
_ESCAPE = re.compile(
    r'\\(?:u\{([0-9a-fA-F]{1,6})\}|u([0-9a-fA-F]{4})|x([0-9a-fA-F]{2})'
    r'|([0-3][0-7]{0,2}|[4-7][0-7]?)|(\r\n|[\r\n\u2028\u2029])|([^\r\n\u2028\u2029]))'
)
_CONTROL_ESCAPES = dict(zip('bfnrtv', '\b\f\n\r\t\v'))


def _unescape(match):
    brace, unicode, hex_byte, octal, newline, other = match.groups()
    if hex_value := brace or unicode or hex_byte:
        point = int(hex_value, 16)
        return chr(point) if point <= 0x10ffff else '\0'
    if octal:
        return chr(int(octal, 8))
    return '' if newline else _CONTROL_ESCAPES.get(other, other)


def _literal_pattern(names, *, subpaths=False):
    choices = '|'.join(re.escape(name) for name in sorted(names))
    after = r"""['"\x60/]""" if subpaths else r"""['"\x60]"""
    return re.compile(r"""['"\x60](""" + choices + r')(?=' + after + ')') if choices else None


def _file_settings(name, config_keys):
    keys = {package: selectors for pattern, package, selectors in config_keys
            if pattern.fullmatch(name)}
    return keys, bool(keys) or _TS_CONFIG.fullmatch(name) is not None


def _valid_part(part):
    return (isinstance(part, str) and part not in {'', '.', '..'} and len(part) <= 255
            and part.isprintable() and not any(char in part for char in ('/', '\\', ':', '\0')))


@dataclass
class Candidate:
    path: str
    sha: str
    size: int
    packages: set
    important: bool
    keys: dict
    module_names: tuple = ()


def _inventory(project, root_handle, config_keys, deadline, start, end, classify):
    entries = []
    eligible = 0
    metadata_bytes = 0
    listed = 0
    stopped = None

    def stop(reason):
        nonlocal stopped
        stopped = reason
        return True

    def walk(parent, prefix, binding):
        nonlocal eligible, metadata_bytes, listed
        if time.monotonic() >= deadline:
            return stop('DISCOVERY_TIME_BUDGET')
        try:
            with os.scandir(binding.path if os.name == 'nt' else binding.fd) as children:
                limit = min(_MAX_DIRECTORY_ENTRIES, _MAX_ENTRIES - listed)
                children = list(islice(children, limit + 1))
            if len(children) > limit:
                if limit < _MAX_DIRECTORY_ENTRIES:
                    return stop('DISCOVERY_ENTRY_BUDGET')
                entries.append((prefix, 'DIRECTORY_ENTRY_LIMIT', None))
                listed += limit + 1
                return False
            listed += len(children)
        except OSError:
            entries.append((prefix, 'UNREADABLE_DIRECTORY', None))
            return False
        for child in sorted(children, key=lambda item: item.name):
            parts = (*prefix, child.name)
            if parts < start and parts != start[:len(parts)]:
                continue
            if end and parts > end:
                return True
            if time.monotonic() >= deadline:
                return stop('DISCOVERY_TIME_BUDGET')
            path = parent / child.name
            try:
                info = child.stat(follow_symlinks=False)
            except OSError:
                if parts > start:
                    entries.append((parts, 'UNREADABLE_ENTRY', None))
                continue
            directory = stat.S_ISDIR(info.st_mode)
            linked = stat.S_ISLNK(info.st_mode) or bool(getattr(info, 'st_file_attributes', 0) & 0x400)
            blocked = not _valid_part(child.name) or linked
            descends = directory and not blocked and child.name not in EXCLUDED and len(parts) < _MAX_DEPTH
            if parts > start:
                sha = None
                if blocked:
                    kind = 'UNSAFE'
                elif directory:
                    kind = 'DIRECTORY' if descends else ('EXCLUDED' if child.name in EXCLUDED else 'DEPTH_LIMIT')
                else:
                    keys, config = _file_settings(child.name, config_keys)
                    suffix = path.suffix.lower()
                    if suffix in _UNSUPPORTED or not stat.S_ISREG(info.st_mode):
                        kind = 'UNSUPPORTED'
                    elif config or suffix in SUFFIXES:
                        if eligible >= _MAX_FILES:
                            return stop('DISCOVERY_FILE_BUDGET')
                        eligible += 1
                        if info.st_size > _MAX_FILE_BYTES:
                            kind = 'OVERSIZED'
                        else:
                            if metadata_bytes + info.st_size > _MAX_DISCOVERY_BYTES:
                                return stop('DISCOVERY_BYTE_BUDGET')
                            metadata_bytes += info.st_size
                            kind, sha = classify(path, binding, parts, info.st_size, keys, config)
                    else:
                        kind = 'IGNORED'
                entries.append((parts, kind, sha))
            if descends:
                try:
                    with bound_directory(parent, path, binding.fd) as child_binding:
                        if walk(path, parts, child_binding):
                            return True
                except (OSError, GoalContractError):
                    entries.append((parts, 'UNREADABLE_DIRECTORY', None))
            if parts == end:
                return True
        return False

    with bound_directory(project, project, root_handle) as binding:
        walk(project, (), binding)
    return entries, stopped


def _module_names(path):
    # A sampled file cannot claim a shorthand that also matches a prefiltered,
    # unreadable or deferred sibling. These are syntax hints, never runtime resolution.
    stem, dot, ext = path.rpartition('.')
    if not dot or '.' + ext.lower() not in SUFFIXES:
        return ()
    return (path, stem, stem[:-6]) if stem.endswith('/index') else (path, stem)


def _walk(project, root_handle, packages, priority, config_keys, deadline, *, start=(), end=(), jsx=False):
    literal = _literal_pattern(packages, subpaths=True)
    symbols = {}
    for changes in priority.values():
        for change in changes:
            if change['specifier']:
                symbols.setdefault(change['specifier'], []).append(change['symbols'])
    preferred = _literal_pattern(symbols)
    candidates = []
    read_bytes = 0

    def classify(path, binding, parts, size, keys, config):
        # Read while the parent is already bound. Reopening its entire ancestor chain
        # for each group of files consumed most of the discovery budget on Windows.
        nonlocal read_bytes
        try:
            raw = _read_bytes(path, size, parent_binding=binding)
        except (OSError, GoalContractError):
            return 'UNREADABLE_SOURCE', None
        read_bytes += len(raw)
        sha = digest(raw)
        try:
            source = raw.decode('utf-8-sig')
        except UnicodeDecodeError:
            return 'INVALID_ENCODING', sha
        # Check both spellings. Normalization can only admit extra candidates, never a finding.
        normalized = _ESCAPE.sub(_unescape, source) if '\\' in source else source
        matched = set(literal.findall(source)) if literal else set()
        if literal and normalized != source:
            matched.update(literal.findall(normalized))
        # Only the opt-in JSX path needs files which refer exclusively to local modules.
        relative = jsx and ("'." in normalized or '".' in normalized)
        if not (matched or config or relative):
            return 'PREFILTERED', sha
        profile_specs = set(preferred.findall(source)) if preferred else set()
        if preferred and normalized != source:
            profile_specs.update(preferred.findall(normalized))
        important = bool(keys) or any(not group or any(symbol in normalized or symbol in source for symbol in group)
                                  for specifier in profile_specs for group in symbols[specifier])
        candidates.append(Candidate('/'.join(parts), sha, len(raw), matched, important, keys))
        return 'CANDIDATE', sha

    visited, stopped = _inventory(project, root_handle, config_keys, deadline, start, end, classify)
    counts = Counter(kind for _, kind, _ in visited)
    unreadable = sum(counts[kind] for kind in ('UNREADABLE_DIRECTORY', 'UNREADABLE_ENTRY', 'UNREADABLE_SOURCE', 'INVALID_ENCODING'))
    discovered = sum(counts[kind] for kind in ('PREFILTERED', 'CANDIDATE', 'INVALID_ENCODING'))
    coverage = dict(eligible=discovered + counts['OVERSIZED'] + counts['UNREADABLE_SOURCE'],
                    scanned=0, excludedDirectories=counts['EXCLUDED'], unreadable=unreadable,
                    unsupported=counts['UNSAFE'] + counts['UNSUPPORTED'], limitReached=False,
                    discoveryEntries=len(visited), discoveryFiles=discovered, discoveryBytes=read_bytes,
                    oversizedFiles=counts['OVERSIZED'], directoryEntriesLimited=counts['DIRECTORY_ENTRY_LIMIT'],
                    pathDepthLimited=counts['DEPTH_LIMIT'], invalidEncodingFiles=counts['INVALID_ENCODING'],
                    unsafeEntries=counts['UNSAFE'], prefilteredFiles=counts['PREFILTERED'],
                    candidateFiles=len(candidates), discoveryStopReason=stopped,
                    unreadableDirectories=counts['UNREADABLE_DIRECTORY'])
    if jsx and not (start or stopped or end or counts['DIRECTORY_ENTRY_LIMIT'] or counts['UNREADABLE_DIRECTORY']):
        names = Counter(name for parts, _, _ in visited for name in _module_names('/'.join(parts)))
        for candidate in candidates:
            candidate.module_names = tuple(name for name in _module_names(candidate.path) if names[name] == 1)
    frequency = Counter(package for candidate in candidates for package in candidate.packages)
    candidates.sort(key=lambda candidate: (
        not candidate.important, not candidate.packages,
        min((frequency[package] for package in candidate.packages), default=0), candidate.path
    ))
    # ASCII escaping allows a rejected filesystem spelling to contribute to the page identity.
    fingerprint = digest(json.dumps(visited, ensure_ascii=True, separators=(',', ':')).encode('ascii'))
    cursor = visited[-1][0] if visited else start
    return coverage, candidates, fingerprint, cursor


def _receipt_path(state, token):
    if not isinstance(token, str) or not _TOKEN.fullmatch(token):
        raise GoalContractError('USAGE_CONTINUATION_INVALID')
    return _plain_under(state / 'migration-usage-continuations' / (token + '.json'), state)


def _cursor(value):
    return (isinstance(value, list) and len(value) <= _MAX_DEPTH
            and all(_valid_part(part) for part in value))


def _read_receipt(state, token, context):
    try:
        path = _receipt_path(state, token)
        row = json.loads(_read_bytes(path, _RECEIPT_BYTES, root=state))
        if (not isinstance(row, dict) or set(row) != {'context', 'created', 'start', 'end', 'fingerprint', 'offset'}
                or not _cursor(row['start']) or not _cursor(row['end'])
                or (row['end'] and row['start'] >= row['end'])
                or not isinstance(row['fingerprint'], str) or not _SHA.fullmatch(row['fingerprint'])
                or type(row['created']) is not int or type(row['offset']) is not int
                or not 0 <= row['offset'] <= _MAX_FILES or not (row['end'] or row['offset'])):
            raise GoalContractError('USAGE_CONTINUATION_INVALID')
    except (OSError, ValueError, RecursionError, GoalContractError) as error:
        raise GoalContractError('USAGE_CONTINUATION_INVALID') from error
    if row['context'] != context or not 0 <= time.time() - row['created'] <= _RECEIPT_TTL:
        raise GoalContractError('USAGE_CONTINUATION_STALE')
    return row


def save_receipt(state, receipt):
    token = uuid.uuid4().hex
    path = _receipt_path(state, token)
    payload = encoded(dict(receipt, created=int(time.time())))
    if len(payload) > _RECEIPT_BYTES:
        raise GoalContractError('USAGE_CONTINUATION_UNAVAILABLE')
    path.parent.mkdir(parents=True, exist_ok=True)
    with bound_directory(state, path.parent) as binding:
        live = 0
        with os.scandir(binding.path if os.name == 'nt' else binding.fd) as entries:
            for entry in islice(entries, _MAX_RECEIPTS + 1):
                if not entry.name.endswith('.json') or not _TOKEN.fullmatch(entry.name[:-5]):
                    live += 1
                    continue
                try:
                    info = entry.stat(follow_symlinks=False)
                    if stat.S_ISREG(info.st_mode) and not getattr(info, 'st_file_attributes', 0) & 0x400:
                        if time.time() - info.st_mtime > _RECEIPT_TTL:
                            if os.name == 'nt':
                                (path.parent / entry.name).unlink()
                            else:
                                os.unlink(entry.name, dir_fd=binding.fd)
                            continue
                    live += 1
                except FileNotFoundError:
                    continue
        if live >= _MAX_RECEIPTS:
            raise GoalContractError('USAGE_CONTINUATION_UNAVAILABLE')
        if os.name == 'nt':
            with path.open('xb') as stream:
                stream.write(payload)
        else:
            fd = os.open(path.name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=binding.fd)
            with os.fdopen(fd, 'wb') as stream:
                stream.write(payload)
    return token


def collect(project, state, root_handle, packages, priority, config_keys, deadline, context, continuation, *, jsx=False):
    discovery_deadline = deadline - 5
    start, boundary, offset = (), (), 0

    def scan(**scope):
        return _walk(project, root_handle, packages, priority, config_keys, discovery_deadline, jsx=jsx, **scope)

    if continuation is not None:
        receipt = _read_receipt(state, continuation, context)
        start, boundary, offset = tuple(receipt['start']), tuple(receipt['end']), receipt['offset']
        page = scan(start=start, end=boundary)
        coverage, candidates, fingerprint, cursor = page
        if coverage['discoveryStopReason'] == 'DISCOVERY_TIME_BUDGET':
            raise GoalContractError('USAGE_DEADLINE')
        if fingerprint != receipt['fingerprint'] or (boundary and boundary != cursor) or offset > len(candidates):
            raise GoalContractError('USAGE_CONTINUATION_STALE')
        if offset == 0:
            start, boundary = boundary, ()
            page = scan(start=start)
    else:
        page = scan()
    coverage, candidates, fingerprint, cursor = page
    stopped = coverage['discoveryStopReason']
    more = bool(stopped or boundary)
    if more:
        boundary = cursor
    if more and not stopped:
        coverage['discoveryStopReason'] = 'DISCOVERY_PAGE_BOUNDARY'
    coverage['enumerationComplete'] = not (start or more or coverage['directoryEntriesLimited']
                                           or coverage['pathDepthLimited'] or coverage['unreadableDirectories'])
    coverage['discoveryHasMore'] = more
    coverage['strategy'] = 'PACKAGE_LITERAL_CANDIDATES'
    coverage['scope'] = 'CURRENT_PAGE_ONLY'
    coverage['discoveryManifestDigest'] = fingerprint
    coverage['candidateOffset'] = offset

    files, identities = [], []
    raw_bytes = 0
    payload_bytes = len(encoded({'files': [], 'packages': packages, 'priority': priority, 'directed': True}))
    if jsx:
        coverage['strategy'] = 'PACKAGE_AND_RELATIVE_IMPORT_CANDIDATES'
        payload_bytes += len(b',"jsx":true')
    index = offset
    # Candidate rank is stable between pages. Read each selected file from its bound parent again.
    for parent, group in groupby(candidates[offset:], key=lambda row: (project / row.path).parent):
        if len(files) >= _MAX_AST_FILES or time.monotonic() >= deadline - 2:
            break
        with bound_directory(project, parent, root_handle) as binding:
            for candidate in group:
                if (len(files) >= _MAX_AST_FILES or raw_bytes + candidate.size > _MAX_AST_BYTES
                        or time.monotonic() >= deadline - 2):
                    break
                try:
                    raw = _read_bytes(project / candidate.path, _MAX_FILE_BYTES, parent_binding=binding)
                except (OSError, GoalContractError) as error:
                    raise GoalContractError('USAGE_SOURCE_CHANGED') from error
                if digest(raw) != candidate.sha:
                    raise GoalContractError('USAGE_SOURCE_CHANGED')
                row = {'path': candidate.path, 'text': raw.decode('utf-8-sig'), 'configKeys': candidate.keys}
                if jsx:
                    row['moduleNames'] = candidate.module_names
                size = len(encoded(row)) + 1
                if payload_bytes + size > _MAX_PAYLOAD_BYTES:
                    break
                payload_bytes += size
                raw_bytes += candidate.size
                files.append(row)
                identities.append((candidate.path, candidate.sha))
                index += 1
            else:
                continue
            break
    coverage['scanned'] = len(files)
    coverage['deferredCandidates'] = len(candidates) - index
    coverage['limitReached'] = bool(more or coverage['deferredCandidates'] or coverage['oversizedFiles']
                                    or coverage['directoryEntriesLimited'] or coverage['pathDepthLimited'])
    next_receipt = None
    if _cursor(list(boundary)) and ((index < len(candidates) and index > offset)
                                    or (index == len(candidates) and more and cursor != start)):
        next_receipt = dict(context=context, start=start, end=boundary, fingerprint=fingerprint,
                            offset=index if index < len(candidates) else 0)
    return files, identities, coverage, next_receipt
