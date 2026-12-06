"""Stable contract review and trusted release-artifact gate regressions."""
import asyncio
import importlib.util
import json
from pathlib import Path
import pytest

ROOT=Path(__file__).resolve().parents[1]


def script(name):
    spec=importlib.util.spec_from_file_location(name,ROOT/'scripts'/(name+'.py'))
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    return module


def test_current_contract_matches_reviewed_snapshots():
    for name,value in script('contract_snapshots').documents().items():
        assert value==json.loads((ROOT/'tests/contracts'/name).read_text()),name


def test_snapshot_catches_a_changed_tool_schema(monkeypatch):
    from contitext.mcp_server import create_mcp_server
    module=script('contract_snapshots')
    original=module.documents()['mcp-tools.json']
    changed=json.loads(json.dumps(original));changed[0]['inputSchema']['properties']['invented']={'type':'string'}
    with pytest.raises(ValueError,match='mcp-tools.json'):
        module.verify(ROOT/'tests/contracts',{'mcp-tools.json':changed})
    assert len(original)==8
    assert not {'project_delete','workspace_delete','account_delete','project_purge'} & {tool['name'] for tool in original}


def test_snapshot_update_requires_changelog_in_same_change():
    module=script('check_contract_changes')
    with pytest.raises(ValueError):module.check(['tests/contracts/mcp-tools.json'])
    module.check(['tests/contracts/mcp-tools.json','CHANGELOG.md'])
    with pytest.raises(ValueError):module.check(['tests/contracts/mcp-tools.json','CHANGELOG.md'],False)


@pytest.mark.parametrize('paths,event,expected',[
    (['docs/project-lifecycle.md'],'pull_request',('true','false','false')),
    (['integrations/PROJECT-CONTEXT-PROTOCOL.md'],'pull_request',('false','false','false')),
    (['src/contitext/lifecycle.py'],'pull_request',('false','false','false')),
    (['src/contitext/migrations/versions/0013_lifecycle.py'],'pull_request',('false','false','true')),
    (['pyproject.toml'],'pull_request',('false','false','true')),
    (['src/contitext/lifecycle.py'],'push',('false','true','true')),
    (['README.md'],'push',('true','false','false')),
    ([], 'schedule',('false','true','true')),
])
def test_ci_path_scopes(paths,event,expected):
    result=script('ci_scope').scope(paths,event=event)
    assert tuple(result[k] for k in ('docs_only','full','heavy'))==expected
    matrix=json.loads(result['matrix'])['include']
    assert len(matrix)==(9 if expected[1]=='true' else 1)


def test_release_gate_rejects_pr_other_repository_branch_and_commit():
    module=script('release_gate');sha='a'*40
    run={'head_sha':sha,'conclusion':'success','status':'completed','event':'push','head_branch':'main',
        'path':'.github/workflows/ci.yml','head_repository':{'full_name':'contitext/contitext'}}
    assert module.trusted(run,'contitext/contitext',sha)
    for field,value in [('event','pull_request'),('conclusion','failure'),('head_sha','b'*40),('head_branch','feature'),
        ('path','.github/workflows/other.yml'),('head_repository',{'full_name':'someone/fork'})]:
        assert not module.trusted({**run,field:value},'contitext/contitext',sha)


def test_release_gate_checks_inventory_digest_and_attempt(tmp_path):
    module=script('release_gate');sha='a'*40
    (tmp_path/'dist').mkdir();(tmp_path/'candidate').mkdir()
    (tmp_path/'dist/a.whl').write_bytes(b'wheel')
    (tmp_path/'candidate/candidate.oci.tar').write_bytes(b'image')
    (tmp_path/'candidate/candidate.json').write_text(json.dumps({'revision':sha}))
    for arch in ('amd64','arm64'):(tmp_path/f'candidate/smoke-{arch}.json').write_text('{"ok":true}')
    gate=module.manifest(tmp_path,sha,42,2)
    module.verify(tmp_path,gate,sha,42,2)
    with pytest.raises(ValueError):module.verify(tmp_path,gate,sha,42,1)
    (tmp_path/'dist/a.whl').write_bytes(b'tampered')
    with pytest.raises(ValueError,match='checksum'):module.verify(tmp_path,gate,sha,42,2)


def test_single_punctuation_does_not_touch_arguments():
    from contitext.chat_commands import parse_chat_command
    value=parse_chat_command('contitext: search？ Project? --connection work\nKeep。  ')
    assert value['command']=='search' and value['args']=='Project? --connection work\nKeep。  '
    for token in ('status??','status?.','status。？','status？？','status...?'):
        assert parse_chat_command('contitext: '+token)['action']=='error'


def test_installed_workspace_route_rehearsal_matches_the_reviewed_surface():
    schema=script('contract_snapshots').documents()['rest-openapi.json']
    actual={path:set(methods) for path,methods in schema['paths'].items() if '/workspaces' in path}
    assert actual==script('check_public_api').WORKSPACE_ROUTES
