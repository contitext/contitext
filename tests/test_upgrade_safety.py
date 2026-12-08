"""Cross-series decisions, conservative local inventories and early schema guards."""
import json
import os
from pathlib import Path
import plistlib
import subprocess
import sys
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, text

from contitext import local_upgrade as u, upgrade_usage as usage
from contitext.db import require_current_schema, SchemaCheckError
from test_local_upgrade import local, file


def test_selection_defaults_to_patch_and_explicit_latest_crosses(monkeypatch):
    monkeypatch.setattr(u, '__version__', '0.10.4')
    from contitext import updates
    monkeypatch.setattr(updates, 'fetch_metadata', lambda: {
        '0.10.4': [file()], '0.10.7': [file()], '0.11.0': [file()],
        '1.0.0': [file()], '2.0.0': [file(yanked=True)], '3.0.0-rc.1': [file()]})
    assert u.resolve(None) == {'target': '0.10.7', 'latest': '1.0.0'}
    assert u.resolve('latest')['target'] == '1.0.0'
    assert u.resolve('0.11.0')['target'] == '0.11.0'


def test_missing_current_series_does_not_jump(monkeypatch):
    monkeypatch.setattr(u, '__version__', '0.10.4')
    from contitext import updates
    monkeypatch.setattr(updates, 'fetch_metadata', lambda: {'0.11.0': [file()]})
    with pytest.raises(u.UpgradeError, match='current series'):
        u.resolve(None)


def test_default_patch_never_reads_core_configs(local, monkeypatch):
    monkeypatch.setattr(u, 'inspect_usage', lambda *a: pytest.fail('Core inventory for patch'))
    result = u.upgrade()
    assert result['target_version'] == '0.10.5' and result['status'] == 'upgraded'
    assert result['new_series_available']['command'] == 'contitext upgrade latest'


@pytest.mark.parametrize('state,attest,allowed', [
    ('core', False, False), ('core', True, False), ('unknown', False, False),
    ('unknown', True, True), ('connector_only', False, True)])
@pytest.mark.parametrize('target', ['latest', '0.11.0', '1.0.0'])
def test_cross_series_guard_precedes_package_manager(local, monkeypatch, state, attest, allowed, target):
    monkeypatch.setattr(u, 'inspect_usage', lambda *a: {'status': state, 'evidence': {}})
    if not allowed:
        monkeypatch.setattr(u, 'manager_plan', lambda *a, **kw: pytest.fail('package manager reached'))
    result = u.upgrade(target, connector_only=attest)
    assert result['status'] == ('upgraded' if allowed else 'failed')
    assert result['cross_series']['from'] == '0.10'
    assert result['cross_series']['connector_only_attested'] is attest
    assert result['release_notes'].endswith('/v' + result['target_version'])
    if not allowed:
        assert result['phase'] == 'core_usage'
        assert 'back up' in result['error'].lower() and 'server upgrade' in result['error']
        assert '/v' + result['target_version'] + '/' in result['upgrade_guide']
        assert not result.get('plan')
        assert result['manual']['command'] is None


def test_unknown_usage_dry_run_and_flag_without_selector_refuse(local, monkeypatch):
    monkeypatch.setattr(u, 'inspect_usage', lambda *a: {'status': 'unknown'})
    assert u.upgrade('latest', dry_run=True)['status'] == 'failed'
    assert u.upgrade(connector_only=True)['phase'] == 'validate'


def test_same_version_preview_is_clear(local, capsys):
    assert u.run(SimpleNamespace(target='0.10.4', dry_run=True, json=False, connector_only=False)) == 0
    text = capsys.readouterr().out
    assert 'Already at 0.10.4; only managed instructions would be refreshed' in text
    assert 'Planned local upgrade' not in text


def test_homebrew_plan_has_long_source_build_timeout(tmp_path, monkeypatch):
    prefix = tmp_path / 'brew/libexec'
    prefix.mkdir(parents=True)
    monkeypatch.setattr(sys, 'prefix', str(prefix))
    monkeypatch.setattr(u, 'tool', lambda _: '/brew')
    def execute(argv, *a, **kw):
        return str(prefix.parent) if '--prefix' in argv else json.dumps({'formulae': [{'versions': {'stable': '0.10.5'}}]})
    monkeypatch.setattr(u, 'execute', execute)
    plan = u.manager_plan('homebrew', '0.10.5', tmp_path, tmp_path / 'log', refresh_metadata=False)
    calls = []
    monkeypatch.setattr(u, 'execute', lambda argv, log, **kw: calls.append(kw))
    monkeypatch.setattr(u, 'verified', lambda *a: {'version': '0.10.5'})
    u.install(plan, '0.10.5', tmp_path / 'log')
    assert calls == [{'timeout': 7200}]


@pytest.fixture
def inventory(tmp_path, monkeypatch):
    home = tmp_path / 'home'
    home.mkdir()
    prefix = home / 'env'
    (prefix / 'bin').mkdir(parents=True)
    python = str(prefix / 'bin/python')
    monkeypatch.setattr(sys, 'prefix', str(prefix))
    monkeypatch.setattr(usage, 'integration_python', lambda: python)
    monkeypatch.setattr(usage, 'process_commands', lambda: [])
    monkeypatch.setattr(usage, 'service_directories', lambda _: [home / 'services'])
    monkeypatch.delenv('DATABASE_URL', raising=False)
    for key in usage.CUSTOM_LOCATIONS:
        monkeypatch.delenv(key, raising=False)
    return home, python


def config(home, python, mode='connect', *, environment=None, profile=None):
    if profile is None:
        profile = {'url': 'https://example.invalid/mcp', 'headers': {'Authorization': 'Bearer private-test'}}
    path = home / 'profile.json'
    path.write_text(json.dumps(profile))
    args = ['-I', '-m', 'contitext.cli', mode]
    if mode == 'connect':
        args += ['--connection', str(path)]
    entry = {'command': python, 'args': args, 'env': environment or {}}
    (home / '.claude.json').write_text(json.dumps({'mcpServers': {'contitext': entry}}))
    return entry


def test_connector_only_needs_positive_evidence(inventory):
    home, python = inventory
    assert usage.inspect_usage(home)['status'] == 'unknown'
    config(home, python)
    assert usage.inspect_usage(home)['status'] == 'connector_only'


def test_custom_config_location_stays_unknown(inventory, monkeypatch):
    home, python = inventory
    config(home, python)
    monkeypatch.setenv('CODEX_HOME', '/private/custom-location')
    result = usage.inspect_usage(home)
    assert result['status'] == 'unknown'
    assert '/private/custom-location' not in json.dumps(result)


def test_other_venv_does_not_turn_this_connector_into_core(inventory):
    home, python = inventory
    config(home, python)
    other = home / 'other'
    (other / 'bin').mkdir(parents=True)
    (other / 'pyvenv.cfg').write_text('home = /base\n')
    document = json.loads((home / '.claude.json').read_text())
    document['mcpServers']['other-core'] = {'command': str(other / 'bin/python'),
        'args': ['-m', 'contitext.cli', 'mcp'], 'env': {'DATABASE_URL': 'private-other-url'}}
    (home / '.claude.json').write_text(json.dumps(document))
    assert usage.inspect_usage(home)['status'] == 'connector_only'


def test_connect_profile_cycle_is_unknown(inventory):
    home, python = inventory
    config(home, python, profile={'command': python, 'args': ['-I', '-m', 'contitext.cli',
        'connect', '--connection', str(home / 'profile.json')]})
    assert usage.inspect_usage(home)['status'] == 'unknown'


def test_codex_nested_claude_and_opencode_core_entries(inventory):
    home, python = inventory
    config(home, python)
    config_path = home / '.codex/config.toml'
    config_path.parent.mkdir()
    config_path.write_text('[mcp_servers.local]\ncommand=' + json.dumps(python) +
        '\nargs=["-I", "-m", "contitext.cli", "mcp"]\n')
    assert usage.inspect_usage(home)['status'] == 'core'
    config_path.unlink()
    document = json.loads((home / '.claude.json').read_text())
    document['projects'] = {'project': {'mcpServers': {'local': {'command': python,
        'args': ['-m', 'contitext.cli', 'mcp']}}}}
    (home / '.claude.json').write_text(json.dumps(document))
    assert usage.inspect_usage(home)['status'] == 'core'
    config(home, python)
    path = home / '.config/opencode/opencode.json'
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({'mcp': {'local': {'command': [python, '-m', 'contitext.cli', 'mcp']}}}))
    assert usage.inspect_usage(home)['status'] == 'core'


@pytest.mark.parametrize('mode', ['mcp', 'mcp-http', 'serve'])
def test_direct_local_core_even_without_embedded_database(inventory, mode):
    home, python = inventory
    config(home, python, mode)
    assert usage.inspect_usage(home)['status'] == 'core'


def test_environment_and_mcp_env_are_core_and_never_leak(inventory, monkeypatch):
    home, python = inventory
    secret = 'postgresql://private:password@private-host/database'
    config(home, python, environment={'DATABASE_URL': secret})
    result = usage.inspect_usage(home)
    assert result['status'] == 'core' and secret not in json.dumps(result)
    config(home, python)
    monkeypatch.setenv('DATABASE_URL', secret)
    assert usage.inspect_usage(home)['status'] == 'core'


def test_connector_can_wrap_local_core_or_remote_ssh(inventory):
    home, python = inventory
    config(home, python, profile={'command': python, 'args': ['-m', 'contitext.mcp_server']})
    assert usage.inspect_usage(home)['status'] == 'core'
    config(home, python, profile={'command': '/usr/bin/ssh', 'args': ['remote-host', 'contitext', 'mcp']})
    assert usage.inspect_usage(home)['status'] == 'connector_only'


def test_literal_wrapper_is_inspected_but_never_executed(inventory):
    import shlex
    home, python = inventory
    wrapper = home / 'contitext-mcp-client'
    wrapper.write_text('#!/bin/sh\nset -eu\nexec ' + shlex.join([python, '-I', '-m', 'contitext.cli', 'mcp']) + '\n')
    (home / '.claude.json').write_text(json.dumps({'mcpServers': {'contitext': {'command': str(wrapper)}}}))
    assert usage.inspect_usage(home)['status'] == 'core'
    wrapper.write_text('#!/bin/sh\ntouch ' + str(home / 'must-not-exist') + '\n')
    assert usage.inspect_usage(home)['status'] == 'unknown'
    assert not (home / 'must-not-exist').exists()


@pytest.mark.parametrize('broken', ['jsonc', 'unreadable', 'symlink', 'process', 'service'])
def test_incomplete_inventory_never_proves_connector_only(inventory, monkeypatch, broken):
    home, python = inventory
    config(home, python)
    if broken in {'jsonc', 'unreadable', 'symlink'}:
        path = home / '.codex/config.toml'
        path.parent.mkdir()
        path.write_text('invalid = [')
        if broken == 'symlink':
            path.unlink()
            path.symlink_to(home / 'missing')
        if broken == 'unreadable':
            original = usage.read
            def fail(p):
                if p == path:
                    raise PermissionError('private-error')
                return original(p)
            monkeypatch.setattr(usage, 'read', fail)
    else:
        def fail(*a):
            raise OSError('private-error')
        monkeypatch.setattr(usage, 'process_commands' if broken == 'process' else 'service_directories', fail)
    result = usage.inspect_usage(home)
    assert result['status'] == 'unknown' and 'private-error' not in json.dumps(result)


@pytest.mark.parametrize('kind', ['launchd', 'systemd', 'process'])
def test_core_service_or_process_wins_over_connector(inventory, monkeypatch, kind):
    import shlex
    home, python = inventory
    config(home, python)
    argv = [python, '-I', '-m', 'contitext.cli', 'serve']
    if kind == 'process':
        monkeypatch.setattr(usage, 'process_commands', lambda: [shlex.join(argv)])
    else:
        services = home / 'services'
        services.mkdir()
        if kind == 'launchd':
            (services / 'homebrew.mxcl.contitext.plist').write_bytes(plistlib.dumps({'ProgramArguments': argv}))
        else:
            (services / 'contitext.service').write_text('[Service]\nExecStart=' + shlex.join(argv) + '\n')
    assert usage.inspect_usage(home)['status'] == 'core'


@pytest.mark.parametrize('script,arguments', [('contitext', ['serve']), ('contitext-mcp', []), ('contitext-api', [])])
def test_python_console_script_process_is_core(inventory, monkeypatch, script, arguments):
    import shlex
    home, python = inventory
    config(home, python)
    command = [python, str(Path(python).parent / script), *arguments]
    monkeypatch.setattr(usage, 'process_commands', lambda: [shlex.join(command)])
    assert usage.inspect_usage(home)['status'] == 'core'


def test_homebrew_keg_entrypoint_belongs_to_libexec(inventory, monkeypatch):
    home, _ = inventory
    prefix = home / 'Cellar/contitext/0.10.4/libexec'
    prefix.mkdir(parents=True)
    monkeypatch.setattr(sys, 'prefix', str(prefix))
    monkeypatch.setattr(usage, 'integration_python', lambda: str(prefix / 'bin/python'))
    inventory = usage.Inventory(home)
    assert inventory.command([str(prefix.parent / 'bin/contitext'), 'serve']) == 'core'


@pytest.mark.parametrize('options', [
    ['--env-file', '/private/server.env'], ['--env-file=/private/server.env'],
    ['--connections-file=/private/registry.json', '--local-operator']])
def test_core_global_option_forms_do_not_become_overrideable_unknown(inventory, options):
    home, python = inventory
    assert usage.Inventory(home).command([python, '-I', '-m', 'contitext.cli', *options, 'mcp']) == 'core'


@pytest.mark.parametrize('revision', ['0001_foundation', None, '9999_future_schema'])
def test_stdio_refuses_schema_before_protocol_or_credentials(migrated_database_url, revision):
    engine = create_engine(migrated_database_url)
    with engine.begin() as connection:
        if revision is None:
            connection.execute(text('DROP TABLE alembic_version'))
        else:
            connection.execute(text('UPDATE alembic_version SET version_num=:revision'), {'revision': revision})
    env = {**os.environ, 'DATABASE_URL': migrated_database_url,
           'CONTITEXT_AUTH_MODE': 'database', 'CONTITEXT_MCP_TOKEN': 'private-invalid-token'}
    result = subprocess.run([sys.executable, '-I', '-m', 'contitext.cli', 'mcp'],
        env=env, input='', capture_output=True, text=True, timeout=15)
    assert result.returncode == 1 and result.stdout == ''
    assert 'schema' in result.stderr.lower() and 'Traceback' not in result.stderr
    assert 'private-invalid-token' not in result.stderr and migrated_database_url not in result.stderr
    if revision is None or revision == '0001_foundation':
        assert 'schema is behind; run contitext server upgrade' in result.stderr
    else:
        assert 'Do not downgrade the database' in result.stderr
    engine.dispose()


def test_current_schema_is_read_only_and_passes(migrated_database_url):
    engine = create_engine(migrated_database_url)
    require_current_schema(engine)
    with engine.connect() as connection:
        assert connection.execute(text('SELECT count(*) FROM alembic_version')).scalar_one() == 1
    engine.dispose()


def test_schema_failure_disposes_engine_and_redacts_sql(monkeypatch):
    from contitext import mcp_server as server
    from sqlalchemy.exc import OperationalError
    class BadEngine:
        disposed = False
        def connect(self):
            raise OperationalError('private sql', {}, Exception('private host'))
        def dispose(self):
            self.disposed = True
    engine = BadEngine()
    monkeypatch.setattr(server.Settings, 'from_env', lambda: SimpleNamespace(database_url='private url'))
    monkeypatch.setattr(server, 'create_database_engine', lambda _: engine)
    monkeypatch.setenv('CONTITEXT_MCP_TOKEN', 'private token')
    with pytest.raises(SchemaCheckError) as error:
        server.server_from_env()
    assert engine.disposed and 'private' not in str(error.value)
