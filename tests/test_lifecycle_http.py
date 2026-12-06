"""Management is authenticated and instance-pinned on the public REST surface."""
from uuid import uuid4
from fastapi.testclient import TestClient
import pytest
from contitext.api import create_app
from contitext.credentials import DatabaseTokenStore
from contitext.service import ContextService
from contitext.lifecycle import LifecycleV1
from test_lifecycle import managed
from test_actors import actors, RESOURCE


def test_lifecycle_rest_denies_anonymous_and_agent_and_requires_revision(actors):
    ids,factory,repo,credential=actors
    identity,token=managed(actors)
    agent,_,agent_token=credential('agent')
    client=TestClient(create_app(service=ContextService(repo),token_store=DatabaseTokenStore(factory,resource=RESOURCE)))
    root='/v1/management/projects/team/project'
    assert client.get(root+'/lifecycle').status_code==401
    assert client.get(root+'/lifecycle',headers={'Authorization':'Bearer '+agent_token}).status_code==403
    headers={'Authorization':'Bearer '+token}
    preview=client.get(root+'/lifecycle',headers=headers)
    assert preview.status_code==200
    assert client.get(root+'/lifecycle',headers={**headers,'x-contitext-instance':str(uuid4())}).status_code==409
    state=preview.json()
    body={'operation_id':str(uuid4()),'expected_revision':state['lifecycle_revision'],
        'expected_membership_revision':state['membership_revision'],'expected_access_revision':state['access_revision'],'confirm':'team/project'}
    assert client.post(root+'/delete',headers=headers,json={**body,'confirm':'team/other'}).status_code==422
    result=client.post(root+'/delete',headers=headers,json=body)
    assert result.status_code==200
    assert client.post(root+'/delete',headers=headers,json=body).json()==result.json()
    assert client.get('/v1/projects',headers=headers).status_code==403
    _,_,context_token=credential('human')
    assert client.get('/v1/projects',headers={'Authorization':'Bearer '+context_token}).json()['projects'][0]['project_id']=='team/second'
    assert client.get('/v1/management/projects/lifecycle?trash=true',headers=headers).json()['projects'][0]['project_id']=='team/project'


def test_revoke_self_only_revokes_authenticated_key(actors):
    ids,factory,repo,credential=actors
    identity,_,token=credential('human')
    other,_,other_token=credential('other')
    client=TestClient(create_app(service=ContextService(repo),token_store=DatabaseTokenStore(factory,resource=RESOURCE)))
    route='/v1/management/credential/revoke-self'
    assert client.post(route,headers={'Authorization':'Bearer '+token},json={'credential_id':str(other.credential_id)}).status_code==422
    assert client.post(route,headers={'Authorization':'Bearer '+token}).status_code==200
    assert client.get('/v1/projects',headers={'Authorization':'Bearer '+token}).status_code==401
    assert client.get('/v1/projects',headers={'Authorization':'Bearer '+other_token}).status_code==200
