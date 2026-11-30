"""Add external subjects, bounded grants and idempotent operator operations."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg

revision = '0005_hosting_identity'
down_revision = '0004_context_metadata'
branch_labels = depends_on = None


def upgrade():
    op.add_column('credentials', sa.Column('resource', sa.Text(), nullable=True))
    for name in ('workspace_ids', 'operations'):
        op.add_column('credentials', sa.Column(name, pg.JSONB(none_as_null=True), nullable=True))
    op.create_table('external_identities',
        sa.Column('id', pg.UUID(as_uuid=True), primary_key=True),
        sa.Column('issuer', sa.Text(), nullable=False),
        sa.Column('subject', sa.Text(), nullable=False),
        sa.Column('principal_id', pg.UUID(as_uuid=True), sa.ForeignKey('principals.id', ondelete='RESTRICT'), nullable=False),
        sa.UniqueConstraint('issuer', 'subject', name='uq_external_identity_subject'))
    op.create_table('external_grants',
        sa.Column('id', pg.UUID(as_uuid=True), primary_key=True),
        sa.Column('identity_id', pg.UUID(as_uuid=True), sa.ForeignKey('external_identities.id', ondelete='RESTRICT'), nullable=False),
        sa.Column('workspace_ids', pg.JSONB(), nullable=False),
        sa.Column('operations', pg.JSONB(), nullable=False),
        sa.Column('expires_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('revoked_at', sa.DateTime(timezone=True), nullable=True))
    op.create_table('operator_operations',
        sa.Column('actor', sa.Text(), primary_key=True),
        sa.Column('operation_id', sa.Text(), primary_key=True),
        sa.Column('action', sa.Text(), nullable=False),
        sa.Column('request_hash', sa.Text(), nullable=False),
        sa.Column('result', pg.JSONB(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.clock_timestamp(), nullable=False))


def downgrade():
    for table in ('external_grants', 'external_identities', 'operator_operations'):
        if op.get_bind().execute(sa.text(f'SELECT EXISTS (SELECT 1 FROM {table})')).scalar_one():
            raise RuntimeError('hosting identity data exists; restore a verified pre-upgrade backup')
    if op.get_bind().execute(sa.text('SELECT EXISTS (SELECT 1 FROM credentials WHERE workspace_ids IS NOT NULL OR operations IS NOT NULL OR resource IS NOT NULL)')).scalar_one():
        raise RuntimeError('scoped credentials exist; refusing to broaden their permissions')
    for table in ('external_grants', 'external_identities', 'operator_operations'):
        op.drop_table(table)
    for name in ('operations', 'workspace_ids'):
        op.drop_column('credentials', name)
    op.drop_column('credentials', 'resource')
