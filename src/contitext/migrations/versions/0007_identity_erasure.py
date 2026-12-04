"""Non-authenticating identity tombstones preserve shared event references."""
from alembic import op
import sqlalchemy as sa

revision = '0007_identity_erasure'
down_revision = '0006_hosting_policy'
branch_labels = depends_on = None


def upgrade():
    op.add_column('principals', sa.Column('erased_at', sa.DateTime(timezone=True), nullable=True))


def downgrade():
    if op.get_bind().scalar(sa.text('SELECT EXISTS (SELECT 1 FROM principals WHERE erased_at IS NOT NULL)')):
        raise RuntimeError('erased identities exist; refusing to remove authentication enforcement')
    op.drop_column('principals', 'erased_at')
