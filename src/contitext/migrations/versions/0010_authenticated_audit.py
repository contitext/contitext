"""Server-derived event attribution and bounded security/permission audit."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg

revision='0010_authenticated_audit'
down_revision='0009_collaboration_actors'
branch_labels=depends_on=None


def upgrade():
    op.add_column('context_events',sa.Column('authentication',pg.JSONB(none_as_null=True),nullable=True))
    op.create_check_constraint('ck_context_event_authentication','context_events',
        "authentication IS NULL OR (jsonb_typeof(authentication)='object' AND authentication->>'principal_id' IS NOT NULL AND authentication->>'principal_id'=principal_id::text)")
    op.create_table('audit_policy',
        sa.Column('singleton',sa.Integer(),primary_key=True),
        sa.Column('security_retention_days',sa.Integer(),nullable=False,server_default='30'),
        sa.Column('security_max_records',sa.Integer(),nullable=False,server_default='10000'),
        sa.Column('updated_at',sa.DateTime(timezone=True),nullable=False,server_default=sa.text('clock_timestamp()')),
        sa.Column('last_pruned_at',sa.DateTime(timezone=True),nullable=False,server_default=sa.text('clock_timestamp()')),
        sa.CheckConstraint('singleton=1',name='ck_audit_policy_singleton'),
        sa.CheckConstraint('security_retention_days BETWEEN 1 AND 3650',name='ck_audit_retention'),
        sa.CheckConstraint('security_max_records BETWEEN 1 AND 1000000',name='ck_audit_capacity'))
    op.execute('INSERT INTO audit_policy(singleton) VALUES (1)')
    op.create_table('operation_audit',
        sa.Column('id',pg.UUID(as_uuid=True),primary_key=True),
        sa.Column('correlation_id',pg.UUID(as_uuid=True),nullable=False),
        sa.Column('instance_id',pg.UUID(as_uuid=True),nullable=False),
        sa.Column('principal_id',pg.UUID(as_uuid=True),sa.ForeignKey('principals.id',ondelete='RESTRICT'),nullable=True),
        sa.Column('actor_kind',sa.Text(),nullable=False),
        sa.Column('sponsor_principal_id',pg.UUID(as_uuid=True),sa.ForeignKey('principals.id',ondelete='RESTRICT'),nullable=True),
        sa.Column('credential_id',pg.UUID(as_uuid=True),nullable=True),
        sa.Column('credential_kind',sa.Text(),nullable=False),
        sa.Column('credential_policy',sa.Text(),nullable=True),
        sa.Column('workspace_policy',sa.Text(),nullable=True),
        sa.Column('delegation_id',pg.UUID(as_uuid=True),nullable=True),
        sa.Column('operator_reference',pg.UUID(as_uuid=True),nullable=True),
        sa.Column('workspace_id',pg.UUID(as_uuid=True),nullable=True),
        sa.Column('project_id',pg.UUID(as_uuid=True),nullable=True),
        sa.Column('event_id',pg.UUID(as_uuid=True),nullable=True),
        sa.Column('subject_principal_id',pg.UUID(as_uuid=True),sa.ForeignKey('principals.id',ondelete='RESTRICT'),nullable=True),
        sa.Column('subject_credential_id',pg.UUID(as_uuid=True),nullable=True),
        sa.Column('subject_credential_kind',sa.Text(),nullable=True),
        sa.Column('related_credential_id',pg.UUID(as_uuid=True),nullable=True),
        sa.Column('previous_role',sa.Text(),nullable=True),
        sa.Column('new_role',sa.Text(),nullable=True),
        sa.Column('authorization_revision',pg.UUID(as_uuid=True),nullable=True),
        sa.Column('operation',sa.Text(),nullable=False),
        sa.Column('outcome',sa.Text(),nullable=False),
        sa.Column('visibility',sa.Text(),nullable=False),
        sa.Column('created_at',sa.DateTime(timezone=True),nullable=False,server_default=sa.text('clock_timestamp()')),
        sa.CheckConstraint("actor_kind IN ('legacy','human','agent','service_account','trusted_operator','unauthenticated')",name='ck_audit_actor_kind'),
        sa.CheckConstraint("credential_kind IN ('config','database','external','trusted_operator','none')",name='ck_audit_credential_kind'),
        sa.CheckConstraint("credential_policy IS NULL OR credential_policy IN ('legacy-v1','collaboration-v1')",name='ck_audit_credential_policy'),
        sa.CheckConstraint("workspace_policy IS NULL OR workspace_policy IN ('legacy-v1','collaboration-v1')",name='ck_audit_workspace_policy'),
        sa.CheckConstraint("operation ~ '^[a-z][a-z_.]{0,63}$'",name='ck_audit_operation'),
        sa.CheckConstraint("outcome IN ('success','denied','error')",name='ck_audit_outcome'),
        sa.CheckConstraint("visibility IN ('security','workspace','project')",name='ck_audit_visibility'),
        sa.CheckConstraint("(visibility<>'workspace' OR workspace_id IS NOT NULL) AND (visibility<>'project' OR (workspace_id IS NOT NULL AND project_id IS NOT NULL))",name='ck_audit_visible_target'),
        sa.CheckConstraint("outcome='success' OR (visibility='security' AND workspace_id IS NULL AND project_id IS NULL AND event_id IS NULL AND subject_principal_id IS NULL AND subject_credential_id IS NULL AND related_credential_id IS NULL)",name='ck_audit_denied_target'),
        sa.CheckConstraint("(subject_credential_id IS NULL AND subject_credential_kind IS NULL) OR (subject_credential_id IS NOT NULL AND subject_credential_kind IN ('database','external'))",name='ck_audit_subject_credential'),
        sa.CheckConstraint("previous_role IS NULL OR previous_role IN ('reader','writer','owner','member')",name='ck_audit_previous_role'),
        sa.CheckConstraint("new_role IS NULL OR new_role IN ('reader','writer','owner','member')",name='ck_audit_new_role'))
    op.create_index('ix_audit_security_time','operation_audit',['created_at','id'],postgresql_where=sa.text("visibility='security'"))
    op.create_index('ix_audit_project_time','operation_audit',['project_id','created_at','id'],postgresql_where=sa.text("visibility='project'"))
    op.create_index('ix_audit_workspace_time','operation_audit',['workspace_id','created_at','id'],postgresql_where=sa.text("visibility='workspace'"))
    # Runtime needs INSERT, never broad DELETE of permission history. These narrow
    # definer functions prune security rows only and use a fixed safe search path.
    op.execute('''CREATE FUNCTION public.contitext_prune_security_audit(reserve_slot boolean DEFAULT false)
        RETURNS bigint LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
        DECLARE retention integer; capacity integer; removed bigint; extra bigint; audit_now timestamptz;
        BEGIN
            PERFORM pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtextextended('contitext:security-audit-capacity',0));
            SELECT security_retention_days,security_max_records INTO STRICT retention,capacity
                FROM public.audit_policy WHERE singleton=1;
            audit_now:=pg_catalog.clock_timestamp();
            DELETE FROM public.operation_audit WHERE visibility='security'
                AND created_at<audit_now-pg_catalog.make_interval(days=>retention);
            GET DIAGNOSTICS removed=ROW_COUNT;
            DELETE FROM public.operation_audit WHERE id IN (
                SELECT id FROM public.operation_audit WHERE visibility='security' ORDER BY created_at,id
                LIMIT GREATEST((SELECT count(*) FROM public.operation_audit WHERE visibility='security')
                    -capacity+CASE WHEN reserve_slot THEN 1 ELSE 0 END,0));
            GET DIAGNOSTICS extra=ROW_COUNT;
            UPDATE public.audit_policy SET last_pruned_at=audit_now WHERE singleton=1;
            RETURN removed+extra;
        END $$''')
    op.execute('REVOKE ALL ON FUNCTION public.contitext_prune_security_audit(boolean) FROM PUBLIC')
    op.execute('''CREATE FUNCTION public.contitext_bound_security_audit() RETURNS trigger
        LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
        BEGIN
            IF NEW.visibility='security' THEN PERFORM public.contitext_prune_security_audit(true); END IF;
            RETURN NEW;
        END $$''')
    op.execute('REVOKE ALL ON FUNCTION public.contitext_bound_security_audit() FROM PUBLIC')
    op.execute('''CREATE TRIGGER contitext_bound_security_audit BEFORE INSERT ON public.operation_audit
        FOR EACH ROW EXECUTE FUNCTION public.contitext_bound_security_audit()''')


def downgrade():
    connection=op.get_bind()
    if connection.execute(sa.text('''SELECT EXISTS (SELECT 1 FROM context_events WHERE authentication IS NOT NULL)
        OR EXISTS (SELECT 1 FROM operation_audit)''')).scalar_one():
        raise RuntimeError('authenticated attribution/audit history exists; downgrade would discard audit evidence')
    op.execute('DROP TRIGGER contitext_bound_security_audit ON public.operation_audit')
    op.execute('DROP FUNCTION public.contitext_bound_security_audit()')
    op.execute('DROP FUNCTION public.contitext_prune_security_audit(boolean)')
    op.drop_table('operation_audit')
    op.drop_table('audit_policy')
    op.drop_constraint('ck_context_event_authentication','context_events',type_='check')
    op.drop_column('context_events','authentication')
