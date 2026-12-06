"""Version visibility describes running processes, independently of SDK/install versions."""
import asyncio
from dataclasses import replace
import json
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
from uuid import uuid4

from fastapi.testclient import TestClient
from mcp import ClientSession, StdioServerParameters, types
from mcp.client.stdio import stdio_client
import pytest

from contitext import __version__
from contitext import versioning as v
from contitext.api import create_app
from contitext.auth import TokenStore


@pytest.mark.parametrize('first,second', [
    ('0.10.0', '0.10.1'), ('0.9.99', '0.10.0'), ('0.10.1-rc.2', '0.10.1-rc.10'),
    ('0.10.1-rc.10', '0.10.1'), ('1.0.0-1', '1.0.0-alpha'),
])
def test_semver(first, second):
    assert v.version_key(first) < v.version_key(second)
    assert v.version_key('1.0.0+abc') == v.version_key('1.0.0+def')


@pytest.mark.parametrize('value', ['v0.10.1', '0.10', '01.2.3', '1.2.3-01', '1.2.3-a..b', '1.2.3+..', '1.2.3\ncommand', None])
def test_invalid_versions(value):
    with pytest.raises(ValueError):
        v.version_key(value)


def test_rest_version_public_without_storage_or_secrets(monkeypatch):
    monkeypatch.setenv('DATABASE_URL', 'private-database-password')
    monkeypatch.setenv('CONTITEXT_MCP_TOKEN', 'private-bearer')
    from contitext import updates
    def forbidden_cache():
        pytest.fail('anonymous compatibility discovery must not read the update cache')
    monkeypatch.setattr(updates, 'cached', forbidden_cache)
    app = create_app(service=SimpleNamespace(), token_store=TokenStore({}))
    with TestClient(app) as client:
        result = client.get('/version')
    assert result.status_code == 200
    data = result.json()
    assert data['version'] == __version__
    assert set(data) == {'version', 'protocols', 'compatibility'}
    assert data['protocols']['connection'] == {'minimum': 1, 'maximum': 1}
    assert data['compatibility']['minimum_client_version'] == '0.9.0'
    assert not any(x in result.text for x in ['private-database', 'private-bearer', str(Path.home()), 'instance_id', 'principal_id'])


def test_public_discovery_omits_build_and_update_information(monkeypatch):
    from contitext import updates
    monkeypatch.setattr(v, 'BUILD', {'version': __version__, 'commit': 'a' * 40,
        'built_at': '2026-12-04T12:00:00Z', 'dirty': False})
    monkeypatch.setattr(updates, 'cached', lambda: {
        'enabled': True, 'status': 'update_available', 'latest_version': '99.0.0',
        'checked_at': 123, 'check_error': False, 'release_notes': None})
    public = v.compatibility_document()
    assert set(public) == {'version', 'protocols', 'compatibility'}
    assert not any(value in json.dumps(public) for value in ['a' * 40, '2026-12-04', '99.0.0', 'update_available'])
    detail = v.version_document()
    assert detail['commit'] == 'a' * 40
    assert detail['update']['status'] == 'update_available'


SERVER = '''from uuid import UUID
from contitext.auth import PrincipalIdentity
from contitext.mcp_server import create_mcp_server
create_mcp_server(None, PrincipalIdentity(UUID('11111111-1111-4111-8111-111111111111'),'test')).run()
'''


def test_actual_mcp_handshake_and_catalog_version_not_sdk_version():
    async def run():
        async with stdio_client(StdioServerParameters(command=sys.executable, args=['-c', SERVER])) as (read, write):
            async with ClientSession(read, write, client_info=types.Implementation(name='unrelated-host', version='0.0.1')) as client:
                initialized = await client.initialize()
                assert initialized.serverInfo.version == __version__
                details = initialized.capabilities.experimental[v.RUNTIME_KEY]
                assert details['version'] == __version__
                assert details['commit'] == v.BUILD['commit'] and details['built_at'] == v.BUILD['built_at']
                assert details['update']['status'] == 'disabled'
                catalog = await client.list_tools()
                assert len(catalog.tools) == 8 and catalog.meta[v.RUNTIME_KEY]['version'] == __version__
                result = await client.call_tool('missing', {})
                assert result.isError and result.meta[v.RUNTIME_KEY]['version'] == __version__
    asyncio.run(run())


def test_actual_mcp_unsupported_managed_client_cannot_call_tools():
    async def run():
        async with stdio_client(StdioServerParameters(command=sys.executable, args=['-c', SERVER])) as (read, write):
            async with ClientSession(read, write, client_info=types.Implementation(name='contitext-client', version='0.8.0')) as client:
                await client.initialize()
                result = await client.call_tool('project_list', {})
                assert result.isError
                error = json.loads(result.content[0].text)
                assert error['code'] == 'client_upgrade_required' and error['minimum_version'] == '0.9.0'
                assert error['upgrade_documentation'] == v.UPGRADING
    asyncio.run(run())


def test_policy_does_not_drop_010_or_compare_other_host_versions():
    assert v.POLICY.client('0.10.0') == 'update_available'
    assert v.check_client(types.Implementation(name='codex', version='0.1')) is None
    assert v.check_client(types.Implementation(name='contitext-client', version='0.10.0'))['status'] == 'update_available'
    with pytest.raises(v.CompatibilityError):
        v.check_client(types.Implementation(name='contitext-client', version='0.10.1',
            contitextProtocols={'connection': {'minimum': 2, 'maximum': 3}}))
    warning = replace(v.POLICY, deprecated_below='0.10.0', deprecation_announced_in='0.10.0', removal_release='0.12.0')
    assert warning.client('0.9.0') == 'deprecated'
    with pytest.raises(ValueError, match='minor release'):
        replace(warning, removal_release='0.11.0').client('0.9.0')


def test_remote_policy_legacy_and_local_upgrade_command(monkeypatch):
    monkeypatch.setattr(v, '__version__', '0.10.4')
    v.check_remote(None)
    v.check_remote({'io.contitext/connection_protocol': 1})
    v.check_remote({v.RUNTIME_KEY: v.public_version()})
    metadata = v.public_version()
    metadata['compatibility']['minimum_client_version'] = '0.11.0'
    monkeypatch.setattr(v, 'install_method', lambda: 'homebrew')
    with pytest.raises(v.CompatibilityError, match='0.11.0.*brew upgrade contitext') as error:
        v.check_remote({v.RUNTIME_KEY: metadata})
    assert error.value.details['upgrade_command'] == 'brew upgrade contitext'
    protocol_error = v.CompatibilityError('0.9.0', protocol=True, method='pip')
    assert protocol_error.details['upgrade_command'].endswith('--upgrade contitext')
    assert '==0.9.0' not in protocol_error.details['upgrade_command']


def test_connector_refuses_incompatible_peer_without_sending_writes(monkeypatch):
    monkeypatch.setattr(v, '__version__', '0.10.4')
    from contitext.connector import Connector
    from test_connector import Network, POLICY, eventually, result_error
    class NewServer(Network):
        async def list_tools(self):
            catalog = await super().list_tools()
            build = v.public_version()
            build['compatibility']['minimum_client_version'] = '0.11.0'
            catalog.meta[v.RUNTIME_KEY] = build
            return catalog
    async def run():
        net = NewServer(); net.online = True
        async with Connector({}, policy=POLICY, connection_factory=net.connect) as bridge:
            await eventually(lambda: bridge.code == 'client_upgrade_required')
            result = result_error(await bridge.call('context_record', {'idempotency_key': 'unsent'}))
            assert result['minimum_version'] == '0.11.0' and result['outcome'] == 'not_sent'
            assert result['retryable'] is False and not net.calls
    asyncio.run(run())


def test_cli_version_is_machine_readable_and_original_flag_is_unchanged(tmp_path):
    for args in [('version', '--json'), ('update-check', '--json')]:
        p = subprocess.run([sys.executable, '-m', 'contitext.cli', *args], capture_output=True, text=True, cwd=tmp_path)
        assert p.returncode == 0 and not p.stderr
        data = json.loads(p.stdout)
        if args[0] == 'version':
            assert data['local']['version'] == __version__ and data['local']['commit'] == v.BUILD['commit']
        else:
            assert data['status'] == 'disabled'
    p = subprocess.run([sys.executable, '-m', 'contitext.cli', '--version'], capture_output=True, text=True)
    assert p.returncode == 0 and p.stdout == __version__ + '\n' and not p.stderr


def test_doctor_reports_runtime_even_without_database_configuration(monkeypatch, capsys):
    from contitext.cli import main
    monkeypatch.delenv('DATABASE_URL', raising=False)
    monkeypatch.delenv('CONTITEXT_TEST_DATABASE_URL', raising=False)
    with pytest.raises(SystemExit) as error:
        main(['--json', 'doctor'])
    assert error.value.code == 1
    report = json.loads(capsys.readouterr().out)
    assert report['version'] == __version__ and report['build_commit'] == v.BUILD['commit']
    assert report['install_method'] == v.install_method()
    assert report['update']['status'] == 'disabled' and report['update']['checked_at'] is None


def test_public_version_does_not_leak_local_cache_permission_diagnostics(monkeypatch):
    from contitext import updates
    monkeypatch.setattr(updates, 'cached', lambda: {
        'enabled': True, 'status': 'unavailable', 'latest_version': None, 'checked_at': None,
        'check_error': True, 'release_notes': None,
        'error': 'update check unavailable: cache directory not private (/private/local/cache)'})
    assert '/private/local' not in json.dumps(v.version_document())


@pytest.mark.parametrize('method,expected', [
    ('homebrew','brew upgrade contitext'), ('pipx','pipx upgrade contitext'),
    ('uv-tool','uv tool upgrade contitext'), ('oci',None),
    ('managed-venv',None), ('source',None), ('unknown',None),
])
def test_upgrade_guidance_never_guesses_owner_managed_commands(method, expected):
    assert v.upgrade_guidance(method)['command'] == expected
    if method == 'oci':
        assert 'contitext server upgrade --help' in v.upgrade_guidance(method)['instructions']


@pytest.mark.parametrize('prefix,installer,expected', [
    ('/opt/homebrew/Cellar/contitext/1.2.3/libexec', 'pip', 'homebrew'),
    ('/home/example/.local/share/pipx/venvs/contitext', 'pip', 'pipx'),
    ('/home/example/.local/share/uv/tools/contitext', 'uv', 'uv-tool'),
    ('/home/example/.local/share/contitext/client-1.2.3', 'uv', 'managed-venv'),
    ('/venv', 'uv', 'uv-pip'), ('/venv', 'pip', 'pip'),
])
def test_detect_installation_without_requiring_pip_in_uv_environments(monkeypatch, prefix, installer, expected):
    monkeypatch.setattr(v.sys, 'prefix', prefix)
    monkeypatch.delenv('CONTITEXT_INSTALL_METHOD', raising=False)
    monkeypatch.setattr(v.Path, 'exists', lambda self: False)
    monkeypatch.setattr(v, 'distribution', lambda name: SimpleNamespace(read_text=lambda file: installer if file == 'INSTALLER' else '{}'))
    assert v.install_method() == expected
    if expected == 'uv-pip':
        assert 'uv pip install --python' in v.upgrade_guidance()['command']


def test_connector_metadata_distinguishes_last_connected_core():
    from contitext.connector import Connector
    bridge = Connector({})
    assert bridge.metadata()['io.contitext/core_version_status'] == 'unavailable'
    bridge.remote_metadata[v.RUNTIME_KEY] = v.public_version()
    assert bridge.metadata()['io.contitext/core_version_status'] == 'last_connected'
    bridge.client = object()
    assert bridge.metadata()['io.contitext/core_version_status'] == 'connected'


def test_profile_probe_reports_core_without_binding_and_sanitizes_errors(tmp_path):
    profile = tmp_path / 'profile.json'
    profile.write_text(json.dumps({'command': sys.executable, 'args': ['-c', SERVER]}))
    command = [sys.executable, '-m', 'contitext.cli', 'version', '--profile', str(profile), '--json']
    result = subprocess.run(command, capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stderr
    remote = json.loads(result.stdout)['remote']
    assert remote['core']['version'] == __version__ and remote['status'] == 'reported'
    assert 'new connection' in remote['note']
    # Service is None: any accidental project binding would have failed the probe.
    profile.write_text(json.dumps({'command': '/nonexistent/private-secret-command'}))
    result = subprocess.run(command, capture_output=True, text=True, timeout=15)
    assert result.returncode != 0 and 'version probe unavailable' in json.loads(result.stdout)['error']
    assert 'private-secret-command' not in result.stdout + result.stderr and 'Traceback' not in result.stderr


def test_profile_probe_waits_for_initial_connection_state(tmp_path,monkeypatch):
    from contextlib import asynccontextmanager
    from contitext import session_client, version_cli
    profile=tmp_path/'profile.json'
    profile.write_text(json.dumps({'command':sys.executable}))
    states=iter(['connection_starting','connection_unavailable','connected'])
    class Client:
        async def list_tools(self):
            state=next(states)
            meta={v.CONNECTOR_KEY:v.public_version(),'io.contitext/connection_state':state}
            if state=='connected':meta[v.RUNTIME_KEY]=v.public_version()
            return types.ListToolsResult(tools=[],_meta=meta)
    @asynccontextmanager
    async def connect(*args,**kwargs):yield Client()
    monkeypatch.setattr(session_client,'connect',connect)
    result=asyncio.run(version_cli.probe(SimpleNamespace(profile=profile,timeout=1)))
    assert result['status']=='reported' and result['core']['version']==__version__


def test_ci_opt_out_survives_sdk_stdio_environment_filter(monkeypatch):
    from contitext.session_client import connect
    monkeypatch.setenv('CI', 'true')
    monkeypatch.setenv('CONTITEXT_UPDATE_CHECK', '1')
    async def run():
        async with connect({'command': sys.executable, 'args': ['-c', SERVER],
                            'env': {'CONTITEXT_UPDATE_CHECK': '1'}}) as client:
            catalog = await client.list_tools()
            assert catalog.meta[v.RUNTIME_KEY]['update']['status'] == 'disabled'
    asyncio.run(run())
