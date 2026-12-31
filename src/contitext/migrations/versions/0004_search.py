"""Entries are found by relevance"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from contitext import ranking
revision = '0004_search'
down_revision = '0003_invitations'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('events', sa.Column('search', postgresql.TSVECTOR(), server_default=sa.text("''"), nullable=False))
    events = sa.table('events', sa.column('seq', sa.BigInteger), sa.column('text', sa.Text),
                      sa.column('search', postgresql.TSVECTOR))
    connection, last = op.get_bind(), -1
    while rows := connection.execute(sa.select(events.c.seq, events.c.text).where(events.c.seq > last)
                                     .order_by(events.c.seq).limit(500)).all():
        for seq, text in rows:
            connection.execute(sa.update(events).where(events.c.seq == seq).values(search=ranking.vector(text)))
        last = rows[-1][0]


def downgrade():
    op.drop_column('events', 'search')
