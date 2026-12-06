"""SQLAlchemy models for the Contitext foundation schema."""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import Integer, BigInteger, Boolean, LargeBinary, CheckConstraint, DateTime, ForeignKey, Index, Text, UniqueConstraint, func, text
from sqlalchemy.dialects.postgresql import JSONB, UUID as PGUUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class CoreInstance(Base):
    __tablename__ = "core_instance"
    __table_args__ = (CheckConstraint("singleton = 1", name="ck_core_instance_singleton"),)

    singleton: Mapped[int] = mapped_column(Integer, primary_key=True)
    instance_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False, unique=True)
    lifecycle_irreversible: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text('false'))
    imports_completed: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text('false'))


class LifecycleColumns:
    lifecycle_restore_state: Mapped[str | None] = mapped_column(Text, nullable=True)
    lifecycle_state: Mapped[str] = mapped_column(Text, nullable=False, server_default='active')
    lifecycle_changed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    lifecycle_changed_by: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), ForeignKey('principals.id', ondelete='RESTRICT'), nullable=True)
    lifecycle_revision: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False, server_default=text('gen_random_uuid()'))
    purge_after: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class Workspace(LifecycleColumns, Base):
    __tablename__ = "workspaces"
    __table_args__ = (CheckConstraint("slug ~ '^[A-Za-z0-9][A-Za-z0-9._-]*$' AND length(slug) <= 128", name="ck_workspaces_slug"),
                     CheckConstraint("authorization_policy IN ('legacy-v1','collaboration-v1')", name="ck_workspaces_authorization_policy"))

    id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True, default=uuid4, server_default=text("gen_random_uuid()"))
    slug: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    display_name: Mapped[str] = mapped_column(Text, nullable=False)
    authorization_policy: Mapped[str] = mapped_column(Text, nullable=False, server_default='legacy-v1')
    membership_revision: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False, server_default=text('gen_random_uuid()'))
    authorization_revision: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False, server_default=text('gen_random_uuid()'))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class WorkspaceMember(Base):
    __tablename__ = "workspace_members"
    __table_args__ = (CheckConstraint("role IN ('member', 'owner')", name="ck_workspace_members_role"),)

    workspace_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("workspaces.id", ondelete="CASCADE"), primary_key=True)
    principal_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("principals.id", ondelete="CASCADE"), primary_key=True)
    role: Mapped[str] = mapped_column(Text, nullable=False)
    generation: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False, server_default=text('gen_random_uuid()'))


class Project(LifecycleColumns, Base):
    __tablename__ = "projects"
    access_revision: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False, server_default=text('gen_random_uuid()'))

    __table_args__ = (
        UniqueConstraint("workspace_id", "slug", name="uq_projects_workspace_slug"),
        CheckConstraint("slug ~ '^[A-Za-z0-9][A-Za-z0-9._-]*$' AND length(slug) <= 128", name="ck_projects_slug"),
    )

    id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True, default=uuid4, server_default=text("gen_random_uuid()"))
    workspace_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("workspaces.id", ondelete="RESTRICT"), nullable=False)
    slug: Mapped[str] = mapped_column(Text, nullable=False)
    display_name: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class Principal(Base):
    __tablename__ = "principals"
    __table_args__ = (CheckConstraint("actor_kind IN ('legacy','human','agent','service_account')",name='ck_principals_actor_kind'),)

    id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True)
    config_revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    deletion_requested_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    deletion_execute_after: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    deletion_request_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), nullable=True)
    erased_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    actor_kind: Mapped[str] = mapped_column(Text, nullable=False, server_default='legacy')
    classification_revision: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False, server_default=text('gen_random_uuid()'))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class ProjectACL(Base):
    __tablename__ = "project_acl"
    __table_args__ = (CheckConstraint("role IN ('reader', 'writer', 'owner')", name="ck_project_acl_role"),)

    project_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("projects.id", ondelete="CASCADE"), primary_key=True)
    principal_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("principals.id", ondelete="CASCADE"), primary_key=True)
    role: Mapped[str] = mapped_column(Text, nullable=False)
    membership_generation: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True),nullable=True)


class ActorDelegation(Base):
    __tablename__='actor_delegations'
    __table_args__=(CheckConstraint('actor_principal_id <> sponsor_principal_id',name='ck_delegation_distinct_sponsor'),
                   Index('uq_active_actor_delegation','actor_principal_id',unique=True,postgresql_where=text('revoked_at IS NULL')))

    id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True),primary_key=True)
    actor_principal_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True),ForeignKey('principals.id',ondelete='RESTRICT'),nullable=False)
    sponsor_principal_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True),ForeignKey('principals.id',ondelete='RESTRICT'),nullable=False)
    revision: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True),nullable=False,server_default=text('gen_random_uuid()'))
    workspace_ids: Mapped[list[str]] = mapped_column(JSONB,nullable=False)
    project_ids: Mapped[list[str]] = mapped_column(JSONB,nullable=False)
    operations: Mapped[list[str]] = mapped_column(JSONB,nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True),nullable=False,server_default=func.clock_timestamp())
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True),nullable=True)


class Credential(Base):
    __tablename__ = "credentials"
    purpose: Mapped[str] = mapped_column(Text, nullable=False, server_default='context')
    __table_args__ = (CheckConstraint("token_hash ~ '^[0-9a-f]{64}$'", name="ck_credentials_hash"),
                     CheckConstraint("authorization_policy IN ('legacy-v1','collaboration-v1')",name='ck_credentials_authorization_policy'))

    id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True)
    principal_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("principals.id", ondelete="RESTRICT"), nullable=False, index=True)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    token_hash: Mapped[str] = mapped_column(Text, unique=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.clock_timestamp(), nullable=False)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    workspace_ids: Mapped[list[str] | None] = mapped_column(JSONB(none_as_null=True), nullable=True)
    operations: Mapped[list[str] | None] = mapped_column(JSONB(none_as_null=True), nullable=True)
    resource: Mapped[str | None] = mapped_column(Text, nullable=True)
    authorization_policy: Mapped[str] = mapped_column(Text,nullable=False,server_default='legacy-v1')
    project_ids: Mapped[list[str] | None] = mapped_column(JSONB(none_as_null=True),nullable=True)
    classification_revision: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True),nullable=True)
    delegation_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True),ForeignKey('actor_delegations.id',ondelete='RESTRICT'),nullable=True)
    delegation_revision: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True),nullable=True)


class ExternalIdentity(Base):
    __tablename__ = "external_identities"
    __table_args__ = (UniqueConstraint("issuer", "subject", name="uq_external_identity_subject"),)

    id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True)
    issuer: Mapped[str] = mapped_column(Text, nullable=False)
    subject: Mapped[str] = mapped_column(Text, nullable=False)
    principal_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("principals.id", ondelete="RESTRICT"), nullable=False)


class ExternalGrant(Base):
    __tablename__ = "external_grants"
    purpose: Mapped[str] = mapped_column(Text, nullable=False, server_default='context')
    __table_args__=(CheckConstraint("authorization_policy IN ('legacy-v1','collaboration-v1')",name='ck_external_grants_authorization_policy'),)

    id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True)
    identity_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("external_identities.id", ondelete="RESTRICT"), nullable=False)
    workspace_ids: Mapped[list[str]] = mapped_column(JSONB, nullable=False)
    operations: Mapped[list[str]] = mapped_column(JSONB, nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    resource: Mapped[str | None] = mapped_column(Text, nullable=True)
    authorization_policy: Mapped[str] = mapped_column(Text,nullable=False,server_default='legacy-v1')
    project_ids: Mapped[list[str] | None] = mapped_column(JSONB(none_as_null=True),nullable=True)
    classification_revision: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True),nullable=True)
    delegation_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True),ForeignKey('actor_delegations.id',ondelete='RESTRICT'),nullable=True)
    delegation_revision: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True),nullable=True)


class OperatorOperation(Base):
    __tablename__ = "operator_operations"

    actor: Mapped[str] = mapped_column(Text, primary_key=True)
    operation_id: Mapped[str] = mapped_column(Text, primary_key=True)
    action: Mapped[str] = mapped_column(Text, nullable=False)
    request_hash: Mapped[str] = mapped_column(Text, nullable=False)
    result: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.clock_timestamp(), nullable=False)


class CredentialAudit(Base):
    __tablename__ = "credential_audit"
    __table_args__ = (CheckConstraint("action IN ('issued', 'imported', 'rotated', 'revoked')", name="ck_credential_audit_action"),)

    id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True)
    credential_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("credentials.id", ondelete="RESTRICT"), nullable=False, index=True)
    action: Mapped[str] = mapped_column(Text, nullable=False)
    related_credential_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), ForeignKey("credentials.id", ondelete="RESTRICT"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.clock_timestamp(), nullable=False)


class ScopeBinding(Base):
    __tablename__ = "scope_bindings"

    principal_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("principals.id", ondelete="CASCADE"), primary_key=True)
    scope_id: Mapped[str] = mapped_column(Text, primary_key=True)
    project_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("projects.id", ondelete="CASCADE"), nullable=False)
    session_id: Mapped[str] = mapped_column(Text, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class ContextEvent(Base):
    __tablename__ = "context_events"
    authentication: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True), nullable=True)
    __table_args__ = (
        CheckConstraint("authentication IS NULL OR (jsonb_typeof(authentication)='object' AND authentication->>'principal_id' IS NOT NULL AND authentication->>'principal_id'=principal_id::text)", name="ck_context_event_authentication"),
        CheckConstraint("event_kind IN ('note', 'decision', 'question', 'checkpoint', 'handoff')", name="ck_context_events_kind"),
        UniqueConstraint("project_id", "idempotency_key", name="uq_context_events_project_idempotency"),
        Index("ix_context_events_project_created_event", "project_id", "created_at", "event_id"),
        Index("ix_context_events_project_kind_created", "project_id", "event_kind", "created_at"),
        Index("ix_context_events_meta_task_id", "project_id", text("(event_metadata->>'task_id')")),
        Index("ix_context_events_meta_supersedes", "project_id", text("(event_metadata->>'supersedes')")),
        Index("ix_context_events_meta_resolves", "project_id", text("(event_metadata->>'resolves')")),
        Index("ix_context_events_project_source", "project_id", "source_kind", "source_id"),
        Index("ix_context_events_payload_search", text("to_tsvector('simple', lower(coalesce(payload::text, '')))"), postgresql_using="gin"),
    )

    event_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True)
    project_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("projects.id", ondelete="CASCADE"), nullable=False)
    principal_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("principals.id", ondelete="RESTRICT"), nullable=False)
    scope_id: Mapped[str] = mapped_column(Text, nullable=False)
    session_id: Mapped[str] = mapped_column(Text, nullable=False)
    agent_id: Mapped[str] = mapped_column(Text, nullable=False)
    source_kind: Mapped[str] = mapped_column(Text, nullable=False)
    source_id: Mapped[str] = mapped_column(Text, nullable=False)
    event_kind: Mapped[str] = mapped_column(Text, nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    event_metadata: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True), nullable=True)
    idempotency_key: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.clock_timestamp(), nullable=False
    )


class ProjectionOffset(Base):
    __tablename__ = "projection_offsets"

    project_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("projects.id", ondelete="CASCADE"), primary_key=True)
    last_event_created_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_event_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), ForeignKey("context_events.event_id", ondelete="SET NULL"), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class WorkspacePolicy(Base):
    __tablename__ = "workspace_policies"

    workspace_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("workspaces.id", ondelete="CASCADE"), primary_key=True)
    limits: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    suspended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class WorkspaceUsage(Base):
    __tablename__ = "workspace_usage"

    workspace_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("workspaces.id", ondelete="CASCADE"), primary_key=True)
    window_start: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    requests: Mapped[int] = mapped_column(BigInteger, nullable=False)


class AuditPolicy(Base):
    __tablename__ = 'audit_policy'
    __table_args__ = (
        CheckConstraint('singleton=1', name='ck_audit_policy_singleton'),
        CheckConstraint('security_retention_days BETWEEN 1 AND 3650', name='ck_audit_retention'),
        CheckConstraint('security_max_records BETWEEN 1 AND 1000000', name='ck_audit_capacity'),
    )
    singleton: Mapped[int] = mapped_column(Integer, primary_key=True)
    security_retention_days: Mapped[int] = mapped_column(Integer, nullable=False, server_default='30')
    security_max_records: Mapped[int] = mapped_column(Integer, nullable=False, server_default='10000')
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.clock_timestamp())
    last_pruned_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.clock_timestamp())


class OperationAudit(Base):
    lifecycle_operation_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), nullable=True)
    __tablename__ = 'operation_audit'
    import_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), nullable=True)
    import_events: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    import_bytes: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    __table_args__ = (
        CheckConstraint("actor_kind IN ('legacy','human','agent','service_account','trusted_operator','unauthenticated')", name='ck_audit_actor_kind'),
        CheckConstraint("credential_kind IN ('config','database','external','trusted_operator','none')", name='ck_audit_credential_kind'),
        CheckConstraint("credential_policy IS NULL OR credential_policy IN ('legacy-v1','collaboration-v1')", name='ck_audit_credential_policy'),
        CheckConstraint("workspace_policy IS NULL OR workspace_policy IN ('legacy-v1','collaboration-v1')", name='ck_audit_workspace_policy'),
        CheckConstraint("operation ~ '^[a-z][a-z_.]{0,63}$'", name='ck_audit_operation'),
        CheckConstraint("outcome IN ('success','denied','error')", name='ck_audit_outcome'),
        CheckConstraint("visibility IN ('security','workspace','project')", name='ck_audit_visibility'),
        CheckConstraint("(visibility<>'workspace' OR workspace_id IS NOT NULL) AND (visibility<>'project' OR (workspace_id IS NOT NULL AND project_id IS NOT NULL))", name='ck_audit_visible_target'),
        CheckConstraint("outcome='success' OR (visibility='security' AND workspace_id IS NULL AND project_id IS NULL AND event_id IS NULL AND subject_principal_id IS NULL AND subject_credential_id IS NULL AND related_credential_id IS NULL)", name='ck_audit_denied_target'),
        CheckConstraint("(subject_credential_id IS NULL AND subject_credential_kind IS NULL) OR (subject_credential_id IS NOT NULL AND subject_credential_kind IN ('database','external'))", name='ck_audit_subject_credential'),
        CheckConstraint("previous_role IS NULL OR previous_role IN ('reader','writer','owner','member')", name='ck_audit_previous_role'),
        CheckConstraint("new_role IS NULL OR new_role IN ('reader','writer','owner','member')", name='ck_audit_new_role'),
        Index('ix_audit_security_time', 'created_at', 'id', postgresql_where=text("visibility='security'")),
        Index('ix_audit_project_time', 'project_id', 'created_at', 'id', postgresql_where=text("visibility='project'")),
        Index('ix_audit_workspace_time', 'workspace_id', 'created_at', 'id', postgresql_where=text("visibility='workspace'")),
    )
    id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True)
    correlation_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    instance_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    principal_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), ForeignKey('principals.id',ondelete='RESTRICT'), nullable=True)
    actor_kind: Mapped[str] = mapped_column(Text, nullable=False)
    sponsor_principal_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), ForeignKey('principals.id',ondelete='RESTRICT'), nullable=True)
    credential_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), nullable=True)
    credential_kind: Mapped[str] = mapped_column(Text, nullable=False)
    credential_policy: Mapped[str | None] = mapped_column(Text, nullable=True)
    workspace_policy: Mapped[str | None] = mapped_column(Text, nullable=True)
    delegation_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), nullable=True)
    operator_reference: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), nullable=True)
    workspace_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), nullable=True)
    project_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), nullable=True)
    event_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), nullable=True)
    subject_principal_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), ForeignKey('principals.id',ondelete='RESTRICT'), nullable=True)
    subject_credential_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), nullable=True)
    subject_credential_kind: Mapped[str | None] = mapped_column(Text, nullable=True)
    related_credential_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), nullable=True)
    previous_role: Mapped[str | None] = mapped_column(Text, nullable=True)
    new_role: Mapped[str | None] = mapped_column(Text, nullable=True)
    authorization_revision: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), nullable=True)
    operation: Mapped[str] = mapped_column(Text, nullable=False)
    outcome: Mapped[str] = mapped_column(Text, nullable=False)
    visibility: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.clock_timestamp())


class ManagementOperation(Base):
    __tablename__ = 'management_operations'
    __table_args__ = (
        CheckConstraint("action IN ('membership','project_access','workspace_leave','project_leave')",name='ck_management_action'),
        CheckConstraint("request_hash ~ '^[0-9a-f]{64}$'",name='ck_management_request_hash'),
    )
    principal_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True),ForeignKey('principals.id',ondelete='RESTRICT'),primary_key=True)
    operation_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True),primary_key=True)
    workspace_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True),ForeignKey('workspaces.id',ondelete='CASCADE'),nullable=False)
    project_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True),ForeignKey('projects.id',ondelete='CASCADE'),nullable=True)
    subject_principal_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True),ForeignKey('principals.id',ondelete='RESTRICT'),nullable=False)
    action: Mapped[str] = mapped_column(Text,nullable=False)
    request_hash: Mapped[str] = mapped_column(Text,nullable=False)
    result: Mapped[dict[str, Any]] = mapped_column(JSONB,nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True),nullable=False,server_default=func.clock_timestamp())


class ProjectImport(Base):
    __tablename__ = 'project_imports'
    __table_args__ = (
        CheckConstraint("state IN ('staging','verified','activating','completed','aborted','expired')", name='ck_import_state'),
        CheckConstraint("mapping_mode IS NULL OR mapping_mode IN ('preserved','ordinal-v1')", name='ck_import_mapping'),
        CheckConstraint("mapping_prefix ~ '^[0-9a-f]{16}$'", name='ck_import_prefix'),
        CheckConstraint('received_bytes>=0 AND received_events>=0 AND wire_bytes>=0 AND stored_bytes>=0 AND next_sequence>=0', name='ck_import_progress'),
        Index('uq_import_active_workspace', 'workspace_id', unique=True,
              postgresql_where=text("state IN ('staging','verified','activating')")),
        Index('uq_import_reserved_slug', 'workspace_id', 'slug', unique=True,
              postgresql_where=text("state IN ('staging','verified','activating')")),
    )
    id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True)
    workspace_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey('workspaces.id', ondelete='CASCADE'), nullable=False)
    creator_principal_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey('principals.id', ondelete='RESTRICT'), nullable=False)
    slug: Mapped[str] = mapped_column(Text, nullable=False)
    display_name: Mapped[str] = mapped_column(Text, nullable=False)
    state: Mapped[str] = mapped_column(Text, nullable=False, server_default='staging')
    manifest: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    request_hash: Mapped[str] = mapped_column(Text, nullable=False)
    mapping_prefix: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    mapping_mode: Mapped[str | None] = mapped_column(Text, nullable=True)
    report: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True), nullable=True)
    activation_identity: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True), nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    partial_event: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True), nullable=True)
    received_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False, server_default='0')
    received_events: Mapped[int] = mapped_column(BigInteger, nullable=False, server_default='0')
    wire_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False, server_default='0')
    stored_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False, server_default='0')
    next_sequence: Mapped[int] = mapped_column(BigInteger, nullable=False, server_default='0')
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.clock_timestamp())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.clock_timestamp())
    last_progress_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.clock_timestamp())


class ProjectImportBatch(Base):
    __tablename__ = 'project_import_batches'
    __table_args__ = (
        CheckConstraint("encoding IN ('jsonl','fragment')", name='ck_import_batch_encoding'),
        CheckConstraint('sequence>=0 AND length BETWEEN 1 AND 1048576 AND octet_length(content)=length', name='ck_import_batch_length'),
        CheckConstraint("sha256 ~ '^[0-9a-f]{64}$'", name='ck_import_batch_hash'),
    )
    import_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey('project_imports.id', ondelete='CASCADE'), primary_key=True)
    sequence: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    sha256: Mapped[str] = mapped_column(Text, nullable=False)
    length: Mapped[int] = mapped_column(Integer, nullable=False)
    encoding: Mapped[str] = mapped_column(Text, nullable=False)
    content: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    fragment: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True), nullable=True)


class ContextEventOrigin(Base):
    __tablename__ = 'context_event_origins'
    __table_args__ = (CheckConstraint("source_provenance IN ('authenticated','legacy_caller_supplied','imported')", name='ck_origin_provenance'),)
    event_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey('context_events.event_id', ondelete='CASCADE'), primary_key=True)
    import_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey('project_imports.id', ondelete='CASCADE'), nullable=False)
    # Immediate source ID is needed for normalized verification after re-import.
    # The exported origin below always keeps the earliest historical attribution.
    package_event_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    source_instance_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    source_event_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    source_principal_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    source_provenance: Mapped[str] = mapped_column(Text, nullable=False)
    source_authentication: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True), nullable=True)


class LifecycleOperation(Base):
    __tablename__ = 'lifecycle_operations'
    principal_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey('principals.id', ondelete='RESTRICT'), primary_key=True)
    operation_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True)
    action: Mapped[str] = mapped_column(Text, nullable=False)
    target_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    request_hash: Mapped[str] = mapped_column(Text, nullable=False)
    result: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.clock_timestamp())


class MaintenanceCursor(Base):
    __tablename__ = 'maintenance_cursors'
    kind: Mapped[str] = mapped_column(Text, primary_key=True)
    last_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), nullable=True)


class AccountDeletion(Base):
    __tablename__ = 'account_deletions'
    id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True)
    principal_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey('principals.id', ondelete='RESTRICT'), nullable=False)
    state: Mapped[str] = mapped_column(Text, nullable=False, server_default='pending')
    requested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    execute_after: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    identity_fingerprint: Mapped[str] = mapped_column(Text, nullable=False)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
