"""Private named profiles with enrolled instance/account identities.

The shared default is a fallback for selection, never an existing route override.
"""
from __future__ import annotations

import argparse
import asyncio
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import tempfile
from uuid import UUID, uuid4

from contitext.resolution import ResolutionError, read_local_json, validate_transport, mapping_lock

IDENTITY_FIELDS = {'connection_id', 'instance_id', 'principal_id'}


def default_registry():
    from contitext.user_paths import config_dir
    return config_dir() / 'connections.json'


def _name(value, *, existing=False):
    if not isinstance(value, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,64}', value):
        raise ResolutionError('connection names require 1–64 ASCII letters, digits, underscores or hyphens')
    if not existing and value.startswith('-'):
        raise ResolutionError('new connection names must not begin with a hyphen')
    return value


def _uuid(value):
    if not isinstance(value, str):
        raise ResolutionError('connection identity must be a UUID string')
    try:
        return str(UUID(value))
    except ValueError:
        raise ResolutionError('connection identity must be a UUID string') from None


def catalog_identity(catalog):
    meta = catalog.meta or {}
    principal = _uuid(meta.get('io.contitext/principal_id'))
    instance = meta.get('io.contitext/instance_id')
    if instance is None:
        return {'verified': False, 'instance_id': None, 'principal_id': principal}
    if type(meta.get('io.contitext/connection_protocol')) is not int or meta['io.contitext/connection_protocol'] != 1:
        raise ResolutionError('unsupported connection identity protocol')
    return {'verified': True, 'instance_id': _uuid(instance), 'principal_id': principal}


def load_verified_profile(path):
    data = read_local_json(path, private=True)
    if set(data) not in ({'version', 'identity', 'transport'}, {'version', 'identity', 'transport', 'purpose'}) or type(data['version']) is not int or data['version'] != 2:
        raise ResolutionError('unsupported verified connection profile')
    if data.get('purpose', 'context') not in {'context', 'human_management'}:
        raise ResolutionError('invalid connection purpose')
    identity = data['identity']
    if not isinstance(identity, dict) or set(identity) != IDENTITY_FIELDS:
        raise ResolutionError('verified profile requires connection, instance and principal UUIDs')
    identity = {k: _uuid(v) for k, v in identity.items()}
    transport = validate_transport(data['transport'])
    return {**transport, '_contitext': identity, '_contitext_path': str(path.absolute()),
            **({'_contitext_management': True} if data.get('purpose') == 'human_management' else {})}


def load_registry(path):
    if not path.exists() and not path.is_symlink():
        return {'version': 1, 'default': None, 'connections': {}}
    data = read_local_json(path, private=True)
    if (set(data) != {'version', 'default', 'connections'} or type(data['version']) is not int
            or data['version'] != 1 or not isinstance(data['connections'], dict) or len(data['connections']) > 100):
        raise ResolutionError('unsupported connection registry')
    ids = set()
    for name, entry in data['connections'].items():
        _name(name, existing=True)
        required = {'connection_id', 'instance_id', 'principal_id', 'profile', 'enrolled_at'}
        if not isinstance(entry, dict) or not required <= set(entry) <= required | {'purpose', 'account_name', 'server_dir'}:
            raise ResolutionError('invalid connection registry entry')
        if 'account_name' in entry and (not isinstance(entry['account_name'], str) or len(entry['account_name']) > 256):
            raise ResolutionError('invalid connection account name')
        if 'server_dir' in entry and (not isinstance(entry['server_dir'], str) or not entry['server_dir'].startswith('/')
                                      or len(entry['server_dir']) > 4096):
            raise ResolutionError('invalid connection server directory')
        if entry.get('purpose', 'context') not in ('context', 'human_management'):
            raise ResolutionError('invalid registered connection purpose')
        identifier = _uuid(entry['connection_id'])
        _uuid(entry['instance_id']); _uuid(entry['principal_id'])
        if identifier in ids:
            raise ResolutionError('duplicate connection identity')
        ids.add(identifier)
        if not isinstance(entry['profile'], str) or not Path(entry['profile']).is_absolute():
            raise ResolutionError('registered profile path must be absolute')
        if not isinstance(entry['enrolled_at'], str):
            raise ResolutionError('invalid enrollment timestamp')
    if data['default'] is not None and data['default'] not in ids:
        raise ResolutionError('default connection is not registered')
    return data


def _write(path, data):
    content = (json.dumps(data, sort_keys=True, indent=2) + '\n').encode()
    if len(content) > 65536:
        raise ResolutionError('connection registry/profile is too large')
    fd, temporary = tempfile.mkstemp(prefix='.contitext-connection-', dir=path.parent)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, 'wb') as stream:
            stream.write(content); stream.flush(); os.fsync(stream.fileno())
        os.replace(temporary, path)
        from contitext.outbox import sync_directory
        sync_directory(path.parent)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def _parent(path):
    if not path.is_absolute():
        raise ResolutionError('connection registry path must be absolute')
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if path.parent.is_symlink():
        raise ResolutionError('connection registry directory must not be a symlink')


def entry_for(path, name=None):
    registry = load_registry(path)
    if name is None:
        name = next((n for n, e in registry['connections'].items() if e['connection_id'] == registry['default']), None)
    if name is None or name not in registry['connections']:
        raise ResolutionError('select a registered connection explicitly')
    entry = registry['connections'][name]
    profile = load_verified_profile(Path(entry['profile']))
    if bool(profile.get('_contitext_management')) != (entry.get('purpose') == 'human_management'):
        raise ResolutionError('registered connection purpose changed')
    if any(profile['_contitext'][key] != entry[key] for key in IDENTITY_FIELDS):
        raise ResolutionError('registered connection identity changed')
    return name, entry, profile


async def inspect_profile(profile, timeout=5, *, management=False):
    if management or profile.get('_contitext_management'):
        from contitext.management_identity import inspect_management
        return await inspect_management(profile, timeout)
    from contitext.session_client import connect
    try:
        async with asyncio.timeout(timeout):
            async with connect(profile, startup_timeout=timeout) as client:
                return catalog_identity(await client.list_tools())
    except ResolutionError:
        raise
    except Exception:
        raise ResolutionError('cannot verify connection identity; check transport, credentials and server version') from None


def read_token(text):
    """A credential file holds {"token": ...} (as `server credential issue` writes) or the bare token."""
    try:
        value = json.loads(text)
    except ValueError:
        value = text.strip()
    if isinstance(value, dict) and set(value) == {'token'}:
        value = value['token']
    if not isinstance(value, str) or not value or len(value) > 4096 or any(c.isspace() for c in value):
        raise ResolutionError('the credential file must contain one token, or {"token": "…"} as written by '
                              'contitext server credential issue')
    return value


def store_token(path, name, token):
    """Keep a private copy of the token next to the registry; the original can then be deleted."""
    directory = path.parent / 'credentials'
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    local = directory / f'{name}-{uuid4()}.json'
    fd = os.open(local, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, 'w', encoding='utf-8') as stream:
        json.dump({'token': token}, stream)
    return local


async def enroll_ssh(path, name, host, server_dir, *, credential_file=None, management=False, timeout=15):
    """Enroll a connection to a self-hosted Core reached over SSH.

    Reads the service address from the profile `contitext server install`
    wrote on the host, and the credential from that install (or the remote
    ``credential_file`` written by `contitext server credential issue`). The
    SSH host key authenticates the server, so the identity it reports through
    the tunnel is pinned without a separate confirmation.
    """
    from contitext.tunnel import TunnelError, read_remote_file
    _name(name)
    if not server_dir.startswith('/'):
        raise ResolutionError('--server-dir must be the absolute deployment directory on the server')
    if credential_file is not None and not str(credential_file).startswith('/'):
        raise ResolutionError('with --ssh, --credential-file is the absolute path of the file on the server')
    try:
        remote = json.loads(read_remote_file(host, server_dir.rstrip('/') + '/agent-connection.json'))
        if not isinstance(remote, dict) or not isinstance(remote.get('url'), str) or not isinstance(remote.get('credential_file'), str):
            raise ValueError
        token = read_token(read_remote_file(host, str(credential_file or remote['credential_file'])))
    except TunnelError:
        raise
    except (ValueError, ResolutionError):
        raise ResolutionError('the server deployment files are not a valid agent profile and credential') from None
    from urllib.parse import urlsplit
    tunneled = urlsplit(remote['url']).scheme == 'http'
    local = store_token(path, name, token)
    try:
        transport = validate_transport({'url': remote['url'], 'credential_file': str(local), **({'ssh': host} if tunneled else {})})
        identity = await inspect_profile(transport, timeout, management=management)
        if not identity.get('verified'):
            raise ResolutionError('server identity is not verified; connection was not enrolled')
        result = await enroll_transport(path, name, transport, identity['instance_id'], identity['principal_id'],
                                        timeout=timeout, management=management, server_dir=server_dir.rstrip('/') or '/')
    except BaseException:
        local.unlink(missing_ok=True)
        raise
    return {**result, 'account': identity['principal_id'], 'ssh': host if tunneled else None, 'credential_file': str(local)}


async def enroll_url(path, name, url, credential_file, *, expect_instance=None, expect_principal=None,
                     management=False, confirm=None, timeout=5, source=None):
    """Enroll an HTTPS connection after the person confirms the server and account it reports.

    ``confirm(identity)`` asks interactively and returns None when it cannot ask;
    then --expect-instance and --expect-principal must name the identity, and the
    error shows the complete command with them. ``source`` is how the person gave
    the server (default: --url and --credential-file), repeated in that command.
    """
    import shlex
    _name(name)
    try:
        token = read_token(Path(credential_file).expanduser().read_text(encoding='utf-8'))
    except OSError:
        raise ResolutionError(f'cannot read the credential file {credential_file}') from None
    local = store_token(path, name, token)
    try:
        transport = validate_transport({'url': url, 'credential_file': str(local)})
        identity = await inspect_profile(transport, timeout, management=management)
        if not identity.get('verified'):
            raise ResolutionError('the server did not report a verifiable identity; connection was not added')
        account = identity.get('name') or (await account_details(transport, timeout, management=management)).get('name')
        shown = {**identity, 'account_name': account, 'address': address(transport)}
        if expect_instance is None and expect_principal is None:
            answer = confirm(shown) if confirm is not None else None
            if answer is None:
                command = ['contitext', 'connection', 'add', name,
                           *(source or ['--url', url, '--credential-file', str(credential_file)]),
                           *(['--management'] if management else []),
                           '--expect-instance', identity['instance_id'], '--expect-principal', identity['principal_id']]
                raise ResolutionError(
                    f'{address(transport)} reports server {identity["instance_id"]} and account '
                    f'{account or identity["principal_id"]}. If that is right, add it with:\n  ' + shlex.join(command))
            if not answer:
                raise ResolutionError('not added')
            expect_instance, expect_principal = identity['instance_id'], identity['principal_id']
        result = await enroll_transport(path, name, transport, expect_instance, expect_principal,
                                        timeout=timeout, management=management)
    except BaseException:
        local.unlink(missing_ok=True)
        raise
    return {**result, 'address': shown['address'], 'credential_file': str(local)}


async def enroll(path, name, source, expected_instance, expected_principal, *, timeout=5, management=False):
    from contitext.resolution import load_connection
    return await enroll_transport(path, name, load_connection(source), expected_instance, expected_principal, timeout=timeout, management=management)


def _name_available(registry, name):
    if name in registry['connections']:
        raise ResolutionError(f'a connection named {name} already exists; choose another name, '
                              'or see your connections: contitext connection list')
    if len(registry['connections']) >= 100:
        raise ResolutionError('this computer already has 100 connections, the limit; '
                              'remove one first: contitext connection remove NAME')


async def enroll_transport(path, name, transport, expected_instance, expected_principal, *, timeout=5, management=False,
                           server_dir=None):
    _name(name)
    _name_available(load_registry(path), name)  # Before contacting the server.
    expected_instance, expected_principal = _uuid(expected_instance), _uuid(expected_principal)
    actual = await inspect_profile(transport, timeout, management=True) if management else await inspect_profile(transport, timeout)
    if management and actual.get('purpose') != 'human_management':
        raise ResolutionError('management enrollment requires a human management credential')
    if not actual['verified'] or (actual['instance_id'], actual['principal_id']) != (expected_instance, expected_principal):
        raise ResolutionError('instance/account confirmation does not match; profile was not registered')
    account_name = actual.get('name') or (await account_details(transport, timeout, management=management)).get('name')
    _parent(path)
    with mapping_lock(path):
        registry = load_registry(path)
        _name_available(registry, name)
        identifier = str(uuid4())
        # A UUID-named file remains stable through alias/default changes. Store
        # only transport and credential references, never credential contents.
        profile_path = path.parent / (path.stem + '-' + identifier + '.json')
        if profile_path.exists() or profile_path.is_symlink():
            raise ResolutionError('connection profile path already exists')
        identity = dict(connection_id=identifier, instance_id=expected_instance, principal_id=expected_principal)
        _write(profile_path, {'version': 2, 'identity': identity,
                              **({'purpose': 'human_management'} if management else {}),
                              'transport': {k: v for k, v in transport.items() if not k.startswith('_contitext')}})
        registry['connections'][name] = {**identity, 'profile': str(profile_path),
                                         **({'purpose': 'human_management'} if management else {}),
                                         **({'account_name': account_name[:256]} if account_name else {}),
                                         **({'server_dir': server_dir} if server_dir else {}),
                                         'enrolled_at': datetime.now(timezone.utc).isoformat()}
        try:
            _write(path, registry)
        except BaseException:
            profile_path.unlink()
            raise
    return {'name': name, **identity, 'profile': str(profile_path), 'state': 'enrolled',
            'address': address(transport), **({'purpose': 'human_management'} if management else {}),
            **({'account_name': account_name} if account_name else {})}


async def account_details(transport, timeout, *, management=False):
    """Account name and writable workspaces as the server reports them; {} if unavailable."""
    if 'url' not in transport:
        return {}
    from contitext.management_identity import inspect_management
    try:
        return await inspect_management({**transport, **({'_contitext_management': True} if management else {})}, timeout)
    except ResolutionError:
        return {}


def address(profile):
    """Where a connection points, in words people recognize."""
    from urllib.parse import urlsplit
    from contitext.connection_presets import is_official
    if is_official(profile):
        return 'Contitext Cloud (official)'
    if profile.get('ssh'):
        return 'ssh ' + profile['ssh']
    if 'url' in profile:
        url = urlsplit(profile['url'])
        return url.scheme + '://' + url.netloc
    command, args = profile.get('command'), profile.get('args') or []
    if command and Path(command).name == 'ssh':
        hosts = [a for i, a in enumerate(args) if not a.startswith('-') and (i == 0 or args[i - 1] not in SSH_VALUE_OPTIONS)]
        if hosts:
            return 'ssh ' + hosts[0]
    return 'command ' + Path(command).name if command else 'local command'


SSH_VALUE_OPTIONS = {'-o', '-i', '-p', '-l', '-F', '-J', '-L', '-R', '-D', '-b', '-c', '-E', '-I', '-m', '-O', '-Q',
                     '-S', '-W', '-w', '-B', '-e'}


def list_connections(path):
    from contitext.connection_presets import is_official
    registry = load_registry(path)
    results = []
    for name in sorted(registry['connections']):
        _, entry, profile = entry_for(path, name)
        identity = profile['_contitext']
        management = bool(profile.get('_contitext_management'))
        results.append({'name': name, **identity, 'profile': entry['profile'], 'state': 'enrolled',
                        'account': identity['principal_id'], 'account_name': entry.get('account_name'),
                        'address': address(profile), 'official': is_official(profile),
                        'purpose': 'human_management' if management else 'context',
                        'default': identity['connection_id'] == registry['default']})
    return {'connections': results}


async def check_connections(path, name=None, timeout=10):
    """Probe each (or one) registered connection; report, never change anything."""
    registry = load_registry(path)
    names = [name] if name is not None else sorted(registry['connections'])
    if name is not None:
        entry_for(path, name)

    async def probe(item):
        result = {'name': item}
        try:
            _, entry, profile = entry_for(path, item)
            result['address'] = address(profile)
            started = asyncio.get_running_loop().time()
            actual = await inspect_profile(profile, timeout)
            pins = profile['_contitext']
            if not actual.get('verified') or (actual['instance_id'], actual['principal_id']) != (pins['instance_id'], pins['principal_id']):
                raise ResolutionError('the server reports a different instance or account than the one enrolled; '
                                      f'remove and add it again: contitext connection remove {item}')
            result.update(status='ok', milliseconds=round((asyncio.get_running_loop().time() - started) * 1000),
                          instance_id=pins['instance_id'], principal_id=pins['principal_id'])
            named = actual.get('name') or (await account_details(
                profile, timeout, management=bool(profile.get('_contitext_management')))).get('name')
            if named:
                result['account_name'] = named
                if not entry.get('account_name'):
                    _remember_account_name(path, item, entry['connection_id'], named)
        except (ResolutionError, TimeoutError, OSError) as error:
            result.update(status='failed', error=str(error) or 'no response')
        return result
    results = await asyncio.gather(*(probe(item) for item in names))
    return {'connections': list(results), 'ok': all(r['status'] == 'ok' for r in results)}


def _remember_account_name(path, name, connection_id, account_name):
    """Connections added before 0.13 have no account name; keep the one the server just reported."""
    with mapping_lock(path):
        registry = load_registry(path)
        entry = registry['connections'].get(name)
        if entry and entry['connection_id'] == connection_id and not entry.get('account_name'):
            entry['account_name'] = account_name[:256]
            _write(path, registry)


def select_default(path, name):
    _parent(path)
    with mapping_lock(path):
        registry = load_registry(path)
        if name is not None and entry_for(path, name)[2].get('_contitext_management'):
            raise ResolutionError('a management-only connection cannot be the shared default')
        identifier = entry_for(path, name)[1]['connection_id'] if name is not None else None
        registry['default'] = identifier
        _write(path, registry)
    return {'default': name, 'connection_id': identifier, 'scope': 'terminal-and-new-conversations'}


def resolve_selection(path, explicit=None, route=None, *, include_management=False):
    """Resolve one connection; never search another instance for a project."""
    registry = load_registry(path)
    entries = {n: e for n, e in registry['connections'].items()
               if include_management or e.get('purpose', 'context') == 'context'}
    if explicit is not None:
        if explicit not in entries:
            raise ResolutionError('choose a registered connection for context; management connections are terminal-only')
        name, source = explicit, 'explicit'
    elif route is not None:
        names = [n for n,e in entries.items() if e['connection_id'] == route['identity']['connection_id']]
        if len(names) != 1 or any(entries[names[0]][k] != route['identity'][k] for k in IDENTITY_FIELDS):
            raise ResolutionError('active route identity is not registered; restore it or use an explicit connection')
        name, source = names[0], 'route'
    elif registry['default'] is not None:
        name = next(n for n,e in entries.items() if e['connection_id'] == registry['default'])
        source = 'default'
    elif len(entries) == 1:
        name, source = next(iter(entries)), 'sole'
    else:
        raise ResolutionError(choose_message(path, entries))
    return entry_for(path, name), source


NO_CONNECTIONS = ('no connections yet. Add one first, for example:\n'
                  '  contitext connection add NAME --ssh SERVER_HOST --server-dir /path/to/deployment\n'
                  'See: contitext connection add --help')


def choose_message(path, entries):
    import shlex
    import sys
    names = sorted(entries)
    if not names:
        return NO_CONNECTIONS
    lines = [f'There are {len(names)} connections and no default, so it is unclear which one to use.', '']
    for item in names:
        try:
            lines.append(f'  {item:<20} {address(entry_for(path, item)[2])}')
        except ResolutionError:
            lines.append(f'  {item}')
    command = ['contitext', *[a for a in sys.argv[1:] if a != '--json']] if sys.argv[1:] else ['contitext', 'project', 'list']
    lines += ['', 'This time:    ' + shlex.join([*command, '--connection', names[0]]),
              'As default:   ' + shlex.join(['contitext', 'connection', 'default', names[0]])]
    return '\n'.join(lines)


def selection_metadata(name, profile, source=None, project=None):
    from contitext.connection_presets import is_official
    result = {'connection': name, **profile['_contitext'],
              'account': profile['_contitext']['principal_id'], 'official': is_official(profile)}
    if source is not None:
        result['selection_source'] = source
        if source == 'default':
            result['notice'] = f'Using default connection {name}'
    if project is not None:
        result['label'] = f'{name} · {project}'
    return result


def rename(path, old, new):
    _name(new)
    _parent(path)
    with mapping_lock(path):
        entry_for(path, old)
        registry = load_registry(path)
        if new in registry['connections']:
            raise ResolutionError('connection name is unavailable')
        registry['connections'][new] = registry['connections'].pop(old)
        _write(path, registry)
    return {'name': new, 'connection_id': registry['connections'][new]['connection_id']}


def client_config(path, name=None):
    from contitext.runtime_paths import integration_python
    explicit_name = name
    names = [name] if name is not None else sorted(load_registry(path)['connections'])
    servers = {}
    for name in names:
        _, entry, profile = entry_for(path, name)
        if profile.get('_contitext_management'):
            if explicit_name is not None:
                raise ResolutionError('human management connections cannot be installed in agent hosts')
            continue
        servers['contitext-' + name] = {'command': integration_python(),
            'args': ['-I', '-m', 'contitext.cli', 'connect', '--connection', entry['profile']]}
    return {'mcpServers': servers}


def selected_for_cli(args):
    explicit = getattr(args, 'connection', None)
    registry = load_registry(args.connections_file)
    if explicit is None and not registry['connections']:
        raise ResolutionError(NO_CONNECTIONS)
    selected, args.connection_source = resolve_selection(args.connections_file, explicit, include_management=getattr(args, 'lifecycle', False))
    return selected


async def all_projects(args):
    """Explicit fan-out only. Keep each connection's result or bounded error."""
    semaphore = asyncio.Semaphore(4)
    async def query(name):
        group = {'connection': name}
        async with semaphore:
            try:
                _, _, profile = entry_for(args.connections_file, name)
                group.update(selection_metadata(name, profile, 'all'))
                result = await remote_project(args, profile)
                if not isinstance(result, dict) or not isinstance(result.get('projects'), list) or any(
                    not isinstance(p, dict) or not isinstance(p.get('project_id'), str) or not p['project_id']
                    for p in result['projects']):
                    raise ResolutionError('invalid project list response')
                group['projects'] = [{**project, 'label': f"{name} · {project['project_id']}"}
                                     for project in result['projects']]
                group['archived_hidden'] = result.get('archived_hidden', 0)
                group['status'] = 'ok'
            except Exception:  # Cancellation is a BaseException; preserve it.
                group.pop('projects', None)
                group.update(status='unavailable', error=f'connection failed. Check it with: contitext connection check {name}')
        return group
    registry = load_registry(args.connections_file)
    # Management connections reach the same projects as their agent connection.
    names = sorted(n for n, e in registry['connections'].items() if e.get('purpose', 'context') == 'context')
    groups = await asyncio.gather(*(query(name) for name in names))
    for group in groups:
        group['default'] = registry['connections'][group['connection']]['connection_id'] == registry['default']
    return {'connections': groups}


async def remote_project(args, profile):
    from contitext.session_client import connect, call
    if args.action not in {'list', 'create'} or getattr(args, 'owner', None) is not None:
        raise ResolutionError(f'`contitext project {args.action}` is not available over a connection; see contitext project --help')
    creating = False
    try:
        async with asyncio.timeout(30):
            async with connect(profile) as client:
                if args.action == 'create':
                    creating = True
                    return await call(client, 'project_create', {'project_id': args.project_id, 'display_name': args.name})
                catalog = await client.list_tools()
                if (catalog.meta or {}).get('io.contitext/lifecycle') == 1 and 'url' in profile:
                    from contitext.lifecycle_cli import remote_list
                    values, seen, cursor = [], set(), None
                    while True:
                        page = await asyncio.to_thread(remote_list, profile, archived=getattr(args, 'archived', False), cursor=cursor)
                        values.extend(page['projects'])
                        cursor = page.get('next_cursor')
                        if not cursor:
                            return {'projects': values, 'archived_hidden': page.get('archived_hidden', 0)}
                        if cursor in seen or len(values)>10000: raise ResolutionError('project listing exceeded its supported limit')
                        seen.add(cursor)
                if getattr(args, 'archived', False):
                    raise ResolutionError('archived listing requires Core 0.12 and an HTTP management connection')
                projects, seen, cursor = [], set(), None
                while True:
                    page = await call(client, 'project_list', {'cursor': cursor} if cursor else {})
                    projects.extend(page['projects'])
                    cursor = page.get('next_cursor')
                    if not cursor:
                        return {'projects': projects}
                    if cursor in seen or len(projects) > 10000:
                        raise ResolutionError('project listing exceeded its supported limit')
                    seen.add(cursor)
    except Exception as error:
        from contitext.session_client import ToolRejected
        rejected = error
        while isinstance(rejected, BaseExceptionGroup) and len(rejected.exceptions) == 1:
            rejected = rejected.exceptions[0]
        if isinstance(rejected, ToolRejected):
            raise rejected from None
        if creating:
            raise ResolutionError('remote creation did not return success; its outcome may be unknown, so inspect the original project before retrying') from None
        if isinstance(error, ResolutionError):
            raise
        raise ResolutionError('remote project operation failed; no local database fallback') from None


def add_arguments(commands):
    parser = commands.add_parser(
        'connection', help='Where your projects live: Contitext Cloud or your own servers.',
        description='Connections on this computer. Each one is a server and the account you use there.')
    actions = parser.add_subparsers(dest='connection_action', required=True, metavar='ACTION')
    actions.add_parser('list', help='Show connections, the default, and the account on each.')
    add = actions.add_parser(
        'add', help='Add a connection to Contitext Cloud or a self-hosted server.',
        description='Add a connection to Contitext Cloud or a self-hosted server.',
        epilog='examples:\n'
               '  Contitext Cloud, with the credential file from the Cloud panel:\n'
               '    contitext connection add contitext-cloud --preset contitext-cloud --credential-file ~/Downloads/contitext.json\n'
               '  A self-hosted server over SSH (the SSH host key identifies the server):\n'
               '    contitext connection add home --ssh myserver --server-dir /srv/contitext\n'
               '  Its management credential, issued on the server with `contitext server credential issue NAME --management`:\n'
               '    contitext connection add home-admin --ssh myserver --server-dir /srv/contitext \\\n'
               '        --credential-file /srv/contitext/admin.json --management\n'
               '  A self-hosted server over HTTPS (you confirm the server and account it reports):\n'
               '    contitext connection add work --url https://contitext.example.com/mcp --credential-file ~/work.json',
        formatter_class=argparse.RawDescriptionHelpFormatter)
    add.add_argument('name', help='A short name for this connection, such as work or contitext-cloud.')
    source = add.add_mutually_exclusive_group(required=True)
    source.add_argument('--preset', choices=['contitext-cloud'], help='Contitext Cloud.')
    source.add_argument('--ssh', metavar='HOST', help='A self-hosted server reached over SSH (host name or ~/.ssh/config alias).')
    source.add_argument('--url', help='A self-hosted server at https://…/mcp.')
    source.add_argument('--profile', type=Path, help='A connection profile file, such as the agent-connection.json '
                        'that server install writes on the server host.')
    add.add_argument('--server-dir', help='With --ssh: the deployment directory on the server (where `contitext server install` ran).')
    add.add_argument('--credential-file', '--token-file', dest='credential_file',
                     help='Credential file from `contitext server credential issue` or the Cloud panel. '
                          'With --ssh it is a path on the server.')
    add.add_argument('--management', action='store_true',
                     help='A human management credential (sharing, delete, restore); terminal only, never used by agents.')
    add.add_argument('--expect-instance', help='Skip the confirmation question: the server ID you expect.')
    add.add_argument('--expect-principal', help='Skip the confirmation question: the account ID you expect.')
    add.add_argument('--timeout', type=float, default=5, help=argparse.SUPPRESS)
    default = actions.add_parser('default', help='Set or clear the connection used when none is named.')
    default.add_argument('name', nargs='?')
    default.add_argument('--clear', action='store_true')
    check = actions.add_parser('check', help='Check that each connection answers as the enrolled server and account.')
    check.add_argument('name', nargs='?', help='Only this connection.')
    check.add_argument('--timeout', type=float, default=10, help=argparse.SUPPRESS)
    renaming = actions.add_parser('rename', help='Rename a connection; chats bound through it keep working.')
    renaming.add_argument('name'); renaming.add_argument('new_name')
    remove = actions.add_parser('remove', help='Remove a connection from this computer; server data is never deleted.')
    remove.add_argument('name'); remove.add_argument('--confirm'); remove.add_argument('--dry-run', action='store_true')
    remove.add_argument('--state-dir', action='append', type=Path, help='Additional private legacy outbox directory; repeat as needed.')
    remove.add_argument('--remove-credential-file', action='store_true', help='Declare that this private credential file is not used by any other client.')
    # Agent integrations and earlier spellings; not listed in help.
    from contitext.routes import add_arguments as route_arguments
    route_arguments(actions)
    from contitext.state_migration import add_arguments as migration_arguments
    migration_arguments(actions)
    inspect = actions.add_parser('inspect')
    inspect.add_argument('--profile', type=Path, required=True)
    inspect.add_argument('--management', action='store_true')
    inspect.add_argument('--timeout', type=float, default=5)
    actions.add_parser('client-config').add_argument('--name')


def confirm_identity(identity):
    """Ask on the terminal whether the reported server and account are the intended ones."""
    import sys
    if not (sys.stdin.isatty() and sys.stderr.isatty()):
        return None
    account = identity.get('account_name') or identity['principal_id']
    print(f"{identity['address']} reports:\n  server   {identity['instance_id']}\n"
          f"  account  {account} ({identity['principal_id']})", file=sys.stderr)
    return input('Add this connection? [y/N] ').strip().lower() in {'y', 'yes'}


def manage(args):
    action, path = args.connection_action, args.connections_file
    if action == 'remove':
        from contitext.connection_removal import remove
        return remove(args)
    if action == 'route':
        from contitext.routes import manage as manage_routes
        return manage_routes(args)
    if action == 'migrate-state':
        from contitext.state_migration import manage as migrate_state
        return migrate_state(args)
    if action in {'add', 'inspect'} and not .1 <= args.timeout <= 30:
        raise ResolutionError('connection timeout must be between 0.1 and 30 seconds')
    if action == 'list': return list_connections(path)
    if action == 'default':
        if bool(args.name) == args.clear:
            raise ResolutionError('provide a connection name or --clear')
        return select_default(path, args.name)
    if action == 'rename': return rename(path, args.name, args.new_name)
    if action == 'client-config': return client_config(path, args.name)
    if action == 'inspect':
        from contitext.resolution import load_connection
        return asyncio.run(inspect_profile(load_connection(args.profile), args.timeout, management=getattr(args, 'management', False)))
    if action == 'check':
        if not .1 <= args.timeout <= 60:
            raise ResolutionError('connection timeout must be between 0.1 and 60 seconds')
        result = asyncio.run(check_connections(path, args.name, args.timeout))
        from contitext.undeliverable import all_reports
        try:
            result['undeliverable'] = all_reports(path)
        except (OSError, ResolutionError):
            result['undeliverable'] = {'unavailable': True}
        return result
    if getattr(args, 'management', False) and args.preset:
        raise ResolutionError('Contitext Cloud management happens in the Cloud panel; add the agent credential with --preset')
    if getattr(args, 'ssh', None):
        if not args.server_dir or args.expect_instance or args.expect_principal:
            raise ResolutionError('--ssh needs --server-dir DIR (and optionally --credential-file /path/on/server); '
                                  'the SSH host key identifies the server')
        return asyncio.run(enroll_ssh(path, args.name, args.ssh, args.server_dir, credential_file=args.credential_file,
                                      management=args.management, timeout=max(args.timeout, 15)))
    if getattr(args, 'server_dir', None):
        raise ResolutionError('--server-dir requires --ssh')
    if getattr(args, 'url', None):
        if not args.credential_file:
            raise ResolutionError('--url needs --credential-file F, the file from `contitext server credential issue`')
        if bool(args.expect_instance) != bool(args.expect_principal):
            raise ResolutionError('give both --expect-instance and --expect-principal, or neither to confirm interactively')
        return asyncio.run(enroll_url(path, args.name, args.url, args.credential_file,
                                      expect_instance=args.expect_instance, expect_principal=args.expect_principal,
                                      management=args.management, confirm=confirm_identity, timeout=args.timeout))
    if args.preset:
        from contitext.connection_presets import enroll_preset
        return asyncio.run(enroll_preset(path, args))
    if args.credential_file:
        raise ResolutionError('--credential-file goes with --url, --ssh or --preset; a --profile names its own credential')
    if bool(args.expect_instance) != bool(args.expect_principal):
        raise ResolutionError('give both --expect-instance and --expect-principal, or neither to confirm interactively')
    if not args.expect_instance:
        # An HTTP profile, such as server install's agent-connection.json: confirm like --url.
        try:
            profile = json.loads(Path(args.profile).expanduser().read_text(encoding='utf-8'))
        except (OSError, ValueError):
            raise ResolutionError(f'cannot read the connection profile {args.profile}') from None
        if not (isinstance(profile, dict) and isinstance(profile.get('url'), str)
                and isinstance(profile.get('credential_file'), str)):
            raise ResolutionError('this profile is not an HTTP profile; add it with --expect-instance and --expect-principal')
        return asyncio.run(enroll_url(path, args.name, profile['url'], profile['credential_file'],
                                      management=getattr(args, 'management', False), confirm=confirm_identity,
                                      timeout=args.timeout, source=['--profile', str(Path(args.profile).absolute())]))
    return asyncio.run(enroll(path, args.name, args.profile, args.expect_instance, args.expect_principal, timeout=args.timeout, management=getattr(args, 'management', False)))
