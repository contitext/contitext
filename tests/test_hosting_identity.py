from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

import pytest
from sqlalchemy import create_engine, select, text

from contitext.auth import AuthenticationError, GrantDeniedError, PrincipalIdentity, ProjectNotFoundError
from contitext.credentials import DatabaseTokenStore, rotate
from contitext.db import create_session_factory
from contitext.models import OperatorOperation, Principal, ProjectACL, WorkspaceMember
from contitext.operator_v1 import (OperatorV1, ProvisionRequest, GrantRequest, CredentialRequest,
    RevokeGrantRequest, resolve_external_grant)
from contitext.repository import Repository, IdempotencyConflictError, BindingNotFoundError
from contitext.schemas import BindProjectRequest, CreateProjectRequest


@pytest.fixture
def hosting(migrated_database_url):
    engine = create_engine(migrated_database_url)
    factory = create_session_factory(engine)
    operator = OperatorV1(factory, allowed_actors=frozenset({'test-operator'}))
    yield operator, factory, Repository(factory, compatibility_workspace='')
    engine.dispose()


def provision(operator, subject='one', workspace='one', operation_id=None, issuer='https://issuer.example'):
    return operator.provision(ProvisionRequest(actor='test-operator', operation_id=operation_id or str(uuid4()),
        issuer=issuer, subject=subject, principal_name='Same display name',
        workspace_slug=workspace, workspace_name=workspace))


def test_provision_retries_concurrency_and_no_name_identity_merge(hosting):
    operator, factory, _ = hosting
    with ThreadPoolExecutor(max_workers=5) as pool:
        results = list(pool.map(lambda _: provision(operator, operation_id='same'), range(8)))
    assert len({r.principal_id for r in results}) == 1
    assert provision(operator, workspace='second').principal_id == results[0].principal_id
    assert provision(operator, subject='two', workspace='two').principal_id != results[0].principal_id
    assert provision(operator, workspace='third', issuer='https://other.example').principal_id != results[0].principal_id
    with pytest.raises(IdempotencyConflictError):
        provision(operator, subject='changed', operation_id='same')
    with pytest.raises(ValueError, match='unavailable'):
        provision(operator, subject='intruder')
    with factory() as session:
        assert session.scalar(select(Principal).where(Principal.name == 'intruder')) is None
        assert len(list(session.scalars(select(OperatorOperation)))) == 4


def test_scoped_credential_intersects_membership_project_acl_and_operations(hosting):
    operator, factory, repo = hosting
    first = provision(operator)
    second = provision(operator, workspace='second')
    unrestricted = PrincipalIdentity(first.principal_id, 'one')
    repo.create_project(unrestricted, CreateProjectRequest(project_id='one/research', display_name='One'))
    repo.create_project(unrestricted, CreateProjectRequest(project_id='second/research', display_name='Two'))
    request = CredentialRequest(actor='test-operator', operation_id='key', principal_id=first.principal_id,
        name='Reader',resource='https://core.example/mcp', token='ctx_'+'x'*40, workspace_ids={first.workspace_id},
        operations={'project_list','context_get','project_current'},
        expires_at=datetime.now(timezone.utc)+timedelta(hours=1))
    result = operator.issue_credential(request)
    assert operator.issue_credential(request) == result
    identity = DatabaseTokenStore(factory).resolve(request.token.get_secret_value())
    assert [p.project_id for p in repo.list_projects(identity).projects] == ['one/research']
    with pytest.raises(ProjectNotFoundError):
        repo.get_context(identity, 'second/research')
    with pytest.raises(GrantDeniedError):
        repo.create_project(identity, CreateProjectRequest(project_id='one/new', display_name='Denied'))
    repo.bind_project(unrestricted, BindProjectRequest(project_id='second/research',scope_id='same',session_id='s'))
    with pytest.raises(BindingNotFoundError):
        repo.current_project(identity, 'same')
    # Workspace ownership alone cannot expose a project without its project ACL.
    with factory.begin() as session:
        session.execute(text('DELETE FROM project_acl WHERE principal_id=:id'), {'id':first.principal_id})
    assert repo.list_projects(identity).projects == []
    with factory() as session:
        saved = session.get(OperatorOperation, ('test-operator','key'))
        assert request.token.get_secret_value() not in str(saved.result)


def test_external_grant_revocation_and_issuer_subject_binding(hosting):
    operator, factory, _ = hosting
    owner = provision(operator)
    result = operator.grant(GrantRequest(actor='test-operator',operation_id='grant',identity_id=owner.identity_id,
        workspace_ids={owner.workspace_id},operations={'project_list'},expires_at=datetime.now(timezone.utc)+timedelta(hours=1)))
    args = dict(issuer='https://issuer.example',subject='one',grant_id=UUID(result['grant_id']))
    assert resolve_external_grant(factory, **args).principal_id == owner.principal_id
    with pytest.raises(AuthenticationError):
        resolve_external_grant(factory, **{**args,'subject':'two'})
    operator.revoke_grant(RevokeGrantRequest(actor='test-operator',operation_id='revoke',grant_id=args['grant_id']))
    with pytest.raises(AuthenticationError):
        resolve_external_grant(factory, **args)


def test_operator_denies_unknown_actor_and_grant_outside_membership(hosting):
    operator, factory, _ = hosting
    owner = provision(operator)
    request = GrantRequest(actor='test-operator',operation_id='grant',identity_id=owner.identity_id,
        workspace_ids={uuid4()},operations={'project_list'},expires_at=datetime.now(timezone.utc)+timedelta(hours=1))
    with pytest.raises(AuthenticationError):
        operator.grant(request.model_copy(update={'actor':'user'}))
    with pytest.raises(ValueError,match='belong'):
        operator.grant(request)
    with pytest.raises(ValueError,match='supported'):
        operator.grant(request.model_copy(update={'operations':frozenset({'admin'})}))


def test_rotation_preserves_grant_and_old_key_is_revoked(hosting):
    operator, factory, _ = hosting
    owner = provision(operator)
    request = CredentialRequest(actor='test-operator',operation_id='key',principal_id=owner.principal_id,
        name='Reader',resource='https://core.example/mcp',token='ctx_'+'z'*40,workspace_ids={owner.workspace_id},operations={'project_list'},
        expires_at=datetime.now(timezone.utc)+timedelta(hours=1))
    result = operator.issue_credential(request)
    with factory.begin() as session:
        _, replacement = rotate(session, UUID(result['credential_id']))
    identity = DatabaseTokenStore(factory).resolve(replacement)
    assert identity.operations == frozenset({'project_list'})
    assert identity.workspace_ids == frozenset({owner.workspace_id})
    with pytest.raises(AuthenticationError):
        DatabaseTokenStore(factory).resolve(request.token.get_secret_value())


def test_084_upgrade_preserves_legacy_credentials_and_refuses_grant_loss(migrated_database_url, tmp_path):
    from alembic import command
    from test_migrations import alembic_config
    from contitext.upgrade import inspect_upgrade, write_snapshot, compare_snapshot
    from contitext.credentials import digest
    config = alembic_config()
    command.downgrade(config, '0004_context_metadata')
    engine = create_engine(migrated_database_url)
    principal_id = uuid4()
    token = 'ctx_' + 'old-key-' * 8
    with engine.begin() as connection:
        connection.execute(text("INSERT INTO principals(id,name) VALUES (:id,'Legacy')"),{'id':principal_id})
        connection.execute(text("INSERT INTO credentials(id,principal_id,name,token_hash) VALUES (:id,:principal,'Legacy',:hash)"),
            {'id':uuid4(),'principal':principal_id,'hash':digest(token)})
    snapshot = tmp_path/'before.json'
    write_snapshot(inspect_upgrade(migrated_database_url),snapshot)
    command.upgrade(config,'head')
    after = inspect_upgrade(migrated_database_url)
    compare_snapshot(after,snapshot)
    assert after['comparison']['matches']
    factory = create_session_factory(engine)
    identity = DatabaseTokenStore(factory).resolve(token)
    assert identity.principal_id == principal_id and identity.operations is None and identity.workspace_ids is None
    operator = OperatorV1(factory,allowed_actors=frozenset({'test-operator'}))
    provision(operator)
    with pytest.raises(RuntimeError,match='audit history|hosting identity data|workspace policies'):
        command.downgrade(config,'0004_context_metadata')
    engine.dispose()
