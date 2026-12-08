"""Stable application-layer request and response contracts."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class AccessRole(StrEnum):
    reader = "reader"
    writer = "writer"
    owner = "owner"


class EventKind(StrEnum):
    note = "note"
    decision = "decision"
    question = "question"
    checkpoint = "checkpoint"
    handoff = "handoff"


class RecordEventKind(StrEnum):
    note = "note"
    decision = "decision"
    question = "question"
    checkpoint = "checkpoint"


class BindProjectRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    project_id: str = Field(min_length=1)
    scope_id: str = Field(min_length=1)
    session_id: str = Field(min_length=1)
    if_unbound: bool = Field(default=False, strict=True)


class ProjectBinding(BaseModel):
    principal_id: UUID
    project_id: str
    scope_id: str
    session_id: str
    updated_at: datetime


class EventMetadata(BaseModel):
    """Explicit provenance/lifecycle fields; arbitrary payload keys have no authority."""
    model_config = ConfigDict(extra="forbid", revalidate_instances="always")
    task_id: str | None = Field(default=None, min_length=1, max_length=128, pattern=r"^[A-Za-z0-9][A-Za-z0-9._:-]*$")
    candidate: bool = Field(default=False, strict=True)
    supersedes: UUID | None = None
    resolves: UUID | None = None


class AssemblyOptions(BaseModel):
    model_config = ConfigDict(extra="forbid")
    task_id: str | None = Field(default=None, min_length=1, max_length=128, pattern=r"^[A-Za-z0-9][A-Za-z0-9._:-]*$")
    token_budget: int = Field(default=4000, ge=1024, le=32000, strict=True)


class AssembledContext(BaseModel):
    project_id: str
    task_id: str | None
    token_budget: int
    budget_unit: str = "compact_json_utf8_bytes"
    used_budget: int = 0
    omitted_events: int = 0
    context: dict[str, Any]


class RecordContextRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", revalidate_instances="always")

    project_id: str = Field(min_length=1)
    scope_id: str = Field(min_length=1)
    session_id: str = Field(min_length=1)
    agent_id: str = Field(min_length=1)
    source_kind: str = Field(min_length=1)
    source_id: str = Field(min_length=1)
    event_kind: RecordEventKind
    payload: dict[str, Any]
    idempotency_key: str = Field(min_length=1)
    event_metadata: EventMetadata | None = None
    expected_binding_updated_at: datetime | None = None


class StoreContextEventRequest(BaseModel):
    """Internal persistence contract; handoffs enter only via HandoffRequest."""

    model_config = ConfigDict(extra="forbid")

    project_id: str = Field(min_length=1)
    scope_id: str = Field(min_length=1)
    session_id: str = Field(min_length=1)
    agent_id: str = Field(min_length=1)
    source_kind: str = Field(min_length=1)
    source_id: str = Field(min_length=1)
    event_kind: EventKind
    payload: dict[str, Any]
    idempotency_key: str = Field(min_length=1)
    event_metadata: EventMetadata | None = None
    expected_binding_updated_at: datetime | None = None


class HandoffRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    project_id: str = Field(min_length=1)
    scope_id: str = Field(min_length=1)
    session_id: str = Field(min_length=1)
    agent_id: str = Field(min_length=1)
    source_kind: str = Field(min_length=1)
    source_id: str = Field(min_length=1)
    summary: str = Field(min_length=1)
    next_action: str = Field(min_length=1)
    completed: list[str] = Field(default_factory=list)
    current: list[str] = Field(default_factory=list)
    blockers: list[str] = Field(default_factory=list)
    idempotency_key: str = Field(min_length=1)
    event_metadata: EventMetadata | None = None
    expected_binding_updated_at: datetime | None = None


class EventAuthentication(BaseModel):
    model_config = ConfigDict(extra='forbid')
    provenance: Literal['authenticated']
    principal_id: UUID
    actor_kind: Literal['legacy', 'human', 'agent', 'service_account']
    sponsor_principal_id: UUID | None
    credential_id: UUID | None
    credential_kind: Literal['config', 'database', 'external']
    credential_policy: Literal['legacy-v1', 'collaboration-v1']
    workspace_policy: Literal['legacy-v1', 'collaboration-v1']
    delegation_id: UUID | None
    instance_id: UUID
    operation: Literal['context_record', 'context_handoff']
    outcome: Literal['success']
    correlation_id: UUID
    recorded_at: datetime


class EventOrigin(BaseModel):
    model_config = ConfigDict(extra='forbid')
    source_instance_id: UUID
    source_event_id: UUID
    source_principal_id: UUID
    source_provenance: Literal['authenticated', 'legacy_caller_supplied', 'imported']
    source_authentication: EventAuthentication | None


class ContextEventResult(BaseModel):
    authentication: EventAuthentication | None = None
    origin: EventOrigin | None = None
    provenance: Literal['legacy_caller_supplied', 'authenticated', 'imported'] = 'legacy_caller_supplied'

    @model_validator(mode='after')
    def provenance_from_stored_evidence(self):
        if self.origin is not None and self.authentication is not None:
            raise ValueError('imported attribution cannot assert local authentication')
        self.provenance = 'imported' if self.origin is not None else 'authenticated' if self.authentication is not None else 'legacy_caller_supplied'
        return self

    event_id: UUID
    project_id: str
    principal_id: UUID
    scope_id: str
    session_id: str
    agent_id: str
    source_kind: str
    source_id: str
    event_kind: EventKind
    payload: dict[str, Any]
    idempotency_key: str
    event_metadata: EventMetadata | None = None
    created_at: datetime


class ProjectOverview(BaseModel):
    project_id: str
    display_name: str
    status: str


class CreateProjectRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", revalidate_instances="always")

    project_id: str = Field(min_length=1, max_length=257, pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]*(/[A-Za-z0-9][A-Za-z0-9._-]*)?$")
    display_name: str = Field(min_length=1, max_length=256)

    @field_validator("display_name")
    @classmethod
    def nonblank_name(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("display_name must not be blank")
        return value


class AccessibleProject(ProjectOverview):
    role: AccessRole


class ProjectListPage(BaseModel):
    projects: list[AccessibleProject]
    next_cursor: str | None


class ProjectContext(BaseModel):
    """Bounded hydration bundle in fixed startup order."""

    overview: ProjectOverview
    status: ContextEventResult | None
    unresolved_questions: list[ContextEventResult]
    recent_decisions: list[ContextEventResult]
    latest_handoff: ContextEventResult | None


class ContextSearchResult(BaseModel):
    event: ContextEventResult
    rank: float


class ContextSearchPage(BaseModel):
    query: str
    results: list[ContextSearchResult]
    total_count: int
    next_cursor: str | None


class ContextEventPage(BaseModel):
    """A project's events, newest first."""
    events: list[ContextEventResult]
    next_cursor: str | None
    # Account names of the events' authors, by principal ID, so people can see who wrote what.
    authors: dict[str, str] = Field(default_factory=dict)


class ProjectionResult(BaseModel):
    project_id: str
    projected_event_ids: list[UUID]
    files_changed: list[str]
    last_event_created_at: datetime | None
    last_event_id: UUID | None
