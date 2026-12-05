"""Real HTTP import transport, shared authorization and background activation."""
import hashlib
import time
from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy import select

from contitext.models import CoreInstance, Project, ProjectImport
from contitext.packages import encoded, verified_package
from test_packages import event, package
from test_remote_mcp import remote, key
from test_imports import destination


def test_remote_import_authentication_pins_and_async_activation(remote, tmp_path):
    factory, operator, url = remote
    owner, token, credential = key(operator, 'one', url)
    path, report = package(tmp_path, [event(payload={'text':'x'*400000})])
    # Raise the workspace event limit for this explicit large-event test.
    from contitext.models import WorkspacePolicy
    with factory.begin() as session:
        policy = session.get(WorkspacePolicy, owner.workspace_id)
        policy.limits = {**policy.limits, 'max_event_bytes': 1048576}
        instance = str(session.get(CoreInstance, 1).instance_id)
    base = url.removesuffix('/mcp')+'/v1/imports'
    identifier = uuid4()
    request = {'import_id':str(identifier),'destination':'one/imported','manifest':report['manifest']}
    headers = {'Authorization':'Bearer '+token, 'x-contitext-instance':instance,'x-contitext-principal':str(owner.principal_id)}
    with httpx.Client(trust_env=False, timeout=10) as client:
        assert client.post(base,json=request).status_code == 401
        wrong = {**headers,'x-contitext-instance':str(uuid4())}
        assert client.post(base,json=request,headers=wrong).status_code == 409
        result = client.post(base,json=request,headers=headers)
        assert result.status_code == 200, result.text
        assert result.headers['x-contitext-instance'] == instance
        with verified_package(path) as (archive, _, __):
            raw = archive.read('events.jsonl')
        response = client.put(base+f'/{identifier}/batches/0',content=raw,headers={**headers,
            'Content-Type':'application/x-ndjson','X-Content-SHA256':hashlib.sha256(raw).hexdigest()})
        assert response.status_code == 200, response.text
        assert client.post(base+f'/{identifier}/finalize',headers=headers).status_code == 200
        result = client.post(base+f'/{identifier}/activate',headers=headers)
        assert result.status_code == 202, result.text
        deadline = time.monotonic()+10
        while time.monotonic()<deadline:
            result = client.get(base+f'/{identifier}',headers=headers)
            assert result.status_code == 200, result.text
            if result.json()['state'] != 'activating':
                break
            time.sleep(.05)
        assert result.json()['state'] == 'completed', result.text
        again = client.post(base,json=request,headers=headers)
        assert again.json()['state'] == 'completed'
        with factory() as session:
            assert session.scalar(select(Project).where(Project.slug=='imported')) is not None
            assert session.get(ProjectImport, identifier).activation_identity is None


def test_rest_uses_same_contract(destination, tmp_path):
    import json
    from fastapi.testclient import TestClient
    from contitext.api import create_app
    from contitext.auth import TokenStore
    from contitext.repository import Repository
    from contitext.service import ContextService
    service, owner, factory, _ = destination
    store = TokenStore.from_json(json.dumps({'test-token': {'principal_id':str(owner.principal_id), 'name':owner.name}}))
    app = create_app(service=ContextService(Repository(factory)), token_store=store)
    path, report = package(tmp_path)
    identifier = uuid4()
    headers = {'Authorization':'Bearer test-token'}
    with TestClient(app) as client:
        assert client.get('/v1/imports/'+str(identifier)).status_code == 401
        response = client.post('/v1/imports', json={'import_id':str(identifier), 'destination':'target/rest', 'manifest':report['manifest']}, headers=headers)
        assert response.status_code == 200, response.text
        with verified_package(path) as (archive, _, __):
            raw = archive.read('events.jsonl')
        assert client.put(f'/v1/imports/{identifier}/batches/0', content=raw, headers={**headers,
            'Content-Type':'application/x-ndjson','X-Content-SHA256':hashlib.sha256(raw).hexdigest()}).status_code == 200
        assert client.post(f'/v1/imports/{identifier}/finalize', headers=headers).status_code == 200
        assert client.post(f'/v1/imports/{identifier}/activate', headers=headers).status_code == 202
        deadline = time.monotonic()+5
        while time.monotonic()<deadline:
            result = client.get(f'/v1/imports/{identifier}', headers=headers).json()
            if result['state'] != 'activating':
                break
            time.sleep(.01)
        assert result['state'] == 'completed', result
        export = client.get('/v1/export/target/rest', headers=headers)
        assert export.status_code == 200, export.text
        assert export.json()['events'][0]['provenance'] == 'imported'
        assert set(export.json()['events'][0]['origin']) == {'source_instance_id','source_event_id','source_principal_id','source_provenance','source_authentication'}


def test_rejected_activation_never_publishes_a_worker_identity(destination, tmp_path):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from contitext.auth import PrincipalIdentity
    from contitext.import_http import install_rest
    from test_imports import stage
    service, owner, factory, _ = destination
    path, _ = package(tmp_path)
    identifier, _ = stage(service, owner, path)
    service.finalize(owner, identifier)
    class Worker:
        instance_id = 'test-worker'
        identities = []
        def submit(self, *args, **kwargs):
            self.identities.append(args)
    worker, app = Worker(), FastAPI()
    other = PrincipalIdentity(uuid4(), 'Other')
    install_rest(app, factory, lambda: other, worker)
    with TestClient(app) as client:
        response = client.post(f'/v1/imports/{identifier}/activate')
    assert response.status_code == 404
    assert worker.identities == []
    assert service.status(owner, identifier)['state']=='verified'
