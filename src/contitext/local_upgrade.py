"""User-requested local upgrades. No remote credentials, Core calls or migrations."""
from __future__ import annotations

from contextlib import contextmanager
from importlib.metadata import distributions
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import tempfile

from packaging.specifiers import SpecifierSet

from contitext import __version__
from contitext.runtime_paths import integration_python
from contitext.upgrade_instructions import refresh
from contitext.upgrade_usage import inspect_usage
from contitext.versioning import install_method, upgrade_guidance, version_key, RELEASES

STABLE = re.compile(r'(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)')
SUPPORTED = {'homebrew', 'pip', 'uv-pip', 'pipx', 'uv-tool', 'managed-venv'}
HOMEBREW_INSTALL_TIMEOUT = 7200


class UpgradeError(ValueError):
    pass


def stable(value):
    if not isinstance(value, str) or len(value) > 128 or not STABLE.fullmatch(value):
        raise UpgradeError('Expected a stable version MAJOR.MINOR.PATCH, without prefixes or suffixes.')
    return value


def selector(value):
    return value if value == 'latest' else stable(value)


def cli_selector(value):
    try:
        return selector(value)
    except UpgradeError as error:
        import argparse
        raise argparse.ArgumentTypeError('Use "latest" or a version such as "0.12.0", without "contitext@".') from error


def series(version):
    return version_key(version)[:2]


def upgrade_guide(target):
    return 'https://github.com/contitext/contitext/blob/v' + target + '/docs/upgrading.md'


def arguments(commands):
    parser = commands.add_parser('upgrade', help='Upgrade this local CLI/connector; never a remote service or database.')
    parser.add_argument('target', nargs='?', type=cli_selector, metavar='latest|VERSION', help='Default: newest patch in the current major.minor series. Use latest or an exact stable version to opt into crossing series.')
    parser.add_argument('--connector-only', action='store_true', help='With an explicit target, attest this installation is only a connector when detection is unknown. Cannot override detected Core use.')
    parser.add_argument('--json', action='store_true', help='Print only JSON on stdout.')
    parser.add_argument('--dry-run', action='store_true', help='Resolve the version and show the plan without installing or refreshing instructions.')


def resolve(target):
    import httpx
    from contitext.updates import fetch_metadata
    try:
        releases = fetch_metadata()
    except (httpx.HTTPError, OSError, ValueError):
        raise UpgradeError('Public release metadata is unavailable; nothing was installed. Retry when connectivity returns.') from None
    eligible = {}
    for version, files in releases.items():
        try:
            stable(version)
        except UpgradeError:
            continue
        if isinstance(files, list):
            live = [file for file in files if isinstance(file, dict) and file.get('yanked') is False
                    and file.get('packagetype') in {'sdist', 'bdist_wheel'}]
            if live:
                eligible[version] = live
    if not eligible:
        raise UpgradeError('No published stable release is available.')
    latest = max(eligible, key=version_key)
    if target is None:
        patches = [v for v in eligible if series(v) == series(__version__)]
        if not patches:
            raise UpgradeError('No published stable release is available in the current series; choose latest explicitly to cross series.')
        target = max(patches, key=version_key)
    elif target == 'latest':
        target = latest
    if target not in eligible:
        raise UpgradeError('The requested version is not a published, non-yanked stable release.')
    python_version = '.'.join(map(str, sys.version_info[:3]))
    try:
        compatible = any(python_version in SpecifierSet(file.get('requires_python') or '')
                         for file in eligible[target])
    except (ValueError, TypeError):
        raise UpgradeError('Invalid Python compatibility information in release metadata.') from None
    if not compatible:
        raise UpgradeError('The requested release does not support this Python version; upgrade Python first.')
    return {'target': target, 'latest': latest}


def protected(path, home, *, directory=True):
    """Check each existing path component below home, without following links."""
    try:
        relative = path.relative_to(home)
    except ValueError:
        raise UpgradeError('The managed upgrade path must be inside the current home directory.') from None
    current = home
    for part in relative.parts:
        current /= part
        info = current.lstat()
        expected = stat.S_ISDIR if current != path or directory else stat.S_ISREG
        if not expected(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o022:
            raise UpgradeError('An upgrade path is not owned and protected: ' + str(current))


@contextmanager
def operation(home):
    try:
        import fcntl
    except ImportError:
        raise UpgradeError('Local upgrade locking is unavailable on this platform; use the manual installation path.') from None
    directory = home / '.local/state/contitext/upgrade'
    # Create one component at a time; never mkdir through a pre-existing link.
    current = home
    for part in directory.relative_to(home).parts:
        current /= part
        current.mkdir(mode=0o700, exist_ok=True)
        protected(current, home)
    os.chmod(directory, 0o700)
    fd = os.open(directory / 'lock', os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
            raise UpgradeError('Upgrade lock is not owned by the current user.')
        os.fchmod(fd, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise UpgradeError('Another local upgrade is running; retry when it finishes.') from None
        yield Path(tempfile.mkdtemp(prefix='attempt-', dir=directory))
    finally:
        os.close(fd)


def execute(argv, log, *, data=None, capture=False, timeout=600):
    # No shell, stdin prompt, project data or process-output leakage into JSON.
    env = {**os.environ, 'CONTITEXT_UPDATE_CHECK': '0', 'PIP_NO_INPUT': '1',
           'PIP_DISABLE_PIP_VERSION_CHECK': '1', 'HOMEBREW_NO_AUTO_UPDATE': '1',
           'HOMEBREW_NO_INSTALL_CLEANUP': '1', 'UV_NO_PROGRESS': '1'}
    with log.open('ab') as output:
        os.chmod(log, 0o600)
        process = None
        try:
            process = subprocess.Popen(argv, stdin=subprocess.DEVNULL if data is None else subprocess.PIPE,
                stdout=subprocess.PIPE if capture else output, stderr=output,
                env=env, text=True, start_new_session=True)
            stdout, _ = process.communicate(data, timeout=timeout)
        except (OSError, subprocess.TimeoutExpired, KeyboardInterrupt):
            if process is not None:
                # Also stop build/download children before discarding a failed
                # managed stage or releasing the upgrade lock.
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                process.wait()
            raise UpgradeError('Local command could not finish; inspect the private upgrade log and retry.') from None
    if process.returncode:
        raise UpgradeError('Local command failed; inspect the private upgrade log and retry.')
    return stdout if capture else None


def tool(name):
    executable = shutil.which(name)
    if executable is None:
        raise UpgradeError(f'{name} is unavailable on PATH; use the installation owner to restore it.')
    return executable


def verified(python, target, log):
    raw = execute([python, '-I', '-m', 'contitext.cli', 'version', '--json'], log, capture=True)
    try:
        report = json.loads(raw)
        if report['local']['version'] != target:
            raise ValueError('wrong version')
        bounds = report['local']['protocols']['connection']
        if not (type(bounds['minimum']) is int and type(bounds['maximum']) is int
                and bounds['minimum'] <= 1 <= bounds['maximum']):
            raise ValueError('incompatible protocol')
    except (ValueError, KeyError, TypeError):
        raise UpgradeError('Installed version/protocol verification failed; existing sessions were not reloaded.') from None
    return report['local']


def managed_layout(home):
    prefix = Path(sys.prefix).resolve()
    protected(prefix, home)
    link = prefix.parent / 'client-current'
    if prefix.parent.name != 'contitext' or prefix.name != 'client-' + __version__:
        raise UpgradeError('Unrecognized managed environment; ask its installation owner to upgrade it.')
    if not link.is_symlink() or link.lstat().st_uid != os.getuid() or link.resolve() != prefix:
        raise UpgradeError('This is not the active client-current environment; rerun using client-current.')
    return prefix, link


def manager_plan(method, target, home, log, *, refresh_metadata):
    """Select only the current installation. Never silently switch package managers."""
    package = 'contitext==' + target
    python = integration_python()
    if method == 'managed-venv':
        prefix, link = managed_layout(home)
        destination = prefix.parent / ('client-' + target)
        if destination.exists() or destination.is_symlink():
            raise UpgradeError('The destination environment already exists; inspect it before retrying: ' + str(destination))
        # venv's base interpreter is outside the environment we retain for active hosts.
        base = sys._base_executable
        # Retain extra packages (for example PyYAML used by installed adapters).
        # Pins preserve the old environment's dependency set. If the new release
        # needs incompatible dependencies, resolution fails before activation.
        retained = []
        for dist in distributions():
            name, version = dist.metadata['Name'], dist.version
            if not isinstance(name, str) or not isinstance(version, str):
                raise UpgradeError('Invalid installed dependency metadata; inspect the managed environment.')
            if name.lower() in {'contitext', 'pip', 'setuptools', 'wheel'}:
                continue
            if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]*', name) or not re.fullmatch(r'[A-Za-z0-9_.+!-]+', version):
                raise UpgradeError('Invalid installed dependency metadata; inspect the managed environment.')
            retained.append(name + '==' + version)
        return {'commands': [[base, '-I', '-m', 'venv', str(destination)],
                [str(destination / 'bin/python'), '-I', '-m', 'pip', 'install', '--upgrade', package, *sorted(retained)]],
                'python': str(link / 'bin/python'), 'stage': str(destination), 'old': str(prefix)}
    if method in {'pip', 'uv-pip'}:
        if sys.prefix == sys.base_prefix:
            raise UpgradeError('Automatic upgrades require an isolated environment; use the manual installation instructions for system/user-site Python.')
        if method == 'pip':
            command = [sys.executable, '-I', '-m', 'pip', 'install', '--upgrade', package]
        else:
            command = [tool('uv'), 'pip', 'install', '--python', sys.executable, '--upgrade', package]
        return {'commands': [command], 'python': python}
    if method == 'pipx':
        # pipx --force modifies the existing environment; injected packages remain.
        metadata = json.loads((Path(sys.prefix) / 'pipx_metadata.json').read_text())
        main = metadata['main_package']
        spec = main.get('package_or_url', 'contitext')
        if main.get('package') != 'contitext' or main.get('suffix') or main.get('pinned') or main.get('pip_args') or not re.fullmatch(r'contitext(?:==[0-9]+\.[0-9]+\.[0-9]+)?', spec):
            raise UpgradeError('Customized or pinned pipx installation; upgrade it with its recorded pipx options.')
        root = execute([tool('pipx'), 'environment', '--value', 'PIPX_LOCAL_VENVS'], log, capture=True).strip()
        if (Path(root) / 'contitext').resolve() != Path(sys.prefix).resolve():
            raise UpgradeError('pipx on PATH manages a different installation.')
        return {'commands': [[tool('pipx'), 'install', '--force', package]], 'python': python}
    if method == 'uv-tool':
        import tomllib
        receipt = tomllib.loads((Path(sys.prefix) / 'uv-receipt.toml').read_text())['tool']
        requirements = receipt['requirements']
        if len(requirements) != 1 or requirements[0].get('name') != 'contitext' or set(requirements[0]) - {'name', 'specifier'} or receipt.get('options'):
            raise UpgradeError('Customized uv tool installation; reinstall with its recorded uv options.')
        root = execute([tool('uv'), 'tool', 'dir'], log, capture=True).strip()
        if (Path(root) / 'contitext').resolve() != Path(sys.prefix).resolve():
            raise UpgradeError('uv on PATH manages a different installation.')
        return {'commands': [[tool('uv'), 'tool', 'install', '--force', '--upgrade', '--python', sys._base_executable, package]], 'python': python}
    if method == 'homebrew':
        brew = tool('brew')
        root = execute([brew, '--prefix', 'contitext'], log, capture=True).strip()
        if (Path(root) / 'libexec').resolve() != Path(sys.prefix).resolve():
            raise UpgradeError('Homebrew on PATH manages a different installation.')
        if refresh_metadata:
            execute([brew, 'update'], log)
        info = json.loads(execute([brew, 'info', '--json=v2', 'contitext'], log, capture=True))
        offered = info['formulae'][0]['versions']['stable']
        if offered != target:
            raise UpgradeError('Homebrew currently offers ' + str(offered) + ', not ' + target + '; wait for the formula or choose its published version.')
        return {'commands': [[brew, 'upgrade', 'contitext']], 'python': str(Path(root) / 'libexec/bin/python'),
                'timeout': HOMEBREW_INSTALL_TIMEOUT}
    raise UpgradeError('This installation requires the manual upgrade path.')


def install(plan, target, log):
    stage = Path(plan['stage']) if 'stage' in plan else None
    if stage:
        # Reserve the final versioned location exclusively. Never move a venv: its
        # scripts contain absolute paths. Failure logs remain for inspection.
        stage.mkdir(mode=0o700)
    activated = False
    try:
        for argv in plan['commands']:
            execute(argv, log, timeout=plan.get('timeout', 600))
        if stage:
            python = str(stage / 'bin/python')
            execute([python, '-I', '-m', 'pip', 'check'], log)
            installed = verified(python, target, log)
            link = Path(plan['python']).parent.parent
            if not link.is_symlink() or link.resolve() != Path(plan['old']):
                raise UpgradeError('client-current changed during upgrade; the staged environment was not activated.')
            temporary = stage.parent / ('.client-current-' + stage.name)
            try:
                temporary.symlink_to(stage.name, target_is_directory=True)
                os.replace(temporary, link)
                activated = True
            finally:
                if temporary.is_symlink():
                    temporary.unlink()
            return installed
        return verified(plan['python'], target, log)
    finally:
        if stage and not activated:
            # Only the exclusively reserved stage is removed. The old environment
            # and private log remain; a subsequent invocation can retry normally.
            shutil.rmtree(stage)


def upgrade(target=None, *, dry_run=False, connector_only=False):
    method = install_method()
    result = {'status': 'failed', 'phase': 'validate', 'previous_version': __version__,
        'target_version': target, 'installed_version': None, 'install_method': method,
        'scope': 'local_cli_and_connector', 'activation': {'status': 'not_verified',
            'instructions': 'Reload the host MCP connection and managed instructions, then verify connector metadata in that same host. Keep the conversation if the host supports reload.'},
        'manual': upgrade_guidance(method), 'instructions': None}
    try:
        if connector_only and target is None:
            raise UpgradeError('--connector-only requires latest or an explicit version.')
        if target is not None:
            selector(target)
            if target != 'latest' and version_key(target) < version_key(__version__):
                raise UpgradeError('Downgrades are refused; the requested version is older than this installation.')
        if method not in SUPPORTED:
            raise UpgradeError('Automatic local upgrade is unavailable for this installation; follow the manual guidance.')
        home = Path.home().resolve()
        with operation(home) as attempt:
            result['log'] = str(attempt / 'upgrade.log')
            result['receipt'] = str(attempt / 'result.json')
            log = attempt / 'upgrade.log'
            installing = False
            try:
                # An already-running old upgrader must not downgrade a replacement
                # installed by another invocation before this lock was acquired.
                verified(integration_python(), __version__, log)
                result['phase'] = 'resolve'
                selection = {'target': target, 'latest': None} if target == __version__ else resolve(target)
                target = selection['target']
                result['target_version'] = target
                result['release_notes'] = RELEASES + target
                result['upgrade_guide'] = upgrade_guide(target)
                latest = selection['latest']
                if latest and series(latest) > series(__version__):
                    result['new_series_available'] = {'version': latest, 'command': 'contitext upgrade latest',
                        'upgrade_guide': upgrade_guide(latest), 'release_notes': RELEASES + latest}
                if version_key(target) < version_key(__version__):
                    raise UpgradeError('The latest published release is older than this installation; no downgrade was performed.')
                if series(target) != series(__version__):
                    result['phase'] = 'core_usage'
                    usage = inspect_usage(home)
                    result['cross_series'] = {'from': '.'.join(map(str, series(__version__))),
                        'to': '.'.join(map(str, series(target))), 'usage': usage,
                        'connector_only_attested': connector_only, 'remote_compatibility': 'not_checked'}
                    if usage['status'] == 'core' or (usage['status'] != 'connector_only' and not connector_only):
                        result['manual'] = {'install_method': method, 'command': None,
                            'local_upgrade_command': None, 'documentation': upgrade_guide(target),
                            'instructions': 'Follow the operator backup, install, migration and restart procedure.'}
                        result['operator_steps'] = [
                            'Back up and verify the database; stop writers and all Core/MCP processes.',
                            'Install the selected version using its version-specific upgrade guide.',
                            'Run contitext migrate with the operator configuration, then contitext doctor.',
                            'Verify integrity before restarting services and reloading MCP connections.']
                        raise UpgradeError('Cross-series automatic upgrade refused: ' +
                            ('this installation is configured for Core.' if usage['status'] == 'core' else
                             'connector-only use could not be established. Use --connector-only only if you have verified this installation never runs Core.') +
                            ' Back up before installing the new Core, then run contitext migrate and restart. See ' + upgrade_guide(target))
                result['phase'] = 'plan'
                old_python = integration_python()
                accepted = list(dict.fromkeys([sys.executable, str(Path(sys.prefix) / 'bin/python'), old_python]))
                plan = {'commands': [], 'python': old_python} if target == __version__ else manager_plan(
                    method, target, home, log, refresh_metadata=not dry_run)
                result['plan'] = plan['commands']
                # Inspect before installation. The freshly installed interpreter
                # repeats checks and uses its own protocol when writing.
                preview = refresh(home=home, accepted=accepted, python=plan['python'], backup=attempt, dry_run=True)
                if preview['errors']:
                    result['instructions'] = preview
                    raise UpgradeError('Managed instructions need repair before upgrading; reinstall adapters for the listed clients.')
                if dry_run:
                    result.update(status='planned', phase='complete', instructions=preview)
                else:
                    result['phase'] = 'install' if plan['commands'] else 'verify'
                    installing = bool(plan['commands'])
                    installed = install(plan, target, log) if plan['commands'] else verified(plan['python'], target, log)
                    result.update(installed_version=installed['version'], build=installed, phase='instructions')
                    request = json.dumps({'accepted': accepted, 'python': plan['python'], 'backup': str(attempt)})
                    instructions = json.loads(execute([plan['python'], '-I', '-m', 'contitext.upgrade_instructions'],
                        log, data=request, capture=True))
                    result['instructions'] = instructions
                    if instructions['errors']:
                        raise UpgradeError('Package installed, but some managed instructions could not be refreshed; retry the same version after repairing the listed clients.')
                    result.update(status='up_to_date' if target == __version__ else 'upgraded', phase='complete')
                    result['activation']['status'] = 'reload_required'
            except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
                result['status'] = 'partial' if result['installed_version'] or installing else 'failed'
                if installing and not result['installed_version']:
                    result['installation_state'] = 'unverified; inspect the installation before retrying'
                result['error'] = str(error) if isinstance(error, UpgradeError) else 'Upgrade unavailable; inspect the private log and installation state.'
            finally:
                fd = os.open(attempt / 'result.json', os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                with os.fdopen(fd, 'w') as stream:
                    json.dump(result, stream, indent=2)
                    stream.write('\n')
    except (OSError, ValueError) as error:
        result['status'] = 'partial' if result['installed_version'] else 'failed'
        result['error'] = str(error) if isinstance(error, UpgradeError) else 'Local upgrade state is unavailable; check ownership and permissions.'
    return result


def run(args):
    result = upgrade(args.target, dry_run=args.dry_run, connector_only=args.connector_only)
    if args.json:
        print(json.dumps(result, indent=2))
    else:
        from contextlib import redirect_stdout
        with redirect_stdout(sys.stdout if result["status"] in {"planned", "upgraded", "up_to_date"} else sys.stderr):
            render_upgrade(result)
    return 0 if result["status"] in {"planned", "upgraded", "up_to_date"} else 1


def render_upgrade(result):
    if result['status'] == 'planned':
        if result['target_version'] == result['previous_version']:
            print('Already at ' + result['target_version'] + '; only managed instructions would be refreshed.')
        else:
            print('Planned local upgrade: ' + str(result['target_version']) + '. No package or instructions changed.')
        print('Installation method: ' + result['install_method'])
        for command in result['plan']:
            print('  ' + shlex.join(command))
    elif result['status'] in {'upgraded', 'up_to_date'}:
        print('Contitext ' + result['installed_version'] + ' is installed locally.')
        clients = result['instructions']['updated']
        print('Managed instructions refreshed: ' + (', '.join(clients) if clients else 'no changes needed') + '.')
        print(result['activation']['instructions'])
    else:
        print(result['error'])
        if result['instructions'] and result['instructions'].get('errors'):
            print('Instruction files needing repair: ' + ', '.join(result['instructions']['errors']) + '.')
        if result['installed_version']:
            print('Installed locally: ' + result['installed_version'] + '; follow-up is still required.')
        if result.get('log'):
            print('Private log: ' + result['log'])
        print('Manual guidance: ' + (result['manual']['command'] or result['manual']['documentation']))
        print(result['manual'].get('instructions', ''))
        evidence = result.get('cross_series', {}).get('usage', {}).get('evidence', {})
        for category, label in (('core', 'Detected Core use'), ('unknown', 'Could not classify')):
            if evidence.get(category):
                print(label + ': ' + ', '.join(evidence[category]))
        for step in result.get('operator_steps', []):
            print(step)
    if cross := result.get('cross_series'):
        verb = 'Crossed' if result['status'] == 'upgraded' else 'Requested crossing'
        print(verb + ' from ' + cross['from'] + ' to ' + cross['to'] + '. Release notes: ' + result['release_notes'])
    if result['status'] in {'planned', 'upgraded', 'up_to_date'} and 'cross_series' not in result and (newer := result.get('new_series_available')):
        print(newer['version'] + ' is available: run contitext upgrade latest (see upgrade guide: ' + newer['upgrade_guide'] + ').')
