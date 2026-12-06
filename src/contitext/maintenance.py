"""Bounded operator maintenance with durable fair progress and isolated failures."""
from datetime import datetime, timezone
from uuid import uuid4
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import OperationalError, InterfaceError
from contitext import audit
from contitext.models import AccountDeletion, Project, Workspace, MaintenanceCursor
from contitext.lifecycle import LifecycleV1, purge_project
from contitext.service import WriterFencedError


def _targets(factory, kind, query, column, limit):
    with factory.begin() as session:
        session.execute(insert(MaintenanceCursor).values(kind=kind).on_conflict_do_nothing())
        cursor = session.get(MaintenanceCursor, kind).last_id
        values = list(session.scalars(query.where(column > cursor).order_by(column).limit(limit))) if cursor else []
        if not values:
            values = list(session.scalars(query.order_by(column).limit(limit)))
        return values


def _advance(factory, kind, identifier):
    with factory.begin() as session:
        session.get(MaintenanceCursor, kind).last_id = identifier


def maintain(factory, *, erasure_key=None, limit=100, writer_fence_file=None):
    api = LifecycleV1(factory, writer_fence_file=writer_fence_file, erasure_key=erasure_key)
    if not 1 <= limit <= 1000:
        raise ValueError('maintenance limit must be between 1 and 1000')

    def fence():
        if api.fence and api.fence.exists():
            raise WriterFencedError('writes are fenced by the operator')

    fence()
    from contitext.imports import expire_imports
    result = {'imports_expired': 0, 'projects_purged': 0, 'workspaces_purged': 0,
        'accounts_deleted': 0, 'accounts_blocked': 0, 'errors': []}

    def attempt(kind, identifier, execute):
        fence()
        try:
            with factory.begin() as session:
                outcome = execute(session)
            # Count only committed outcomes, including the commit itself failing.
            if outcome:
                result[outcome] += 1
        except (WriterFencedError, OperationalError, InterfaceError, audit.AuditUnavailableError):
            raise  # Do not continue after an infrastructure/safety failure.
        except Exception:
            # No exception strings: SQL parameters may contain personal content.
            result['errors'].append({'kind': kind, 'id': str(identifier), 'error': 'item_failed; inspect operator diagnostics and retry'})
        _advance(factory, kind, identifier)

    with factory.begin() as session:
        result['imports_expired'] = expire_imports(session, limit=limit)
    now = datetime.now(timezone.utc)
    for model, field in ((Workspace, 'workspaces_purged'), (Project, 'projects_purged')):
        query = select(model.id).where(model.lifecycle_state == 'deleted', model.purge_after <= now)
        if model is Project:
            query = query.join(Workspace).where(Workspace.lifecycle_state == 'active')
        for target_id in _targets(factory, field, query, model.id, limit):
            def purge(session):
                if model is Project:
                    workspace_id = session.scalar(select(Project.workspace_id).where(Project.id == target_id))
                    workspace = session.scalar(select(Workspace).where(Workspace.id == workspace_id).with_for_update())
                    if workspace is None or workspace.lifecycle_state != 'active':
                        return None
                target = session.scalar(select(model).where(model.id == target_id).with_for_update().execution_options(populate_existing=True))
                if target is None or target.lifecycle_state != 'deleted' or target.purge_after > now:
                    return None
                workspace_id = target.id if model is Workspace else target.workspace_id
                if model is Workspace:
                    from contitext.operator_v1 import purge_workspace
                    purge_workspace(session, target)
                else:
                    purge_project(session, target)
                audit.operator_success(session, 'workspace_purge' if model is Workspace else 'project_purge', actor='maintenance',
                    workspace_id=workspace_id, project_id=target_id if model is Project else None, lifecycle_operation_id=uuid4())
                return field
            attempt(field, target_id, purge)
    query = select(AccountDeletion.id).where(AccountDeletion.state.in_(('pending', 'blocked')), AccountDeletion.execute_after <= now)
    due = _targets(factory, 'accounts', query, AccountDeletion.id, limit)
    if due:
        from contitext.account_deletion import erasure_key as load_key, execute_due
        try:
            key = load_key(erasure_key)
        except (ValueError, OSError):
            result['accounts_blocked'] = len(due)
            result['errors'].append('account deletion unavailable: configure the stable private erasure key')
            _advance(factory, 'accounts', due[-1])
        else:
            for identifier in due:
                def erase(session):
                    if execute_due(session, identifier, key):
                        return 'accounts_deleted'
                    row = session.get(AccountDeletion, identifier)
                    return 'accounts_blocked' if row and row.state == 'blocked' else None
                attempt('accounts', identifier, erase)
    return result
