"""Local upgrade boundaries: no live clients, public network or database needed."""
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from contitext import local_upgrade as u
from contitext import upgrade_instructions as instructions


@pytest.fixture
def local(monkeypatch, tmp_path):
    home = tmp_path / 'home'
    home.mkdir()
    monkeypatch.setenv('HOME', str(home))
    monkeypatch.setattr(u, '__version__', '0.10.4')
    monkeypatch.setattr(u, 'install_method', lambda: 'pip')
    monkeypatch.setattr(u, 'integration_python', lambda: '/local/bin/python')
    monkeypatch.setattr(u, 'verified', lambda python, target, log: {'version': target})
    monkeypatch.setattr(u, 'resolve', lambda target: {'target': ('0.11.0' if target == 'latest' else target) or '0.10.5', 'latest': '0.11.0'})
    monkeypatch.setattr(u, 'manager_plan', lambda *a, **kw: {'commands': [['installer', 'contitext==' + a[1]]], 'python': '/local/bin/python'})
    monkeypatch.setattr(u, 'install', lambda plan, target, log: {'version': target})
    monkeypatch.setattr(u, 'execute', lambda *a, **kw: json.dumps({'updated': [], 'current': [], 'skipped': [], 'errors': []}))
    return home


@pytest.mark.parametrize('target', ['0.9.0', '0.10.3', 'v0.10.5', '01.2.3', '0.10.5-rc.1',
    '0.10.5+test', '0.10.5\n', '0.10.5;false', '０.10.5', '--help', '0.10.5 0.10.6'])
def test_reject_before_network_or_mutation(local, monkeypatch, target):
    monkeypatch.setattr(u, 'resolve', lambda *a: pytest.fail('network'))
    monkeypatch.setattr(u, 'operation', lambda *a: pytest.fail('mutation'))
    result = u.upgrade(target)
    assert result['status'] == 'failed' and result['phase'] == 'validate'
    assert not list(local.iterdir())


def test_same_version_repairs_instructions_without_resolving_or_reinstalling(local, monkeypatch):
    monkeypatch.setattr(u, 'resolve', lambda *a: pytest.fail('network'))
    monkeypatch.setattr(u, 'install', lambda *a: pytest.fail('reinstall'))
    result = u.upgrade('0.10.4')
    assert result['status'] == 'up_to_date'
    assert result['installed_version'] == '0.10.4'
    assert result['activation']['status'] == 'reload_required'
    assert Path(result['receipt']).stat().st_mode & 0o777 == 0o600


def test_latest_and_dry_run(local, monkeypatch):
    monkeypatch.setattr(u, 'install', lambda *a: pytest.fail('install'))
    result = u.upgrade(dry_run=True)
    assert result['status'] == 'planned' and result['target_version'] == '0.10.5'
    assert result['installed_version'] is None
    assert result['activation']['status'] == 'not_verified'
    assert result['plan'] == [['installer', 'contitext==0.10.5']]


@pytest.mark.parametrize('method', ['oci', 'source', 'uvx', 'unknown'])
def test_unsupported_never_installs(local, monkeypatch, method):
    monkeypatch.setattr(u, 'install_method', lambda: method)
    monkeypatch.setattr(u, 'install', lambda *a: pytest.fail('install'))
    assert u.upgrade()['status'] == 'failed'


def test_install_failure_is_not_reported_as_rollback_or_success(local, monkeypatch):
    def fail(*a):
        raise u.UpgradeError('test failure')
    monkeypatch.setattr(u, 'install', fail)
    result = u.upgrade()
    assert result['status'] == 'partial'
    assert result['installed_version'] is None
    assert 'unverified' in result['installation_state']
    assert result['phase'] == 'install'


def test_instruction_failure_reports_installed_package(local, monkeypatch):
    monkeypatch.setattr(u, 'execute', lambda *a, **kw: json.dumps({'errors': ['codex']}))
    result = u.upgrade()
    assert result['status'] == 'partial' and result['installed_version'] == '0.10.5'
    assert result['phase'] == 'instructions'
    assert result['activation']['status'] == 'not_verified'


def test_concurrent_upgrade_refused_and_lock_released(tmp_path):
    with u.operation(tmp_path):
        with pytest.raises(u.UpgradeError, match='Another local upgrade'):
            with u.operation(tmp_path):
                pytest.fail('second upgrade ran')
    with u.operation(tmp_path) as attempt:
        assert attempt.is_dir()


def test_upgrade_state_symlink_refused(tmp_path):
    elsewhere = tmp_path / 'elsewhere'
    elsewhere.mkdir()
    (tmp_path / '.local').symlink_to(elsewhere, target_is_directory=True)
    with pytest.raises(u.UpgradeError):
        with u.operation(tmp_path):
            pytest.fail('followed symlink')
    assert not list(elsewhere.iterdir())


def file(*, yanked=False, python='>=3.11', kind='bdist_wheel'):
    return {'yanked': yanked, 'requires_python': python, 'packagetype': kind}


def test_release_selection(monkeypatch):
    monkeypatch.setattr(u, '__version__', '0.10.4')
    from contitext import updates
    monkeypatch.setattr(updates, 'fetch_metadata', lambda: {
        '0.10.4': [file()], '0.10.5': [file(yanked=True), file()],
        '0.10.6': [file(yanked=True)], '0.11.0rc1': [file()],
        '0.11.0-rc.1': [file()], 'v99.0.0': [file()], '0.10.7': [],
    })
    assert u.resolve(None)['target'] == '0.10.5'
    assert u.resolve('0.10.4')['target'] == '0.10.4'
    for version in ('0.10.6', '0.10.7', '99.0.0'):
        with pytest.raises(u.UpgradeError, match='not a published'):
            u.resolve(version)
    monkeypatch.setattr(updates, 'fetch_metadata', lambda: {'0.10.5': [file(python='>=99')]})
    with pytest.raises(u.UpgradeError, match='does not support'):
        u.resolve(None)


def test_no_implicit_fallback_from_incompatible_latest(monkeypatch):
    monkeypatch.setattr(u, '__version__', '0.10.4')
    from contitext import updates
    monkeypatch.setattr(updates, 'fetch_metadata', lambda: {'0.10.4': [file()], '0.10.5': [file(python='>=99')]})
    with pytest.raises(u.UpgradeError):
        u.resolve(None)


def test_execute_keeps_output_private_and_never_uses_shell(tmp_path):
    log = tmp_path / 'upgrade.log'
    with pytest.raises(u.UpgradeError):
        u.execute([sys.executable, '-I', '-c', 'import sys; print("private detail"); sys.exit(2)'], log)
    assert 'private detail' in log.read_text()
    assert log.stat().st_mode & 0o777 == 0o600
    literal = '$(touch should-not-exist); `false`'
    output = u.execute([sys.executable, '-I', '-c', 'import sys; print(sys.argv[1])', literal], log, capture=True)
    assert output.strip() == literal
    assert not (tmp_path / 'should-not-exist').exists()


def test_timeout_stops_package_manager_children_before_cleanup(tmp_path):
    import time
    marker = tmp_path / 'orphan-ran'
    child = 'import time; from pathlib import Path; time.sleep(1); Path(' + repr(str(marker)) + ').write_text("orphan")'
    parent = 'import subprocess,sys,time; subprocess.Popen([sys.executable,"-I","-c",' + repr(child) + ']); time.sleep(10)'
    with pytest.raises(u.UpgradeError):
        u.execute([sys.executable, '-I', '-c', parent], tmp_path / 'log', timeout=.3)
    time.sleep(1)
    assert not marker.exists()


def test_version_mismatch_and_protocol_refused(monkeypatch, tmp_path):
    monkeypatch.setattr(u, 'execute', lambda *a, **kw: json.dumps({'local': {'version': '0.10.3'}}))
    with pytest.raises(u.UpgradeError, match='verification failed'):
        u.verified('/python', '0.10.5', tmp_path / 'log')
    monkeypatch.setattr(u, 'execute', lambda *a, **kw: json.dumps({'local': {
        'version': '0.10.5', 'protocols': {'connection': {'minimum': 2, 'maximum': 3}}}}))
    with pytest.raises(u.UpgradeError, match='verification failed'):
        u.verified('/python', '0.10.5', tmp_path / 'log')


def test_pip_and_uv_use_exact_environment(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, 'prefix', '/isolated/env')
    monkeypatch.setattr(sys, 'executable', '/isolated/env/bin/python')
    monkeypatch.setattr(u, 'integration_python', lambda: sys.executable)
    monkeypatch.setattr(u, 'tool', lambda name: '/tools/' + name)
    pip = u.manager_plan('pip', '0.10.5', tmp_path, tmp_path / 'log', refresh_metadata=False)
    assert pip['commands'] == [['/isolated/env/bin/python', '-I', '-m', 'pip', 'install', '--upgrade', 'contitext==0.10.5']]
    uv = u.manager_plan('uv-pip', '0.10.5', tmp_path, tmp_path / 'log', refresh_metadata=False)
    assert uv['commands'][0][4:7] == ['/isolated/env/bin/python', '--upgrade', 'contitext==0.10.5']
    monkeypatch.setattr(sys, 'prefix', sys.base_prefix)
    with pytest.raises(u.UpgradeError, match='isolated environment'):
        u.manager_plan('pip', '0.10.5', tmp_path, tmp_path / 'log', refresh_metadata=False)


def test_brew_lag_refused_before_package_mutation(monkeypatch, tmp_path):
    prefix = tmp_path / 'brew/opt/contitext/libexec'
    prefix.mkdir(parents=True)
    monkeypatch.setattr(sys, 'prefix', str(prefix))
    monkeypatch.setattr(u, 'tool', lambda name: '/tools/' + name)
    calls = []
    def run(argv, *a, **kw):
        calls.append(argv)
        if '--prefix' in argv:
            return str(prefix.parent)
        if 'info' in argv:
            return json.dumps({'formulae': [{'versions': {'stable': '0.10.4'}}]})
    monkeypatch.setattr(u, 'execute', run)
    with pytest.raises(u.UpgradeError, match='currently offers'):
        u.manager_plan('homebrew', '0.10.5', tmp_path, tmp_path / 'log', refresh_metadata=True)
    assert not any('upgrade' in call for call in calls)
    assert ['/tools/brew', 'update'] in calls


def managed(tmp_path):
    root = tmp_path / 'contitext'
    old = root / 'client-0.10.4'
    old.mkdir(parents=True)
    link = root / 'client-current'
    link.symlink_to(old.name, target_is_directory=True)
    stage = root / 'client-0.10.5'
    return old, link, stage, {'stage': str(stage), 'old': str(old), 'python': str(link / 'bin/python'), 'commands': [['installer']]}


def test_managed_stage_failure_leaves_old_active_and_can_retry(tmp_path, monkeypatch):
    old, link, stage, plan = managed(tmp_path)
    def failed(*a, **kw):
        raise u.UpgradeError('download failed')
    monkeypatch.setattr(u, 'execute', failed)
    with pytest.raises(u.UpgradeError):
        u.install(plan, '0.10.5', tmp_path / 'log')
    assert link.resolve() == old and old.is_dir() and not stage.exists()
    monkeypatch.setattr(u, 'execute', lambda *a, **kw: None)
    monkeypatch.setattr(u, 'verified', lambda *a: {'version': '0.10.5'})
    assert u.install(plan, '0.10.5', tmp_path / 'log')['version'] == '0.10.5'
    assert link.resolve() == stage and old.is_dir()


def test_managed_concurrent_switch_not_overwritten(tmp_path, monkeypatch):
    old, link, stage, plan = managed(tmp_path)
    other = old.parent / 'other'
    other.mkdir()
    def verify(*a):
        link.unlink()
        link.symlink_to(other.name)
        return {'version': '0.10.5'}
    monkeypatch.setattr(u, 'execute', lambda *a, **kw: None)
    monkeypatch.setattr(u, 'verified', verify)
    with pytest.raises(u.UpgradeError, match='changed during'):
        u.install(plan, '0.10.5', tmp_path / 'log')
    assert link.resolve() == other and not stage.exists() and old.exists()


def instruction_text(python='/local/bin/python'):
    return ('user instructions before\n' + instructions.BEGIN + '\n## Adapter\n'
        '# Contitext Agent Protocol\nOld protocol.\n\n## Installed version command\n\n```json\n'
        + json.dumps({'version_helper': [python, '-I', '-m', 'contitext.cli', 'version', '--json']})
        + '\n```\n\n## Installed named connection configuration\n\n```json\n'
        + json.dumps({'route_helper': [python, '-I', '-m', 'contitext.cli', '--connections-file', '/local/connections.json'], 'connections':[{'name':'work'}]}) + '\n```\n'
        + instructions.END + '\nuser instructions after\n')


def test_refresh_preserves_user_content_routing_and_native_configs(tmp_path):
    home = tmp_path / 'home'
    path = home / instructions.PATHS['codex']
    path.parent.mkdir(parents=True)
    before = instruction_text()
    path.write_text(before)
    native = path.with_name('config.toml')
    native.write_text('leave this byte for byte\n')
    backup = tmp_path / 'backup'
    backup.mkdir()
    result = instructions.refresh(home=home, accepted=['/local/bin/python'], python='/stable/bin/python', backup=backup)
    assert result['updated'] == ['codex'] and not result['errors']
    after = path.read_text()
    assert after.startswith('user instructions before\n') and after.endswith('user instructions after\n')
    import re
    routing = json.loads(re.findall(r'```json\n(.*?)\n```', after, re.S)[-1])
    assert routing['connections'] == [{'name': 'work'}]
    assert routing['route_helper'] == ['/stable/bin/python', '-I', '-m', 'contitext.cli', '--json', '--connections-file', '/local/connections.json']
    assert instructions.protocol().strip() in after and 'upgrade_helper' in after
    assert native.read_text() == 'leave this byte for byte\n'
    assert (backup / 'codex.md').read_text() == before
    assert (backup / 'codex.md').stat().st_mode & 0o777 == 0o600
    result = instructions.refresh(home=home, accepted=['/stable/bin/python'], python='/stable/bin/python', backup=backup)
    assert result['current'] == ['codex'] and not result['errors']


def test_refresh_skips_foreign_helper_and_refuses_symlinks(tmp_path):
    path = tmp_path / instructions.PATHS['codex']
    path.parent.mkdir()
    path.write_text(instruction_text('/other/python'))
    before = path.read_bytes()
    result = instructions.refresh(home=tmp_path, accepted=['/local/bin/python'], python='/local/bin/python', backup=tmp_path)
    assert 'codex' in result['skipped'] and path.read_bytes() == before
    path.unlink()
    other = tmp_path / 'private'
    other.write_bytes(before)
    path.symlink_to(other)
    result = instructions.refresh(home=tmp_path, accepted=['/other/python'], python='/local/bin/python', backup=tmp_path)
    assert result['errors'] == ['codex'] and other.read_bytes() == before


def test_refresh_detects_concurrent_edit(tmp_path, monkeypatch):
    path = tmp_path / instructions.PATHS['codex']
    path.parent.mkdir()
    path.write_text(instruction_text())
    original = instructions.safe_path
    calls = 0
    def change(candidate, home):
        nonlocal calls
        if candidate == path:
            calls += 1
            if calls == 2:
                path.write_text('concurrent user edit')
        return original(candidate, home)
    monkeypatch.setattr(instructions, 'safe_path', change)
    result = instructions.refresh(home=tmp_path, accepted=['/local/bin/python'], python='/local/bin/python', backup=tmp_path)
    assert result['errors'] == ['codex'] and path.read_text() == 'concurrent user edit'


def test_json_and_cli_early_dispatch(local, monkeypatch, capsys):
    from contitext.cli import main
    from contitext.config import Settings
    monkeypatch.setattr(Settings, 'from_env', lambda *a, **kw: pytest.fail('database/config loaded'))
    with pytest.raises(SystemExit) as error:
        main(['upgrade', '0.10.4', '--json'])
    assert error.value.code == 0
    assert json.loads(capsys.readouterr().out)['status'] == 'up_to_date'
    with pytest.raises(SystemExit) as error:
        main(['--env-file', '/never/read/credentials', 'upgrade', '--json'])
    assert error.value.code == 2


def test_stale_upgrader_does_not_install_after_another_upgrade(local, monkeypatch):
    def fail(*a):
        raise u.UpgradeError('Installed version/protocol verification failed')
    monkeypatch.setattr(u, 'verified', fail)
    monkeypatch.setattr(u, 'install', lambda *a: pytest.fail('reinstalled'))
    result = u.upgrade()
    assert result['status'] == 'failed' and result['phase'] == 'validate'


def test_metadata_outage_is_an_actionable_error(monkeypatch):
    import httpx
    from contitext import updates
    def offline():
        raise httpx.ConnectError('private proxy diagnostic')
    monkeypatch.setattr(updates, 'fetch_metadata', offline)
    with pytest.raises(u.UpgradeError, match='Retry when connectivity returns') as error:
        u.resolve(None)
    assert 'private proxy' not in str(error.value)


@pytest.mark.parametrize('method', ['uv-tool', 'pipx'])
def test_tool_manager_must_own_this_environment(tmp_path, monkeypatch, method):
    prefix = tmp_path / 'tools/contitext'
    prefix.mkdir(parents=True)
    (prefix / 'uv-receipt.toml').write_text('[tool]\nrequirements = [{name = "contitext"}]\n')
    (prefix / 'pipx_metadata.json').write_text(json.dumps({'main_package': {'package': 'contitext'}}))
    monkeypatch.setattr(sys, 'prefix', str(prefix))
    monkeypatch.setattr(u, 'tool', lambda name: '/tools/' + name)
    monkeypatch.setattr(u, 'execute', lambda *a, **kw: str(tmp_path / 'other-tools'))
    with pytest.raises(u.UpgradeError, match='different installation'):
        u.manager_plan(method, '0.10.5', tmp_path, tmp_path / 'log', refresh_metadata=False)
    monkeypatch.setattr(u, 'execute', lambda *a, **kw: str(prefix.parent))
    plan = u.manager_plan(method, '0.10.5', tmp_path, tmp_path / 'log', refresh_metadata=False)
    assert plan['commands'][0][-1] == 'contitext==0.10.5'


def test_real_staged_install_and_verification(tmp_path):
    """Use an offline synthetic wheel to exercise real venv/pip/process switching."""
    import zipfile
    old, link, stage, plan = managed(tmp_path)
    wheel = tmp_path / 'contitext-0.10.5-py3-none-any.whl'
    with zipfile.ZipFile(wheel, 'w') as archive:
        archive.writestr('contitext/__init__.py', '__version__ = "0.10.5"\n')
        archive.writestr('contitext/cli.py', 'import json\nprint(json.dumps({"local": {"version": "0.10.5", "protocols": {"connection": {"minimum": 1, "maximum": 1}}}}))\n')
        archive.writestr('contitext-0.10.5.dist-info/METADATA', 'Metadata-Version: 2.1\nName: contitext\nVersion: 0.10.5\n')
        archive.writestr('contitext-0.10.5.dist-info/WHEEL', 'Wheel-Version: 1.0\nGenerator: test\nRoot-Is-Purelib: true\nTag: py3-none-any\n')
        archive.writestr('contitext-0.10.5.dist-info/RECORD', '')
    python = str(stage / 'bin/python')
    plan['commands'] = [[sys._base_executable, '-I', '-m', 'venv', str(stage)],
        [python, '-I', '-m', 'pip', 'install', '--no-index', '--no-deps', str(wheel)]]
    result = u.install(plan, '0.10.5', tmp_path / 'private.log')
    assert result['version'] == '0.10.5' and link.resolve() == stage and old.is_dir()
