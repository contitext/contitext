"""Create-only project import staging and historical origins."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg

revision = '0012_project_imports'
down_revision = '0011_authorized_sharing'
branch_labels = depends_on = None


def upgrade():
    op.add_column('core_instance', sa.Column('imports_completed', sa.Boolean(), nullable=False, server_default=sa.false()))
    op.create_table('project_imports',
        sa.Column('id', pg.UUID(as_uuid=True), primary_key=True),
        sa.Column('workspace_id', pg.UUID(as_uuid=True), sa.ForeignKey('workspaces.id', ondelete='CASCADE'), nullable=False),
        sa.Column('creator_principal_id', pg.UUID(as_uuid=True), sa.ForeignKey('principals.id', ondelete='RESTRICT'), nullable=False),
        sa.Column('slug', sa.Text(), nullable=False),
        sa.Column('display_name', sa.Text(), nullable=False),
        sa.Column('state', sa.Text(), nullable=False, server_default='staging'),
        sa.Column('manifest', pg.JSONB(), nullable=False),
        sa.Column('request_hash', sa.Text(), nullable=False),
        sa.Column('mapping_prefix', sa.Text(), nullable=False, unique=True),
        sa.Column('mapping_mode', sa.Text(), nullable=True),
        sa.Column('report', pg.JSONB(none_as_null=True), nullable=True),
        sa.Column('activation_identity', pg.JSONB(none_as_null=True), nullable=True),
        sa.Column('last_error', sa.Text(), nullable=True),
        sa.Column('partial_event', pg.JSONB(none_as_null=True), nullable=True),
        *(sa.Column(name, sa.BigInteger(), nullable=False, server_default='0') for name in
          ('received_bytes', 'received_events', 'wire_bytes', 'stored_bytes', 'next_sequence')),
        *(sa.Column(name, sa.DateTime(timezone=True), nullable=False, server_default=sa.text('clock_timestamp()'))
          for name in ('created_at', 'updated_at', 'last_progress_at')),
        sa.CheckConstraint("state IN ('staging','verified','activating','completed','aborted','expired')", name='ck_import_state'),
        sa.CheckConstraint("mapping_mode IS NULL OR mapping_mode IN ('preserved','ordinal-v1')", name='ck_import_mapping'),
        sa.CheckConstraint("mapping_prefix ~ '^[0-9a-f]{16}$'", name='ck_import_prefix'),
        sa.CheckConstraint('received_bytes>=0 AND received_events>=0 AND wire_bytes>=0 AND stored_bytes>=0 AND next_sequence>=0', name='ck_import_progress'))
    for name, columns in (('uq_import_active_workspace', ['workspace_id']),
                          ('uq_import_reserved_slug', ['workspace_id', 'slug'])):
        op.create_index(name, 'project_imports', columns, unique=True,
                        postgresql_where=sa.text("state IN ('staging','verified','activating')"))
    op.create_index('ix_import_maintenance', 'project_imports', ['state', 'last_progress_at'])
    op.create_table('project_import_batches',
        sa.Column('import_id', pg.UUID(as_uuid=True), sa.ForeignKey('project_imports.id', ondelete='CASCADE'), primary_key=True),
        sa.Column('sequence', sa.BigInteger(), primary_key=True),
        sa.Column('sha256', sa.Text(), nullable=False),
        sa.Column('length', sa.Integer(), nullable=False),
        sa.Column('encoding', sa.Text(), nullable=False),
        sa.Column('content', sa.LargeBinary(), nullable=False),
        sa.Column('fragment', pg.JSONB(none_as_null=True), nullable=True),
        sa.CheckConstraint("encoding IN ('jsonl','fragment')", name='ck_import_batch_encoding'),
        sa.CheckConstraint('sequence>=0 AND length BETWEEN 1 AND 1048576 AND octet_length(content)=length', name='ck_import_batch_length'),
        sa.CheckConstraint("sha256 ~ '^[0-9a-f]{64}$'", name='ck_import_batch_hash'))
    op.create_table('context_event_origins',
        sa.Column('event_id', pg.UUID(as_uuid=True), sa.ForeignKey('context_events.event_id', ondelete='CASCADE'), primary_key=True),
        sa.Column('import_id', pg.UUID(as_uuid=True), sa.ForeignKey('project_imports.id', ondelete='CASCADE'), nullable=False),
        *(sa.Column(name, pg.UUID(as_uuid=True), nullable=False) for name in
          ('package_event_id', 'source_instance_id', 'source_event_id', 'source_principal_id')),
        sa.Column('source_provenance', sa.Text(), nullable=False),
        sa.Column('source_authentication', pg.JSONB(none_as_null=True), nullable=True),
        sa.CheckConstraint("source_provenance IN ('authenticated','legacy_caller_supplied','imported')", name='ck_origin_provenance'))
    op.create_index('ix_origin_import', 'context_event_origins', ['import_id'])
    for name, kind in (('import_id', pg.UUID(as_uuid=True)), ('import_events', sa.BigInteger()), ('import_bytes', sa.BigInteger())):
        op.add_column('operation_audit', sa.Column(name, kind, nullable=True))
    # A narrow definer trigger records a monotonic downgrade boundary; runtime
    # cannot reset it even after the associated workspace has been purged.
    op.execute('''CREATE FUNCTION public.contitext_import_completed() RETURNS trigger
        LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
        BEGIN
            IF NEW.state='completed' THEN UPDATE public.core_instance SET imports_completed=true WHERE singleton=1; END IF;
            RETURN NULL;
        END $$''')
    op.execute('REVOKE ALL ON FUNCTION public.contitext_import_completed() FROM PUBLIC')
    op.execute('''CREATE TRIGGER contitext_import_completed AFTER INSERT OR UPDATE OF state
        ON public.project_imports FOR EACH ROW EXECUTE FUNCTION public.contitext_import_completed()''')


def downgrade():
    connection = op.get_bind()
    if connection.scalar(sa.text("SELECT imports_completed FROM core_instance WHERE singleton=1")):
        raise RuntimeError('completed project import history exists; downgrade requires a verified pre-import backup')
    if connection.scalar(sa.text("SELECT EXISTS (SELECT 1 FROM project_imports WHERE state IN ('staging','verified','activating'))")):
        raise RuntimeError('active project imports exist; abort them before downgrade')
    op.execute('DROP TRIGGER contitext_import_completed ON public.project_imports')
    op.execute('DROP FUNCTION public.contitext_import_completed()')
    op.drop_table('context_event_origins')
    op.drop_table('project_import_batches')
    op.drop_table('project_imports')
    for name in ('import_id', 'import_events', 'import_bytes'):
        op.drop_column('operation_audit', name)
    op.drop_column('core_instance', 'imports_completed')
