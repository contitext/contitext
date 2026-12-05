"""Database-coordinated workspace limits; no process-local quota counters."""
from __future__ import annotations

import json
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select, text

from contitext.models import WorkspacePolicy


class Limits(BaseModel):
    model_config=ConfigDict(extra='forbid',frozen=True)
    max_projects: int=Field(default=1000,ge=1,le=1000000)
    max_events: int=Field(default=100000,ge=1,le=1000000000)
    max_storage_bytes: int=Field(default=104857600,ge=1,le=1099511627776)
    # Imports can carry large historical events without increasing ordinary
    # interactive HTTP/MCP request or hydration budgets.
    max_event_bytes: int=Field(default=131072,ge=1,le=2147483648)
    requests_per_minute: int=Field(default=600,ge=1,le=1000000)
    concurrent_requests: int=Field(default=8,ge=1,le=64)


class ResourceLimitError(RuntimeError):
    def __init__(self,code,*,retry_after=None):
        self.code,self.retry_after=code,retry_after
        super().__init__(json.dumps({'code':code,'retry_after_seconds':retry_after}))


def policy(session,workspace_id):
    row=session.get(WorkspacePolicy,workspace_id)
    return Limits.model_validate(row.limits) if row else None


def admit(session,workspace_id):
    # Deduplicate nested resolution of a binding in the same transaction.
    admitted=session.info.setdefault('contitext_admitted_workspaces',set())
    if workspace_id in admitted:
        return
    limits=policy(session,workspace_id)
    if limits is None:
        return
    # Transaction-scoped advisory slots are visible across workers and vanish
    # automatically on commit, rollback or process death.
    for slot in range(limits.concurrent_requests):
        acquired=session.scalar(text('SELECT pg_try_advisory_xact_lock(hashtextextended(:key,0))'),
            {'key':f'contitext:request:{workspace_id}:{slot}'})
        if acquired:
            break
    else:
        raise ResourceLimitError('workspace_concurrency_limit',retry_after=1)
    accepted=session.scalar(text('''
        INSERT INTO workspace_usage(workspace_id,window_start,requests)
        VALUES (:workspace,date_trunc('minute',clock_timestamp()),1)
        ON CONFLICT(workspace_id) DO UPDATE SET
          window_start=EXCLUDED.window_start,
          requests=CASE WHEN workspace_usage.window_start=EXCLUDED.window_start
                        THEN workspace_usage.requests+1 ELSE 1 END
        WHERE workspace_usage.window_start<>EXCLUDED.window_start OR workspace_usage.requests<:maximum
        RETURNING requests
    '''),{'workspace':workspace_id,'maximum':limits.requests_per_minute})
    if accepted is None:
        raise ResourceLimitError('workspace_rate_limit',retry_after=60)
    admitted.add(workspace_id)


def serialize_growth(session,workspace_id):
    session.execute(text('SELECT pg_advisory_xact_lock(hashtextextended(:key,0))'),
        {'key':f'contitext:growth:{workspace_id}'})


def check_project_growth(session,workspace_id):
    limits=policy(session,workspace_id)
    if limits is None:return
    serialize_growth(session,workspace_id)
    count=session.scalar(text('SELECT count(*) FROM projects WHERE workspace_id=:workspace'),{'workspace':workspace_id})
    if count>=limits.max_projects:
        raise ResourceLimitError('workspace_project_limit')


def check_event_growth(session,workspace_id,event_id):
    limits=policy(session,workspace_id)
    if limits is None:return
    # The caller holds the workspace growth lock before inserting. Count the
    # entire new stored event, including provenance, in this same transaction.
    size=session.scalar(text('SELECT octet_length(row_to_json(e)::text) FROM context_events e WHERE e.event_id=:event'),{'event':event_id})
    if size>limits.max_event_bytes:
        raise ResourceLimitError('event_size_limit')
    count,used=session.execute(text("""SELECT count(*),coalesce(sum(octet_length(row_to_json(e)::text)),0)
        FROM context_events e JOIN projects p ON p.id=e.project_id WHERE p.workspace_id=:workspace"""),{'workspace':workspace_id}).one()
    used += session.scalar(text('''SELECT coalesce(sum(octet_length(row_to_json(o)::text)),0)
        FROM context_event_origins o JOIN context_events e ON e.event_id=o.event_id
        JOIN projects p ON p.id=e.project_id WHERE p.workspace_id=:workspace'''), {'workspace':workspace_id})
    if count>limits.max_events:
        raise ResourceLimitError('workspace_event_limit')
    if used>limits.max_storage_bytes:
        raise ResourceLimitError('workspace_storage_limit')
