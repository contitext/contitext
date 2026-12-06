"""Public build identity, compatibility and manual upgrade guidance; no network I/O."""
from __future__ import annotations

from dataclasses import dataclass
from contextvars import ContextVar
from importlib.metadata import distribution, PackageNotFoundError
import json
import os
from pathlib import Path
import re
import shlex
import sys

from contitext import __version__

RELEASES = 'https://github.com/contitext/contitext/releases/tag/v'
UPGRADING = 'https://github.com/contitext/contitext/blob/main/docs/upgrading.md'
RUNTIME_KEY = 'io.contitext/runtime'
CONNECTOR_KEY = 'io.contitext/connector'
HTTP_CLIENT = ContextVar('contitext_http_client', default=None)
SEMVER = re.compile(r'(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)(?:-([0-9A-Za-z.-]+))?(?:\+([0-9A-Za-z.-]+))?')


def version_key(value):
    """SemVer ordering (including prereleases); build metadata does not order versions."""
    if not isinstance(value, str) or len(value) > 128 or not (match := SEMVER.fullmatch(value)):
        raise ValueError('expected a semantic version')
    pre = match[4]
    identifiers = []
    if pre is not None:
        for part in pre.split('.'):
            if not part or (part.isdigit() and len(part) > 1 and part.startswith('0')):
                raise ValueError('invalid prerelease identifier')
            identifiers.append((0, int(part)) if part.isdigit() else (1, part))
    if match[5] is not None and any(not part for part in match[5].split('.')):
        raise ValueError('invalid build identifier')
    return tuple(int(match[n]) for n in (1, 2, 3)) + (pre is None, tuple(identifiers))


def _build():
    fallback = {'version': __version__, 'commit': None, 'built_at': None, 'dirty': None}
    try:
        data = json.loads(Path(__file__).with_name('_build_info.json').read_text())
        if data['version'] != __version__ or set(data) != set(fallback):
            return fallback
        if data['commit'] is not None and not re.fullmatch(r'[0-9a-f]{40}', data['commit']):
            return fallback
        if data['dirty'] is not None and type(data['dirty']) is not bool:
            return fallback
        from datetime import datetime
        if datetime.fromisoformat(data['built_at'].replace('Z', '+00:00')).tzinfo is None:
            return fallback
        return data
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return fallback


# Snapshot at import: changing an installed symlink does not change a running process's identity.
BUILD = _build()


def install_method():
    prefix = Path(sys.prefix).resolve()
    parts = prefix.parts
    if 'Cellar' in parts and 'contitext' in parts and prefix.name == 'libexec':
        return 'homebrew'
    if os.environ.get('CONTITEXT_INSTALL_METHOD') == 'oci' or Path('/.dockerenv').exists():
        return 'oci'
    if 'pipx' in parts and 'venvs' in parts:
        return 'pipx'
    if 'uv' in parts and 'tools' in parts:
        return 'uv-tool'
    if 'uv' in parts and any(part.startswith('archive-') for part in parts):
        return 'uvx'
    if prefix.parent.name == 'contitext' and prefix.name.startswith('client-'):
        return 'managed-venv'
    try:
        dist = distribution('contitext')
        direct = json.loads(dist.read_text('direct_url.json') or '{}')
        if direct.get('dir_info', {}).get('editable'):
            return 'source'
        installer = (dist.read_text('INSTALLER') or '').strip()
        if installer in {'pip', 'uv'}:
            return 'uv-pip' if installer == 'uv' else 'pip'
    except (PackageNotFoundError, ValueError, OSError):
        pass
    return 'unknown'


def upgrade_guidance(method=None, *, target=None):
    method = method or install_method()
    if target is not None:
        version_key(target)
    package = 'contitext' + ('==' + target if target else '')
    commands = {
        'homebrew': 'brew upgrade contitext',
        'pipx': 'pipx upgrade contitext',
        'uv-tool': 'uv tool upgrade contitext',
        'uvx': 'uvx --refresh --from ' + shlex.quote(package) + ' contitext --version',
        'pip': shlex.join([sys.executable, '-m', 'pip', 'install', '--upgrade', package]),
        'uv-pip': shlex.join(['uv', 'pip', 'install', '--python', sys.executable, '--upgrade', package]),
        'oci': None,
    }
    note = 'Reload the host MCP connection after upgrading; resume the same conversation.'
    if method == 'oci':
        note = ('This command is running inside Core, not a local client. On the Docker server, use '
                'contitext server upgrade --help. Do not replace a Core image before verifying a backup and migration.')
    if method in {'source', 'unknown'}:
        note = 'Use the installation owner or source checkout to upgrade; do not replace an active environment in place. ' + note
    return {'install_method': method, 'command': commands.get(method),
        'local_upgrade_command': ('contitext upgrade' + (' ' + target if target else ''))
            if method in {'homebrew', 'pipx', 'uv-tool', 'pip', 'uv-pip', 'managed-venv'} else None, 'instructions': note, 'documentation': UPGRADING}


@dataclass(frozen=True)
class Compatibility:
    minimum_client: str = '0.9.0'
    recommended_client: str = __version__
    deprecated_below: str | None = None
    deprecation_announced_in: str | None = None
    removal_release: str | None = None

    def client(self, version):
        actual = version_key(version)
        if actual < version_key(self.minimum_client):
            return 'unsupported'
        if self.deprecated_below is not None and actual < version_key(self.deprecated_below):
            if self.removal_release is None or self.deprecation_announced_in is None:
                raise ValueError('deprecation requires announcement and removal releases')
            announced, removal = version_key(self.deprecation_announced_in), version_key(self.removal_release)
            if removal[:2] <= (announced[0], announced[1] + 1):
                raise ValueError('support removal must leave at least one complete minor release of warning')
            return 'deprecated'
        return 'update_available' if actual < version_key(self.recommended_client) else 'supported'


POLICY = Compatibility()


def public_version():
    from mcp.shared.version import SUPPORTED_PROTOCOL_VERSIONS
    return {**BUILD, 'protocols': {
        'mcp': list(SUPPORTED_PROTOCOL_VERSIONS), 'connection': {'minimum': 1, 'maximum': 1},
        'management': {'minimum': 1, 'maximum': 1},
        'project_package': {'minimum': 1, 'maximum': 1},
        'project_import': {'minimum': 1, 'maximum': 1, 'preview': True}},
        'compatibility': {'minimum_client_version': POLICY.minimum_client,
            'recommended_client_version': POLICY.recommended_client,
            'deprecated_below': POLICY.deprecated_below,
            'deprecation_announced_in': POLICY.deprecation_announced_in, 'removal_release': POLICY.removal_release},
        'release_notes': RELEASES + __version__, 'upgrade_documentation': UPGRADING}


def compatibility_document():
    """Anonymous HTTP discovery contains only the compatibility contract."""
    version = public_version()
    return {key: version[key] for key in ('version', 'protocols', 'compatibility')}


def version_document():
    """Detailed identity for local processes and authenticated MCP connections."""
    from contitext.updates import cached
    update = cached()
    # Remote authenticated metadata still excludes local paths and configuration.
    return {**public_version(), 'update': {key: update[key] for key in
        ('enabled', 'status', 'latest_version', 'checked_at', 'check_error', 'release_notes')}}


def check_client(info, *, policy=None):
    """Software policy applies to our clients, never unrelated MCP host versions."""
    policy = policy or POLICY
    if info is None or info.name not in {'contitext-client', 'contitext-connector'}:
        return None
    try:
        status = policy.client(info.version)
    except ValueError:
        raise CompatibilityError(policy.minimum_client, method='unknown') from None
    if status == 'unsupported':
        raise CompatibilityError(policy.minimum_client, method='unknown')
    extra = info.model_extra or {}
    declared = extra.get('contitextProtocols')
    if declared is not None:
        try:
            bounds = declared['connection']
            valid = type(bounds['minimum']) is int and type(bounds['maximum']) is int and bounds['minimum'] <= 1 <= bounds['maximum']
        except (TypeError, KeyError):
            valid = False
        if not valid:
            raise CompatibilityError(policy.minimum_client, protocol=True, method='unknown')
    return {'status': status, 'minimum_version': policy.minimum_client,
        'recommended_version': policy.recommended_client, 'removal_release': policy.removal_release}


class CompatibilityError(ValueError):
    def __init__(self, minimum, *, protocol=False, method=None):
        self.minimum = minimum
        # A protocol mismatch can occur above the minimum; never suggest downgrading
        # an installed client to that older floor. Upgrade using the installer's latest.
        guide = upgrade_guidance(method)
        action = guide['command'] or ('Follow ' + guide['documentation'])
        self.details = {'code': 'client_upgrade_required', 'minimum_version': minimum,
            'protocol': protocol,
            'upgrade_command': guide['command'], 'upgrade_documentation': guide['documentation']}
        super().__init__(f'Contitext requires client version {minimum} or newer'
            + (' with a compatible connection protocol' if protocol else '') + '. Upgrade: ' + action)


def check_remote(metadata):
    """Older servers without additive version metadata remain supported."""
    if not isinstance(metadata, dict) or RUNTIME_KEY not in metadata:
        return
    value = metadata[RUNTIME_KEY]
    try:
        minimum = value['compatibility']['minimum_client_version']
        if version_key(__version__) < version_key(minimum):
            raise CompatibilityError(minimum)
        protocol = value['protocols']['connection']
        if not (type(protocol['minimum']) is int and type(protocol['maximum']) is int
                and protocol['minimum'] <= 1 <= protocol['maximum']):
            raise CompatibilityError(minimum, protocol=True)
    except CompatibilityError:
        raise
    except (KeyError, TypeError, ValueError):
        raise ValueError('invalid Contitext version metadata') from None
