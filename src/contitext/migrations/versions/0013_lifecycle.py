"""Explicit lifecycle state, human management credentials and deletion receipts."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg

revision = '0013_lifecycle'
down_revision = '0012_project_imports'
branch_labels = depends_on = None


def upgrade():
    # Operator-only progress; failed items cannot monopolize every bounded run.
    op.create_table('maintenance_cursors',
        sa.Column('kind', sa.Text(), primary_key=True),
        sa.Column('last_id', pg.UUID(as_uuid=True), nullable=True))
    op.add_column('core_instance', sa.Column('lifecycle_irreversible', sa.Boolean(), nullable=False, server_default=sa.false()))
    for table in ('projects', 'workspaces'):
        op.add_column(table, sa.Column('lifecycle_restore_state', sa.Text(), nullable=True))
        op.add_column(table, sa.Column('lifecycle_state', sa.Text(), nullable=False, server_default='active'))
        op.add_column(table, sa.Column('lifecycle_changed_at', sa.DateTime(timezone=True), nullable=True))
        op.add_column(table, sa.Column('lifecycle_changed_by', pg.UUID(as_uuid=True), sa.ForeignKey('principals.id', ondelete='RESTRICT'), nullable=True))
        op.add_column(table, sa.Column('lifecycle_revision', pg.UUID(as_uuid=True), nullable=False, server_default=sa.text('gen_random_uuid()')))
        op.add_column(table, sa.Column('purge_after', sa.DateTime(timezone=True), nullable=True))
        states="'active','archived','deleted'" if table == 'projects' else "'active','deleted'"
        op.create_check_constraint('ck_'+table+'_lifecycle', table, 'lifecycle_state IN ('+states+')')
        op.create_check_constraint('ck_'+table+'_trash_deadline', table, "(lifecycle_state='deleted') = (purge_after IS NOT NULL)")
        op.create_index('ix_'+table+'_purge_after', table, ['purge_after'], postgresql_where=sa.text("lifecycle_state='deleted'"))
    for field in ('config_revoked_at', 'deletion_requested_at', 'deletion_execute_after'):
        op.add_column('principals', sa.Column(field, sa.DateTime(timezone=True), nullable=True))
    op.add_column('principals', sa.Column('deletion_request_id', pg.UUID(as_uuid=True), nullable=True))
    op.create_check_constraint('ck_principal_deletion_request', 'principals', '(deletion_requested_at IS NULL) = (deletion_execute_after IS NULL) AND (deletion_requested_at IS NULL) = (deletion_request_id IS NULL)')
    for table in ('credentials', 'external_grants'):
        op.add_column(table, sa.Column('purpose', sa.Text(), nullable=False, server_default='context'))
        op.create_check_constraint('ck_'+table+'_purpose', table, "purpose IN ('context','human_management')")
    op.add_column('operation_audit', sa.Column('lifecycle_operation_id', pg.UUID(as_uuid=True), nullable=True))
    op.create_table('lifecycle_operations',
        sa.Column('principal_id', pg.UUID(as_uuid=True), sa.ForeignKey('principals.id', ondelete='RESTRICT'), primary_key=True),
        sa.Column('operation_id', pg.UUID(as_uuid=True), primary_key=True),
        sa.Column('action', sa.Text(), nullable=False), sa.Column('target_id', pg.UUID(as_uuid=True), nullable=False),
        sa.Column('request_hash', sa.Text(), nullable=False), sa.Column('result', pg.JSONB(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False, server_default=sa.func.clock_timestamp()))
    op.create_table('account_deletions',
        sa.Column('id', pg.UUID(as_uuid=True), primary_key=True),
        sa.Column('principal_id', pg.UUID(as_uuid=True), sa.ForeignKey('principals.id', ondelete='RESTRICT'), nullable=False),
        sa.Column('state', sa.Text(), nullable=False, server_default='pending'),
        sa.Column('requested_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('execute_after', sa.DateTime(timezone=True), nullable=False),
        sa.Column('finished_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('identity_fingerprint', sa.Text(), nullable=False), sa.Column('last_error', sa.Text(), nullable=True),
        sa.CheckConstraint("state IN ('pending','cancelled','completed','blocked')", name='ck_account_deletion_state'))
    op.create_index('uq_account_pending_deletion', 'account_deletions', ['principal_id'], unique=True,
        postgresql_where=sa.text("state IN ('pending','blocked')"))
    op.create_index('ix_account_deletion_due', 'account_deletions', ['execute_after'],
        postgresql_where=sa.text("state IN ('pending','blocked')"))
    op.execute("""CREATE FUNCTION public.contitext_lifecycle_irreversible() RETURNS trigger
        LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
        BEGIN
            UPDATE public.core_instance SET lifecycle_irreversible=true WHERE singleton=1;
            RETURN NULL;
        END $$""")
    op.execute('REVOKE ALL ON FUNCTION public.contitext_lifecycle_irreversible() FROM PUBLIC')
    op.execute("""CREATE FUNCTION public.contitext_lifecycle_workspace_cleanup() RETURNS trigger
        LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
        BEGIN
            DELETE FROM public.operation_audit WHERE workspace_id=OLD.id AND lifecycle_operation_id IS NULL;
            RETURN NULL;
        END $$""")
    op.execute('REVOKE ALL ON FUNCTION public.contitext_lifecycle_workspace_cleanup() FROM PUBLIC')
    op.execute('CREATE TRIGGER contitext_lifecycle_cleanup AFTER DELETE ON public.workspaces FOR EACH ROW EXECUTE FUNCTION public.contitext_lifecycle_workspace_cleanup()')

    for table in ('projects', 'workspaces'):
        op.execute(f'CREATE TRIGGER contitext_lifecycle_purge AFTER DELETE ON public.{table} FOR EACH ROW EXECUTE FUNCTION public.contitext_lifecycle_irreversible()')
    op.execute("""CREATE TRIGGER contitext_lifecycle_erasure AFTER UPDATE OF erased_at ON public.principals
        FOR EACH ROW WHEN (OLD.erased_at IS NULL AND NEW.erased_at IS NOT NULL)
        EXECUTE FUNCTION public.contitext_lifecycle_irreversible()""")


def downgrade():
    connection = op.get_bind()
    if connection.scalar(sa.text('SELECT lifecycle_irreversible FROM core_instance WHERE singleton=1')):
        raise RuntimeError('lifecycle purge or erasure has executed; restore a verified backup instead of downgrading')
    if connection.scalar(sa.text("SELECT EXISTS (SELECT 1 FROM lifecycle_operations) OR EXISTS (SELECT 1 FROM account_deletions) OR EXISTS (SELECT 1 FROM projects WHERE lifecycle_state!='active') OR EXISTS (SELECT 1 FROM workspaces WHERE lifecycle_state!='active')")):
        raise RuntimeError('lifecycle state or receipts exist; downgrade would discard history')
    op.execute('DROP TRIGGER contitext_lifecycle_cleanup ON public.workspaces')
    op.execute('DROP FUNCTION public.contitext_lifecycle_workspace_cleanup()')
    op.execute('DROP TRIGGER contitext_lifecycle_erasure ON public.principals')
    for table in ('projects', 'workspaces'):
        op.execute(f'DROP TRIGGER contitext_lifecycle_purge ON public.{table}')
    op.execute('DROP FUNCTION public.contitext_lifecycle_irreversible()')
    op.drop_table('maintenance_cursors')
    op.drop_table('account_deletions'); op.drop_table('lifecycle_operations')
    op.drop_column('operation_audit', 'lifecycle_operation_id')
    for table in ('credentials', 'external_grants'):
        op.drop_constraint('ck_'+table+'_purpose', table); op.drop_column(table, 'purpose')
    op.drop_constraint('ck_principal_deletion_request', 'principals')
    for field in ('config_revoked_at', 'deletion_requested_at', 'deletion_execute_after', 'deletion_request_id'):
        op.drop_column('principals', field)
    for table in ('projects', 'workspaces'):
        op.drop_index('ix_'+table+'_purge_after', table_name=table)
        op.drop_constraint('ck_'+table+'_trash_deadline', table); op.drop_constraint('ck_'+table+'_lifecycle', table)
        for field in ('lifecycle_restore_state','purge_after','lifecycle_revision','lifecycle_changed_by','lifecycle_changed_at','lifecycle_state'):
            op.drop_column(table,field)
    op.drop_column('core_instance','lifecycle_irreversible')
