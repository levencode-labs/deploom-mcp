"""Local syntax observations only. No source bodies leave the trusted host."""
from __future__ import annotations
import hashlib,json,os,re,shutil,stat,time,uuid
from deploom_mcp import migration_discovery as discovery, migration_observation_cache as syntax_cache
from contextlib import ExitStack
from itertools import groupby
from pathlib import Path
from deploom_mcp.migration_sources import digest,encoded
from deploom_mcp.goal_contract import GoalContractError
from deploom_mcp.workspace_input_io import bound_directory, selected_root
from deploom_mcp.workspace_inventory import _read_bytes, _safe
from deploom_mcp.migration_evidence import _app
from deploom_mcp.goal_report import _plain_under
from deploom_mcp.process_runner import run_process
from deploom_mcp.process_errors import ProcessRunnerError
from deploom_mcp.migration_discovery import SUFFIXES, EXCLUDED
_BUNDLED_PARSER=Path(__file__).with_name('resources')/'typescript'/'lib'/'typescript.js'
_BUNDLED_PARSER_SHA256='569177652966bd528c319171c7dd22860dbf72bde116cbc4f644f1d02bb12e39'
_PARSER_VERSION='6.0.3'
_PARSER_COUNTS = ('parseErrors', 'dynamicLoads', 'aliasLoads', 'dynamicConfigs', 'omittedObservations', 'omittedSymbols', 'unresolvedAliases')

def _buffer_profile(files, project):
    """Only opt in for a closed, single-file DOM profile with host-provided declarations."""
    folder = os.environ.get('DEPLOOM_MCP_TS59_LIB')
    if not folder or not Path(folder).is_absolute():
        return None
    try:
        lib = Path(folder).resolve(strict=True)
        if lib.is_relative_to(project) or not lib.is_dir():
            return None
        configs = [row for row in files if row['path'].endswith('.json')]
        if len(configs) != 1 or configs[0]['path'] != 'tsconfig.json':
            return None
        config = json.loads(configs[0]['text'])
        options = {'target': 'ES2022', 'module': 'ESNext', 'strict': True, 'noEmit': True,
                   'lib': ['ES2022', 'DOM'], 'types': [], 'skipLibCheck': False}
        if (not isinstance(config, dict) or set(config) != {'compilerOptions', 'files'}
                or encoded(config['compilerOptions']) != encoded(options)
                or not isinstance(config['files'], list) or len(config['files']) != 1):
            return None
        entry = config['files'][0]
        if (not isinstance(entry, str) or not entry.endswith('.ts') or entry.endswith('.d.ts')
                or not any(row['path'] == entry for row in files)):
            return None
        return {'lib': str(lib), 'entry': entry}
    except (OSError, RuntimeError, ValueError):
        return None


def inspect_usage(project,packages,state,*,deadline,source_identity,config_keys=None,buffer_check=False,priority=None,
                  sample=False,continuation=None,scan_context=None,jsx=False):
    if continuation is not None and not sample:
        return _app(reason='USAGE_CONTINUATION_INVALID')
    result=_app(reason='LOCAL_INSPECTION_UNAVAILABLE');project=Path(project);state=Path(state)
    try:
        project = _plain_under(project.absolute(), project.absolute())
        state = _plain_under(state.absolute(), state.absolute())
        project,state=project.resolve(),state.resolve()
        if state.is_relative_to(project) or project.is_relative_to(state):
            return _app(reason='USAGE_STATE_OVERLAP_REJECTED')
    except (OSError, GoalContractError):
        return _app(reason='USAGE_ROOT_UNAVAILABLE')
    parser_value=os.environ.get('DEPLOOM_MCP_TYPESCRIPT_PATH')
    expected=os.environ.get('DEPLOOM_MCP_TYPESCRIPT_SHA256')
    if parser_value is None and expected is None:
        if not _BUNDLED_PARSER.is_file():return result
        parser,expected=_BUNDLED_PARSER,_BUNDLED_PARSER_SHA256
    else:
        if not parser_value or expected is None:return result
        parser=Path(parser_value)
    if not parser.is_absolute() or len(expected)!=64:return result
    try:
        if parser.resolve().is_relative_to(project) or parser.is_symlink() or not parser.is_file() or parser.stat().st_size>16*1024*1024 or digest(parser.read_bytes())!=expected:
            return _app(reason='HOST_PARSER_IDENTITY_REJECTED')
        package=json.loads((parser.parent.parent/'package.json').read_bytes())
        if package.get('name')!='typescript' or package.get('version')!=_PARSER_VERSION:return _app(reason='HOST_PARSER_VERSION_UNSUPPORTED')
    except (OSError,ValueError,AttributeError,RuntimeError):return _app(reason='HOST_PARSER_IDENTITY_UNAVAILABLE')
    try:
        with selected_root(project, _safe(project, directory=True)) as root_handle:
            return _inspect(project, packages, state, parser, expected, deadline, source_identity, config_keys,
                            root_handle, buffer_check, priority, sample, continuation, scan_context, jsx)
    except (OSError, GoalContractError):
        return _app(reason='USAGE_ROOT_UNAVAILABLE')


def _node_digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def _parse_files(payload, state, node, helper, parser, env, deadline, *, type_check=False):
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise GoalContractError('USAGE_DEADLINE')
    input_path = state / ('migration-usage-input-' + uuid.uuid4().hex + '.json')
    created = False
    try:
        _plain_under(input_path, state)
        state.mkdir(parents=True, exist_ok=True)
        with open(input_path, 'xb', opener=lambda path, flags: os.open(path, flags, 0o600)) as stream:
            created = True
            stream.write(payload)
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise GoalContractError('USAGE_DEADLINE')
        flags = ['--max-old-space-size=320'] if type_check else []
        observed = run_process([str(node), *flags, str(helper), str(parser), str(input_path)],
                               cwd=str(helper.parent), env=env, timeout=min(10, remaining),
                               max_output_bytes=65536, inherit_worker_group=True)
        if observed.timed_out or observed.returncode:
            raise GoalContractError('USAGE_PARSER_INCOMPLETE')
        parsed = json.loads(observed.stdout)
        if (not isinstance(parsed, dict) or parsed.get('parserVersion') != _PARSER_VERSION
                or parsed.get('sourceEvaluationPerformed') is not False or parsed.get('projectImportsResolved') is not False
                or not isinstance(parsed.get('observations'), list)
                or any(type(parsed.get(name)) is not int or parsed[name] < 0 for name in _PARSER_COUNTS)
                or any(not isinstance(row, dict) or not isinstance(row.get('path'), str)
                       or not isinstance(row.get('package'), str) for row in parsed['observations'])):
            raise GoalContractError('USAGE_PARSER_PROTOCOL_INVALID')
        return parsed
    finally:
        if created:
            input_path.unlink(missing_ok=True)


def _collect_all(project, config_keys, root_handle, deadline):
    files=[];identities=[];total=0;coverage={'eligible':0,'scanned':0,'excludedDirectories':0,'unreadable':0,'unsupported':0,'limitReached':False}

    def traversal_error(_error):
        coverage['unreadable']+=1
    for directory,dirs,names in os.walk(project,followlinks=False,onerror=traversal_error):
        if time.monotonic()>=deadline:raise GoalContractError('USAGE_DEADLINE')
        parent=Path(directory)
        kept=[]
        for name in sorted(dirs):
            if name in EXCLUDED:
                coverage['excludedDirectories']+=1
                continue
            try:
                info=(parent/name).lstat()
            except OSError:
                coverage['unreadable']+=1
                continue
            if (not stat.S_ISDIR(info.st_mode) or getattr(info,'st_file_attributes',0)&0x400):
                coverage['unsupported']+=1
            else:
                kept.append(name)
        dirs[:]=kept
        with ExitStack() as handles:
            binding = None
            for name in sorted(names):
                path = parent / name
                suffix = path.suffix.lower()
                if suffix in {'.vue','.svelte','.astro'}:
                    coverage['unsupported'] += 1
                    continue
                keys = {package: selectors for pattern, package, selectors in config_keys or ()
                        if pattern.fullmatch(name)}
                if suffix not in SUFFIXES and not keys and not re.fullmatch(r'tsconfig(?:\.[A-Za-z0-9_-]+)*\.json', name):
                    continue
                coverage['eligible'] += 1
                if len(files) >= 256:
                    coverage['limitReached'] = True
                    continue
                if time.monotonic() >= deadline:
                    raise GoalContractError('USAGE_DEADLINE')
                try:
                    if binding is None:
                        binding = handles.enter_context(bound_directory(project, parent, root_handle))
                    raw = _read_bytes(path, 131072, parent_binding=binding)
                    if total + len(raw) > 1048576:
                        coverage['limitReached'] = True
                        continue
                    source = raw.decode('utf-8-sig')
                    relative = path.relative_to(project).as_posix()
                except GoalContractError as error:
                    if error.code == 'WORKSPACE_INPUT_LIMIT':
                        coverage['limitReached'] = True
                    else:
                        coverage['unreadable'] += 1
                    continue
                except (OSError, ValueError):
                    coverage['unreadable'] += 1
                    continue
                total += len(raw)
                files.append({'path': relative, 'text': source, 'configKeys': keys})
                identities.append((relative, digest(raw)))
                coverage['scanned'] += 1
    return files, identities, coverage


def _inspect(project, packages, state, parser, expected, deadline, source_identity, config_keys, root_handle,
             buffer_check, priority, sample, continuation, scan_context, jsx):
    result=_app(reason='LOCAL_INSPECTION_UNAVAILABLE')
    helper=Path(__file__).with_name('migration_usage.cjs');helper_digest=digest(helper.read_bytes())
    node=shutil.which('node')
    if not node:return _app(reason='USAGE_NODE_UNAVAILABLE')
    try:
        node=Path(node).resolve(strict=True)
        if node.is_relative_to(project):
            return _app(reason='PROJECT_NODE_EXECUTABLE_REJECTED')
    except (OSError,RuntimeError):
        return _app(reason='USAGE_NODE_UNAVAILABLE')
    try:
        env = {k:v for k,v in os.environ.items() if k.upper() not in {'NODE_OPTIONS','NODE_PATH','NODE_V8_COVERAGE'}}
        node_digest = _node_digest(node)
        root_identity = os.fstat(root_handle)
        toolchain = [str(parser), expected, _PARSER_VERSION, str(helper), helper_digest, str(node), node_digest]
        root_id = [str(project), root_identity.st_dev, root_identity.st_ino]
        context = digest(encoded([root_id, packages, priority, sample, toolchain, digest(encoded(env))]))
        next_receipt = None
        if sample:
            selectors = [(pattern.pattern, pattern.flags, package, keys) for pattern, package, keys in config_keys or ()]
            page_context = digest(encoded([root_id, toolchain, scan_context, packages, priority, selectors,
                                           digest(Path(discovery.__file__).read_bytes())]))
            files, identities, coverage, next_receipt = discovery.collect(
                project, state, root_handle, packages, priority or {}, config_keys or (), deadline, page_context, continuation, jsx=jsx
            )
        else:
            files, identities, coverage = _collect_all(project, config_keys, root_handle, deadline)
        profile = _buffer_profile(files, project) if buffer_check else None
        payload = {'packages': packages, 'files': files, 'priority': priority or {}}
        if jsx:
            payload['jsx'] = True
        if sample:
            payload['directed'] = True
        if profile:
            payload['bufferProbe'] = profile
        full_payload = encoded(payload)
        if len(full_payload) > 2 * 1024 * 1024:
            return _app(reason='USAGE_PARSER_INCOMPLETE')
        keys, hits, missing = ({}, {}, files) if jsx else syntax_cache.select(files, identities, context)
        if profile:
            # The type probe depends on the full profile, never reuse file-local hits.
            hits, missing = {}, files
        parser_started = False

        def parse(batch):
            nonlocal parser_started
            parser_started = True
            batch_payload = full_payload if len(batch) == len(files) else encoded(dict(payload, files=batch))
            return _parse_files(batch_payload, state, node, helper, parser, env, deadline, type_check=bool(profile))

        parsed = None
        if missing or not hits:
            try:
                parsed = parse(missing)
            except json.JSONDecodeError:
                if not hits:
                    raise
            except GoalContractError as error:
                if not hits or error.code not in {'USAGE_PARSER_INCOMPLETE', 'USAGE_PARSER_PROTOCOL_INVALID'}:
                    raise
        else:
            parsed = syntax_cache.empty(_PARSER_VERSION, context)
        combined = syntax_cache.combine(files, hits, parsed, prioritized=bool(priority)) if parsed is not None else None
        if combined is None:
            # A partial parse can hit the transport cap before earlier cached
            # files would have filled the observation limits in full order.
            combined = parse(files)
            if parsed is not None:
                combined['parserReportedCpuSeconds'] = (
                    (parsed.get('parserReportedCpuSeconds') or 0) + (combined.get('parserReportedCpuSeconds') or 0)
                )
        parsed = combined
        if (digest(parser.read_bytes()) != expected or digest(helper.read_bytes()) != helper_digest
                or (parser_started and _node_digest(node) != node_digest)):
            return _app(status='STALE',reason='USAGE_IMPLEMENTATION_CHANGED')
        for parent, inputs in groupby(identities, key=lambda row: (project / row[0]).parent):
            with bound_directory(project, parent, root_handle) as binding:
                for relative, expected_sha in inputs:
                    if time.monotonic() >= deadline:
                        return _app(reason='USAGE_DEADLINE')
                    if digest(_read_bytes(project / relative, 131072, parent_binding=binding)) != expected_sha:
                        return _app(status='STALE', reason='USAGE_SOURCE_CHANGED')
        if time.monotonic() >= deadline:
            return _app(reason='USAGE_DEADLINE')
        if not jsx:
            syntax_cache.remember(keys, parsed, context)
        hashes = dict(identities)
        for row in parsed['observations']:
            row['beforeSha256'] = hashes[row['path']]
        if profile:
            result['bufferProbe'] = parsed['bufferResult']
            result['bufferProbe']['configSha256'] = hashes['tsconfig.json']
            for row in result['bufferProbe'].get('locations', []):
                row['beforeSha256'] = hashes[row['path']]
        coverage.update({name: parsed[name] for name in _PARSER_COUNTS})
        if next_receipt is not None and not jsx:
            try:
                coverage['continuation'] = discovery.save_receipt(state, next_receipt)
            except (OSError, GoalContractError):
                coverage['continuationUnavailableReason'] = 'USAGE_CONTINUATION_UNAVAILABLE'
        elif sample and (coverage['discoveryHasMore'] or coverage['deferredCandidates']):
            coverage['continuationUnavailableReason'] = 'DISCOVERY_OR_PARSE_BUDGET_PREVENTED_PROGRESS'
        # Alias configuration affects package attribution, not proof that the
        # literal config key itself exists. Consumers apply that scope guard.
        incomplete=any(coverage[x] for x in ['unreadable','unsupported','limitReached',
                                           *[name for name in _PARSER_COUNTS if name != 'unresolvedAliases']])
        if sample:
            # The cheap discovery pass does not classify dynamic loads in files it leaves out.
            incomplete |= bool(coverage['prefilteredFiles'] or not coverage['enumerationComplete']
                               or coverage['candidateOffset'])
        result.update(status='UNKNOWN' if incomplete else ('OBSERVED_SYNTAX_ONLY' if parsed['observations'] else 'NOT_OBSERVED_SCOPED'),
            reason='PARTIAL_OR_DYNAMIC_SCOPE' if incomplete else 'DECLARED_JS_TS_SYNTAX_SCOPE_ONLY',sourceIdentity=source_identity,
            localCoverage=coverage,observations=parsed['observations'],fileManifestDigest=digest(encoded(identities)),
            parser={'name':'typescript','version':_PARSER_VERSION,'sha256':expected,'helperSha256':helper_digest},parserReportedCpuSeconds=parsed.get('parserReportedCpuSeconds'),
            nodeVersion=parsed.get('nodeVersion'),
            configSelectors={package: sorted({key for _, name, selectors in config_keys or ()
                                             if name == package for key in selectors})
                             for package in packages},
            absenceClaimScope='INSPECTED_JS_TS_FILES_ONLY_NOT_RUNTIME_OR_WHOLE_PROJECT')
        return result
    except ProcessRunnerError as error:
        return {**_app(reason=error.code), 'error': error.details()}
    except GoalContractError as error:
        if error.code == 'USAGE_SOURCE_CHANGED':
            return _app(status='STALE',reason=error.code)
        reason = error.code if error.code in {'USAGE_DEADLINE', 'USAGE_PARSER_INCOMPLETE', 'USAGE_PARSER_PROTOCOL_INVALID',
                                              'USAGE_CONTINUATION_INVALID', 'USAGE_CONTINUATION_STALE'} else 'USAGE_INPUT_OR_OUTPUT_UNAVAILABLE'
        return _app(reason=reason)
    except (OSError,ValueError,KeyError,TypeError):return _app(reason='USAGE_INPUT_OR_OUTPUT_UNAVAILABLE')
