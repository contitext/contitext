"""Server-derived attribution and transaction-local operation audit.

No caller provenance, bearer material, labels, unvalidated target names or client
request IDs enter these records. Security capacity is enforced by a database
trigger; runtime roles cannot delete permission history.
"""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
from functools import wraps
import logging
from uuid import UUID, uuid4, uuid5

from sqlalchemy import select, text
from sqlalchemy.exc import SQLAlchemyError

from contitext.models import (ActorDelegation, CoreInstance, Credential, ExternalGrant,
                             ExternalIdentity, OperationAudit, Principal, Workspace)

correlation = ContextVar('contitext_server_correlation', default=None)
denial_marker = ContextVar('contitext_denial_marker', default=None)
logger = logging.getLogger(__name__)


class AuditUnavailableError(RuntimeError):
    pass


def _instance(session):
    instance = session.get(CoreInstance, 1)
    if instance is None:
        raise AuditUnavailableError('audit instance identity is unavailable')
    return instance.instance_id


def attribution(session, identity, operation, *, outcome='success'):
    """Use verified runtime identity and retained enrollment references only.

    Call after project authorization for successes. The actor SHARE lock fences
    classification/erasure; credentials and delegation references are immutable
    across rotation/transfer, so an in-flight operation retains its old sponsor.
    """
    principal = session.get(Principal, identity.principal_id) if identity is not None else None
    credential = None
    kind = 'none'
    if principal is not None and identity.credential_id is not None:
        if identity.credential_kind == 'database':
            credential = session.scalar(select(Credential).where(Credential.id == identity.credential_id,
                Credential.principal_id == principal.id))
        elif identity.credential_kind == 'external':
            credential = session.scalar(select(ExternalGrant).join(ExternalIdentity).where(
                ExternalGrant.id == identity.credential_id, ExternalIdentity.principal_id == principal.id))
        if credential is not None:
            kind = identity.credential_kind
    elif principal is not None and identity.credential_kind == 'config':
        # Configuration tokens have no enrolled opaque credential UUID. Do not
        # invent an enrollment or expose a token-derived fingerprint.
        kind = 'config'
    delegation = session.get(ActorDelegation, credential.delegation_id) if credential is not None and credential.delegation_id else None
    return {'principal_id': str(principal.id) if principal else None,
        'actor_kind': principal.actor_kind if principal else 'unauthenticated',
        'sponsor_principal_id': str(delegation.sponsor_principal_id) if delegation else None,
        'credential_id': str(credential.id) if credential else None,
        'credential_kind': kind,
        'credential_policy': credential.authorization_policy if credential else ('legacy-v1' if kind == 'config' else None),
        'workspace_policy': session.info.get('contitext_audit_workspace_policy'),
        'delegation_id': str(delegation.id) if delegation else None,
        'instance_id': str(_instance(session)), 'operation': operation, 'outcome': outcome,
        'correlation_id': str(correlation.get() or uuid4()), 'recorded_at': datetime.now(timezone.utc).isoformat()}


def event_authentication(session, identity, operation):
    result = attribution(session, identity, operation)
    if result['principal_id'] is None:
        raise AuditUnavailableError('authenticated event attribution is unavailable')
    return {'provenance': 'authenticated', **result}


def authorized_target(session, project):
    session.info['contitext_audit_workspace_policy'] = project.workspace.authorization_policy
    session.info['contitext_audit_target'] = {'workspace_id': project.workspace.id, 'project_id': project.id}


def append(session, facts, *, visibility='security', workspace_id=None, project_id=None,
           event_id=None, subject_principal_id=None, subject_credential_id=None, subject_credential_kind=None,
           related_credential_id=None, previous_role=None, new_role=None,
           authorization_revision=None, operator_reference=None,
           import_id=None, import_events=None, import_bytes=None, lifecycle_operation_id=None):
    # The fixed schema has no arbitrary JSON/details field. Denials deliberately
    # discard targets even when the caller supplied a plausible reference.
    if facts['outcome'] != 'success':
        visibility, workspace_id, project_id, event_id, subject_principal_id = 'security', None, None, None, None
        subject_credential_id = subject_credential_kind = related_credential_id = None
        import_id = import_events = import_bytes = None
        # The validated request UUID correlates a failed lifecycle operation;
        # it is not a claim about a visible target or a content field.
    def identifier(key):
        return UUID(facts[key]) if facts.get(key) else None
    row = OperationAudit(id=uuid4(), correlation_id=identifier('correlation_id'),
        instance_id=identifier('instance_id'), principal_id=identifier('principal_id'),
        actor_kind=facts['actor_kind'], sponsor_principal_id=identifier('sponsor_principal_id'),
        credential_id=identifier('credential_id'), credential_kind=facts['credential_kind'],
        credential_policy=facts['credential_policy'], workspace_policy=facts['workspace_policy'],
        delegation_id=identifier('delegation_id'), operator_reference=operator_reference,
        workspace_id=workspace_id, project_id=project_id, event_id=event_id,
        subject_principal_id=subject_principal_id, subject_credential_id=subject_credential_id,
        subject_credential_kind=subject_credential_kind, related_credential_id=related_credential_id,
        previous_role=previous_role, new_role=new_role,
        authorization_revision=authorization_revision, operation=facts['operation'],
        outcome=facts['outcome'], visibility=visibility,
        import_id=import_id, import_events=import_events, import_bytes=import_bytes, lifecycle_operation_id=lifecycle_operation_id)
    try:
        session.add(row)
        session.flush()
    except SQLAlchemyError:
        raise AuditUnavailableError('audit storage is temporarily unavailable') from None
    return row


def success(session, identity, operation, **targets):
    target = {**session.info.get('contitext_audit_target', {}), **targets}
    if 'event_id' not in target and session.info.get('contitext_audit_event'):
        target['event_id'] = session.info['contitext_audit_event']
    facts = attribution(session, identity, operation)
    workspace = session.get(Workspace, target["workspace_id"]) if target.get("workspace_id") else None
    facts["workspace_policy"] = workspace.authorization_policy if workspace else None
    return append(session, facts, **target)


def operator_success(session, operation, *, actor=None, identity=None, **targets):
    # Native database operations identify their authenticated DB role through the
    # server, while hosted operators have already validated an explicit allowlist.
    actor = actor if actor is not None else session.scalar(text('SELECT session_user'))
    instance = _instance(session)
    facts = attribution(session, identity, operation)
    if identity is None:
        facts['actor_kind'], facts['credential_kind'] = 'trusted_operator', 'trusted_operator'
    target = targets
    workspace = session.get(Workspace, target['workspace_id']) if target.get('workspace_id') else None
    facts['workspace_policy'] = workspace.authorization_policy if workspace else None
    return append(session, facts, operator_reference=uuid5(instance, 'operator:' + actor), **target)


def denied(factory, identity, operation, *, operator_actor=None, outcome='denied', lifecycle_operation_id=None):
    """Best-effort recording after rollback; a denial remains a denial on failure."""
    marker = denial_marker.get()
    if marker is not None and marker.get('recorded'):
        return
    try:
        with factory.begin() as session:
            facts = attribution(session, identity, operation, outcome=outcome)
            reference = None
            if operator_actor is not None:
                facts['actor_kind'], facts['credential_kind'] = 'trusted_operator', 'trusted_operator'
                reference = uuid5(_instance(session), 'operator:' + operator_actor)
            append(session, facts, operator_reference=reference, lifecycle_operation_id=lifecycle_operation_id)
        if marker is not None:
            marker['recorded'] = True
    except Exception:
        logger.warning('security_audit_unavailable')


def audited(operation):
    """Capture failures outside transactions too, including operation bounds."""
    def decorate(function):
        @wraps(function)
        def run(self, identity, *args, **kwargs):
            name = operation
            if name == 'context_record':
                request = args[0] if args else kwargs.get('request')
                if getattr(getattr(request, 'event_kind', None), 'value', None) == 'handoff':
                    name = 'context_handoff'
            token = correlation.set(correlation.get() or uuid4())
            try:
                return function(self, identity, *args, **kwargs)
            except Exception as error:
                denied(self._session_factory, identity, name, outcome=failure_outcome(error))
                raise
            finally:
                correlation.reset(token)
        return run
    return decorate


@contextmanager
def transaction(factory, identity, operation):
    with factory.begin() as session:
        for key in ('contitext_audit_target', 'contitext_audit_workspace_policy', 'contitext_audit_event'):
            session.info.pop(key, None)
        yield session
        success(session, identity, operation)


def failure_outcome(error):
    from contitext.auth import AuthenticationError, GrantDeniedError, ProjectNotFoundError
    return 'denied' if isinstance(error, (AuthenticationError, GrantDeniedError, ProjectNotFoundError)) else 'error'


def audited_function(operation):
    def decorate(function):
        @wraps(function)
        def run(factory, identity, *args, **kwargs):
            token = correlation.set(correlation.get() or uuid4())
            try:
                return function(factory, identity, *args, **kwargs)
            except Exception as error:
                denied(factory, identity, operation, outcome=failure_outcome(error))
                raise
            finally:
                correlation.reset(token)
        return run
    return decorate


def permission_success(session, operation, **targets):
    """Trusted CLI helpers and future authenticated management share one sink."""
    if session.info.get('contitext_operator_managed'):
        return None  # The outer reviewed operation records its aggregate receipt.
    identity = session.info.get('contitext_audit_identity')
    if identity is None:
        return operator_success(session, operation, **targets)
    facts = attribution(session, identity, operation)
    workspace = session.get(Workspace, targets['workspace_id']) if targets.get('workspace_id') else None
    facts['workspace_policy'] = workspace.authorization_policy if workspace else None
    return append(session, facts, **targets)


def audited_operator_read(operation):
    def decorate(function):
        @wraps(function)
        def run(self, *, actor, **kwargs):
            token = correlation.set(correlation.get() or uuid4())
            try:
                return function(self, actor=actor, **kwargs)
            except Exception as error:
                denied(self.session_factory, None, operation,
                       operator_actor=actor if actor in self.allowed_actors else None,
                       outcome=failure_outcome(error))
                raise
            finally:
                correlation.reset(token)
        return run
    return decorate
