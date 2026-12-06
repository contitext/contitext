"""Operator orchestration safety: a failed phase must not publish/restart data."""
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from contitext import server_ops as s
from contitext.cli import main


def test_select_target_uses_server_series_and_non_yanked_stable(monkeypatch):
    from contitext import updates
    monkeypatch.setattr(updates, 'fetch_metadata', lambda: {
        '0.11.0': [{}], '0.11.5': [{}], '0.12.0': [{}],
        '0.13.0': [{'yanked': True}], '0.14.0rc1': [{}]})
    assert s.select_target(None, '0.11.0') == '0.11.5'
    assert s.select_target('latest', '0.11.0') == '0.12.0'
    with pytest.raises(s.ServerError, match='Downgrades'):
        s.select_target('0.11.0', '0.12.0')
    for value in ('0.12.0;id', 'contitext@latest', '01.2.3', '0.12.0\n'):
        with pytest.raises(s.ServerError):
            s.select_target(value, '0.11.0')


def test_apply_requires_external_writer_attestation_before_inventory(monkeypatch):
    monkeypatch.setattr(s, 'plan', lambda *a: pytest.fail('inventory reached'))
    args = SimpleNamespace(server_action='upgrade', apply=True, dry_run=False, writers_stopped=False)
    with pytest.raises(s.ServerError, match='Pause external'):
        s.run(args)


def test_preview_never_executes_upgrade(tmp_path, monkeypatch):
    monkeypatch.setattr(s, 'plan', lambda *a: ({}, {'ok': True, 'status': 'preview'}))
    monkeypatch.setattr(s.Upgrade, 'execute', lambda *a: pytest.fail('execution reached'))
    args = SimpleNamespace(server_action='upgrade', apply=False, dry_run=True, writers_stopped=False,
                           directory=tmp_path, target='0.12.0')
    assert s.run(args)['status'] == 'preview'
    assert list(tmp_path.iterdir()) == []


def test_install_validation_and_preview_write_nothing(tmp_path, monkeypatch):
    monkeypatch.delenv('DATABASE_URL', raising=False)
    monkeypatch.setattr(s, 'select_target', lambda *a: '0.12.0')
    monkeypatch.setattr(s, 'local_docker', lambda: pytest.fail('Docker mutation'))
    args = SimpleNamespace(directory=tmp_path/'server', project='personal/demo', target='latest', port=18791, apply=False)
    assert s.install_server(args)['status'] == 'preview'
    assert not args.directory.exists()
    args.project = 'demo'
    with pytest.raises(s.ServerError, match='workspace/project'):
        s.install_server(args)


def test_existing_custom_override_is_preserved(tmp_path, monkeypatch):
    (tmp_path/'compose.yaml').write_text('{}')
    custom = tmp_path/'compose.override.yaml'
    custom.write_text('custom: true')
    monkeypatch.setattr(s, 'compose', lambda *a, **kw: pytest.fail('compose reached'))
    with pytest.raises(s.ServerError, match='preserved'):
        s.configuration(tmp_path)
    assert custom.read_text() == 'custom: true'


def test_configuration_includes_inactive_profiles(tmp_path, monkeypatch):
    (tmp_path/'compose.yaml').write_text('{}')
    calls = []
    def compose(_, *args, **kw):
        calls.append(args)
        return '{"services":{"app":{},"reader":{"profiles":["reader"]}}}'
    monkeypatch.setattr(s, 'compose', compose)
    assert 'reader' in s.configuration(tmp_path)['services']
    assert calls == [('--profile', '*', 'config', '--format', 'json')]


def test_unfinished_operation_refuses_without_mutation(tmp_path):
    root = tmp_path/'.contitext-upgrades'
    root.mkdir(mode=0o700)
    (root/'in-progress.json').write_text('{"phase":"live_migration"}')
    with pytest.raises(s.ServerError, match='unfinished'):
        s.Upgrade(tmp_path, {}, {}).execute()


def test_subprocess_failure_does_not_disclose_secrets(monkeypatch):
    monkeypatch.setattr(s.subprocess, 'run', lambda *a, **kw: SimpleNamespace(returncode=1, stdout=b'ctx_secret', stderr=b'password'))
    with pytest.raises(s.ServerError) as error:
        s.call(['docker', 'anything'])
    assert 'ctx_secret' not in str(error.value) and 'password' not in str(error.value)


def test_private_receipts_and_symlink_protection(tmp_path):
    path = tmp_path/'receipt.json'
    s.private(path, '{}')
    assert path.stat().st_mode & 0o777 == 0o600
    link = tmp_path/'link'
    link.symlink_to(path)
    with pytest.raises(OSError):
        s.private(link, 'replacement')
    assert path.read_text() == '{}'


def test_cli_json_failure_has_nonzero_exit(monkeypatch, capsys):
    monkeypatch.setattr(s, 'run', lambda _: {'ok': False, 'status': 'failed', 'phase': 'live_migration'})
    with pytest.raises(SystemExit) as error:
        main(['server', 'upgrade', '--json'])
    assert error.value.code == 1
    assert json.loads(capsys.readouterr().out)['phase'] == 'live_migration'


@pytest.fixture
def operation(tmp_path, monkeypatch):
    data = dict(config={'name': 'test', 'services': {'app': {}, 'postgres': {}, 'reader': {}}},
                app={'Id': 'app-old'}, postgres={'Id': 'pg', 'Image': 'sha256:postgres'},
                pg_env={'POSTGRES_USER': 'owner', 'POSTGRES_DB': 'database'}, env={},
                fence=tmp_path/'writers-fenced', writers=['app', 'reader'])
    monkeypatch.setattr(s, 'inventory', lambda _: data)
    monkeypatch.setattr(s, 'configuration', lambda _: data['config'])
    monkeypatch.setattr(s, 'container', lambda *a: {'Id': 'app-new'})
    calls=[]
    def call(argv, **kw):
        calls.append(argv)
        if argv[:3] == ['docker', 'image', 'inspect']:
            return json.dumps([{'RepoDigests': [s.IMAGE+'@sha256:digest']}])
        return '0.12.0'
    monkeypatch.setattr(s, 'call', call)
    monkeypatch.setattr(s, 'compose', lambda _, *a, **kw: calls.append(list(a)))
    op = s.Upgrade(tmp_path, data, {'ok': True, 'target_version': '0.12.0'})
    monkeypatch.setattr(op, 'idle', lambda: None)
    monkeypatch.setattr(op, 'snapshot', lambda image, name, **kw: s.private(op.attempt/name, '{}'))
    monkeypatch.setattr(op, 'pg', lambda *a, **kw: None)
    monkeypatch.setattr(op, 'restore_and_rehearse', lambda image: op.phase('rehearsed'))
    monkeypatch.setattr(op, 'core', lambda *a, **kw: calls.append(['core', *a]))
    return op, calls


def test_failed_rehearsal_never_migrates_original_or_restarts(operation, monkeypatch):
    op, calls = operation
    def fail(_):
        op.phase('restore_rehearsal')
        raise s.ServerError('Restore failed')
    monkeypatch.setattr(op, 'restore_and_rehearse', fail)
    result = op.execute()
    assert not result['ok'] and result['phase'] == 'restore_rehearsal'
    assert not any('Run again' in step for step in result['next_steps'])
    assert any('RECOVERY.txt' in step for step in result['next_steps'])
    assert op.marker.exists() and op.data['fence'].exists()
    assert not any(c[0] in {'core', 'up'} for c in calls)
    assert not (op.directory/'compose.override.yaml').exists()


def test_migration_failure_retains_fence_and_recovery(operation, monkeypatch):
    op, calls = operation
    def fail(*a, **kw):
        raise s.ServerError('Migration failed')
    monkeypatch.setattr(op, 'core', fail)
    result = op.execute()
    assert not result['ok'] and result['phase'] == 'live_migration'
    assert op.marker.exists() and op.data['fence'].exists()
    assert 'do not start the old image' in Path(result['recovery']).read_text()
    assert not any(c[0] == 'up' for c in calls)


def test_success_keeps_backup_and_publishes_only_core_images(operation):
    op, calls = operation
    result = op.execute()
    assert result['ok'] and result['status'] == 'upgraded'
    assert not op.marker.exists() and not op.data['fence'].exists()
    assert (op.attempt/'database.dump').exists()
    override = json.loads((op.directory/'compose.override.yaml').read_text())
    assert set(override['services']) == {'app', 'reader'}


def test_restart_failure_stops_services_again(operation, monkeypatch):
    op, calls = operation
    def compose(_, *args, **kw):
        calls.append(list(args))
        if args[0] == 'up':
            raise s.ServerError('health check failed')
    monkeypatch.setattr(s, 'compose', compose)
    result = op.execute()
    assert not result['ok'] and result['phase'] == 'restart'
    assert op.data['fence'].exists() and op.marker.exists()
    assert calls[-1] == ['stop', 'app', 'reader']


def test_configuration_change_during_upgrade_blocks_restart(operation, monkeypatch):
    op, calls = operation
    monkeypatch.setattr(s, 'configuration', lambda _: {'changed': True})
    result = op.execute()
    assert not result['ok'] and 'changed during' in result['error']
    assert op.data['fence'].exists()
    assert not any(c[0] == 'up' for c in calls)


def test_cleanup_failure_is_not_reported_as_success(operation, monkeypatch):
    op, calls = operation
    original = s.call
    op.container_created = True
    def call(argv, **kwargs):
        if argv[:2] == ['docker', 'rm']:
            raise s.ServerError('cleanup failed')
        return original(argv, **kwargs)
    monkeypatch.setattr(s, 'call', call)
    result = op.execute()
    assert result['status'] == 'partial' and not result['ok']
    assert result['phase'] == 'completed' and result['cleanup_errors']
    assert json.loads((op.attempt/'receipt.json').read_text())['cleanup_errors']
