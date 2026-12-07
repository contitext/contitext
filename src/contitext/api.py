"""Thin FastAPI adapter for the Contitext application service."""

from __future__ import annotations

import logging
import time
from typing import Any, Callable
from uuid import UUID, uuid4
from datetime import datetime

from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from contitext import __version__
from contitext.auth import AuthenticationError, GrantDeniedError, PrincipalIdentity, ProjectNotFoundError, TokenStore
from contitext.credentials import DatabaseTokenStore
from contitext.config import Settings
from contitext.db import create_database_engine, create_session_factory
from contitext.repository import BindingConflictError, BindingNotFoundError, IdempotencyConflictError, ProjectCreationConflictError, Repository
from contitext.projector import Projector
from contitext.schemas import (
    ContextEventPage,
    EventKind,
    EventMetadata,
    BindProjectRequest,
    CreateProjectRequest,
    HandoffRequest,
    RecordEventKind,
    RecordContextRequest,
)
from contitext.service import ContextService, WriterFencedError, ProjectionUnavailableError

logger = logging.getLogger("contitext.http")
bearer = HTTPBearer(auto_error=False)


class BindBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    project_id: str = Field(min_length=1)
    session_id: str = Field(min_length=1)
    if_unbound: bool = Field(default=False, strict=True)


class RecordBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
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


class HandoffBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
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


def create_app(
    *,
    service: ContextService | None = None,
    token_store: TokenStore | DatabaseTokenStore | None = None,
    projection: Callable[[PrincipalIdentity, str], Any] | None = None,
) -> FastAPI:
    owned_engine = None
    if service is None or token_store is None:
        settings = Settings.from_env()
        owned_engine = create_database_engine(settings.database_url)
        factory = create_session_factory(owned_engine)
        if service is None:
            configured_projector = None
            if projection is None:
                import os
                projects_root = os.environ.get("CONTITEXT_PROJECTS_ROOT")
                if projects_root:
                    configured_projector = Projector(factory, projects_root, legacy_marker_prefixes=tuple(
                        prefix.strip() for prefix in os.environ.get("CONTITEXT_LEGACY_MARKER_PREFIXES", "").split(",") if prefix.strip()
                    ))
            service = ContextService(Repository(factory), configured_projector)
        if token_store is None:
            token_store = settings.credential_resolver(factory)
    if token_store is None:
        raise AuthenticationError("local bearer token resolver is required")

    app = FastAPI(
        title="Contitext",
        version=__version__,
        docs_url=None,
        redoc_url=None,
    )
    app.state.service = service
    app.state.token_store = token_store
    app.state.projection = projection
    app.state.engine = owned_engine

    @app.get('/version')
    def running_version():
        from contitext.versioning import compatibility_document
        return compatibility_document()

    from contextlib import asynccontextmanager
    from contitext.updates import monitoring
    previous_lifespan = app.router.lifespan_context
    @asynccontextmanager
    async def version_lifespan(application):
        async with monitoring(), previous_lifespan(application):
            yield
    app.router.lifespan_context = version_lifespan

    audit_factory = getattr(getattr(service, '_repository', None), '_session_factory', None)
    from contitext.audit import correlation, denial_marker, denied, AuditUnavailableError

    @app.middleware("http")
    async def request_context(request: Request, call_next):
        request_id = str(uuid4())
        request.state.request_id = request_id
        correlation_token = correlation.set(UUID(request_id))
        marker_token = denial_marker.set({'recorded': False})
        started = time.monotonic()
        try:
            response = await call_next(request)
            response.headers["x-request-id"] = request_id
            if audit_factory is not None and response.status_code >= 400:
                from functools import partial
                from starlette.concurrency import run_in_threadpool
                await run_in_threadpool(partial(denied, audit_factory,
                    getattr(request.state, 'audit_identity', None), 'http_request',
                    outcome='denied' if response.status_code in (401, 403, 404) else 'error'))
            logger.info("http_request", extra={
                "request_id": request_id,
                "method": request.method if request.method in {'GET','POST','PUT','PATCH','DELETE','HEAD','OPTIONS'} else 'OTHER',
                "path": getattr(request.scope.get('route'), 'path', '<unmatched>'),
                "status_code": response.status_code,
                "duration_ms": round((time.monotonic() - started) * 1000, 3),
            })
            return response
        except Exception:
            if audit_factory is not None:
                from functools import partial
                from starlette.concurrency import run_in_threadpool
                await run_in_threadpool(partial(denied, audit_factory,
                    getattr(request.state, 'audit_identity', None), 'http_request', outcome='error'))
            raise
        finally:
            denial_marker.reset(marker_token)
            correlation.reset(correlation_token)

    def principal(
        request: Request,
        credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
    ) -> PrincipalIdentity:
        if credentials is None or credentials.scheme.lower() != "bearer":
            if audit_factory is not None:
                denied(audit_factory, None, "authenticate")
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="invalid bearer credential")
        try:
            identity = token_store.resolve(credentials.credentials)
            request.state.audit_identity = identity
            return identity
        except AuthenticationError as exc:
            if audit_factory is not None:
                denied(audit_factory, None, "authenticate")
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=str(exc)) from exc

    def context_principal(identity: PrincipalIdentity = Depends(principal)):
        from contitext.auth import require_context
        return require_context(identity)

    from contitext.limits import ResourceLimitError
    @app.exception_handler(ResourceLimitError)
    async def resource_limit(_: Request, exc: ResourceLimitError):
        from fastapi.responses import JSONResponse
        return JSONResponse({'error':exc.code},status_code=429 if exc.retry_after else 413,
            headers={'Retry-After':str(exc.retry_after)} if exc.retry_after else {})

    @app.exception_handler(AuditUnavailableError)
    async def audit_unavailable(_: Request, __: AuditUnavailableError):
        return _json_error(503, "audit storage is temporarily unavailable")

    @app.exception_handler(GrantDeniedError)
    async def grant_denied(_: Request, __: GrantDeniedError):
        return _json_error(403, "credential does not permit this operation")

    from contitext.lifecycle import LifecycleUnavailable

    @app.exception_handler(LifecycleUnavailable)
    async def lifecycle_unavailable(_: Request, exc: LifecycleUnavailable):
        return JSONResponse({'error': exc.code, 'message': str(exc)}, status_code=410 if exc.code == 'project_deleted' else 409)

    @app.exception_handler(ProjectNotFoundError)
    async def project_not_found(_: Request, __: ProjectNotFoundError):
        return _json_error(404, "project not found")

    @app.exception_handler(AuthenticationError)
    async def unprovisioned_identity(_: Request, __: AuthenticationError):
        return _json_error(401, "authenticated principal is not provisioned")

    @app.exception_handler(BindingNotFoundError)
    async def binding_not_found(_: Request, __: BindingNotFoundError):
        return _json_error(404, "scope is not bound")

    @app.exception_handler(ValueError)
    async def invalid_value(_: Request, exc: ValueError):
        return _json_error(422, str(exc))

    @app.exception_handler(BindingConflictError)
    @app.exception_handler(ProjectCreationConflictError)
    @app.exception_handler(IdempotencyConflictError)
    async def idempotency_conflict(_: Request, exc: IdempotencyConflictError):
        return _json_error(409, str(exc))

    @app.exception_handler(ProjectionUnavailableError)
    async def projection_unavailable(_: Request, exc: ProjectionUnavailableError):
        return _json_error(503, str(exc))

    @app.exception_handler(WriterFencedError)
    async def writers_fenced(_: Request, exc: WriterFencedError):
        return _json_error(503, str(exc))

    from contitext.management_http import install_rest
    install_rest(app, audit_factory, principal)
    from contitext.lifecycle_http import install_rest as install_lifecycle
    install_lifecycle(app, audit_factory, principal)
    if audit_factory is not None:
        from contitext.import_worker import ImportWorker
        from contitext.import_http import install_rest as install_imports
        worker = ImportWorker(audit_factory)
        install_imports(app, audit_factory, principal, worker)
        prior_lifespan = app.router.lifespan_context
        @asynccontextmanager
        async def import_lifespan(application):
            async with worker.lifespan(), prior_lifespan(application):
                yield
        app.router.lifespan_context = import_lifespan

        @app.get('/v1/export/{workspace}/{project}')
        def portable_export(workspace: str, project: str, request: Request, cursor: str | None = None,
                            limit: int = 100, identity=Depends(context_principal)):
            from contitext.management_http import _pins
            from contitext.portable import export_project
            pins = _pins(audit_factory, identity, request.headers)
            return JSONResponse(export_project(audit_factory, identity, f'{workspace}/{project}',
                                cursor=cursor, limit=limit), headers=pins)

    @app.get("/v1/audit/projects/{workspace}/{project}")
    def project_audit(workspace: str, project: str, limit: int = Query(default=100, ge=1, le=100),
                      cursor: str | None = None, identity: PrincipalIdentity = Depends(context_principal)):
        return service.audit_project(identity, workspace + '/' + project, limit=limit, cursor=cursor)

    @app.get("/v1/audit/workspaces/{workspace}")
    def workspace_audit(workspace: str, limit: int = Query(default=100, ge=1, le=100),
                        cursor: str | None = None, identity: PrincipalIdentity = Depends(context_principal)):
        return service.audit_workspace(identity, workspace, limit=limit, cursor=cursor)

    @app.get("/v1/projects")
    def list_projects(
        limit: int = Query(default=100, ge=1, le=100),
        cursor: str | None = None,
        identity: PrincipalIdentity = Depends(context_principal),
    ):
        return service.list_projects(identity, limit=limit, cursor=cursor)

    @app.post("/v1/projects", status_code=201)
    def create_project(body: CreateProjectRequest, identity: PrincipalIdentity = Depends(context_principal)):
        return service.create_project(identity, body)

    @app.put("/v1/scopes/{scope_id}/binding")
    def bind(scope_id: str, body: BindBody, identity: PrincipalIdentity = Depends(context_principal)):
        return service.bind_project(identity, BindProjectRequest(
            project_id=body.project_id, scope_id=scope_id, session_id=body.session_id, if_unbound=body.if_unbound,
        ))

    @app.get("/v1/scopes/{scope_id}/binding")
    def current(scope_id: str, identity: PrincipalIdentity = Depends(context_principal)):
        return service.current_project(identity, scope_id)

    @app.get("/v1/projects/{project_id:path}/context")
    def context(project_id: str, task_id: str | None = None, token_budget: int | None = Query(default=None, ge=1024, le=32000), identity: PrincipalIdentity = Depends(context_principal)):
        return service.get_context(identity, project_id, task_id=task_id, token_budget=token_budget)

    @app.get("/v1/projects/{project_id:path}/search")
    def search(
        project_id: str,
        q: str = Query(min_length=1),
        limit: int = Query(default=20, ge=1, le=100),
        cursor: str | None = None,
        identity: PrincipalIdentity = Depends(context_principal),
    ):
        return service.search_context(identity, project_id, q, limit=limit, cursor=cursor)

    @app.get("/v1/projects/{project_id:path}/events", response_model=ContextEventPage)
    def events(
        project_id: str,
        request: Request,
        limit: int = Query(default=20, ge=1, le=100),
        cursor: str | None = None,
        kind: list[EventKind] | None = Query(default=None),
        identity: PrincipalIdentity = Depends(context_principal),
    ):
        # Preview: newest first, for `contitext context log`. Pins as management does.
        page = service.list_events(identity, project_id, limit=limit, cursor=cursor,
                                   kinds=[k.value for k in kind] if kind else None)
        headers = {}
        if audit_factory is not None:
            from contitext.management_http import _pins, ManagementConflictError
            try:
                headers = _pins(audit_factory, identity, request.headers)
            except ManagementConflictError as error:
                return _json_error(409, str(error))
        return JSONResponse(page.model_dump(mode="json"), headers=headers)

    @app.post("/v1/projects/{project_id:path}/events", status_code=201)
    def record(project_id: str, body: RecordBody, identity: PrincipalIdentity = Depends(context_principal)):
        return service.record_context(identity, RecordContextRequest(
            project_id=project_id, **body.model_dump(),
        ))

    @app.post("/v1/projects/{project_id:path}/handoffs", status_code=201)
    def handoff(project_id: str, body: HandoffBody, identity: PrincipalIdentity = Depends(context_principal)):
        return service.create_handoff(identity, HandoffRequest(
            project_id=project_id, **body.model_dump(),
        ))

    @app.post("/v1/projects/{project_id:path}/projection")
    def project(project_id: str, identity: PrincipalIdentity = Depends(context_principal)):
        if projection is not None:
            return projection(identity, project_id)
        return service.project_context(identity, project_id)

    @app.get("/health/live")
    def live():
        return {"status": "live"}

    @app.get("/health/ready")
    def ready(response: Response):
        if not service.ready():
            response.status_code = 503
            return {"status": "not ready"}
        return {"status": "ready"}

    return app


def _json_error(status_code: int, detail: str):
    from fastapi.responses import JSONResponse
    return JSONResponse(status_code=status_code, content={"detail": detail})


def app_from_env() -> FastAPI:
    return create_app()
