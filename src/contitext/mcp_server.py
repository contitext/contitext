"""Official-SDK stdio MCP adapter over the shared application service."""

from __future__ import annotations

import os
from datetime import datetime
from typing import Annotated, Any, Callable

from pydantic import Field

from mcp.server.fastmcp import FastMCP

from contitext.auth import AuthenticationError, PrincipalIdentity
from contitext.config import Settings
from contitext.db import create_database_engine, create_session_factory, require_current_schema, SchemaCheckError
from contitext.repository import Repository
from contitext.schemas import (
    BindProjectRequest,
    AccessibleProject,
    CreateProjectRequest,
    ProjectListPage,
    ContextEventResult,
    ContextSearchPage,
    HandoffRequest,
    ProjectBinding,
    ProjectContext,
    EventMetadata,
    AssembledContext,
    RecordEventKind,
    RecordContextRequest,
)
from contitext.service import ContextService


def create_mcp_server(service: ContextService, principal: PrincipalIdentity | Callable[[], PrincipalIdentity],
                      *, run_in_threads: bool = False, instance_id=None, **server_options) -> FastMCP:
    from contitext.auth import require_context
    if not callable(principal):
        require_context(principal)
    server = FastMCP("contitext", log_level="WARNING", **server_options)
    from contitext import __version__
    from contitext.versioning import RUNTIME_KEY, version_document, check_client, CompatibilityError
    server._mcp_server.version = __version__
    original_capabilities = server._mcp_server.get_capabilities
    def version_capabilities(*args, **kwargs):
        capabilities = original_capabilities(*args, **kwargs)
        capabilities.experimental = {**(capabilities.experimental or {}), RUNTIME_KEY: version_document()}
        return capabilities
    server._mcp_server.get_capabilities = version_capabilities
    audit_factory = getattr(getattr(service, '_repository', None), '_session_factory', None)

    def client_compatibility():
        try:
            params = server._mcp_server.request_context.session.client_params
        except LookupError:
            return None  # Direct in-process service tests have no MCP handshake.
        from contitext.versioning import HTTP_CLIENT
        return check_client(params.clientInfo if params else HTTP_CLIENT.get())

    def tool(**options):
        def decorate(function):
            if run_in_threads:
                from functools import wraps, partial
                import anyio
                @wraps(function)
                async def threaded(*args, **kwargs):
                    from sqlalchemy.exc import SQLAlchemyError
                    try:
                        result = await anyio.to_thread.run_sync(partial(function, *args, **kwargs), abandon_on_cancel=True)
                        import json
                        value = result.model_dump(mode='json') if hasattr(result, 'model_dump') else result
                        if len(json.dumps(value, default=str).encode()) > 1048576:
                            from contitext.limits import ResourceLimitError
                            raise ResourceLimitError('response_too_large_use_bounded_context_or_export')
                        return result
                    except SQLAlchemyError:
                        raise RuntimeError("Contitext storage is temporarily unavailable") from None
                return server.tool(**options)(threaded)
            return server.tool(**options)(function)
        return decorate

    def identity() -> PrincipalIdentity:
        try:
            return require_context(principal() if callable(principal) else principal)
        except AuthenticationError:
            if audit_factory is not None:
                from contitext.audit import denied
                denied(audit_factory, None, 'authenticate')
            raise

    @tool(name="project_bind", structured_output=True)
    def project_bind(scope_id: str, project_id: str, session_id: str, if_unbound: bool = False) -> ProjectBinding:
        """Bind explicitly, or preserve any existing authorized binding when if_unbound is true."""
        return service.bind_project(identity(), BindProjectRequest(
            project_id=project_id, scope_id=scope_id, session_id=session_id, if_unbound=if_unbound,
        ))

    @tool(name="project_current", structured_output=True)
    def project_current(scope_id: str) -> ProjectBinding:
        return service.current_project(identity(), scope_id)

    @tool(name="context_get", structured_output=True)
    def context_get(project_id: str, task_id: str | None = None, token_budget: int | None = None) -> dict[str, Any]:
        """Get legacy context, or request task-aware assembly with a conservative token budget."""
        # Keep the original top-level object: an MCP union return annotation
        # wraps it in {"result": ...}, which would break existing clients.
        return service.get_context(identity(), project_id, task_id=task_id, token_budget=token_budget).model_dump(mode="json")

    @tool(name="context_search", structured_output=True)
    def context_search(
        project_id: str,
        query: str,
        limit: int = 20,
        cursor: str | None = None,
    ) -> ContextSearchPage:
        return service.search_context(
            identity(), project_id, query, limit=limit, cursor=cursor
        )

    @tool(name="context_record", structured_output=True)
    def context_record(
        project_id: str,
        scope_id: str,
        session_id: str,
        agent_id: str,
        source_kind: str,
        source_id: str,
        event_kind: RecordEventKind,
        payload: dict[str, Any],
        idempotency_key: str,
        event_metadata: EventMetadata | None = None,
        expected_binding_updated_at: datetime | None = None,
    ) -> ContextEventResult:
        return service.record_context(identity(), RecordContextRequest(
            project_id=project_id,
            scope_id=scope_id,
            session_id=session_id,
            agent_id=agent_id,
            source_kind=source_kind,
            source_id=source_id,
            event_kind=event_kind,
            payload=payload,
            idempotency_key=idempotency_key,
            event_metadata=event_metadata,
            expected_binding_updated_at=expected_binding_updated_at,
        ))

    @tool(name="context_handoff", structured_output=True)
    def context_handoff(
        project_id: str,
        scope_id: str,
        session_id: str,
        agent_id: str,
        source_kind: str,
        source_id: str,
        summary: str,
        next_action: str,
        idempotency_key: str,
        completed: list[str] | None = None,
        current: list[str] | None = None,
        blockers: list[str] | None = None,
        event_metadata: EventMetadata | None = None,
        expected_binding_updated_at: datetime | None = None,
    ) -> ContextEventResult:
        return service.create_handoff(identity(), HandoffRequest(
            project_id=project_id,
            scope_id=scope_id,
            session_id=session_id,
            agent_id=agent_id,
            source_kind=source_kind,
            source_id=source_id,
            summary=summary,
            next_action=next_action,
            completed=completed or [],
            current=current or [],
            blockers=blockers or [],
            idempotency_key=idempotency_key,
            event_metadata=event_metadata,
            expected_binding_updated_at=expected_binding_updated_at,
        ))

    @tool(name="project_list", structured_output=True)
    def project_list(
        limit: Annotated[int, Field(ge=1, le=100)] = 100,
        cursor: str | None = None,
    ) -> ProjectListPage:
        """List projects accessible to the authenticated caller without selecting one."""
        return service.list_projects(identity(), limit=limit, cursor=cursor)

    @tool(name="project_create", structured_output=True)
    def project_create(project_id: str, display_name: str) -> AccessibleProject:
        """Create a project owned by the authenticated caller; does not bind a conversation."""
        return service.create_project(identity(), CreateProjectRequest(
            project_id=project_id, display_name=display_name,
        ))

    # Additive authenticated metadata lets a reconnecting bridge pin the account
    # without introducing another user tool or guessing identity from arguments.
    from mcp.types import ListToolsResult
    @server._mcp_server.list_tools()
    async def authenticated_catalog():
        compatibility = client_compatibility()
        metadata = {"io.contitext/principal_id": str(identity().principal_id), RUNTIME_KEY: version_document(), "io.contitext/lifecycle": 1,
            "io.contitext/credential_purpose": identity().purpose}
        if compatibility is not None:
            metadata['io.contitext/client_compatibility'] = compatibility
        if instance_id is not None:
            metadata.update({"io.contitext/instance_id": str(instance_id), "io.contitext/connection_protocol": 1})
        return ListToolsResult(tools=await server.list_tools(), _meta=metadata)

    # One server-generated correlation per RPC, shared with the worker thread.
    # SDK validation failures also get a bounded record with no tool arguments.
    from mcp import types
    from contitext.audit import correlation, denial_marker, denied
    from uuid import uuid4
    handler = server._mcp_server.request_handlers[types.CallToolRequest]
    async def bounded_result(request):
        correlation_token = correlation.set(correlation.get() or uuid4())
        marker_token = denial_marker.set(denial_marker.get() or {'recorded': False})
        try:
            try:
                compatibility = client_compatibility()
            except CompatibilityError as error:
                import json
                return types.ServerResult(types.CallToolResult(isError=True, content=[types.TextContent(
                    type='text', text=json.dumps({**error.details, 'message': str(error)}))],
                    _meta={RUNTIME_KEY: version_document()}))
            result = await handler(request)
            if run_in_threads and len(result.model_dump_json(by_alias=True, exclude_none=True).encode()) > 1048576:
                result = types.ServerResult(types.CallToolResult(isError=True, content=[types.TextContent(
                    type='text', text='{"code":"response_too_large_use_bounded_context_or_export"}')]))
            if result.root.isError and audit_factory is not None and not denial_marker.get()['recorded']:
                try:
                    caller = identity()
                except AuthenticationError:
                    caller = None
                import anyio
                from functools import partial
                await anyio.to_thread.run_sync(partial(denied, audit_factory, caller, 'mcp_request', outcome='error'))
            result.root.meta = {**(result.root.meta or {}), 'io.contitext/correlation_id': str(correlation.get()),
                RUNTIME_KEY: version_document()}
            if compatibility is not None:
                result.root.meta['io.contitext/client_compatibility'] = compatibility
            return result
        finally:
            denial_marker.reset(marker_token)
            correlation.reset(correlation_token)
    server._mcp_server.request_handlers[types.CallToolRequest] = bounded_result

    return server


def server_from_env() -> FastMCP:
    settings = Settings.from_env()
    token = os.environ.get("CONTITEXT_MCP_TOKEN", "")
    if not token:
        raise AuthenticationError("CONTITEXT_MCP_TOKEN is required")
    engine = create_database_engine(settings.database_url)
    try:
        require_current_schema(engine)
        factory = create_session_factory(engine)
        resolver = settings.credential_resolver(factory)
        resolver.resolve(token)
        service = ContextService(Repository(factory))
        from contitext.instance import instance_id
        server = create_mcp_server(service, lambda: resolver.resolve(token), instance_id=instance_id(factory))
    except BaseException:
        engine.dispose()
        raise
    # Keep the engine alive for the stdio server lifetime without exposing it as a tool.
    server._contitext_engine = engine
    return server


def main() -> None:
    import asyncio
    from contitext.updates import monitoring
    async def stdio():
        server = server_from_env()
        try:
            async with monitoring():
                await server.run_stdio_async()
        finally:
            server._contitext_engine.dispose()
    try:
        asyncio.run(stdio())
    except SchemaCheckError as error:
        import sys
        print(str(error), file=sys.stderr)
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
