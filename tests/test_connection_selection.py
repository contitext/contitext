"""Default selection never redirects an existing route or grants instance privileges."""
import asyncio
from itertools import product
import json
from types import SimpleNamespace
from uuid import uuid4

import pytest

from contitext.cli import main
from contitext.connections import (enroll_transport, entry_for, list_connections, load_registry,
    resolve_selection, select_default, selected_for_cli)
from contitext.connection_presets import enroll_preset, is_official, official_definition
from contitext.resolution import ResolutionError
from contitext.routes import current, resolve, select
from test_connections import private_json
from test_routes import pair  # noqa: F401


def registry_with(tmp_path, monkeypatch, names=('personal', 'work')):
    registry=tmp_path/'connections.json'
    for name in names:
        identity={'verified':True,'instance_id':str(uuid4()),'principal_id':str(uuid4())}
        async def inspect(profile, timeout=5, identity=identity):return identity
        monkeypatch.setattr('contitext.connections.inspect_profile',inspect)
        asyncio.run(enroll_transport(registry,name,{'command':'/bin/true'},identity['instance_id'],identity['principal_id']))
    return registry


@pytest.mark.parametrize('count,explicit,route,default',[
    (count,explicit,route,default) for count in (0,1,2)
    for explicit,route,default in product((False,True), repeat=3)
    if count or not (explicit or route or default)])
def test_selection_precedence_matrix(tmp_path,monkeypatch,count,explicit,route,default):
    names=('personal','work')[:count]
    registry=registry_with(tmp_path,monkeypatch,names)
    if default:select_default(registry,names[-1])
    old={'identity':entry_for(registry,names[0])[2]['_contitext']} if route else None
    if count==0 or (count==2 and not(explicit or route or default)):
        with pytest.raises(ResolutionError,match='no connections yet' if count==0 else 'no default'):resolve_selection(registry)
        return
    chosen,source=resolve_selection(registry,names[-1] if explicit else None,old)
    expected='explicit' if explicit else 'route' if route else 'default' if default else 'sole'
    assert source==expected
    assert chosen[0]==(names[0] if expected=='route' else names[-1])
    args=SimpleNamespace(connections_file=registry,local_operator=False,connection=names[-1] if explicit else None)
    if count==2 and not(explicit or default):
        with pytest.raises(ResolutionError):selected_for_cli(args)
    else:
        assert selected_for_cli(args)[0]==names[-1]
        assert args.connection_source==('explicit' if explicit else 'default' if default else 'sole')
    assert current(registry,'new-chat')['route'] is None


def test_unknown_or_stale_choice_never_falls_through(tmp_path,monkeypatch):
    registry=registry_with(tmp_path,monkeypatch)
    select_default(registry,'work')
    with pytest.raises(ResolutionError):resolve_selection(registry,'missing')
    identity=entry_for(registry,'personal')[2]['_contitext']
    with pytest.raises(ResolutionError,match='route identity'):
        resolve_selection(registry,route={'identity':{**identity,'principal_id':str(uuid4())}})
    # An explicit selection wins; the switching helper separately fences old work.
    assert resolve_selection(registry,'work',{'identity':{**identity,'principal_id':str(uuid4())}})[1]=='explicit'


def test_defaults_route_metadata_and_all_listing_are_independent(pair,tmp_path,capsys):
    registry,personal,work=pair
    route=asyncio.run(select(registry,'private','chat','session','team/website','unbound'))['route']
    main(['--json', '--connections-file',str(registry),'connection','default','hosted'])
    assert json.loads(capsys.readouterr().out)['default']=='hosted'
    assert resolve(registry,'chat')['connection']=='private'
    assert resolve(registry,'chat','hosted')['selection_source']=='explicit'
    new=resolve(registry,'new-chat');assert new['connection']=='hosted' and new['notice']=='Using default connection hosted'
    shown=current(registry,'chat')
    assert shown['label']=='private · team/website' and shown['route']==route
    main(['--json', '--connections-file',str(registry),'project','list'])
    listed=json.loads(capsys.readouterr().out)
    assert listed['connection']=='hosted' and listed['projects'][0]['label']=='hosted · team/website'
    main(['--json', '--connections-file',str(registry),'project','list','--all'])
    groups=json.loads(capsys.readouterr().out)['connections']
    assert [g['connection'] for g in groups]==['hosted','private']
    assert all(g['status']=='ok' and len(g['projects'])==1 for g in groups)
    assert current(registry,'chat')['route']==route
    # One offline endpoint cannot hide a successful group or change the route.
    path=entry_for(registry,'hosted')[1]['profile']
    from pathlib import Path
    path=Path(path);doc=json.loads(path.read_text());doc['transport']['url']='http://127.0.0.1:1/mcp';private_json(path,doc)
    main(['--json', '--connections-file',str(registry),'project','list','--all'])
    groups=json.loads(capsys.readouterr().out)['connections']
    assert groups[0]['status']=='unavailable' and groups[1]['status']=='ok'
    assert groups[1]['projects'][0]['label']=='private · team/website'
    main(['--json', '--connections-file',str(registry),'connection','default','private'])
    assert json.loads(capsys.readouterr().out)['default']=='private'
    with pytest.raises(SystemExit):
        main(['--connections-file',str(registry),'connection','use','private'])
    main(['--json', '--connections-file',str(registry),'connection','default','--clear'])
    assert json.loads(capsys.readouterr().out)['default'] is None
    assert current(registry,'chat')['route']==route
    with pytest.raises(ResolutionError):resolve(registry,'new-chat')


@pytest.mark.parametrize('arguments',[
    ['connection','default'],['connection','default','personal','--clear'],
    ['project','list','--all','--connection','personal'],
    ['--local-operator','project','list','--all']])
def test_invalid_selection_cli_fails_without_writes(tmp_path,capsys,arguments):
    registry=tmp_path/'connections.json'
    with pytest.raises(SystemExit):main(['--connections-file',str(registry),*arguments])
    assert not registry.exists()


def test_official_preset_authenticated_pin_and_no_implicit_default(tmp_path,monkeypatch):
    definition=official_definition();assert definition['instance_id']
    registry=tmp_path/'connections.json';secret=private_json(tmp_path/'token.json',{'token':'ctx_test'})
    args=SimpleNamespace(name='my-account',credential_file=secret,expect_instance=None,expect_principal=None,timeout=5)
    principal=str(uuid4());observed=[]
    async def wrong(profile, timeout):
        observed.append(profile)
        return {'verified':True,'instance_id':str(uuid4()),'principal_id':principal}
    monkeypatch.setattr('contitext.connections.inspect_profile',wrong)
    with pytest.raises(ResolutionError,match='identity mismatch'):asyncio.run(enroll_preset(registry,args))
    assert not registry.exists()
    async def matching(profile, timeout):
        observed.append(profile)
        return {'verified':True,'instance_id':definition['instance_id'],'principal_id':principal}
    monkeypatch.setattr('contitext.connections.inspect_profile',matching)
    result=asyncio.run(enroll_preset(registry,args))
    assert result['official'] and result['account']==principal
    assert load_registry(registry)['default'] is None
    assert all(p['url']==definition['url'] and p['credential_file']==str(secret) for p in observed)
    count=len(observed)
    listed=list_connections(registry)['connections'][0]
    assert listed['official'] and listed['account']==principal and not listed['default']
    assert len(observed)==count  # Listing never contacts the preset or any endpoint.
    assert 'ctx_test' not in registry.read_text()
    args.name='other';args.expect_instance=str(uuid4())
    with pytest.raises(ResolutionError,match='cannot be overridden'):asyncio.run(enroll_preset(registry,args))


@pytest.mark.parametrize('hostname,identity,expected',[
    ('api.contitext.com',True,True),('lookalike.example',True,False),
    ('api.contitext.com',False,False),('lookalike.example',False,False)])
def test_official_label_requires_both_identity_and_hostname(hostname,identity,expected):
    definition=official_definition()
    profile={'url':'https://'+hostname+'/mcp','_contitext':{'instance_id':definition['instance_id'] if identity else str(uuid4())}}
    assert is_official(profile)==expected


def test_connection_names_can_start_with_digits_or_separators(tmp_path,monkeypatch):
    registry=registry_with(tmp_path,monkeypatch,('2-work','_personal','team-'))
    assert len(list_connections(registry)['connections'])==3
