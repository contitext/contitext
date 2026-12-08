"""Removal retires routes and preserves work without deleting shared secrets."""
import asyncio
import json
from types import SimpleNamespace
from uuid import uuid4
from pathlib import Path
import pytest
from contitext.connections import enroll_transport, entry_for, select_default, load_registry
from contitext.connection_removal import remove
from contitext.outbox import atomic_json
from contitext.routes import current, route_path
from contitext.resolution import ResolutionError, connection_key
from contitext.undeliverable import register, move, report
from contitext.lifecycle_cli import confirm_exact


def fixture(tmp_path, monkeypatch, *, shared=False):
    tmp_path.chmod(0o700)
    identity={'instance_id':str(uuid4()),'principal_id':str(uuid4()),'verified':True}
    async def inspect(*args,**kwargs):return identity
    monkeypatch.setattr('contitext.connections.inspect_profile',inspect)
    monkeypatch.setattr('contitext.connection_removal.inspect_profile',inspect)
    calls=[]
    def request(self,*args,**kwargs):calls.append(args);return {'revoked':True}
    monkeypatch.setattr('contitext.lifecycle_cli.Remote.request',request)
    token=tmp_path/'token.json';atomic_json(token,{'token':'ctx_'+'a'*48})
    registry=tmp_path/'connections.json'
    transport={'url':'https://test.example/mcp','credential_file':str(token)}
    asyncio.run(enroll_transport(registry,'personal',transport,identity['instance_id'],identity['principal_id']))
    if shared:asyncio.run(enroll_transport(registry,'work',transport,identity['instance_id'],identity['principal_id']))
    select_default(registry,'personal')
    profile=entry_for(registry,'personal')[2]
    binding={'scope_id':'scope','session_id':'session','project_id':'team/project','principal_id':identity['principal_id'],'updated_at':'2026-12-05T00:00:00+00:00'}
    route={'version':1,'scope_id':'scope','revision':str(uuid4()),'identity':profile['_contitext'], 'profile':profile['_contitext_path'],'binding':binding}
    atomic_json(route_path(tmp_path/'.contitext-routes','scope',create=True),route)
    state=tmp_path/'state';state.mkdir(mode=0o700)
    register(profile,state)
    candidate={'version':1,'connection':connection_key(profile),'binding':binding,'request':{'payload':{'text':'work'},'idempotency_key':'unchanged'}}
    atomic_json(state/'item.pending.json',candidate)
    args=SimpleNamespace(connections_file=registry,name='personal',dry_run=False,confirm='personal',state_dir=[],remove_credential_file=True)
    return args,profile,state,candidate,calls,token


def test_remove_revokes_retires_route_clears_default_and_preserves_pending_bytes(tmp_path,monkeypatch):
    args,profile,state,candidate,calls,token=fixture(tmp_path,monkeypatch)
    raw=(state/'item.pending.json').read_bytes()
    result=remove(args)
    assert result['credential_revoked'] and len(calls)==1
    assert not load_registry(args.connections_file)['connections']
    assert load_registry(args.connections_file)['default'] is None
    assert current(args.connections_file,'scope')['state']=='removed'
    assert not token.exists() and not Path(profile['_contitext_path']).exists()
    assert (state/'undeliverable/item.pending.json').read_bytes()==raw
    assert report(state)['reasons']=={'connection_removed':1}


def test_shared_credential_is_not_revoked_or_deleted(tmp_path,monkeypatch):
    args,profile,state,candidate,calls,token=fixture(tmp_path,monkeypatch,shared=True)
    result=remove(args)
    assert not result['credential_revoked'] and not calls and token.exists()
    assert 'work' in load_registry(args.connections_file)['connections']
    assert any('shared' in warning for warning in result['warnings'])


def test_offline_removal_warns_and_dry_run_changes_nothing(tmp_path,monkeypatch):
    args,profile,state,candidate,calls,token=fixture(tmp_path,monkeypatch)
    args.dry_run=True
    assert remove(args)['server_data_deleted'] is False
    assert current(args.connections_file,'scope')['state']=='selected' and not calls
    args.dry_run=False
    async def unavailable(*a,**k):raise ResolutionError('offline')
    monkeypatch.setattr('contitext.connection_removal.inspect_profile',unavailable)
    monkeypatch.setattr('contitext.connection_removal.credential_rejected',lambda profile:False)
    result=remove(args)
    assert not result['credential_revoked']
    assert any('could not be reached' in warning and 'may still be valid' in warning for warning in result['warnings'])


def test_already_revoked_credential_is_not_reported_as_still_valid(tmp_path,monkeypatch):
    args,profile,state,candidate,calls,token=fixture(tmp_path,monkeypatch)
    async def rejected(*a,**k):raise ResolutionError('cannot verify connection identity')
    monkeypatch.setattr('contitext.connection_removal.inspect_profile',rejected)
    monkeypatch.setattr('contitext.connection_removal.credential_rejected',lambda profile:True)
    result=remove(args)
    assert result['removed'] and not result['credential_revoked'] and not calls
    assert any('no longer accepts this credential' in warning for warning in result['warnings'])
    assert not any('valid until expiry' in warning for warning in result['warnings'])


def test_credential_rejected_only_on_401(monkeypatch,tmp_path):
    import httpx
    from contitext.connection_removal import credential_rejected
    token=tmp_path/'token.json';tmp_path.chmod(0o700);atomic_json(token,{'token':'ctx_'+'a'*48})
    profile={'url':'https://test.example/mcp','credential_file':str(token)}
    real=httpx.Client
    for status,expected in ((401,True),(200,False),(503,False)):
        transport=httpx.MockTransport(lambda request,status=status:httpx.Response(status))
        monkeypatch.setattr(httpx,'Client',lambda **kw:real(transport=transport,**kw))
        assert credential_rejected(profile) is expected
    def offline(request):raise httpx.ConnectError('down')
    monkeypatch.setattr(httpx,'Client',lambda **kw:real(transport=httpx.MockTransport(offline),**kw))
    assert credential_rejected(profile) is False


@pytest.mark.parametrize('damage', ['missing', 'malformed', 'not_private'])
def test_unavailable_local_credential_does_not_block_removal(tmp_path, monkeypatch, damage):
    args, profile, state, candidate, calls, token = fixture(tmp_path, monkeypatch)
    if damage == 'missing':
        token.unlink()
    elif damage == 'malformed':
        token.write_text('{broken')
    else:
        token.chmod(0o644)
    result = remove(args)
    assert result['removed'] and not result['credential_revoked'] and not calls
    assert not load_registry(args.connections_file)['connections']
    assert load_registry(args.connections_file)['default'] is None
    assert current(args.connections_file, 'scope')['state'] == 'removed'
    assert report(state)['count'] == 1
    assert token.exists() is (damage != 'missing')
    assert any('server credential may remain valid until expiry' in value for value in result['warnings'])


def test_unreadable_other_credential_preserves_potentially_shared_secret(tmp_path, monkeypatch):
    args, profile, state, candidate, calls, token = fixture(tmp_path, monkeypatch, shared=True)
    _, other_entry, _ = entry_for(args.connections_file, 'work')
    other_path = Path(other_entry['profile'])
    other = json.loads(other_path.read_text())
    other['transport']['credential_file'] = str(tmp_path / 'missing-key.json')
    atomic_json(other_path, other)
    result = remove(args)
    assert result['removed'] and not result['credential_revoked'] and not calls
    assert token.exists() and 'work' in load_registry(args.connections_file)['connections']
    assert any('could not be verified' in value for value in result['warnings'])


def test_credential_disappearing_after_revocation_does_not_report_failed_removal(tmp_path, monkeypatch):
    args, profile, state, candidate, calls, token = fixture(tmp_path, monkeypatch)
    def revoke(*args, **kwargs):
        token.unlink()
        return {'revoked': True}
    monkeypatch.setattr('contitext.lifecycle_cli.Remote.request', revoke)
    result = remove(args)
    assert result['removed'] and result['credential_revoked']
    assert current(args.connections_file, 'scope')['state'] == 'removed'


def test_non_tty_and_wrong_confirmation_refuse(monkeypatch):
    monkeypatch.setattr('sys.stdin.isatty',lambda:False)
    with pytest.raises(ResolutionError):confirm_exact('team/project')
    with pytest.raises(ResolutionError):confirm_exact('team/project','team/other')
    assert confirm_exact('team/project','team/project')=='team/project'
    with pytest.raises(ResolutionError,match='--purge-confirm team/project'):
        confirm_exact('team/project',option='--purge-confirm')


def test_quarantine_does_not_touch_other_targets_or_rewrite_requests(tmp_path):
    tmp_path.chmod(0o700)
    original={'version':1,'connection':'origin','binding':{'scope_id':'scope','project_id':'team/project'},'request':{'idempotency_key':'key','payload':{'text':'keep'}}}
    atomic_json(tmp_path/'one.pending.json',original)
    atomic_json(tmp_path/'two.pending.json',{**original,'connection':'another'})
    assert move(tmp_path,key='origin',reason='project_deleted')==1
    assert (tmp_path/'two.pending.json').exists()
    assert json.loads((tmp_path/'undeliverable/one.pending.json').read_text())==original
    assert move(tmp_path,key='origin',reason='project_deleted')==0


def test_new_route_during_confirmation_requires_new_preview(tmp_path, monkeypatch):
    args,profile,state,candidate,calls,token=fixture(tmp_path,monkeypatch)
    def confirm(*a, **kw):
        path=route_path(tmp_path/'.contitext-routes','scope',create=False)
        value=json.loads(path.read_text());value['scope_id']='new-scope';value['binding']['scope_id']='new-scope'
        atomic_json(route_path(tmp_path/'.contitext-routes','new-scope',create=True),value)
    monkeypatch.setattr('contitext.connection_removal.confirm_exact',confirm)
    with pytest.raises(ResolutionError,match='routes changed'):remove(args)
    assert not calls and token.exists()
    assert 'personal' in load_registry(args.connections_file)['connections']


def test_existing_connector_reports_removed_before_trying_remote_recovery(tmp_path,monkeypatch):
    from contitext.connector import Connector
    args,profile,state,candidate,calls,token=fixture(tmp_path,monkeypatch)
    connector=Connector(profile)
    remove(args)
    for name,arguments in [('project_current',{'scope_id':'scope'}),('project_list',{})]:
        result=asyncio.run(connector.call(name,arguments))
        body=json.loads(result.content[0].text)
        assert body['code']=='connection_removed' and body['retryable'] is False
        assert body['outcome']=='not_sent'
    assert connector.code=='connection_removed'
