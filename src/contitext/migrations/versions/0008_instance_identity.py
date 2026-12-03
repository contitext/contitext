"""Persist one stable deployment identity across restarts and upgrades."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg

revision = '0008_instance_identity'
down_revision = '0007_identity_erasure'
branch_labels = depends_on = None


def upgrade():
    op.create_table('core_instance',
        sa.Column('singleton', sa.Integer(), primary_key=True),
        sa.Column('instance_id', pg.UUID(as_uuid=True), nullable=False, unique=True),
        sa.CheckConstraint('singleton = 1', name='ck_core_instance_singleton'))
    op.execute('INSERT INTO core_instance (singleton, instance_id) VALUES (1, gen_random_uuid())')


def downgrade():
    # Older binaries cannot satisfy verified profiles. Restoring/re-enrolling
    # identity explicitly is required after a downgrade/re-upgrade cycle.
    op.drop_table('core_instance')
