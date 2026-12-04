"""Revisioned membership/project management and minimal retry receipts."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg

revision='0011_authorized_sharing'
down_revision='0010_authenticated_audit'
branch_labels=depends_on=None


def upgrade():
    op.add_column('workspaces',sa.Column('membership_revision',pg.UUID(as_uuid=True),nullable=False,server_default=sa.text('gen_random_uuid()')))
    op.add_column('projects',sa.Column('access_revision',pg.UUID(as_uuid=True),nullable=False,server_default=sa.text('gen_random_uuid()')))
    op.create_table('management_operations',
        sa.Column('principal_id',pg.UUID(as_uuid=True),sa.ForeignKey('principals.id',ondelete='RESTRICT'),primary_key=True),
        sa.Column('operation_id',pg.UUID(as_uuid=True),primary_key=True),
        sa.Column('workspace_id',pg.UUID(as_uuid=True),sa.ForeignKey('workspaces.id',ondelete='CASCADE'),nullable=False),
        sa.Column('project_id',pg.UUID(as_uuid=True),sa.ForeignKey('projects.id',ondelete='CASCADE'),nullable=True),
        sa.Column('subject_principal_id',pg.UUID(as_uuid=True),sa.ForeignKey('principals.id',ondelete='RESTRICT'),nullable=False),
        sa.Column('action',sa.Text(),nullable=False),sa.Column('request_hash',sa.Text(),nullable=False),
        sa.Column('result',pg.JSONB(),nullable=False),
        sa.Column('created_at',sa.DateTime(timezone=True),nullable=False,server_default=sa.text('clock_timestamp()')),
        sa.CheckConstraint("action IN ('membership','project_access','workspace_leave','project_leave')",name='ck_management_action'),
        sa.CheckConstraint("request_hash ~ '^[0-9a-f]{64}$'",name='ck_management_request_hash'))
    # All writers, including existing trusted administration, invalidate reviewed
    # revisions. Narrow definer triggers need no broader runtime UPDATE grants.
    op.execute('''CREATE FUNCTION public.contitext_membership_revision() RETURNS trigger
        LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
        BEGIN
            IF TG_OP<>'INSERT' THEN UPDATE public.workspaces SET membership_revision=pg_catalog.gen_random_uuid() WHERE id=OLD.workspace_id; END IF;
            IF TG_OP<>'DELETE' THEN UPDATE public.workspaces SET membership_revision=pg_catalog.gen_random_uuid() WHERE id=NEW.workspace_id; END IF;
            RETURN NULL;
        END $$''')
    op.execute('''CREATE FUNCTION public.contitext_access_revision() RETURNS trigger
        LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
        BEGIN
            IF TG_OP<>'INSERT' THEN UPDATE public.projects SET access_revision=pg_catalog.gen_random_uuid() WHERE id=OLD.project_id; END IF;
            IF TG_OP<>'DELETE' THEN UPDATE public.projects SET access_revision=pg_catalog.gen_random_uuid() WHERE id=NEW.project_id; END IF;
            RETURN NULL;
        END $$''')
    for name,table in (('membership','workspace_members'),('access','project_acl')):
        op.execute(f'REVOKE ALL ON FUNCTION public.contitext_{name}_revision() FROM PUBLIC')
        op.execute(f'CREATE TRIGGER contitext_{name}_revision AFTER INSERT OR UPDATE OR DELETE ON public.{table} FOR EACH ROW EXECUTE FUNCTION public.contitext_{name}_revision()')


def downgrade():
    if op.get_bind().scalar(sa.text('SELECT EXISTS (SELECT 1 FROM management_operations)')):
        raise RuntimeError('management receipts exist; downgrade would discard retry evidence')
    for name,table in (('membership','workspace_members'),('access','project_acl')):
        op.execute(f'DROP TRIGGER contitext_{name}_revision ON public.{table}')
        op.execute(f'DROP FUNCTION public.contitext_{name}_revision()')
    op.drop_table('management_operations')
    op.drop_column('projects','access_revision')
    op.drop_column('workspaces','membership_revision')
