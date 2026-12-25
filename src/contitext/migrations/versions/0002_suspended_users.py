"""Users can be suspended"""
from alembic import op
import sqlalchemy as sa
revision = '0002_suspended_users'
down_revision = '0001_initial'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('users', sa.Column('suspended_at', sa.DateTime(timezone=True), nullable=True))


def downgrade():
    op.drop_column('users', 'suspended_at')
