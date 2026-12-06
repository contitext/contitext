"""Database acceptance for create-only package imports and authorization."""
from datetime import timedelta
import hashlib
from uuid import UUID, uuid4

import pytest
from sqlalchemy import create_engine, delete, func, select, text
from sqlalchemy.orm import sessionmaker

from contitext.auth import GrantDeniedError, PrincipalIdentity, ProjectNotFoundError
from contitext.imports import ImportConflict, ImportService, expire_imports, mapped_id
from contitext.models import (ContextEvent, ContextEventOrigin, CoreInstance, OperationAudit,
    Principal, Project, ProjectImport, ProjectImportBatch, Workspace, WorkspaceMember, WorkspacePolicy)
from contitext.packages import PackageError, encoded, verified_package
from test_packages import event, package


@pytest.fixture
def destination(migrated_database_url):
    engine = create_engine(migrated_database_url)
    factory = sessionmaker(engine, expire_on_commit=False)
    owner, workspace = uuid4(), uuid4()
    with factory.begin() as session:
        session.add(Principal(id=owner, name='Owner'))
        session.add(Workspace(id=workspace, slug='target', display_name='Destination'))
        session.flush()
        session.add(WorkspaceMember(workspace_id=workspace, principal_id=owner, role='owner'))
    yield ImportService(factory), PrincipalIdentity(owner, 'Owner'), factory, workspace
    engine.dispose()


def stage(service, owner, path, target='target/launch', import_id=None):
    import_id = import_id or uuid4()
    with verified_package(path) as (archive, manifest, _):
        created = service.create(owner, import_id, target, manifest)
        raw = archive.read('events.jsonl')
        if raw:
            service.upload(owner, import_id, 0, raw, hashlib.sha256(raw).hexdigest())
    return import_id, created


def test_complete_preserves_history_and_hides_staging(destination, tmp_path):
    service, owner, factory, workspace = destination
    path, report = package(tmp_path, [event(), event(2, event_kind='checkpoint', payload={'summary': 'latest'})])
    identifier, created = stage(service, owner, path)
    assert created['state'] == 'staging'
    with factory() as session:
        assert session.scalar(select(func.count()).select_from(Project)) == 0
    verified = service.finalize(owner, identifier)
    assert verified['mapping_mode'] == 'preserved'
    assert service.queue(owner, identifier)['state'] == 'activating'
    activated = service.activate(owner, identifier)
    assert activated['state'] == 'completed'
    assert activated['report']['activated']['content_sha256'] == report['manifest']['events']['content_sha256']
    assert activated['report']['context']['status']['event_id'] == str(UUID(int=2))
    with factory() as session:
        events = list(session.scalars(select(ContextEvent).order_by(ContextEvent.event_id)))
        assert [e.principal_id for e in events] == [owner.principal_id] * 2
        assert all(e.authentication is None for e in events)
        assert session.get(CoreInstance, 1).imports_completed
        assert session.scalar(select(func.count()).select_from(ContextEventOrigin)) == 2
        assert session.scalar(select(func.count()).select_from(ProjectImportBatch)) == 0
        assert list(session.scalars(select(OperationAudit.operation).where(OperationAudit.import_id == identifier).order_by(OperationAudit.created_at))) == [
            'project_import_create', 'project_import_finalize', 'project_import_activate']
    assert service.activate(owner, identifier) == activated
    # Operators must report the same storage that import and write quotas charge.
    from contitext.operator_v1 import OperatorV1, WorkspaceRequest
    operator = OperatorV1(factory, allowed_actors=frozenset({'test'}))
    usage = operator.usage(WorkspaceRequest(actor='test', operation_id='usage',
        workspace_id=workspace, owner_principal_id=owner.principal_id))
    assert usage['storage_bytes'] == activated['report']['activated']['stored_bytes']
    assert usage['projects'] == 1 and usage['events'] == 2
    with pytest.raises(ImportConflict, match='completed'):
        service.abort(owner, identifier)


def test_remap_preserves_equal_timestamp_order_and_references(destination, tmp_path):
    service, owner, factory, _ = destination
    events = [event(1, event_kind='question'), event(2, event_metadata={'resolves': str(UUID(int=1))}),
              event(3, event_kind='checkpoint'), event(4, event_kind='checkpoint')]
    path, _ = package(tmp_path, events)
    first, _ = stage(service, owner, path)
    service.finalize(owner, first)
    service.activate(owner, first)
    second, _ = stage(service, owner, path, 'target/again')
    assert service.finalize(owner, second)['mapping_mode'] == 'ordinal-v1'
    result = service.activate(owner, second)
    with factory() as session:
        item = session.get(ProjectImport, second)
        project = session.scalar(select(Project).where(Project.slug == 'again'))
        rows = list(session.scalars(select(ContextEvent).where(ContextEvent.project_id == project.id).order_by(ContextEvent.created_at, ContextEvent.event_id)))
        assert [e.event_id for e in rows] == [mapped_id(item.mapping_prefix, i) for i in range(1, 5)]
        assert rows[1].event_metadata['resolves'] == str(rows[0].event_id)
        assert result['report']['context']['status']['source_event_id'] == str(UUID(int=4))
        assert session.scalar(select(func.count()).select_from(ContextEvent)) == 8


def test_create_retry_preview_and_batch_retry(destination, tmp_path):
    service, owner, factory, _ = destination
    path, report = package(tmp_path)
    manifest = report['manifest']
    identifier = uuid4()
    assert service.create(owner, identifier, 'target/launch', manifest, dry_run=True)['dry_run']
    with factory() as session:
        assert session.scalar(select(func.count()).select_from(ProjectImport)) == 0
    first, created = stage(service, owner, path, import_id=identifier)
    retried = service.create(owner, identifier, 'target/launch', manifest)
    assert retried['next_sequence'] == 1
    with pytest.raises(ImportConflict, match='different request'):
        service.create(owner, identifier, 'target/changed', manifest)
    with pytest.raises(ImportConflict, match='active import'):
        service.create(owner, uuid4(), 'target/other', manifest)
    with verified_package(path) as (archive, _, __):
        raw = archive.read('events.jsonl')
    assert service.upload(owner, identifier, 0, raw, hashlib.sha256(raw).hexdigest()) == retried
    with pytest.raises(PackageError, match='hash'):
        service.upload(owner, identifier, 0, raw, '0' * 64)
    changed = raw.replace(b'History', b'history')
    with pytest.raises(ImportConflict, match='different data'):
        service.upload(owner, identifier, 0, changed, hashlib.sha256(changed).hexdigest())


@pytest.mark.parametrize('role,kind', [('member', 'human'), ('owner', 'agent'), ('owner', 'service_account')])
def test_nonowner_and_delegated_actor_denied(destination, tmp_path, role, kind):
    service, owner, factory, workspace = destination
    with factory.begin() as session:
        session.get(Principal, owner.principal_id).actor_kind = kind
        session.get(WorkspaceMember, (workspace, owner.principal_id)).role = role
    _, report = package(tmp_path)
    with pytest.raises((GrantDeniedError, ProjectNotFoundError)):
        service.create(owner, uuid4(), 'target/launch', report['manifest'])


def test_suspension_revocation_abort_and_expiry(destination, tmp_path):
    service, owner, factory, workspace = destination
    path, report = package(tmp_path)
    identifier, _ = stage(service, owner, path)
    service.finalize(owner, identifier)
    with factory.begin() as session:
        session.add(WorkspacePolicy(workspace_id=workspace, limits={}, suspended_at=func.clock_timestamp()))
    with pytest.raises(GrantDeniedError, match='suspended'):
        service.activate(owner, identifier)
    with factory.begin() as session:
        session.get(WorkspacePolicy, workspace).suspended_at = None
        session.get(WorkspaceMember, (workspace, owner.principal_id)).role = 'member'
    with pytest.raises(ProjectNotFoundError):
        service.activate(owner, identifier)
    with factory.begin() as session:
        session.get(WorkspaceMember, (workspace, owner.principal_id)).role = 'owner'
        session.get(ProjectImport, identifier).last_progress_at = func.clock_timestamp() - timedelta(days=8)
    with pytest.raises(ImportConflict, match='expired'):
        service.activate(owner, identifier)
    second = service.create(owner, uuid4(), 'target/new', report['manifest'])
    with factory() as session:
        assert session.get(ProjectImport, identifier).state == 'expired'
        assert session.scalar(select(func.count()).select_from(ProjectImportBatch)) == 0
    assert service.abort(owner, UUID(second['import_id']))['state'] == 'aborted'


def test_large_fragment_resume_and_corruption(destination, tmp_path):
    service, owner, factory, workspace = destination
    with factory.begin() as session:
        session.add(WorkspacePolicy(workspace_id=workspace, limits={'max_event_bytes':2097152, 'max_storage_bytes':4194304}))
    path, report = package(tmp_path, [event(payload={'text': 'x' * 1100000})])
    identifier = uuid4()
    service.create(owner, identifier, 'target/large', report['manifest'])
    with verified_package(path) as (archive, _, __):
        raw = archive.read('events.jsonl').decode()
    offset = 0
    for sequence, chunk in enumerate([raw[:600000], raw[600000:]]):
        body = encoded(dict(event_id=str(UUID(int=1)), offset=offset, text=chunk, complete=offset+len(chunk)==len(raw)))
        service.upload(owner, identifier, sequence, body, hashlib.sha256(body).hexdigest(), encoding='fragment')
        offset += len(chunk)
    service.finalize(owner, identifier)
    assert service.activate(owner, identifier)['state'] == 'completed'


def test_activation_rollback_on_digest_and_no_disclosure(destination, tmp_path, monkeypatch):
    service, owner, factory, workspace = destination
    path, report = package(tmp_path)
    identifier, _ = stage(service, owner, path)
    service.finalize(owner, identifier)
    import contitext.imports as imports
    monkeypatch.setattr(imports, 'content_line', lambda *args, **kwargs: b'corrupt\n')
    with pytest.raises(PackageError, match='digest'):
        service.activate(owner, identifier)
    with factory() as session:
        assert session.scalar(select(func.count()).select_from(Project)) == 0
        assert session.scalar(select(func.count()).select_from(ContextEvent)) == 0
        assert session.get(ProjectImport, identifier).state == 'verified'
    with pytest.raises(ProjectNotFoundError, match='import not found'):
        service.status(PrincipalIdentity(uuid4(), 'Other'), identifier)


def test_export_reimport_preserves_earliest_origin_and_context(destination, tmp_path):
    from contitext.portable import export_project
    from contitext.package_source import prepare
    from contitext.packages import write_package
    from contitext.repository import Repository
    service, owner, factory, _ = destination
    events = [event(1, event_kind='decision', event_metadata={'task_id':'task', 'candidate':False}),
              event(2, event_kind='decision', event_metadata={'task_id':'task', 'supersedes':str(UUID(int=1))}),
              event(3, event_kind='checkpoint', payload={'summary':'latest'}),
              event(4, event_kind='handoff', payload={'summary':'handoff', 'next_action':'continue'})]
    path, report = package(tmp_path, events)
    first, _ = stage(service, owner, path)
    service.finalize(owner, first)
    service.activate(owner, first)
    with factory() as session:
        instance = str(session.get(CoreInstance,1).instance_id)
    fetch = lambda reference, cursor: export_project(factory, owner, reference, cursor=cursor, limit=1)
    source, high, stream = prepare(fetch, 'target/launch', instance)
    back = tmp_path/'back.ctxpkg'
    exported = write_package(back, source, stream, high_water=high, producer_version='0.11.0')
    assert exported['manifest']['events']['content_sha256'] == report['manifest']['events']['content_sha256']
    second, _ = stage(service, owner, back, 'target/again')
    service.finalize(owner, second)
    service.activate(owner, second)
    page = export_project(factory, owner, 'target/again')
    assert all(e['provenance']=='imported' for e in page['events'])
    assert [e['origin']['source_event_id'] for e in page['events']] == [e['event_id'] for e in events]
    assert all(e['origin']['source_instance_id']==report['manifest']['source']['instance_id'] for e in page['events'])
    context = Repository(factory).get_context(owner, 'target/again')
    assert context.status.payload == {'summary':'latest'}
    assert context.latest_handoff.payload['summary'] == 'handoff'
    assert len(context.recent_decisions) == 1
    assert context.status.provenance == 'imported'
    assert context.status.authentication is None


@pytest.mark.parametrize('reimport', [False, True])
def test_search_preserves_imported_origins_with_pagination(destination, tmp_path, reimport):
    from contitext.package_source import prepare
    from contitext.packages import write_package
    from contitext.portable import export_project
    from contitext.repository import Repository

    service, owner, factory, _ = destination
    path, _ = package(tmp_path, [event(i, event_kind='handoff',
        payload={'summary': 'searchable history', 'next_action': 'continue'}) for i in (1, 2)])
    identifier, _ = stage(service, owner, path)
    service.finalize(owner, identifier)
    service.activate(owner, identifier)
    reference = 'target/launch'
    if reimport:
        with factory() as session:
            instance = str(session.get(CoreInstance, 1).instance_id)
        source, high, stream = prepare(lambda ref, cursor: export_project(factory, owner, ref, cursor=cursor), reference, instance)
        back = tmp_path / 'search-roundtrip.ctxpkg'
        write_package(back, source, stream, high_water=high, producer_version='0.11.0')
        reference = 'target/again'
        identifier, _ = stage(service, owner, back, reference)
        service.finalize(owner, identifier)
        service.activate(owner, identifier)

    exported = export_project(factory, owner, reference)['events']
    expected = {item['event_id']: item['origin'] for item in exported}
    repo = Repository(factory)
    first = repo.search_context(owner, reference, 'searchable', limit=1)
    assert first.total_count == 2 and first.next_cursor
    second = repo.search_context(owner, reference, 'searchable', limit=1, cursor=first.next_cursor)
    assert second.total_count == 2 and second.next_cursor is None
    results = first.results + second.results
    assert [str(item.event.event_id) for item in results] == [item['event_id'] for item in reversed(exported)]
    for item in results:
        assert item.event.provenance == 'imported'
        assert item.event.authentication is None
        assert item.event.origin.model_dump(mode='json') == expected[str(item.event.event_id)]
        assert set(item.event.origin.model_dump()) == {'source_instance_id', 'source_event_id',
            'source_principal_id', 'source_provenance', 'source_authentication'}
    assert results[0].event == repo.get_context(owner, reference).latest_handoff

    # Both MCP representations must carry the same server-derived attribution.
    import asyncio
    import json
    from contitext.mcp_server import create_mcp_server
    from contitext.service import ContextService
    content, structured = asyncio.run(create_mcp_server(ContextService(repo), owner).call_tool(
        'context_search', {'project_id': reference, 'query': 'searchable', 'limit': 1}))
    assert structured['results'][0]['event'] == results[0].event.model_dump(mode='json')
    assert json.loads(content[0].text) == structured


@pytest.mark.parametrize('change', ['revoked', 'resource'])
def test_background_restart_revalidates_database_credential(destination, tmp_path, change):
    from contitext.credentials import issue, revoke
    from contitext.auth import credential_identity
    from contitext.import_worker import ImportWorker
    from datetime import datetime, timezone
    service, owner, factory, workspace = destination
    with factory.begin() as session:
        credential, _ = issue(session, owner.principal_id, 'import', workspace_ids={workspace},
            operations={'project_import'}, resource='https://original.example/mcp',
            expires_at=datetime.now(timezone.utc)+timedelta(hours=1))
        identity = credential_identity(session.get(Principal, owner.principal_id), credential, resource='https://original.example/mcp')
        credential_id = credential.id
    path, _ = package(tmp_path)
    identifier, _ = stage(service, identity, path)
    service.finalize(identity, identifier)
    service.queue(identity, identifier)
    # A new worker has no in-memory credential cache, yet can revalidate the DB grant.
    ImportWorker(factory).run_once()
    assert service.status(owner, identifier)['state'] == 'completed'
    second, _ = stage(service, identity, path, 'target/revoked')
    service.finalize(identity, second)
    service.queue(identity, second)
    with factory.begin() as session:
        if change == 'revoked':
            revoke(session, credential_id)
        else:
            from contitext.models import Credential
            session.get(Credential, credential_id).resource='https://different.example/mcp'
    ImportWorker(factory).run_once()
    assert service.status(owner, second)['state'] == 'verified'
    assert service.status(owner, second)['last_error']=='import_authority_revoked'
    with factory() as session:
        assert session.scalar(select(Project).where(Project.slug=='revoked')) is None


def test_config_job_after_restart_needs_fresh_authentication(destination, tmp_path):
    from contitext.import_worker import ImportWorker
    service, owner, factory, _ = destination
    path, _ = package(tmp_path)
    identifier, _ = stage(service, owner, path)
    service.finalize(owner, identifier)
    service.queue(owner, identifier)
    with factory.begin() as session:
        session.get(ProjectImport, identifier).updated_at = func.clock_timestamp() - timedelta(seconds=6)
    worker = ImportWorker(factory)
    worker.run_once()
    status = service.status(owner, identifier)
    assert status['state'] == 'verified' and status['last_error']=='reauthentication_required'
    worker.submit(owner, identifier)
    service.queue(owner, identifier)
    worker.run_once()
    assert service.status(owner, identifier)['state']=='completed'


def test_policy_rejection_has_no_partial_project_and_lists_large_events(destination, tmp_path):
    service, owner, factory, workspace = destination
    path, report = package(tmp_path)
    identifier, _ = stage(service, owner, path)
    # Raw event fits but destination origin/storage overhead does not.
    with factory.begin() as session:
        session.add(WorkspacePolicy(workspace_id=workspace, limits={'max_event_bytes': report['manifest']['events']['max_event_bytes']+1}))
    with pytest.raises(ImportConflict, match=str(UUID(int=1))):
        service.finalize(owner, identifier)
    with factory() as session:
        assert session.scalar(select(func.count()).select_from(Project))==0
        assert session.get(ProjectImport, identifier).state=='staging'


def test_invalid_batches_consume_rate_budget(destination, tmp_path):
    from contitext.limits import ResourceLimitError
    service, owner, factory, workspace = destination
    path, _ = package(tmp_path)
    identifier, _ = stage(service, owner, path)
    with factory.begin() as session:
        session.add(WorkspacePolicy(workspace_id=workspace, limits={'requests_per_minute':2}))
    for _ in range(2):
        with pytest.raises(PackageError):
            service.upload(owner, identifier, 1, b'bad', 'wrong')
    with pytest.raises(ResourceLimitError, match='rate_limit'):
        service.upload(owner, identifier, 1, b'bad', 'wrong')


def test_purge_removes_staging_and_origins_but_downgrade_boundary_survives(destination, tmp_path):
    from alembic import command
    from test_migrations import alembic_config
    service, owner, factory, workspace = destination
    path, _ = package(tmp_path)
    identifier, _ = stage(service, owner, path)
    service.finalize(owner, identifier)
    service.activate(owner, identifier)
    second, _ = stage(service, owner, path, 'target/pending')
    with factory.begin() as session:
        session.execute(delete(Project).where(Project.workspace_id==workspace))
        session.execute(delete(Workspace).where(Workspace.id==workspace))
    with factory() as session:
        for model in (ProjectImport, ProjectImportBatch, ContextEventOrigin, ContextEvent):
            assert session.scalar(select(func.count()).select_from(model))==0
    with pytest.raises(RuntimeError, match='completed project import history|lifecycle purge or erasure'):
        command.downgrade(alembic_config(), '0011_authorized_sharing')


def test_runtime_role_can_import_but_cannot_reset_downgrade_marker(destination, tmp_path, migrated_database_url):
    from sqlalchemy.engine import make_url
    from sqlalchemy.exc import DBAPIError
    from contitext.database_roles import grant_runtime_access, require_runtime_role
    service, owner, factory, _ = destination
    role = 'import_runtime_'+uuid4().hex[:12]
    admin = factory.kw['bind']
    runtime = None
    with admin.begin() as connection:
        connection.execute(text(f"CREATE ROLE {role} LOGIN PASSWORD 'synthetic-only' NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT"))
        grant_runtime_access(connection, role)
    try:
        runtime = create_engine(make_url(migrated_database_url).set(username=role, password='synthetic-only'))
        require_runtime_role(runtime)
        restricted = ImportService(sessionmaker(runtime, expire_on_commit=False))
        path, _ = package(tmp_path)
        identifier, _ = stage(restricted, owner, path)
        restricted.finalize(owner, identifier)
        assert restricted.activate(owner, identifier)['state']=='completed'
        for command in ('UPDATE core_instance SET imports_completed=false', 'DELETE FROM context_event_origins', 'DELETE FROM operation_audit'):
            with runtime.begin() as connection:
                with pytest.raises(DBAPIError):
                    connection.execute(text(command))
    finally:
        if runtime is not None:
            runtime.dispose()
        with admin.begin() as connection:
            connection.execute(text(f'DROP OWNED BY {role}'))
            connection.execute(text(f'DROP ROLE {role}'))


def test_collaboration_import_requires_explicit_human_grant(destination, tmp_path):
    from datetime import datetime, timezone
    from contitext.credentials import issue, DatabaseTokenStore
    service, owner, factory, workspace = destination
    resource = 'https://example.test/mcp'
    with factory.begin() as session:
        session.get(Principal, owner.principal_id).actor_kind='human'
        session.get(Workspace, workspace).authorization_policy='collaboration-v1'
        credential, token = issue(session, owner.principal_id, 'import', resource=resource,
            workspace_ids={workspace}, operations={'project_import'}, authorization_policy='collaboration-v1',
            expires_at=datetime.now(timezone.utc)+timedelta(hours=1))
        credential_id = credential.id
    identity = DatabaseTokenStore(factory, resource=resource).resolve(token)
    path, report = package(tmp_path)
    with pytest.raises(GrantDeniedError):
        service.create(owner, uuid4(), 'target/legacy-denied', report['manifest'])
    identifier, _ = stage(service, identity, path)
    service.finalize(identity, identifier)
    # Revision changes invalidate a previously resolved identity before activation.
    with factory.begin() as session:
        session.get(Principal, owner.principal_id).classification_revision=uuid4()
    with pytest.raises(GrantDeniedError):
        service.activate(identity, identifier)
    with factory() as session:
        assert session.scalar(select(func.count()).select_from(Project))==0


def test_concurrent_creates_reserve_only_one_import(destination, tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    service, owner, factory, _ = destination
    _, report = package(tmp_path)
    def create(slug):
        try:
            return service.create(owner, uuid4(), 'target/'+slug, report['manifest'])['state']
        except ImportConflict:
            return 'conflict'
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(create, ['one','two']))
    assert sorted(results)==['conflict','staging']
    with factory() as session:
        assert session.scalar(select(func.count()).select_from(ProjectImport))==1
        assert session.scalar(select(func.count()).select_from(Project))==0


def test_activation_is_invisible_and_status_does_not_wait_for_commit(destination, tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    import threading
    import contitext.imports as module
    service, owner, factory, workspace = destination
    path, _ = package(tmp_path)
    with factory.begin() as session:
        session.add(WorkspacePolicy(workspace_id=workspace, limits={}))
    identifier, _ = stage(service, owner, path)
    service.finalize(owner, identifier)
    service.queue(owner, identifier)
    inserted, release = threading.Event(), threading.Event()
    original = module.content_line
    def pause(*args, **kwargs):
        inserted.set()
        assert release.wait(5)
        return original(*args, **kwargs)
    monkeypatch.setattr(module, 'content_line', pause)
    with ThreadPoolExecutor(max_workers=2) as pool:
        activation = pool.submit(service.activate, owner, identifier)
        try:
            assert inserted.wait(3)
            with factory() as session:
                assert session.scalar(select(func.count()).select_from(Project))==0
            status = pool.submit(service.status, owner, identifier).result(timeout=2)
            assert status['state']=='activating'
        finally:
            release.set()
        assert activation.result()['state']=='completed'


def test_many_event_batches_preserve_order_and_actual_report(destination, tmp_path):
    from contitext.package_cli import batches
    service, owner, factory, _ = destination
    path, report = package(tmp_path, [event(i, payload={'text':str(i)*100}) for i in range(1,1501)])
    identifier = uuid4()
    service.create(owner, identifier, 'target/many', report['manifest'])
    with verified_package(path) as (archive, manifest, __):
        for sequence, (body, encoding) in enumerate(batches(archive, manifest)):
            service.upload(owner, identifier, sequence, body, hashlib.sha256(body).hexdigest(), encoding=encoding)
    finalized = service.finalize(owner, identifier)
    result = service.activate(owner, identifier)
    assert result['report']['activated']['count']==1500
    assert result['report']['activated']['stored_bytes']==finalized['report']['destination_stored_bytes']
    assert result['stored_bytes']==0
    assert result['report']['activated']['content_sha256']==report['manifest']['events']['content_sha256']


def test_worker_preserves_durable_queue_during_writer_fence(destination, tmp_path):
    from contitext.import_worker import ImportWorker
    service, owner, factory, _ = destination
    path, _ = package(tmp_path)
    identifier, _ = stage(service, owner, path)
    service.finalize(owner, identifier)
    service.queue(owner, identifier)
    worker = ImportWorker(factory)
    fence = tmp_path/'maintenance.fence'
    fence.write_text('maintenance')
    worker.service.fence = fence
    worker.submit(owner, identifier)
    worker.run_once()
    assert service.status(owner, identifier)['state']=='activating'
    fence.unlink()
    worker.run_once()
    assert service.status(owner, identifier)['state']=='completed'


def test_external_lease_cannot_be_stolen_by_another_worker(destination, tmp_path):
    from contitext.import_worker import ImportWorker
    service, owner, factory, _ = destination
    path, _ = package(tmp_path)
    identifier, _ = stage(service, owner, path)
    service.finalize(owner, identifier)
    first, other = ImportWorker(factory), ImportWorker(factory)
    service.queue(owner, identifier, worker_id=first.instance_id)
    first.submit(owner, identifier)
    other.run_once()
    assert service.status(owner, identifier)['state']=='activating'
    first.run_once()
    assert service.status(owner, identifier)['state']=='completed'


def test_reserved_slug_blocks_normal_create_until_abort(destination, tmp_path):
    from contitext.repository import Repository, ProjectCreationConflictError
    from contitext.schemas import CreateProjectRequest
    service, owner, factory, _ = destination
    path, _ = package(tmp_path)
    identifier, _ = stage(service, owner, path)
    request = CreateProjectRequest(project_id='target/launch', display_name='Launch')
    repository = Repository(factory)
    with pytest.raises(ProjectCreationConflictError, match='reserved'):
        repository.create_project(owner, request)
    service.abort(owner, identifier)
    with factory() as session:
        assert session.scalar(select(func.count()).select_from(ProjectImportBatch))==0
    assert repository.create_project(owner, request).project_id=='target/launch'


def test_round_trip_through_fresh_instances(destination, tmp_path, migrated_database_url):
    """Reuse only the disposable database, with a new Core identity/schema each leg."""
    from alembic import command
    from alembic.config import Config
    from conftest import REPO_ROOT
    from contitext.package_source import prepare
    from contitext.packages import write_package
    from contitext.portable import export_project
    from contitext.repository import Repository

    service, owner, factory, _ = destination
    events = [event(1, event_kind='question'),
              event(2, event_metadata={'resolves': str(UUID(int=1))}),
              event(3, event_kind='checkpoint', payload={'summary': 'current'}),
              event(4, event_kind='handoff', payload={'summary': 'done', 'next_action': 'continue'})]
    path, original = package(tmp_path, events)
    instances = set()
    for leg in range(3):
        identifier, _ = stage(service, owner, path)
        assert service.finalize(owner, identifier)['mapping_mode'] == 'preserved'
        activated = service.activate(owner, identifier)
        assert activated['report']['activated']['content_sha256'] == original['manifest']['events']['content_sha256']
        with factory() as session:
            instance = str(session.get(CoreInstance, 1).instance_id)
        assert instance not in instances
        instances.add(instance)
        page = export_project(factory, owner, 'target/launch')
        assert [e['event_id'] for e in page['events']] == [e['event_id'] for e in events]
        assert [e['payload'] for e in page['events']] == [e['payload'] for e in events]
        assert [e['event_metadata'] for e in page['events']] == [e['event_metadata'] for e in events]
        assert all(e['origin']['source_instance_id'] == original['manifest']['source']['instance_id'] for e in page['events'])
        context = Repository(factory).get_context(owner, 'target/launch')
        assert context.status.payload == {'summary': 'current'}
        assert context.latest_handoff.payload['next_action'] == 'continue'
        if leg == 2:
            break
        fetch = lambda reference, cursor: export_project(factory, owner, reference, cursor=cursor, limit=1)
        source, high, stream = prepare(fetch, 'target/launch', instance)
        path = tmp_path / f'leg-{leg}.ctxpkg'
        write_package(path, source, stream, high_water=high, producer_version='0.11.0')
        # The normal test fixture already restricts this URL to a dedicated test
        # database. No source project or principal survives into the next Core.
        with factory.kw['bind'].begin() as connection:
            connection.execute(text('DROP SCHEMA public CASCADE'))
            connection.execute(text('CREATE SCHEMA public'))
        config = Config(str(REPO_ROOT / 'alembic.ini'))
        config.set_main_option('script_location', str(REPO_ROOT / 'src' / 'contitext' / 'migrations'))
        command.upgrade(config, 'head')
        owner = PrincipalIdentity(uuid4(), 'Next owner')
        workspace = uuid4()
        with factory.begin() as session:
            session.add(Principal(id=owner.principal_id, name=owner.name))
            session.add(Workspace(id=workspace, slug='target', display_name='Fresh destination'))
            session.flush()
            session.add(WorkspaceMember(workspace_id=workspace, principal_id=owner.principal_id, role='owner'))
