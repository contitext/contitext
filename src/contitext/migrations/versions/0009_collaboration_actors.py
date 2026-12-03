"""Explicit actor categories, bounded delegation and opt-in collaboration policy."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg

revision='0009_collaboration_actors'
down_revision='0008_instance_identity'
branch_labels=depends_on=None


def upgrade():
    op.add_column('principals',sa.Column('actor_kind',sa.Text(),nullable=False,server_default='legacy'))
    op.add_column('principals',sa.Column('classification_revision',pg.UUID(as_uuid=True),nullable=False,server_default=sa.text('gen_random_uuid()')))
    op.create_check_constraint('ck_principals_actor_kind','principals',"actor_kind IN ('legacy','human','agent','service_account')")
    op.add_column('workspaces',sa.Column('authorization_policy',sa.Text(),nullable=False,server_default='legacy-v1'))
    op.add_column('workspaces',sa.Column('authorization_revision',pg.UUID(as_uuid=True),nullable=False,server_default=sa.text('gen_random_uuid()')))
    op.create_check_constraint('ck_workspaces_authorization_policy','workspaces',"authorization_policy IN ('legacy-v1','collaboration-v1')")
    op.add_column('workspace_members',sa.Column('generation',pg.UUID(as_uuid=True),nullable=False,server_default=sa.text('gen_random_uuid()')))
    op.add_column('project_acl',sa.Column('membership_generation',pg.UUID(as_uuid=True),nullable=True))
    op.create_table('actor_delegations',
        sa.Column('id',pg.UUID(as_uuid=True),primary_key=True),
        sa.Column('actor_principal_id',pg.UUID(as_uuid=True),sa.ForeignKey('principals.id',ondelete='RESTRICT'),nullable=False),
        sa.Column('sponsor_principal_id',pg.UUID(as_uuid=True),sa.ForeignKey('principals.id',ondelete='RESTRICT'),nullable=False),
        sa.Column('revision',pg.UUID(as_uuid=True),nullable=False,server_default=sa.text('gen_random_uuid()')),
        sa.Column('workspace_ids',pg.JSONB(),nullable=False),
        sa.Column('project_ids',pg.JSONB(),nullable=False),
        sa.Column('operations',pg.JSONB(),nullable=False),
        sa.Column('created_at',sa.DateTime(timezone=True),nullable=False,server_default=sa.text('clock_timestamp()')),
        sa.Column('revoked_at',sa.DateTime(timezone=True),nullable=True),
        sa.CheckConstraint('actor_principal_id <> sponsor_principal_id',name='ck_delegation_distinct_sponsor'))
    op.create_index('uq_active_actor_delegation','actor_delegations',['actor_principal_id'],unique=True,
                    postgresql_where=sa.text('revoked_at IS NULL'))
    op.add_column('external_grants',sa.Column('resource',sa.Text(),nullable=True))
    for table in ('credentials','external_grants'):
        op.add_column(table,sa.Column('authorization_policy',sa.Text(),nullable=False,server_default='legacy-v1'))
        op.add_column(table,sa.Column('project_ids',pg.JSONB(none_as_null=True),nullable=True))
        op.add_column(table,sa.Column('classification_revision',pg.UUID(as_uuid=True),nullable=True))
        op.add_column(table,sa.Column('delegation_id',pg.UUID(as_uuid=True),nullable=True))
        op.add_column(table,sa.Column('delegation_revision',pg.UUID(as_uuid=True),nullable=True))
        op.create_check_constraint('ck_'+table+'_authorization_policy',table,"authorization_policy IN ('legacy-v1','collaboration-v1')")
        op.create_foreign_key('fk_'+table+'_delegation',table,'actor_delegations',['delegation_id'],['id'],ondelete='RESTRICT')


def downgrade():
    connection=op.get_bind()
    used=connection.execute(sa.text("""SELECT
        EXISTS (SELECT 1 FROM principals WHERE actor_kind <> 'legacy') OR
        EXISTS (SELECT 1 FROM workspaces WHERE authorization_policy <> 'legacy-v1') OR
        EXISTS (SELECT 1 FROM credentials WHERE authorization_policy <> 'legacy-v1') OR
        EXISTS (SELECT 1 FROM external_grants WHERE authorization_policy <> 'legacy-v1') OR
        EXISTS (SELECT 1 FROM actor_delegations)""")).scalar_one()
    if used:
        raise RuntimeError('collaboration identity/policy data exists; downgrade would remove authorization boundaries')
    op.drop_column('external_grants','resource')
    for table in ('credentials','external_grants'):
        op.drop_constraint('fk_'+table+'_delegation',table,type_='foreignkey')
        op.drop_constraint('ck_'+table+'_authorization_policy',table,type_='check')
        for column in ('delegation_revision','delegation_id','classification_revision','project_ids','authorization_policy'):
            op.drop_column(table,column)
    op.drop_table('actor_delegations')
    op.drop_column('project_acl','membership_generation')
    op.drop_column('workspace_members','generation')
    op.drop_constraint('ck_workspaces_authorization_policy','workspaces',type_='check')
    op.drop_column('workspaces','authorization_revision')
    op.drop_column('workspaces','authorization_policy')
    op.drop_constraint('ck_principals_actor_kind','principals',type_='check')
    op.drop_column('principals','classification_revision')
    op.drop_column('principals','actor_kind')
