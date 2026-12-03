"""Workspace resource policies and shared request accounting."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg

revision = '0006_hosting_policy'
down_revision = '0005_hosting_identity'
branch_labels = depends_on = None


def upgrade():
    op.create_table('workspace_policies',
        sa.Column('workspace_id',pg.UUID(as_uuid=True),sa.ForeignKey('workspaces.id',ondelete='CASCADE'),primary_key=True),
        sa.Column('limits',pg.JSONB(),nullable=False),
        sa.Column('suspended_at',sa.DateTime(timezone=True),nullable=True))
    op.create_table('workspace_usage',
        sa.Column('workspace_id',pg.UUID(as_uuid=True),sa.ForeignKey('workspaces.id',ondelete='CASCADE'),primary_key=True),
        sa.Column('window_start',sa.DateTime(timezone=True),nullable=False),
        sa.Column('requests',sa.BigInteger(),nullable=False))


def downgrade():
    if op.get_bind().execute(sa.text('SELECT EXISTS (SELECT 1 FROM workspace_policies)')).scalar_one():
        raise RuntimeError('workspace policies exist; refusing to remove enforcement')
    op.drop_table('workspace_usage')
    op.drop_table('workspace_policies')
