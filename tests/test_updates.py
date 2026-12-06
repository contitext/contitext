"""No public network in tests: verify cache, privacy, failure and notice behavior."""
import json
import multiprocessing
import os
from pathlib import Path
import subprocess
import sys
import time

import httpx
import pytest

from contitext import updates as u
from contitext import __version__


@pytest.fixture
def cache(tmp_path, monkeypatch):
    monkeypatch.setattr(u, '__version__', '0.10.4')
    monkeypatch.setenv('CONTITEXT_UPDATE_CHECK', '1')
    for key in ('CI', 'GITHUB_ACTIONS', 'GITLAB_CI', 'BUILD_BUILDID', 'JENKINS_URL', 'TF_BUILD'):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv('CONTITEXT_UPDATE_CACHE_DIR', str(tmp_path / 'private'))
    return tmp_path / 'private/updates.json'


def test_at_most_daily_success_failure_and_clock_reversal(cache):
    calls = []
    def fetch():
        calls.append(True)
        return '0.11.0'
    first = u.check(fetch=fetch, now=100000)
    assert first['status'] == 'update_available'
    for now in (100000, 100001, 99999, 100000 + u.DAY - 1):
        assert u.check(fetch=fetch, now=now)['latest_version'] == '0.11.0'
    assert len(calls) == 1
    def offline():
        calls.append(True)
        raise RuntimeError('private host credentials')
    result = u.check(fetch=offline, now=100000 + u.DAY)
    assert result['check_error'] and result['latest_version'] == '0.11.0'
    u.check(fetch=offline, now=100001 + u.DAY)
    assert len(calls) == 2 and 'private host' not in cache.read_text()
    assert cache.stat().st_mode & 0o777 == 0o600


def concurrent_worker(attempts):
    def fetch():
        with attempts.get_lock():
            attempts.value += 1
        time.sleep(.15)
        return '0.11.0'
    u.check(fetch=fetch, now=100000)


def test_concurrent_processes_and_restart_share_one_attempt(cache):
    context = multiprocessing.get_context('spawn')
    attempts = context.Value('i', 0)
    processes = [context.Process(target=concurrent_worker, args=(attempts,)) for _ in range(6)]
    for process in processes: process.start()
    for process in processes:
        process.join(5)
        assert process.exitcode == 0
    assert attempts.value == 1
    # A fresh interpreter sees the persisted reservation rather than making a request.
    code = 'from contitext.updates import check; print(check(fetch=lambda: (_ for _ in ()).throw(AssertionError("network")),now=100001)["latest_version"])'
    p = subprocess.run([sys.executable, '-c', code], capture_output=True, text=True)
    assert p.returncode == 0 and p.stdout.strip() == '0.11.0'


@pytest.mark.parametrize('key,value', [('CONTITEXT_UPDATE_CHECK','0'), ('CI','true'), ('CI','0'), ('GITHUB_ACTIONS','true')])
def test_disable_makes_no_outbound_attempt_or_cache(cache, monkeypatch, key, value):
    monkeypatch.setenv(key, value)
    def forbidden(): raise AssertionError('network was called')
    assert u.check(fetch=forbidden)['status'] == 'disabled'
    monkeypatch.setattr(u.subprocess, 'Popen', lambda *a, **kw: forbidden())
    u.schedule()
    assert u.notice() is None and not cache.exists()
    assert u.child_environment({'CONTITEXT_UPDATE_CHECK': '1'})['CONTITEXT_UPDATE_CHECK'] == '0'
    monkeypatch.setenv('PRIVATE_SECRET', 'never inherited')
    assert 'PRIVATE_SECRET' not in u.child_environment()


def test_notice_is_once_a_day_even_when_release_changes(cache):
    u.check(fetch=lambda: '0.11.0', now=100000)
    assert '0.11.0' in u.notice(now=100000)
    assert u.notice(now=100001) is None
    data = json.loads(cache.read_text()); data['latest'] = '0.12.0'
    cache.write_text(json.dumps(data))
    assert u.notice(now=100002) is None
    assert '0.12.0' in u.notice(now=100000 + u.DAY)


def test_delayed_worker_reserves_at_actual_attempt_time(cache):
    cache.parent.mkdir(mode=0o700)
    cache.write_text(json.dumps({'checked_at': 100000, 'reservation': 'delayed', 'status': 'checking'}))
    cache.chmod(0o600)
    attempts = []
    def fetch(): attempts.append(True); return '0.11.0'
    u.check(fetch=fetch, now=100000 + u.DAY + 1, reservation='delayed')
    u.check(fetch=fetch, now=100000 + u.DAY + 2)
    assert len(attempts) == 1


def test_private_cache_rejects_symlinks_and_corruption(cache, tmp_path):
    attempts = []
    def fetch(): attempts.append(True); return '0.11.0'
    cache.parent.mkdir(mode=0o700)
    other = tmp_path / 'other'; other.write_text('unchanged')
    cache.symlink_to(other)
    u.check(fetch=fetch)
    assert other.read_text() == 'unchanged' and not attempts
    cache.unlink(); cache.write_text('{broken'); cache.chmod(0o600)
    u.check(fetch=fetch)
    assert not attempts


@pytest.mark.parametrize('operation', ['cached', 'check'])
def test_repairs_existing_owned_0755_directory_and_0644_files(cache, operation):
    cache.parent.mkdir(mode=0o755)
    cache.parent.chmod(0o755)
    cache.write_text(json.dumps({'checked_at': 100000, 'latest': '0.11.0', 'status': 'checked', 'source': u.URL}))
    cache.chmod(0o644)
    lock = cache.with_suffix('.lock'); lock.write_text(''); lock.chmod(0o644)
    result = u.cached() if operation == 'cached' else u.check(fetch=lambda: pytest.fail('fresh cache must not fetch'), now=100001)
    assert result['status'] == 'update_available'
    assert cache.parent.stat().st_mode & 0o777 == 0o700
    assert cache.stat().st_mode & 0o777 == lock.stat().st_mode & 0o777 == 0o600


@pytest.mark.parametrize('entry', ['directory', 'lock', 'cache'])
def test_unrepairable_permissions_are_actionable_in_local_commands(cache, monkeypatch, capsys, entry):
    from contitext.cli import main
    cache.parent.mkdir(mode=0o700)
    cache.write_text('{}'); cache.chmod(0o600)
    lock = cache.with_suffix('.lock'); lock.write_text(''); lock.chmod(0o600)
    target = {'directory': cache.parent, 'lock': lock, 'cache': cache}[entry]
    target.chmod(0o755 if entry == 'directory' else 0o644)
    monkeypatch.setattr(u.os, 'fchmod', lambda *a: (_ for _ in ()).throw(PermissionError('private system detail')))
    expected = f'update check unavailable: cache directory not private ({cache.parent})'
    assert u.check(fetch=lambda: pytest.fail('no network on unrepairable cache'))['error'] == expected
    for command in ('version', 'update-check'):
        main(['--json', command]); result = capsys.readouterr()
        assert expected in result.out and not result.err and 'private system detail' not in result.out
        main([command, '--json']); result = capsys.readouterr()
        data = json.loads(result.out)
        assert (data['update'] if command == 'version' else data)['error'] == expected
        assert not result.err


def test_wrong_owner_is_not_chmodded(cache, monkeypatch):
    cache.parent.mkdir(mode=0o755); cache.parent.chmod(0o755)
    real_uid = os.getuid()
    monkeypatch.setattr(u.os, 'getuid', lambda: real_uid + 1)
    monkeypatch.setattr(u.os, 'fchmod', lambda *a: pytest.fail('must not change another owner'))
    assert u.check(fetch=lambda: pytest.fail('network'))['status'] == 'unavailable'
    assert cache.parent.stat().st_mode & 0o777 == 0o755


def test_old_announcement_cache_is_not_publication_evidence(cache):
    cache.parent.mkdir(mode=0o700)
    cache.write_text(json.dumps({'checked_at': 100000, 'latest': '0.99.0', 'status': 'checked'})); cache.chmod(0o600)
    result = u.check(fetch=lambda: pytest.fail('preserve the daily attempt budget'), now=100001)
    assert result['latest_version'] is None and result['upgrade'] is None


def test_doctor_includes_last_check_without_making_a_request(cache, monkeypatch, capsys):
    from contitext.cli import main
    u.check(fetch=lambda: '0.11.0', now=100000)
    monkeypatch.delenv('DATABASE_URL', raising=False)
    monkeypatch.delenv('CONTITEXT_TEST_DATABASE_URL', raising=False)
    monkeypatch.setattr(u, 'check', lambda **kw: pytest.fail('doctor must only read cached status'))
    with pytest.raises(SystemExit) as error:
        main(['--json', 'doctor'])
    assert error.value.code == 1
    report = json.loads(capsys.readouterr().out)
    assert report['version'] == __version__ and 'build_commit' in report and report['install_method']
    assert report['update']['status'] == 'update_available' and report['update']['checked_at'] == 100000
    assert report['update']['latest_version'] == '0.11.0'


def test_background_schedule_reserves_without_network_and_is_single_use(cache, monkeypatch):
    children = []
    monkeypatch.setattr(u.subprocess, 'Popen', lambda args, **kw: children.append((args,kw)))
    u.schedule(); u.schedule()
    assert len(children) == 1
    args, kwargs = children[0]
    assert args[:4] == [sys.executable, '-I', '-m', 'contitext.updates']
    assert kwargs['stdout'] == subprocess.DEVNULL and kwargs['stderr'] == subprocess.DEVNULL
    attempts = []
    def fetch(): attempts.append(True); return '0.11.0'
    u.check(fetch=fetch, reservation=args[-1]); u.check(fetch=fetch, reservation=args[-1])
    assert len(attempts) == 1


def test_release_transport_no_credentials_user_data_redirects_or_prereleases(cache, monkeypatch):
    actual = httpx.Client
    requests = []
    response = {'info': {'version': '0.99.0rc1'}, 'releases': {
        '0.10.0': [{'yanked': False, 'packagetype': 'sdist'}],
        '0.11.0': [{'yanked': False, 'packagetype': 'bdist_wheel'}],
        '0.12.0': [{'yanked': True, 'packagetype': 'sdist'}],
        '0.13.0': [], '0.14.0': [{'yanked': False, 'packagetype': 'unknown'}],
        '0.99.0rc1': [{'yanked': False, 'packagetype': 'sdist'}],
        '0.99.0-rc.1': [{'yanked': False, 'packagetype': 'sdist'}],
        '0.99.0\nrun-command': [{'yanked': False, 'packagetype': 'sdist'}]}}
    def handle(request):
        requests.append(request)
        return httpx.Response(200, json=response)
    def client(**kwargs):
        assert kwargs['trust_env'] is False and kwargs['follow_redirects'] is False
        return actual(**kwargs, transport=httpx.MockTransport(handle))
    monkeypatch.setattr(httpx, 'Client', client)
    monkeypatch.setenv('CONTITEXT_MCP_TOKEN','not-sent')
    monkeypatch.setenv('HTTPS_PROXY','http://not-used.invalid')
    assert u.fetch_release() == '0.11.0'
    assert str(requests[0].url) == u.URL and not requests[0].content
    assert requests[0].headers['user-agent'] == 'contitext/' + u.__version__
    assert requests[0].headers['accept'] == 'application/json'
    assert 'authorization' not in requests[0].headers and 'cookie' not in requests[0].headers
    response['releases']['0.11.0'][0]['yanked'] = True
    assert u.fetch_release() == '0.10.0'
    response['releases']['0.12.0'].append({'yanked': False, 'packagetype': 'bdist_wheel'})
    assert u.fetch_release() == '0.12.0'
    response['releases'] = {'1.0.0rc1': [{'yanked': False, 'packagetype': 'sdist'}], '1.0.0': []}
    with pytest.raises(ValueError): u.fetch_release()


def test_machine_output_does_not_schedule_or_print_notices(cache, monkeypatch, capsys):
    monkeypatch.setattr(u.sys.stdout, 'isatty', lambda: False)
    monkeypatch.setattr(u.subprocess, 'Popen', lambda *a, **kw: pytest.fail('background process'))
    u.interactive_notice()
    captured = capsys.readouterr()
    assert not captured.out and not captured.err


@pytest.mark.parametrize('setting,ci,expected', [
    (None, False, False), ('0', False, False), ('false', False, False),
    ('unexpected', False, False), ('1', False, True), ('true', False, True),
    ('ON', False, True), ('yes', False, True), ('1', True, False),
])
def test_background_monitoring_requires_explicit_opt_in(cache, monkeypatch, setting, ci, expected):
    import asyncio
    if setting is None:
        monkeypatch.delenv('CONTITEXT_UPDATE_CHECK')
    else:
        monkeypatch.setenv('CONTITEXT_UPDATE_CHECK', setting)
    if ci:
        monkeypatch.setenv('CI', 'true')
    calls = []
    async def run():
        observed = asyncio.Event()
        async def thread(function):
            assert function is u.check
            calls.append(True)
            observed.set()
        monkeypatch.setattr(asyncio, 'to_thread', thread)
        async with u.monitoring():
            if expected:
                await asyncio.wait_for(observed.wait(), 1)
            else:
                await asyncio.sleep(0)
        assert bool(calls) is expected
    asyncio.run(run())
    assert not cache.parent.exists()


def test_default_still_allows_explicit_cli_check(cache, monkeypatch):
    monkeypatch.delenv('CONTITEXT_UPDATE_CHECK')
    assert u.enabled() and not u.background_enabled()
    assert u.check(fetch=lambda: '99.0.0', now=100000)['status'] == 'update_available'


def test_explicit_background_choice_propagates_to_stdio_children(cache, monkeypatch):
    assert u.child_environment()['CONTITEXT_UPDATE_CHECK'] == '1'
    assert u.child_environment({'CONTITEXT_UPDATE_CHECK': '0'})['CONTITEXT_UPDATE_CHECK'] == '0'
    monkeypatch.delenv('CONTITEXT_UPDATE_CHECK')
    assert 'CONTITEXT_UPDATE_CHECK' not in u.child_environment()
