"""Conservative, read-only local Core inventory for cross-series upgrades.

Configuration is data: never run a discovered launcher, source a dotenv file,
connect to a server, or include raw commands/environment values in diagnostics.
"""
from __future__ import annotations

import json
from collections.abc import Mapping
import os
from pathlib import Path
import plistlib
import shlex
import shutil
import stat
import subprocess
import sys
import tomllib

from contitext.runtime_paths import integration_python

CONFIGS = ('.codex/config.toml', '.claude.json', '.config/zed/settings.json',
    '.hermes/config.yaml', '.openclaw/openclaw.json', '.copilot/mcp-config.json',
    '.cursor/mcp.json', '.config/opencode/opencode.json', '.config/opencode/opencode.jsonc',
    '.gemini/settings.json')
CORE = {'mcp', 'mcp-http', 'serve'}
MAX_BYTES = 1048576
CUSTOM_LOCATIONS = ('CODEX_HOME', 'CLAUDE_CONFIG_DIR', 'XDG_CONFIG_HOME', 'HERMES_HOME',
                    'OPENCLAW_CONFIG_PATH', 'OPENCLAW_STATE_DIR', 'OPENCODE_CONFIG', 'OPENCODE_CONFIG_DIR')


def read(path):
    """Bounded regular local files only. Unsafe or unsupported inputs stay unknown."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid not in {0, os.getuid()} or info.st_mode & 0o022:
            raise ValueError('untrusted file')
        value = stream.read(MAX_BYTES + 1)
    if len(value) > MAX_BYTES:
        raise ValueError('oversized file')
    return value


def database(environment):
    return isinstance(environment, Mapping) and bool(environment.get('DATABASE_URL'))


def process_commands():
    result = subprocess.run(['/bin/ps', '-axo', 'command='], capture_output=True,
        text=True, timeout=3, check=False)
    if result.returncode or len(result.stdout) > MAX_BYTES:
        raise ValueError('process inventory unavailable')
    return result.stdout.splitlines()


def service_directories(home):
    if sys.platform == 'darwin':
        return [home / 'Library/LaunchAgents', Path('/Library/LaunchAgents'), Path('/Library/LaunchDaemons')]
    if sys.platform.startswith('linux'):
        return [home / '.config/systemd/user', Path('/etc/systemd/system'), Path('/usr/lib/systemd/system')]
    raise ValueError('service inventory unavailable')


class Inventory:
    def __init__(self, home):
        self.home = home
        self.prefixes = {Path(sys.prefix).absolute(), Path(sys.prefix).resolve(),
                         Path(integration_python()).parent.parent.absolute()}
        self.evidence = {'core': set(), 'connector': set(), 'unknown': set()}

    def note(self, state, source):
        if state in self.evidence:
            self.evidence[state].add(source)

    def owned(self, executable):
        path = Path(executable)
        if not path.is_absolute():
            found = shutil.which(executable)
            if not found:
                return False
            path = Path(found)
        # Never compare Python binary inodes: unrelated venvs share a base Python.
        parents = {path.parent.parent.absolute(), path.parent.parent.resolve()}
        if parents & self.prefixes:
            return True
        if path.name.startswith('contitext'):
            owner = path.resolve().parent.parent
            return owner in self.prefixes or owner / 'libexec' in self.prefixes
        return False

    def command(self, argv, *, relevant=False, environment=None, depth=0):
        if depth > 5 or not isinstance(argv, list) or not argv or any(not isinstance(x, str) for x in argv):
            return 'unknown'
        executable, args = argv[0], argv[1:]
        own = self.owned(executable)
        relevant = relevant or own or any('contitext' in x.lower() for x in argv)
        if not relevant:
            return 'unrelated'
        script_args = args[1:] if args[:1] == ['-I'] else args
        if Path(executable).name.startswith('python') and script_args and Path(script_args[0]).name in {'contitext', 'contitext-mcp', 'contitext-api'} and self.owned(script_args[0]):
            return self.command(script_args, relevant=True, environment=environment, depth=depth + 1)
        path = Path(executable)
        if not own and path.is_absolute() and (path.name.startswith('python') or path.name in {'contitext', 'contitext-mcp', 'contitext-api'}):
            # A positively identified different venv does not share our package.
            # Do not use samefile() on Python: both venvs can share one binary.
            if (path.parent.parent / 'pyvenv.cfg').is_file():
                return 'unrelated'
        if database(environment):
            return 'core'  # Never echo the database value.
        name = Path(executable).name
        if name in {'sh', 'bash', 'zsh'} and len(args) == 2 and args[0] == '-c' and not any(c in args[1] for c in '$`;|&\n'):
            nested = shlex.split(args[1])
            return self.command(nested[1:] if nested[:1] == ['exec'] else nested,
                relevant=True, environment=environment, depth=depth + 1)
        if name == 'env' and any(self.owned(arg) for arg in args if arg.startswith('/')) and any(arg in CORE for arg in args):
            return 'core'
        if own:
            if name == 'contitext-mcp':
                return 'core'
            if name == 'contitext-api':
                return 'core'
            if name.startswith('python'):
                if args[:2] == ['-I', '-m']:
                    args = args[1:]
                if args[:2] == ['-m', 'contitext.mcp_server']:
                    return 'core'
                if args[:2] != ['-m', 'contitext.cli']:
                    return 'unknown'
                args = args[2:]
            elif name != 'contitext':
                return 'unknown'
            # Parse only the CLI's known global options; never open a dotenv.
            # Both --env-file PATH and --env-file=PATH are common service forms.
            dotenv = False
            while args and args[0].startswith('--'):
                option = args[0]
                if option in {'--env-file', '--connections-file'}:
                    if len(args) < 2:
                        return 'unknown'
                    dotenv = dotenv or option == '--env-file'
                    args = args[2:]
                elif option.startswith(('--env-file=', '--connections-file=')):
                    dotenv = dotenv or option.startswith('--env-file=')
                    args = args[1:]
                elif option in {'--local-operator', '--json'}:
                    args = args[1:]
                else:
                    break
            if args and args[0] in CORE:
                return 'core'
            if dotenv:
                return 'unknown'
            if args and args[0] == 'connect':
                if len(args) != 3 or args[1] != '--connection' or not Path(args[2]).is_absolute():
                    return 'unknown'
                try:
                    profile = json.loads(read(Path(args[2])))
                    if profile.get('version') == 2:
                        profile = profile['transport']
                    if set(profile) == {'mcpServers'}:
                        profile = profile['mcpServers']['contitext']
                    if database(profile.get('env')):
                        return 'core'
                    if isinstance(profile.get('url'), str) and profile['url'].startswith(('https://', 'http://')) and 'command' not in profile:
                        return 'connector'
                    upstream = profile.get('command')
                    upstream_args = profile.get('args', [])
                    if upstream == '/usr/bin/ssh' and isinstance(upstream_args, list):
                        return 'connector'  # Remote Core is not this installation.
                    return self.command([upstream, *upstream_args], relevant=True,
                                        environment=profile.get('env'), depth=depth + 1)
                except (OSError, ValueError, TypeError, KeyError, AttributeError):
                    return 'unknown'
            if args and args[0] in {'upgrade', 'version', 'update-check', '--version', '--help'}:
                return 'unrelated'
            return 'unknown'
        # Recognize only the literal exec wrappers emitted by our installer.
        # Complex/custom shell code is never evaluated and cannot prove safety.
        try:
            path = Path(executable)
            if not path.is_absolute():
                return 'unknown'
            raw = read(path).decode()
            lines = [line.strip() for line in raw.splitlines() if line.strip() and not line.startswith('#')]
            if lines[:1] == ['set -eu']:
                lines = lines[1:]
            if len(lines) != 1 or not lines[0].startswith('exec ') or '$' in raw or '`' in raw:
                return 'unknown'
            return self.command(shlex.split(lines[0][5:]) + args, relevant=True,
                                environment=environment, depth=depth + 1)
        except (OSError, ValueError, UnicodeError):
            return 'unknown'

    def entry(self, name, value, source):
        if not isinstance(value, dict):
            self.note('unknown', source)
            return
        command = value.get('command')
        if command is None and isinstance(value.get('url'), str):
            return  # Direct remote hosts do not identify a local Python installation.
        argv = command if isinstance(command, list) else [command, *value.get('args', [])]
        env = value.get('env', value.get('environment', value.get('env_vars')))
        self.note(self.command(argv, relevant='contitext' in name.lower(), environment=env), source)

    def config(self, value, source, depth=0):
        if depth > 20:
            raise ValueError('configuration nesting limit')
        if not isinstance(value, dict):
            return
        for key, child in value.items():
            if key in {'mcpServers', 'mcp_servers', 'context_servers', 'mcp'}:
                if not isinstance(child, dict):
                    raise ValueError('invalid MCP configuration')
                entries = child.get('servers', child)
                if not isinstance(entries, dict):
                    raise ValueError('invalid MCP entries')
                for name, entry in entries.items():
                    self.entry(name, entry, source)
            elif isinstance(child, dict):
                self.config(child, source, depth + 1)

    def scan_configs(self):
        for relative in CONFIGS:
            path = self.home / relative
            try:
                raw = read(path)
                if path.suffix == '.toml':
                    value = tomllib.loads(raw.decode())
                elif path.suffix == '.yaml':
                    import yaml
                    value = yaml.safe_load(raw)
                else:
                    from contitext.agent_jsonc import parse_jsonc, document_value
                    value = document_value(parse_jsonc(raw.decode())[0])
                if not isinstance(value, dict):
                    raise ValueError('invalid configuration')
                self.config(value, relative)
            except FileNotFoundError:
                if path.is_symlink():
                    self.note('unknown', relative)
            except Exception:
                self.note('unknown', relative)

    def scan_services(self):
        for directory in service_directories(self.home):
            try:
                files = list(directory.iterdir())
            except FileNotFoundError:
                continue
            except OSError:
                self.note('unknown', 'service inventory')
                continue
            if len(files) > 512:
                self.note('unknown', 'service inventory')
                continue
            for path in files:
                if path.suffix not in {'.plist', '.service'}:
                    continue
                try:
                    raw = read(path)
                    if path.suffix == '.plist':
                        config = plistlib.loads(raw)
                        args = config.get('ProgramArguments', [config.get('Program', '')])
                        self.note(self.command(args, relevant='contitext' in path.name,
                            environment=config.get('EnvironmentVariables')), 'launchd service: ' + path.name)
                        if 'Program' in config:
                            self.note(self.command([config['Program'], *args[1:]], relevant='contitext' in path.name), 'launchd service: ' + path.name)
                    else:
                        text = raw.decode()
                        for line in text.splitlines():
                            if line.startswith('ExecStart='):
                                self.note(self.command(shlex.split(line.partition('=')[2]),
                                    relevant='contitext' in path.name), 'systemd service: ' + path.name)
                except Exception:
                    self.note('unknown', 'service inventory: ' + path.name)

    def result(self):
        if database(os.environ):
            self.note('core', 'current DATABASE_URL environment')
        if any(os.environ.get(key) for key in CUSTOM_LOCATIONS):
            self.note('unknown', 'custom client configuration location')
        self.scan_configs()
        try:
            self.scan_services()
            for command in process_commands():
                try:
                    self.note(self.command(shlex.split(command)), 'running process')
                except ValueError:
                    self.note('unknown', 'process inventory')
        except Exception:
            self.note('unknown', 'service/process inventory')
        status = 'core' if self.evidence['core'] else 'unknown' if self.evidence['unknown'] or not self.evidence['connector'] else 'connector_only'
        return {'status': status, 'evidence': {key: sorted(value) for key, value in self.evidence.items()}}


def inspect_usage(home):
    return Inventory(home).result()
