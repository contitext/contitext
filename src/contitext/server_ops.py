"""Operator-driven upgrades for a local, single-database Compose deployment.

No shell evaluation, remote Docker contexts, PostgreSQL version changes, or
implicit rollback. An interrupted operation leaves a durable stop marker.
"""
from __future__ import annotations

import contextlib
from contextvars import ContextVar
import datetime
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
import time
from urllib.parse import urlsplit, unquote
from types import SimpleNamespace

IMAGE = "ghcr.io/contitext/contitext"
GUIDE = "https://github.com/contitext/contitext/blob/main/docs/server-operations.md"
VERSION = re.compile(r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\Z")
PRIVATE_LOG = ContextVar('server_operation_log', default=None)


class ServerError(ValueError):
    pass


def version(value):
    if not isinstance(value, str) or not VERSION.fullmatch(value):
        raise ServerError("Use a stable version such as 0.12.0 (without contitext@).")
    return tuple(map(int, value.split('.')))


def private(path, value):
    data = value.encode() if isinstance(value, str) else value
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, 'wb') as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())
    sync_parent(path)


def sync_parent(path):
    fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def save(path, value):
    temporary = path.with_name(path.name + '.' + secrets.token_hex(6))
    private(temporary, json.dumps(value, indent=2) + '\n')
    os.replace(temporary, path)
    sync_parent(path)


def call(argv, *, directory=None, output=None, input_file=None, timeout=1800):
    # Raw output may contain credentials; keep failures deliberately generic.
    try:
        result = subprocess.run(argv, cwd=directory, stdin=input_file,
            stdout=output or subprocess.PIPE, stderr=subprocess.PIPE,
            timeout=timeout, check=False)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise ServerError('Command unavailable or timed out; inspect the saved operation receipt.') from error
    if result.returncode:
        log = PRIVATE_LOG.get()
        if log:
            fd = os.open(log, os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW, 0o600)
            with os.fdopen(fd, 'ab') as stream:
                stream.write(b'Command failed (private output):\n' + (result.stdout or b'') + b'\n' + result.stderr + b'\n')
        raise ServerError('Docker operation failed (exit ' + str(result.returncode) + '). ' +
                          ('Private diagnostic log: ' + str(log) if log else 'Inspect container health; raw output may contain secrets.'))
    return result.stdout.decode().strip() if output is None else ''


def local_docker():
    if os.environ.get('DOCKER_HOST') or os.environ.get('DOCKER_CONTEXT'):
        raise ServerError('Use the local Docker context without DOCKER_HOST/DOCKER_CONTEXT overrides.')
    context = json.loads(call(['docker', 'context', 'inspect']))[0]
    if not context['Endpoints']['docker']['Host'].startswith('unix://'):
        raise ServerError('Remote Docker contexts are unsupported; run this command on the server.')


def compose(directory, *args, **kwargs):
    return call(['docker', 'compose', '--project-directory', str(directory), *args], directory=directory, **kwargs)


def inspect_container(identifier):
    return json.loads(call(['docker', 'inspect', identifier]))[0]


def container(directory, service):
    identifiers = compose(directory, 'ps', '-q', service).splitlines()
    if len(identifiers) != 1:
        raise ServerError('Expected one running ' + service + ' container; no changes made.')
    return inspect_container(identifiers[0])


def environment(container):
    return dict(item.split('=', 1) for item in container['Config']['Env'] if '=' in item)


def configuration(directory):
    if not directory.is_absolute() or not directory.is_dir() or directory.is_symlink():
        raise ServerError('Supply an existing absolute deployment directory.')
    info = directory.stat()
    if info.st_uid != os.getuid() or info.st_mode & 0o022:
        raise ServerError('Deployment directory must be owned by you and not writable by others.')
    if any(os.environ.get(key) for key in ('COMPOSE_FILE', 'COMPOSE_PROJECT_NAME', 'COMPOSE_PROFILES')):
        raise ServerError('Unset Compose overrides; use the deployment directory saved with the running containers.')
    candidates = [directory / name for name in ('compose.yaml', 'compose.yml', 'docker-compose.yaml', 'docker-compose.yml')]
    if sum(path.exists() for path in candidates) != 1:
        raise ServerError('Expected exactly one conventional Compose file.')
    for name in ('compose.override.yml', 'docker-compose.override.yml', 'docker-compose.override.yaml'):
        if (directory / name).exists():
            raise ServerError('Custom Compose overrides need the advanced operator procedure: ' + GUIDE)
    override = directory / 'compose.override.yaml'
    if override.exists():
        try:
            if override.is_symlink() or json.loads(override.read_text()).get('x-contitext-upgrade') != 1:
                raise ValueError()
        except (ValueError, OSError):
            raise ServerError('Existing custom compose.override.yaml is preserved; use the advanced operator procedure.') from None
    # Include inactive profiles: a later reader start must use the upgraded image,
    # and a hidden worker must not escape the supported-layout check.
    return json.loads(compose(directory, '--profile', '*', 'config', '--format', 'json'))


def inventory(directory):
    local_docker()
    config = configuration(directory)
    services = config['services']
    if set(services) - {'app', 'postgres', 'reader'} or not {'app', 'postgres'} <= set(services):
        raise ServerError('Supported layout: app, postgres and optional reader. Other services require the advanced operator procedure.')
    app, postgres = container(directory, 'app'), container(directory, 'postgres')
    for item in (app, postgres):
        labels = item['Config'].get('Labels') or {}
        if labels.get('com.docker.compose.project') != config['name']:
            raise ServerError('Running containers do not match this Compose project.')
        if Path(labels.get('com.docker.compose.project.working_dir', '')).resolve() != directory.resolve():
            raise ServerError('Run from the original Compose deployment directory.')
        service = labels.get('com.docker.compose.service')
        expected_hash = compose(directory, 'config', '--hash', service).split()
        if len(expected_hash) != 2 or expected_hash[1] != labels.get('com.docker.compose.config-hash'):
            raise ServerError('Compose configuration differs from the running container; reconcile it before upgrading.')
    app_env, pg_env = environment(app), environment(postgres)
    url = urlsplit(app_env.get('DATABASE_URL', ''))
    # This first operator path intentionally uses the database-owner stack.
    if (url.scheme not in {'postgresql', 'postgresql+psycopg'} or url.hostname != 'postgres'
            or url.port not in {None, 5432} or url.query or url.fragment
            or unquote(url.username or '') != pg_env.get('POSTGRES_USER')
            or unquote(url.path[1:]) != pg_env.get('POSTGRES_DB')
            or unquote(url.password or '') != pg_env.get('POSTGRES_PASSWORD')):
        raise ServerError('External databases or separate runtime/operator roles require their operator upgrade procedure. No service was stopped.')
    if services['postgres'].get('ports'):
        raise ServerError('PostgreSQL publishes a port; external writers cannot be fenced by this tool.')
    for key in ('app', 'postgres'):
        expected = services[key].get('environment', {})
        observed = app_env if key == 'app' else pg_env
        if any(observed.get(name) != str(value) for name, value in expected.items() if value is not None):
            raise ServerError('Compose configuration differs from the running container; reconcile it before upgrading.')
    current = call(['docker', 'exec', app['Id'], 'contitext', '--version'])
    if version(current) < (0, 10, 0):
        raise ServerError('Automatic server upgrades start at Core 0.10.0; use its migration guide for older data.')
    running = compose(directory, '--profile', '*', 'ps', '--services', '--status', 'running').splitlines()
    writers = [name for name in running if name != 'postgres']
    fence = None
    fence_target = app_env.get('CONTITEXT_WRITER_FENCE_FILE')
    if fence_target:
        for mount in app['Mounts']:
            target = Path(fence_target)
            if mount['Type'] == 'bind' and target.parent == Path(mount['Destination']):
                fence = Path(mount['Source']) / target.name
        if fence is None:
            raise ServerError('Writer fence is not a supported host bind mount; use the advanced operator procedure.')
        if fence.exists() or fence.is_symlink():
            raise ServerError('An existing writer fence is active; inspect its owner before a new upgrade.')
    return dict(config=config, app=app, postgres=postgres, env=app_env, pg_env=pg_env,
                current=current, writers=writers, fence=fence)


def select_target(requested, current):
    from contitext.updates import fetch_metadata
    if requested not in {None, 'latest'}:
        version(requested)
    try:
        releases = fetch_metadata()
    except Exception as error:
        raise ServerError('Public release metadata is unavailable; no deployment was changed. Retry later.') from error
    stable = [v for v, files in releases.items() if VERSION.fullmatch(v)
              and any(not item.get('yanked', False) for item in files)]
    if requested not in {None, 'latest'}:
        version(requested)
        if requested not in stable:
            raise ServerError('Target must be a published, non-yanked stable release.')
        selected = requested
    else:
        choices = [v for v in stable if requested == 'latest' or version(v)[:2] == version(current)[:2]]
        if not choices:
            raise ServerError('No published release in this series; choose an explicit version.')
        selected = max(choices, key=version)
    if version(selected) < version(current):
        raise ServerError('Downgrades are refused; restore a verified backup instead.')
    return selected


def plan(directory, requested):
    data = inventory(directory)
    target = data['current'] if requested == data['current'] else select_target(requested, data['current'])
    if target != data['current'] and version(target) < (0, 12, 0):
        raise ServerError('This tool migrates to Core 0.12.0 or later. Use the matching upgrade guide for older targets.')
    result = dict(ok=True, status='preview', current_version=data['current'], target_version=target,
        project=data['config']['name'], directory=str(directory), postgres_image=data['postgres']['Image'],
        services=data['writers'], changes=['Core image only; PostgreSQL, volumes and instance identity are preserved.'],
        steps=['Stop Core and reader; check for other database sessions.',
               'Create a private database backup; restore it in an isolated internal Docker network.',
               'Compare the restored data, rehearse migration and compare again.',
               'Migrate the original database, compare integrity, restart and check readiness.'],
        next_steps=['Pause external watchdogs, maintenance jobs and other writers before --apply.',
                    'Run again with --apply --writers-stopped to execute this plan.'])
    if target == data['current']:
        result.update(status='up_to_date', steps=[], next_steps=['Already at the requested version; nothing to upgrade.'])
    return data, result


class Upgrade:
    def __init__(self, directory, data, result, progress=None):
        self.directory, self.data, self.result = directory, data, result
        self.root = directory / '.contitext-upgrades'
        self.attempt = None
        self.scratch = 'contitext-rehearsal-' + secrets.token_hex(12)
        self.network_created = self.container_created = False
        self.marker = self.root / 'in-progress.json'
        self.recovery = None
        self.progress = progress

    def phase(self, phase):
        self.result['phase'] = phase
        save(self.attempt / 'receipt.json', self.result)
        save(self.marker, {'attempt': str(self.attempt), 'phase': phase})
        if self.progress:
            self.progress(phase.replace('_', ' ').capitalize())

    def pg(self, *args, **kwargs):
        return call(['docker', 'exec', '-i', self.data['postgres']['Id'], *args], **kwargs)

    def idle(self):
        pg = self.data['pg_env']
        value = self.pg('psql', '-X', '-U', pg['POSTGRES_USER'], '-d', pg['POSTGRES_DB'], '-Atc',
            "SELECT count(*) FROM pg_stat_activity WHERE datname=current_database() AND pid<>pg_backend_pid() AND backend_type='client backend'")
        if value != '0':
            raise ServerError('Other database sessions remain. Keep writers stopped; do not bypass this check.')

    def core(self, image, *args, rehearsal=False):
        # Dedicated one-off commands: never run the service entrypoint or seed data.
        if rehearsal:
            return call(['docker', 'run', '--rm', '--network', self.scratch,
                '--env-file', str(self.attempt / 'rehearsal.env'), '--entrypoint', 'contitext', image, *args])
        config = json.loads(json.dumps(self.data['config']))
        app = config['services']['app']
        app.pop('build', None)
        app.update(image=image, entrypoint=['contitext'], command=list(args))
        config['services'] = {'app': app}
        app.pop('depends_on', None)
        app.pop('ports', None)
        path = self.attempt / 'operator.json'
        save(path, config)
        return call(['docker', 'compose', '-p', self.data['config']['name'], '-f', str(path),
                     'run', '--rm', '--no-deps', '-T', 'app'])

    def snapshot(self, image, name, *, rehearsal=False, baseline=None):
        # Use the target reader on both old and new schemas, so normalization is identical.
        raw = self.core(image, '--json', 'upgrade-check', rehearsal=rehearsal)
        report = json.loads(raw)
        if baseline is not None:
            from contitext.upgrade import compare_snapshot
            compare_snapshot(report, baseline)
        private(self.attempt / name, json.dumps(report, indent=2))
        if not report.get('ok'):
            raise ServerError('Integrity comparison failed; writers remain stopped. See ' + name)
        return report

    def restore_and_rehearse(self, image):
        self.phase('restore_rehearsal')
        password = secrets.token_hex(24)
        pg = self.data['pg_env']
        user, database = pg['POSTGRES_USER'], pg['POSTGRES_DB']
        if not all(re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]{0,62}', value) for value in (user, database)):
            raise ServerError('Database names with special characters require the advanced operator procedure.')
        private(self.attempt / 'postgres.env', f'POSTGRES_USER={user}\nPOSTGRES_DB={database}\nPOSTGRES_PASSWORD={password}\n')
        env = f'DATABASE_URL=postgresql+psycopg://{user}:{password}@{self.scratch}:5432/{database}\nCONTITEXT_UPDATE_CHECK=0\n'
        compatibility = self.data['env'].get('CONTITEXT_COMPATIBILITY_WORKSPACE')
        if compatibility:
            if '\n' in compatibility or '\r' in compatibility:
                raise ServerError('Invalid compatibility workspace.')
            env += f'CONTITEXT_COMPATIBILITY_WORKSPACE={compatibility}\n'
        private(self.attempt / 'rehearsal.env', env)
        self.result['rehearsal_resources'] = {'container': self.scratch, 'network': self.scratch}
        save(self.attempt / 'receipt.json', self.result)
        call(['docker', 'network', 'create', '--internal', self.scratch])
        self.network_created = True
        # Exact current PostgreSQL image; private temporary volume, no published ports.
        call(['docker', 'run', '-d', '--name', self.scratch, '--network', self.scratch,
              '--env-file', str(self.attempt / 'postgres.env'), self.data['postgres']['Image']])
        self.container_created = True
        for _ in range(60):
            try:
                call(['docker', 'exec', self.scratch, 'pg_isready', '-U', user, '-d', database], timeout=5)
                break
            except ServerError:
                time.sleep(1)
        else:
            raise ServerError('Restore database did not become ready.')
        with (self.attempt / 'database.dump').open('rb') as stream:
            call(['docker', 'exec', '-i', self.scratch, 'pg_restore', '--exit-on-error',
                  '-U', user, '-d', database], input_file=stream)
        self.snapshot(image, 'restored.json', rehearsal=True, baseline=self.attempt / 'before.json')
        self.core(image, 'migrate', rehearsal=True)
        self.snapshot(image, 'rehearsed.json', rehearsal=True, baseline=self.attempt / 'before.json')

    def execute(self):
        self.root.mkdir(mode=0o700, exist_ok=True)
        info = self.root.lstat()
        if self.root.is_symlink() or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ServerError('Upgrade state directory must be private and owned by you.')
        fd = os.open(self.root / 'lock', os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, 'w') as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise ServerError('Another server upgrade is running.') from None
            if self.marker.exists() or self.marker.is_symlink():
                raise ServerError('An unfinished upgrade exists. Inspect .contitext-upgrades/in-progress.json; do not remove it until recovery is complete.')
            # Recheck after obtaining the lock, before any deployment mutation.
            fresh = inventory(self.directory)
            if fresh['config'] != self.data['config'] or fresh['app']['Id'] != self.data['app']['Id']:
                raise ServerError('Deployment changed since preview; retry.')
            self.attempt = self.root / (datetime.datetime.now(datetime.timezone.utc).strftime('%Y%m%dT%H%M%SZ') + '-' + secrets.token_hex(4))
            self.attempt.mkdir(mode=0o700)
            log_token = PRIVATE_LOG.set(self.attempt / 'commands.log')
            self.result['receipt'] = str(self.attempt / 'receipt.json')
            self.result['status'] = 'running'
            self.recovery = self.attempt / 'RECOVERY.txt'
            private(self.recovery, 'Writers must remain stopped until recovery is verified.\n'
                'Before live_migration: the original database was not migrated. Restore the saved Compose override if changed, remove only the fence created by this operation, then restart the original services.\n'
                'At or after live_migration: do not start the old image against this database. Repair forward using the target image, or restore database.dump into a NEW database volume using the previous configuration. Keep the current volume intact.\n'
                'The database dump does not contain configuration, bind-mounted files, or erasure keys. Save those separately.\n'
                'After recovery and health checks, archive in-progress.json; never delete volumes to clear this marker.\n')
            self.phase('pull')
            try:
                image = IMAGE + ':' + self.result['target_version']
                call(['docker', 'pull', image])
                details = json.loads(call(['docker', 'image', 'inspect', image]))[0]
                pinned = next((value for value in details.get('RepoDigests', []) if value.startswith(IMAGE + '@sha256:')), None)
                if pinned is None or call(['docker', 'run', '--rm', '--network', 'none', '--entrypoint', 'contitext', image, '--version']) != self.result['target_version']:
                    raise ServerError('Pulled image identity/version could not be verified.')
                self.result['image'] = pinned
                private(self.attempt / 'compose-before.json', json.dumps(self.data['config'], indent=2))
                override = self.directory / 'compose.override.yaml'
                if override.exists():
                    private(self.attempt / 'override-before.json', override.read_bytes())
                self.phase('stopping')
                if self.data['fence']:
                    private(self.data['fence'], 'Contitext upgrade: ' + str(self.attempt) + '\n')
                compose(self.directory, 'stop', *self.data['writers'])
                self.idle()
                self.phase('backup')
                self.snapshot(pinned, 'before.json')
                pg = self.data['pg_env']
                dump = self.attempt / 'database.dump'
                private(dump, b'')
                with dump.open('wb') as stream:
                    self.pg('pg_dump', '-U', pg['POSTGRES_USER'], '-d', pg['POSTGRES_DB'], '-Fc', output=stream)
                    stream.flush()
                    os.fsync(stream.fileno())
                with dump.open('rb') as stream:
                    self.result['backup_sha256'] = hashlib.file_digest(stream, 'sha256').hexdigest()
                self.restore_and_rehearse(pinned)
                self.idle()
                self.snapshot(pinned, 'before-migration.json', baseline=self.attempt / 'before.json')
                self.phase('live_migration')
                self.core(pinned, 'migrate')
                self.snapshot(pinned, 'after.json', baseline=self.attempt / 'before.json')
                self.phase('restart')
                if configuration(self.directory) != self.data['config']:
                    raise ServerError('Compose configuration changed during the upgrade. Preserve the backup and review before restarting.')
                save(override, {'x-contitext-upgrade': 1, 'services': {name: {'image': pinned} for name in self.data['config']['services'] if name != 'postgres'}})
                if self.data['fence']:
                    self.data['fence'].unlink()
                try:
                    compose(self.directory, 'up', '-d', '--no-build', '--wait', '--wait-timeout', '180', *self.data['writers'])
                    observed = container(self.directory, 'app')
                    if call(['docker', 'exec', observed['Id'], 'contitext', '--version']) != self.result['target_version']:
                        raise ServerError('Running Core version differs from target.')
                    call(['docker', 'exec', observed['Id'], 'contitext', '--json', 'doctor'])
                except Exception:
                    if self.data['fence'] and not self.data['fence'].exists():
                        private(self.data['fence'], 'Restart verification failed; inspect ' + str(self.attempt))
                    compose(self.directory, 'stop', *self.data['writers'])
                    raise
                self.result.update(ok=True, status='upgraded', next_steps=[
                    'Resume external supervisors and maintenance jobs after reviewing the receipt.',
                    'Keep the backup, previous images, configuration and separately saved erasure key.',
                    'Reload agent MCP connections; routes and pending writes retain their original targets.',
                    'For Core 0.12, maintenance scripts must request --json when parsing output. See ' + GUIDE])
                self.phase('completed')
                self.marker.unlink()
                return self.result
            except Exception as error:
                self.result.update(ok=False, status='failed', error=str(error) if isinstance(error, ServerError) else 'Unexpected failure; inspect the saved phase and recovery instructions.',
                                   recovery=str(self.recovery), next_steps=[
                    'Keep external writers and supervisors paused; inspect the receipt phase.',
                    'Read ' + str(self.recovery) + ' before restarting or retrying.',
                    'Do not remove in-progress.json or start an older image until recovery is verified.'])
                save(self.attempt / 'receipt.json', self.result)
                return self.result
            finally:
                cleanup_errors = []
                if self.container_created:
                    try:
                        call(['docker', 'rm', '-f', '-v', self.scratch])
                    except ServerError:
                        cleanup_errors.append('Temporary restore container: ' + self.scratch)
                if self.network_created:
                    try:
                        call(['docker', 'network', 'rm', self.scratch])
                    except ServerError:
                        cleanup_errors.append('Temporary restore network: ' + self.scratch)
                if cleanup_errors:
                    self.result['cleanup_errors'] = cleanup_errors
                    if self.result['status'] == 'upgraded':
                        self.result.update(ok=False, status='partial', error='Core upgraded, but private rehearsal resources need cleanup; do not roll back the database.')
                    save(self.attempt / 'receipt.json', self.result)
                PRIVATE_LOG.reset(log_token)


def arguments(commands):
    group = commands.add_parser('server', help='Preview or upgrade a local Docker Compose Core deployment.')
    actions = group.add_subparsers(dest='server_action', required=True)
    install = actions.add_parser('install', help='Create a private local Compose server; preview unless --apply is supplied.')
    install.add_argument('--directory', type=Path, required=True, help='New deployment directory.')
    install.add_argument('--project', required=True, help='Initial workspace/project reference; never a conversation default.')
    install.add_argument('--version', default='latest', dest='target', help='Published stable version; defaults to latest.')
    install.add_argument('--port', type=int, default=18791, help='Loopback REST port.')
    install.add_argument('--apply', action='store_true')
    install.add_argument('--dry-run', action='store_true')
    parser = actions.add_parser('upgrade', help='Verify a backup and rehearse migration before upgrading Core.')
    parser.add_argument('target', nargs='?', help='Stable VERSION or latest. Default: current series patch.')
    parser.add_argument('--directory', type=Path, default=Path.cwd(), help='Compose deployment directory; run on the server.')
    parser.add_argument('--apply', action='store_true', help='Execute the previewed upgrade.')
    parser.add_argument('--writers-stopped', action='store_true', help='Attest that external writers, watchdogs and maintenance schedules are paused.')
    parser.add_argument('--dry-run', action='store_true', help='Preview only (the default).')


def run(args):
    if args.apply and args.dry_run:
        raise ServerError('--apply and --dry-run cannot be combined.')
    if args.server_action == 'install':
        return install_server(args)
    if args.apply and not args.writers_stopped:
        raise ServerError('Pause external writers, watchdogs and maintenance jobs; then pass --apply --writers-stopped. Core and reader are stopped by this tool.')
    directory = args.directory.expanduser().absolute()
    data, result = plan(directory, args.target)
    if not args.apply or result['status'] == 'up_to_date':
        return result
    progress = None if getattr(args, 'json', False) else lambda message: print(message + '…', file=sys.stderr, flush=True)
    return Upgrade(directory, data, result, progress=progress).execute()


def install_server(args):
    from contitext.onboarding import initialize
    directory = args.directory.expanduser().absolute()
    if directory.exists() or directory.is_symlink():
        raise ServerError('Installation requires a new directory; existing data was preserved.')
    if os.environ.get('DATABASE_URL'):
        raise ServerError('Unset DATABASE_URL for the bundled local Compose installation.')
    parts = args.project.split('/')
    if len(parts) != 2 or any(not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]{0,127}', x) for x in parts):
        raise ServerError('--project must be an explicit workspace/project reference.')
    if not 1024 <= args.port <= 65535:
        raise ServerError('--port must be between 1024 and 65535.')
    selected = select_target(args.target, '0.12.0')
    if version(selected) < (0, 12, 0):
        raise ServerError('The new-server template requires Core 0.12.0 or later.')
    result = dict(ok=True, status='preview', target_version=selected, directory=str(directory),
        next_steps=['Run again with --apply to create PostgreSQL, private configuration and Core.',
                    'The REST listener is local only. See ' + GUIDE + ' for agent connections and remote hosting.'])
    if not args.apply:
        return result
    local_docker()
    directory.mkdir(mode=0o700, parents=False)
    receipt = directory / 'installation.json'
    result.update(status='installing', phase='configuration', receipt=str(receipt))
    save(receipt, result)
    log_token = PRIVATE_LOG.set(directory / 'installation.log')
    try:
        initialize(SimpleNamespace(workspace=parts[0], workspace_name=None, project=parts[1],
            name=None, principal_name='Local operator', output=directory / '.env'))
        key = directory / 'erasure.key'
        private(key, secrets.token_bytes(32))
        image = IMAGE + ':' + selected
        call(['docker', 'pull', image])
        detail = json.loads(call(['docker', 'image', 'inspect', image]))[0]
        image = next(x for x in detail['RepoDigests'] if x.startswith(IMAGE + '@sha256:'))
        if call(['docker', 'run', '--rm', '--network', 'none', '--entrypoint', 'contitext', image, '--version']) != selected:
            raise ServerError('Image version verification failed.')
        config = {'name': 'contitext-' + secrets.token_hex(6), 'services': {
            'postgres': {'image': 'postgres:16', 'environment': {
                'POSTGRES_USER': '${POSTGRES_USER}', 'POSTGRES_DB': '${POSTGRES_DB}',
                'POSTGRES_PASSWORD': '${POSTGRES_PASSWORD}'},
                'volumes': ['postgres-data:/var/lib/postgresql/data'],
                'healthcheck': {'test': ['CMD-SHELL', 'pg_isready -U "$${POSTGRES_USER}" -d "$${POSTGRES_DB}"'],
                    'interval': '2s', 'timeout': '5s', 'retries': 30}, 'restart': 'unless-stopped'},
            'app': {'image': image, 'env_file': ['.env'], 'user': f'{os.getuid()}:{os.getgid()}',
                'environment': {'CONTITEXT_UPDATE_CHECK': '0', 'CONTITEXT_ERASURE_KEY_FILE': '/run/contitext/erasure.key',
                                'CONTITEXT_TRASH_DAYS': '30', 'CONTITEXT_ACCOUNT_CANCELLATION_DAYS': '7'},
                'volumes': ['./erasure.key:/run/contitext/erasure.key:ro'],
                'ports': [f'127.0.0.1:{args.port}:8000'],
                'entrypoint': ['contitext'], 'command': ['serve', '--host', '0.0.0.0'],
                'depends_on': {'postgres': {'condition': 'service_healthy'}},
                'init': True, 'read_only': True, 'tmpfs': ['/tmp'], 'cap_drop': ['ALL'],
                'security_opt': ['no-new-privileges:true'], 'restart': 'unless-stopped',
                'healthcheck': {'test': ['CMD', 'python', '-c', "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health/ready', timeout=3)"],
                    'interval': '5s', 'timeout': '5s', 'retries': 30}}},
            'volumes': {'postgres-data': {}}}
        private(directory / 'compose.yaml', json.dumps(config, indent=2))
        result['phase'] = 'database'
        save(receipt, result)
        compose(directory, 'up', '-d', '--wait', 'postgres')
        for command in (['migrate'], ['admin', 'seed', '--if-empty']):
            compose(directory, 'run', '--rm', '--no-deps', '-T', 'app', *command)
        compose(directory, 'up', '-d', '--wait', '--wait-timeout', '180', 'app')
        app = container(directory, 'app')
        call(['docker', 'exec', app['Id'], 'contitext', '--json', 'doctor'])
        result.update(status='installed', phase='completed', next_steps=[
            'Keep .env and erasure.key private; back up the key separately from the database.',
            'Schedule maintenance and configure agent access: ' + GUIDE,
            'No conversation was bound. Select a project explicitly in each new conversation.'])
    except Exception as error:
        result.update(ok=False, status='failed', error=str(error) if isinstance(error, ServerError) else 'Installation failed; preserve the directory and inspect the receipt phase.',
            next_steps=['Preserve the installation directory, receipt and private log.',
                        'Inspect the failed phase before recovery; do not retry installation into this existing directory.'])
        if (directory / 'compose.yaml').exists():
            with contextlib.suppress(ServerError):
                compose(directory, 'stop', 'app')
    finally:
        PRIVATE_LOG.reset(log_token)
    save(receipt, result)
    return result
