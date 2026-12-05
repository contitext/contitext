"""Bounded operator maintenance; schedule regularly, never from an agent tool."""
from datetime import datetime, timezone
from uuid import uuid4
from sqlalchemy import select
from contitext import audit
from contitext.models import AccountDeletion, Project, Workspace
from contitext.lifecycle import LifecycleV1, purge_project


def maintain(factory, *, erasure_key=None, limit=100, writer_fence_file=None):
    api = LifecycleV1(factory, writer_fence_file=writer_fence_file, erasure_key=erasure_key)
    if not 1 <= limit <= 1000:
        raise ValueError('maintenance limit must be between 1 and 1000')
    if api.fence and api.fence.exists():
        from contitext.service import WriterFencedError
        raise WriterFencedError('writes are fenced by the operator')
    from contitext.imports import expire_imports
    result = {'imports_expired': 0, 'projects_purged': 0, 'workspaces_purged': 0,
        'accounts_deleted': 0, 'accounts_blocked': 0, 'errors': []}
    with factory.begin() as session:
        result['imports_expired'] = expire_imports(session, limit=limit)
    now = datetime.now(timezone.utc)
    for model, field in ((Workspace, 'workspaces_purged'), (Project, 'projects_purged')):
        with factory() as session:
            query = select(model.id).where(model.lifecycle_state == 'deleted', model.purge_after <= now).order_by(model.id).limit(limit)
            if model is Project:
                query = query.join(Workspace).where(Workspace.lifecycle_state == 'active')
            targets = list(session.scalars(query))
        for target_id in targets:
            with factory.begin() as session:
                if model is Project:
                    workspace_id = session.scalar(select(Project.workspace_id).where(Project.id == target_id))
                    workspace = session.scalar(select(Workspace).where(Workspace.id == workspace_id).with_for_update())
                    if workspace is None or workspace.lifecycle_state != 'active':
                        continue
                target = session.scalar(select(model).where(model.id == target_id).with_for_update().execution_options(populate_existing=True))
                if target is None or target.lifecycle_state != 'deleted' or target.purge_after > now:
                    continue
                workspace_id = target.id if model is Workspace else target.workspace_id
                if model is Workspace:
                    from contitext.operator_v1 import purge_workspace
                    purge_workspace(session, target)
                else:
                    purge_project(session, target)
                audit.operator_success(session, 'workspace_purge' if model is Workspace else 'project_purge', actor='maintenance',
                    workspace_id=workspace_id, project_id=target_id if model is Project else None, lifecycle_operation_id=uuid4())
                result[field] += 1
    with factory() as session:
        due = list(session.scalars(select(AccountDeletion.id).where(AccountDeletion.state.in_(('pending','blocked')),
            AccountDeletion.execute_after <= now).order_by(AccountDeletion.execute_after).limit(limit)))
    if due:
        from contitext.account_deletion import erasure_key as load_key, execute_due
        try:
            key = load_key(erasure_key)
        except (ValueError, OSError):
            result['accounts_blocked'] = len(due)
            result['errors'].append('account deletion unavailable: configure the stable private erasure key')
        else:
            for identifier in due:
                with factory.begin() as session:
                    completed = execute_due(session, identifier, key)
                    result['accounts_deleted' if completed else 'accounts_blocked'] += 1
    return result
