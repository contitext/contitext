"""Deliberate terminal package/import operations; never conversation routing."""
from __future__ import annotations

import asyncio
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import sys
import tempfile
import time
from urllib.parse import urlsplit
from uuid import UUID, uuid4

import httpx

from contitext.connections import selected_for_cli
from contitext.imports import BATCH_BYTES, ImportService
from contitext.packages import (PackageError, bounded_lines, encoded, json_object,
    verified_package, verify_package, write_package)
from contitext.resolution import ResolutionError, mapping_lock, read_local_json
from contitext.user_paths import state_dir


class PortabilityError(ResolutionError):
    pass


def remote_error(value):
    """Show bounded diagnostics without trusting arbitrary server-supplied prose."""
    if not isinstance(value, str):
        return 'request_rejected'
    if len(value) < 80 and value.replace('_', '').isalnum():
        return value
    fixed = {'destination project already exists', 'workspace already has an active import',
        'import ID was already used for a different request', 'import expired; create a new import',
        'event collisions changed after verification; abort and create a new import'}
    if value in fixed:
        return value
    if len(value) <= 8192 and re.fullmatch(r'destination per-event limit exceeded(?: \([0-9]{1,10} events; first 100 IDs\))?: [0-9a-f, -]+', value):
        try:
            identifiers = value.split(': ', 1)[1].split(', ')
            if 1 <= len(identifiers) <= 100 and all(str(UUID(identifier)) == identifier for identifier in identifiers):
                return value
        except ValueError:
            pass
    return 'request_rejected'


def add_arguments(actions):
    package = actions.add_parser('package', help='Write verified complete project history to a private .ctxpkg file.')
    package.add_argument('project_id', nargs='?')
    package.add_argument('--all', action='store_true', help='Write one package per accessible project to the output directory.')
    package.add_argument('--output', type=Path, required=True)
    verify = actions.add_parser('package-verify', help='Verify a package locally without network access.')
    verify.add_argument('package', type=Path)
    importing = actions.add_parser('import', help='Create a new project from a verified package; never merge or change bindings.')
    importing.add_argument('packages', type=Path, nargs='*')
    importing.add_argument('--to', dest='destination', help='Explicit new workspace/project.')
    importing.add_argument('--name', help='Override the source display name.')
    importing.add_argument('--mapping', type=Path, help='JSON object mapping exact source references to destination workspace/project references.')
    importing.add_argument('--dry-run', action='store_true')
    modes = importing.add_mutually_exclusive_group()
    for name in ('resume', 'status', 'abort'):
        modes.add_argument('--'+name, type=UUID)
    importing.add_argument('--state-dir', type=Path, default=state_dir()/'imports')
    importing.add_argument('--wait', type=float, default=600, help='Poll activation up to this many seconds; pending imports remain resumable.')
    maintenance = actions.add_parser('import-maintenance', help='Expire inactive staging imports; run regularly as a trusted database operator.')
    maintenance.add_argument('--limit', type=int, default=100)
    for action in (package, importing, maintenance):
        action.add_argument('--local-operator', action='store_true', default=__import__('argparse').SUPPRESS)
        action.add_argument('--connection', help='Verified named HTTP connection.')
        action.add_argument('--principal', type=UUID, help='Explicit local principal; requires --local-operator.')


async def _inspect(profile, *, projects=False):
    from contitext.session_client import connect, call
    from contitext.connections import catalog_identity
    async with connect(profile) as client:
        catalog = await client.list_tools()
        identity = catalog_identity(catalog)
        if not identity['verified']:
            raise PortabilityError('a verified Core 0.10.0 or later connection is required')
        from contitext.versioning import RUNTIME_KEY, version_key
        software = (catalog.meta or {}).get(RUNTIME_KEY)
        if software and version_key(software['version']) < version_key('0.10.0'):
            raise PortabilityError('source requires Core 0.10.0 or later')
        result = []
        if projects:
            cursor, seen = None, set()
            while True:
                page = await call(client, 'project_list', {'cursor': cursor} if cursor else {})
                result.extend(page['projects'])
                cursor = page.get('next_cursor')
                if cursor is None:
                    break
                if cursor in seen:
                    raise PortabilityError('project listing did not advance')
                seen.add(cursor)
        return identity, result


class Remote:
    def __init__(self, name, profile):
        from contitext.session_client import http_token
        if 'url' not in profile:
            raise PortabilityError('packages/import require a named HTTP connection; on a stdio-only source run package --local-operator on its Core host')
        parsed = urlsplit(profile['url'])
        if parsed.path != '/mcp' or parsed.query or parsed.fragment:
            raise PortabilityError('portability requires a verified HTTP /mcp resource')
        asyncio.run(_inspect(profile))
        self.name, self.profile = name, profile
        self.identity = profile['_contitext']
        from contextlib import ExitStack
        from contitext.tunnel import TunnelError, base_url, endpoint
        self._stack = ExitStack()
        try:
            url, routing = self._stack.enter_context(endpoint(profile))
        except TunnelError as error:
            raise PortabilityError(f'{error}; nothing was sent') from None
        self.base = base_url(url)
        self.headers = {'Authorization': 'Bearer '+http_token(profile),
            'x-contitext-instance': self.identity['instance_id'], 'x-contitext-principal': self.identity['principal_id']}
        self.routing = routing
        self.client = httpx.Client(trust_env=False, follow_redirects=False, timeout=httpx.Timeout(30, connect=5))

    def close(self):
        self.client.close()
        self._stack.close()

    def request(self, method, path, *, body=None, params=None, headers=None, pins=True, timeout=30):
        try:
            with self.client.stream(method, self.base+path, headers={**self.headers, **self.routing, **(headers or {})},
                                    content=body, params=params, timeout=timeout) as response:
                data = bytearray()
                for chunk in response.iter_bytes(chunk_size=16384):
                    data.extend(chunk)
                    if len(data) > 2*BATCH_BYTES:
                        raise PortabilityError('remote response exceeds the portability limit')
                result = json_object(bytes(data))
                if response.status_code not in (200, 202):
                    code = result.get('error')
                    # Display only known fixed server diagnostics, never arbitrary content.
                    safe = remote_error(code)
                    raise PortabilityError(f'portability request failed ({response.status_code}: {safe}); preserve the import ID and inspect status')
                if pins and any(response.headers.get(k) != self.headers[k] for k in ('x-contitext-instance', 'x-contitext-principal')):
                    raise PortabilityError('connection identity was not confirmed; preserve the import ID and enroll the intended account')
                return result
        except (httpx.HTTPError, ValueError):
            raise PortabilityError('portability response was not confirmed; preserve the import ID and resume the same operation') from None

    def export(self, reference, cursor):
        from contitext.namespaces import ProjectResolver
        workspace, slug = ProjectResolver('').split(reference)
        # 0.10 responses do not carry identity headers. The verified MCP catalog
        # and stable project identity bracket packaging; 0.11 adds body identity.
        return self.request('GET', f'/v1/export/{workspace}/{slug}', params={'cursor': cursor} if cursor else {}, pins=False)

    def projects(self):
        return asyncio.run(_inspect(self.profile, projects=True))[1]

    def confirm(self):
        asyncio.run(_inspect(self.profile))

    def create(self, identifier, destination, manifest, *, name=None, dry_run=False):
        return self.request('POST', '/v1/imports', body=encoded({'import_id': str(identifier),
            'destination': destination, 'manifest': manifest, 'display_name': name, 'dry_run': dry_run}),
            headers={'Content-Type': 'application/json'})

    def upload(self, identifier, sequence, body, encoding):
        content_type = 'application/x-ndjson' if encoding == 'jsonl' else 'application/vnd.contitext.event-fragment+json'
        return self.request('PUT', f'/v1/imports/{identifier}/batches/{sequence}', body=body,
            headers={'Content-Type': content_type, 'X-Content-SHA256': hashlib.sha256(body).hexdigest()})

    def action(self, identifier, action):
        method = 'GET' if action == 'status' else 'DELETE' if action == 'abort' else 'POST'
        path = f'/v1/imports/{identifier}' + ('/'+action if action in ('finalize', 'activate') else '')
        return self.request(method, path, timeout=600 if action == 'finalize' else 30)


class Local:
    def __init__(self, args):
        from contitext.config import Settings
        from contitext.db import create_database_engine, create_session_factory, require_current_schema
        from contitext.auth import PrincipalIdentity, active_principal
        from contitext.models import CoreInstance
        settings = Settings.from_env(require_auth=False)
        self.engine = create_database_engine(settings.database_url)
        try:
            require_current_schema(self.engine)
            self.factory = create_session_factory(self.engine)
            with self.factory() as session:
                if args.principal is None:
                    raise PortabilityError('--local-operator requires --principal UUID for package/import')
                principal = active_principal(session, args.principal)
                self.caller = PrincipalIdentity(principal.id, principal.name)
                self.identity = {'instance_id': str(session.get(CoreInstance, 1).instance_id), 'principal_id': str(principal.id)}
            self.service = ImportService(self.factory, local_operator=True)
            self.name = None
        except Exception:
            self.engine.dispose()
            raise

    def close(self):
        self.engine.dispose()

    def export(self, reference, cursor):
        from contitext.portable import export_project
        return export_project(self.factory, self.caller, reference, cursor=cursor, local_operator=True)

    def projects(self):
        from sqlalchemy import select
        from contitext.models import Project, ProjectACL, Workspace, WorkspaceMember, WorkspacePolicy
        from contitext.authority import generation_matches
        from contitext.auth import active_principal
        with self.factory() as session:
            active_principal(session, self.caller.principal_id)
            query = select(Workspace.slug, Project.slug).select_from(Project).join(Workspace).join(
                WorkspaceMember, (WorkspaceMember.workspace_id == Workspace.id) & (WorkspaceMember.principal_id == self.caller.principal_id)).join(
                ProjectACL, (ProjectACL.project_id == Project.id) & (ProjectACL.principal_id == self.caller.principal_id)).outerjoin(
                WorkspacePolicy, WorkspacePolicy.workspace_id == Workspace.id).where(WorkspacePolicy.suspended_at.is_(None),
                    generation_matches(ProjectACL, WorkspaceMember)).order_by(Workspace.slug, Project.slug)
            return [{'project_id': f'{workspace}/{project}'} for workspace, project in session.execute(query)]

    def confirm(self):
        return None

    def create(self, identifier, destination, manifest, *, name=None, dry_run=False):
        return self.service.create(self.caller, identifier, destination, manifest, display_name=name, dry_run=dry_run)

    def upload(self, identifier, sequence, body, encoding):
        return self.service.upload(self.caller, identifier, sequence, body, hashlib.sha256(body).hexdigest(), encoding=encoding)

    def action(self, identifier, action):
        return getattr(self.service, action)(self.caller, identifier)


@contextmanager
def backend(args):
    selected = selected_for_cli(args)
    if args.local_operator:
        target = Local(args)
    elif selected is None:
        raise PortabilityError('select a verified --connection or explicitly use --local-operator')
    else:
        if args.principal is not None:
            raise PortabilityError('--principal is a trusted local operator option only')
        target = Remote(selected[0], selected[2])
    try:
        yield target
    finally:
        target.close()


def batches(archive, manifest):
    """Deterministic boundaries: retries produce exactly the original sequence hashes."""
    buffer = bytearray()
    with archive.open('events.jsonl') as stream:
        for line in bounded_lines(stream, manifest['events']['max_event_bytes']):
            if len(line) > BATCH_BYTES:
                if buffer:
                    yield bytes(buffer), 'jsonl'
                    buffer.clear()
                event = json_object(line)
                value = line.decode('utf-8')
                # At most 6 bytes of JSON escaping per character, well below 1 MiB.
                for offset in range(0, len(value), 65536):
                    chunk = value[offset:offset+65536]
                    yield encoded({'event_id': event['event_id'], 'offset': offset, 'text': chunk,
                                   'complete': offset+len(chunk) == len(value)}), 'fragment'
            else:
                if len(buffer)+len(line) > BATCH_BYTES:
                    yield bytes(buffer), 'jsonl'
                    buffer.clear()
                buffer.extend(line)
        if buffer:
            yield bytes(buffer), 'jsonl'


def state_file(directory, identifier):
    directory = Path(directory).absolute()
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = directory.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
        raise PortabilityError('import state directory must be owned by the current user and not a symlink')
    directory.chmod(0o700)
    return directory/f'{identifier}.json'


def save_state(path, state):
    data = encoded(state)+b'\n'
    if len(data) > 80000:
        raise PortabilityError('import resume state exceeds its size limit')
    fd, temporary = tempfile.mkstemp(prefix='.import-', dir=path.parent)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, 'wb') as out:
            out.write(data); out.flush(); os.fsync(out.fileno())
        os.replace(temporary, path)
        from contitext.outbox import sync_directory
        sync_directory(path.parent)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def read_state(path):
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(descriptor, 'rb') as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise PortabilityError('resume state must be a private regular file owned by the current user')
        data = stream.read(80001)
    if len(data) > 80000:
        raise PortabilityError('resume state is too large')
    state = json_object(data)
    if state.get('version') != 1:
        raise PortabilityError('unsupported import resume state')
    return state


def import_one(target, path, args, destination=None):
    from contitext.namespaces import ProjectResolver
    identifier = args.resume or uuid4()
    with verified_package(path) as (archive, manifest, _):
        if args.dry_run:
            ProjectResolver('').split(destination)
            return target.create(identifier, destination, manifest, name=args.name, dry_run=True)
        state = state_file(args.state_dir, identifier)
        with mapping_lock(state):
            if args.resume:
                saved = read_state(state)
                if saved.get('identity') != target.identity or saved.get('manifest') != manifest:
                    raise PortabilityError('resume requires the original package and enrolled destination instance/account')
                if saved.get('import_id') != str(identifier):
                    raise PortabilityError('resume state has a different import ID')
                destination, name = saved['destination'], saved['name']
            else:
                ProjectResolver('').split(destination)
                name = args.name
                saved = {'version': 1, 'import_id': str(identifier), 'identity': target.identity,
                         'destination': destination, 'name': name, 'manifest': manifest}
                if state.exists():
                    raise PortabilityError('import state already exists; resume its original operation')
                save_state(state, saved)
            if not getattr(args, 'json', False):
                print(f'Import {identifier}; resume state: {state}', file=sys.stderr, flush=True)
            # Also reconciles the very first create request if its response was lost.
            result = target.create(identifier, destination, manifest, name=name)
            if result['state'] in ('aborted', 'expired'):
                raise PortabilityError('import was aborted or expired; start a new import with a new ID')
            if result['state'] == 'staging':
                sequence = result['next_sequence']
                human = not getattr(args, 'json', False)
                total = sum(1 for _ in batches(archive, manifest)) if human else None
                for number, (body, encoding) in enumerate(batches(archive, manifest)):
                    if number >= sequence:
                        result = target.upload(identifier, number, body, encoding)
                        if human:
                            print(f'Uploading {number + 1}/{total} batches', file=sys.stderr, flush=True)
                result = target.action(identifier, 'finalize')
            if result['state'] in ('verified', 'activating'):
                result = target.action(identifier, 'activate')
            deadline = time.monotonic()+args.wait
            while result['state'] == 'activating' and time.monotonic() < deadline:
                time.sleep(min(1, max(0, deadline-time.monotonic())))
                result = target.action(identifier, 'status')
            if result['state'] == 'completed':
                saved['completed'] = True
                save_state(state, saved)
                next_step = f'contitext: use --connection {target.name} {destination}' if target.name else f'contitext: use {destination}'
                result['next_step'] = next_step
            else:
                result['resume'] = f'contitext project import --resume {identifier} --connection <destination> <package.ctxpkg>'
            return result


def run(args):
    if args.action == 'package-verify':
        return verify_package(args.package)
    if args.action == 'import-maintenance':
        if not args.local_operator or args.connection or not 1 <= args.limit <= 1000:
            raise PortabilityError('maintenance requires --local-operator and a limit from 1 to 1000')
        from contitext.config import Settings
        from contitext.db import create_database_engine, create_session_factory, require_current_schema
        from contitext.maintenance import maintain
        engine = create_database_engine(Settings.from_env(require_auth=False).database_url)
        try:
            require_current_schema(engine)
            result = maintain(create_session_factory(engine), limit=args.limit)
            return {**result, 'expired': result['imports_expired'], 'deprecated_alias': 'Use contitext maintenance --local-operator'}
        finally:
            engine.dispose()
    if args.action == 'import':
        if not 0 <= args.wait <= 86400:
            raise PortabilityError('--wait must be between 0 and 86400 seconds')
        if args.status or args.abort:
            if args.packages or args.destination or args.mapping or args.name or args.dry_run:
                raise PortabilityError('status/abort accepts an import ID and destination connection only')
            with backend(args) as target:
                return target.action(args.status or args.abort, 'status' if args.status else 'abort')
        if args.resume:
            if len(args.packages) != 1 or args.destination or args.mapping or args.name or args.dry_run:
                raise PortabilityError('resume requires exactly one original package; target/name are read from private state')
        elif not args.packages or bool(args.destination) == bool(args.mapping) or (args.destination and len(args.packages) != 1):
            raise PortabilityError('use --to for one package, or --mapping for explicit batch destinations')
    with backend(args) as target:
        if args.action == 'package':
            if bool(args.project_id) == bool(args.all):
                raise PortabilityError('choose one project reference or --all')
            references = [p['project_id'] for p in target.projects()] if args.all else [args.project_id]
            if args.all:
                args.output.mkdir(mode=0o700, parents=True, exist_ok=True)
                if not args.output.is_dir() or args.output.is_symlink():
                    raise PortabilityError('--all output must be a regular directory')
            reports = []
            from contitext.package_source import prepare
            from contitext import __version__
            for reference in references:
                source, high, events = prepare(target.export, reference, target.identity['instance_id'])
                output = args.output/(str(source['project_id'])+'.ctxpkg') if args.all else args.output
                # Reconfirm the verified source before write_package publishes it.
                def checked_events():
                    yield from events
                    target.confirm()
                report = write_package(output, source, checked_events(), high_water=high, producer_version=__version__)
                reports.append({'path': str(output), **report})
            return {'packages': reports}
        mapping = None
        if args.mapping:
            with args.mapping.open('rb') as source:
                raw = source.read(1048577)
            if len(raw) > 1048576:
                raise PortabilityError('mapping file is too large')
            mapping = json_object(raw)
            if not mapping or not all(isinstance(v, str) for v in mapping.values()) or len(set(mapping.values())) != len(mapping):
                raise PortabilityError('mapping must contain unique explicit destination references')
            from contitext.namespaces import ProjectResolver
            for source, destination in mapping.items():
                ProjectResolver('').split(source); ProjectResolver('').split(destination)
            # Validate all packages/mappings before starting the first independent import.
            references = [verify_package(path)['manifest']['source']['reference'] for path in args.packages]
            if len(set(references)) != len(references) or set(references) != set(mapping):
                raise PortabilityError('mapping must match every source package exactly once')
        results = []
        for path in args.packages:
            destination = mapping[verify_package(path)['manifest']['source']['reference']] if mapping else args.destination
            results.append(import_one(target, path, args, destination))
        return {'imports': results}
