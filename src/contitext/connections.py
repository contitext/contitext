"""Private named profiles with enrolled instance/account identities.

The shared default is a fallback for selection, never an existing route override.
"""
from __future__ import annotations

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
        if not isinstance(entry, dict) or set(entry) not in ({'connection_id', 'instance_id', 'principal_id', 'profile', 'enrolled_at'}, {'connection_id', 'instance_id', 'principal_id', 'profile', 'enrolled_at', 'purpose'}):
            raise ResolutionError('invalid connection registry entry')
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


async def enroll_ssh(path, name, host, server_dir, *, timeout=15):
    """Enroll an agent connection to a self-hosted Core reached over SSH.

    Reads the profile and credential written by `contitext server install` on
    the host. The SSH host key authenticates the server, so the identity it
    reports through the tunnel is pinned.
    """
    from contitext.tunnel import TunnelError, read_remote_file
    _name(name)
    if not server_dir.startswith('/'):
        raise ResolutionError('--server-dir must be the absolute deployment directory on the server')
    try:
        remote = json.loads(read_remote_file(host, server_dir.rstrip('/') + '/agent-connection.json'))
        if not isinstance(remote, dict) or not isinstance(remote.get('url'), str) or not isinstance(remote.get('credential_file'), str):
            raise ValueError
        credential = json.loads(read_remote_file(host, remote['credential_file']))
        if not isinstance(credential, dict) or set(credential) != {'token'} or not isinstance(credential['token'], str):
            raise ValueError
    except TunnelError:
        raise
    except ValueError:
        raise ResolutionError('the server deployment files are not a valid agent profile and credential') from None
    from urllib.parse import urlsplit
    tunneled = urlsplit(remote['url']).scheme == 'http'
    directory = path.parent / 'credentials'
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    local = directory / f'{name}-{uuid4()}.json'
    fd = os.open(local, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, 'w', encoding='utf-8') as stream:
        json.dump({'token': credential['token']}, stream)
    try:
        transport = validate_transport({'url': remote['url'], 'credential_file': str(local), **({'ssh': host} if tunneled else {})})
        identity = await inspect_profile(transport, timeout)
        if not identity.get('verified'):
            raise ResolutionError('server identity is not verified; connection was not enrolled')
        result = await enroll_transport(path, name, transport, identity['instance_id'], identity['principal_id'], timeout=timeout)
    except BaseException:
        local.unlink(missing_ok=True)
        raise
    return {**result, 'account': identity['principal_id'], 'ssh': host if tunneled else None, 'credential_file': str(local)}


async def enroll(path, name, source, expected_instance, expected_principal, *, timeout=5, management=False):
    from contitext.resolution import load_connection
    return await enroll_transport(path, name, load_connection(source), expected_instance, expected_principal, timeout=timeout, management=management)


async def enroll_transport(path, name, transport, expected_instance, expected_principal, *, timeout=5, management=False):
    _name(name)
    expected_instance, expected_principal = _uuid(expected_instance), _uuid(expected_principal)
    actual = await inspect_profile(transport, timeout, management=True) if management else await inspect_profile(transport, timeout)
    if management and actual.get('purpose') != 'human_management':
        raise ResolutionError('management enrollment requires a human management credential')
    if not actual['verified'] or (actual['instance_id'], actual['principal_id']) != (expected_instance, expected_principal):
        raise ResolutionError('instance/account confirmation does not match; profile was not registered')
    _parent(path)
    with mapping_lock(path):
        registry = load_registry(path)
        if name in registry['connections'] or len(registry['connections']) >= 100:
            raise ResolutionError('connection name is unavailable or registry is full')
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
                                         'enrolled_at': datetime.now(timezone.utc).isoformat()}
        try:
            _write(path, registry)
        except BaseException:
            profile_path.unlink()
            raise
    return {'name': name, **identity, 'profile': str(profile_path), 'state': 'enrolled'}


def list_connections(path):
    from contitext.connection_presets import is_official
    registry = load_registry(path)
    results = []
    for name in sorted(registry['connections']):
        _, entry, profile = entry_for(path, name)
        identity = profile['_contitext']
        results.append({'name': name, **identity, 'profile': entry['profile'], 'state': 'enrolled',
                        'account': identity['principal_id'], 'official': is_official(profile),
                        'purpose': 'human_management' if profile.get('_contitext_management') else 'context',
                        'default': identity['connection_id'] == registry['default']})
    return {'connections': results}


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
        raise ResolutionError('choose a registered connection with --connection NAME or connection default NAME')
    return entry_for(path, name), source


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
    if args.local_operator:
        if explicit is not None:
            raise ResolutionError('--local-operator cannot select a remote connection')
        return None
    registry = load_registry(args.connections_file)
    if explicit is None and not registry['connections']:
        return None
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
                group.update(status='unavailable', error='connection_unavailable; check this connection and retry')
        return group
    names = sorted(load_registry(args.connections_file)['connections'])
    return {'connections': await asyncio.gather(*(query(name) for name in names))}


async def remote_project(args, profile):
    from contitext.session_client import connect, call
    if args.action not in {'list', 'create'} or getattr(args, 'owner', None) is not None:
        raise ResolutionError('this action has no remote user interface; use the supported management interface or explicit --local-operator')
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
    parser = commands.add_parser('connection', help='Manage named, identity-pinned remote connections.')
    actions = parser.add_subparsers(dest='connection_action', required=True)
    from contitext.routes import add_arguments as route_arguments
    route_arguments(actions)
    from contitext.state_migration import add_arguments as migration_arguments
    migration_arguments(actions)
    remove = actions.add_parser('remove', help='Remove one local connection; server data is never deleted.')
    remove.add_argument('name'); remove.add_argument('--confirm'); remove.add_argument('--dry-run', action='store_true')
    remove.add_argument('--state-dir', action='append', type=Path, help='Additional private legacy outbox directory; repeat as needed.')
    remove.add_argument('--remove-credential-file', action='store_true', help='Declare that this private credential file is not used by any other client.')
    actions.add_parser('list', help='List enrolled identities; does not probe health or select a project.')
    inspect = actions.add_parser('inspect', help='Read authenticated server identity before enrollment.')
    inspect.add_argument('--profile', type=Path, required=True)
    inspect.add_argument('--management', action='store_true', help='Verify through the management identity endpoint, never MCP.')
    inspect.add_argument('--timeout', type=float, default=5)
    add = actions.add_parser('add', help='Enroll a profile after exact instance/account confirmation.')
    add.add_argument('name', help='Local name (letters, digits, _, -; cannot start with -); contitext-cloud is suggested for the official service.')
    source = add.add_mutually_exclusive_group(required=True)
    source.add_argument('--profile', type=Path)
    source.add_argument('--preset', choices=['contitext-cloud'])
    source.add_argument('--ssh', metavar='HOST', help='Self-hosted Core reached over SSH (host name or ~/.ssh/config alias); use with --server-dir.')
    add.add_argument('--server-dir', help='Absolute deployment directory on the SSH host (where `contitext server install` ran).')
    add.add_argument('--credential-file', type=Path, help='Private JSON credential file for preset enrollment.')
    add.add_argument('--expect-instance'); add.add_argument('--expect-principal')
    add.add_argument('--management', action='store_true', help='Enroll a terminal-only human management credential (not an agent connection).')
    add.add_argument('--timeout', type=float, default=5)
    default = actions.add_parser('default', help='Set or clear the fallback for terminal selection and new conversations.')
    default.add_argument('name', nargs='?')
    default.add_argument('--clear', action='store_true')
    renaming = actions.add_parser('rename', help='Rename an alias while preserving its immutable identity.')
    renaming.add_argument('name'); renaming.add_argument('new_name')
    actions.add_parser('client-config', help='Generate independently named persistent MCP entries.').add_argument('--name')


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
    if getattr(args, 'management', False) and args.preset:
        raise ResolutionError('management enrollment requires an explicit --profile')
    if getattr(args, 'ssh', None):
        if not args.server_dir or args.credential_file or args.expect_instance or args.expect_principal or getattr(args, 'management', False):
            raise ResolutionError('--ssh enrollment takes --server-dir only; the SSH host key authenticates the server')
        return asyncio.run(enroll_ssh(path, args.name, args.ssh, args.server_dir, timeout=max(args.timeout, 15)))
    if getattr(args, 'server_dir', None):
        raise ResolutionError('--server-dir requires --ssh')
    if args.preset:
        from contitext.connection_presets import enroll_preset
        return asyncio.run(enroll_preset(path, args))
    if args.credential_file or not args.expect_instance or not args.expect_principal:
        raise ResolutionError('--profile enrollment requires --expect-instance and --expect-principal; --credential-file requires --preset')
    return asyncio.run(enroll(path, args.name, args.profile, args.expect_instance, args.expect_principal, timeout=args.timeout, management=getattr(args, 'management', False)))
