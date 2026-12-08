"""Trusted setup of a pre-existing runtime role; never creates login secrets."""
import re
from sqlalchemy import text

READ_TABLES=('alembic_version','core_instance','workspaces','workspace_members','projects','project_acl','principals',
    'scope_bindings','context_events','credentials','external_identities','external_grants',
    'workspace_policies','workspace_usage','actor_delegations','audit_policy','operation_audit','management_operations',
    'project_imports','project_import_batches','context_event_origins','lifecycle_operations','account_deletions')


def grant_runtime_access(connection,role: str):
    if not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]{0,62}',role):
        raise ValueError('invalid runtime role name')
    quoted=connection.dialect.identifier_preparer.quote(role)
    connection.execute(text(f'GRANT USAGE ON SCHEMA public TO {quoted}'))
    for table in READ_TABLES:
        connection.execute(text(f'GRANT SELECT ON TABLE public.{table} TO {quoted}'))
    for table in ('projects','project_acl','scope_bindings','context_events','workspace_usage','operation_audit','workspace_members','management_operations'):
        connection.execute(text(f'GRANT INSERT ON TABLE public.{table} TO {quoted}'))
    for table in ('scope_bindings','workspace_usage'):
        connection.execute(text(f'GRANT UPDATE ON TABLE public.{table} TO {quoted}'))
    for table in ('workspace_members','project_acl'):
        connection.execute(text(f'GRANT DELETE ON TABLE public.{table} TO {quoted}'))
    connection.execute(text(f'GRANT UPDATE (role) ON TABLE public.workspace_members TO {quoted}'))
    connection.execute(text(f'GRANT UPDATE (role, membership_generation) ON TABLE public.project_acl TO {quoted}'))
    # PostgreSQL requires UPDATE on at least one column for SELECT FOR SHARE /
    # KEY SHARE. Core uses these grants only to fence ACL and workspace changes.
    for table,column in (('workspaces','id'),('workspace_members','workspace_id'),('project_acl','project_id'),('principals','id')):
        connection.execute(text(f'GRANT UPDATE ({column}) ON TABLE public.{table} TO {quoted}'))
    for table in ('project_imports','project_import_batches','context_event_origins'):
        connection.execute(text(f'GRANT INSERT ON TABLE public.{table} TO {quoted}'))
    connection.execute(text(f'GRANT UPDATE ON TABLE public.project_imports TO {quoted}'))
    connection.execute(text(f'GRANT DELETE ON TABLE public.project_import_batches TO {quoted}'))

    for table in ('lifecycle_operations', 'account_deletions'):
        connection.execute(text(f'GRANT INSERT ON TABLE public.{table} TO {quoted}'))
    for table in ('projects', 'workspaces'):
        connection.execute(text(f'GRANT UPDATE (id, lifecycle_state, lifecycle_restore_state, lifecycle_changed_at, lifecycle_changed_by, lifecycle_revision, purge_after) ON TABLE public.{table} TO {quoted}'))
        connection.execute(text(f'GRANT DELETE ON TABLE public.{table} TO {quoted}'))
    # Owners rename a project's display name; its reference and history never change.
    connection.execute(text(f'GRANT UPDATE (display_name) ON TABLE public.projects TO {quoted}'))
    connection.execute(text(f'GRANT UPDATE (config_revoked_at, deletion_requested_at, deletion_execute_after, deletion_request_id) ON TABLE public.principals TO {quoted}'))
    for table in ('credentials', 'external_grants', 'actor_delegations'):
        connection.execute(text(f'GRANT UPDATE (revoked_at, workspace_ids, project_ids) ON TABLE public.{table} TO {quoted}'))
    connection.execute(text(f'GRANT UPDATE (operations) ON TABLE public.actor_delegations TO {quoted}'))
    connection.execute(text(f'GRANT DELETE ON TABLE public.scope_bindings TO {quoted}'))


def require_runtime_role(engine):
    with engine.connect() as connection:
        unsafe=connection.scalar(text("""SELECT rolsuper OR rolcreatedb OR rolcreaterole
            OR has_schema_privilege(current_user,'public','CREATE')
            OR pg_has_role(current_user,(SELECT tableowner FROM pg_tables WHERE schemaname='public' AND tablename='projects'),'MEMBER')
            FROM pg_roles WHERE rolname=current_user"""))
    if unsafe is not False:
        raise ValueError('remote MCP requires a non-owner runtime database role without schema administration')
