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


def test_private_cache_rejects_symlinks_unsafe_permissions_and_corruption(cache, tmp_path):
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
    cache.unlink(); cache.parent.chmod(0o755)
    u.check(fetch=fetch)
    assert not attempts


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
    response = {'draft':False, 'prerelease':False, 'tag_name':'v0.11.0', 'html_url':'https://untrusted.invalid'}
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
    assert requests[0].headers['user-agent'] == 'contitext/' + __version__
    assert 'authorization' not in requests[0].headers and 'cookie' not in requests[0].headers
    response['prerelease'] = True
    with pytest.raises(ValueError): u.fetch_release()
    response['prerelease'] = False; response['tag_name'] = 'v0.11.0-rc.1'
    with pytest.raises(ValueError): u.fetch_release()
    response['tag_name'] = 'v0.11.0\nrun-command'
    with pytest.raises(ValueError): u.fetch_release()


def test_machine_output_does_not_schedule_or_print_notices(cache, monkeypatch, capsys):
    monkeypatch.setattr(u.sys.stdout, 'isatty', lambda: False)
    monkeypatch.setattr(u.subprocess, 'Popen', lambda *a, **kw: pytest.fail('background process'))
    u.interactive_notice()
    captured = capsys.readouterr()
    assert not captured.out and not captured.err
