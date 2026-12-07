"""Authenticated, request-scoped MCP HTTP resource server."""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
import json
import os
import time
from urllib.parse import urlsplit
from uuid import UUID

import anyio
import httpx
from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.auth.provider import AccessToken
from mcp.server.auth.settings import AuthSettings
from mcp.server.transport_security import TransportSecuritySettings, RequestBodyLimitMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from contitext.audit import AuditUnavailableError
from contitext.auth import AuthenticationError, PrincipalIdentity
from contitext.credentials import digest
from contitext.db import create_database_engine, create_session_factory
from contitext.models import Credential, Principal
from contitext.operator_v1 import resolve_external_grant
from contitext.repository import Repository
from contitext.service import ContextService


from contitext.urls import secure_url


@dataclass(frozen=True)
class RemoteSettings:
    resource_url: str
    # Only needed for externally issued (introspected) tokens. Database-issued
    # ctx_ credentials work without an authorization server.
    issuer_url: str | None = None
    introspection_url: str | None = None
    introspection_client_id: str | None = None
    introspection_client_secret: str | None = field(default=None, repr=False)
    allowed_hosts: tuple[str, ...] = ()
    allowed_origins: tuple[str, ...] = ()
    max_body_bytes: int = 262144
    request_timeout: float = 20.0

    def __post_init__(self):
        for name in ('resource_url', 'issuer_url', 'introspection_url'):
            value = getattr(self, name)
            if value is not None:
                object.__setattr__(self, name, secure_url(value))
        if urlsplit(self.resource_url).path != '/mcp':
            raise ValueError('the resource URL must end with /mcp')
        if self.introspection_url and not self.issuer_url:
            raise ValueError('token introspection requires CONTITEXT_ISSUER_URL')
        if self.introspection_url and (not self.introspection_client_id or not self.introspection_client_secret):
            raise ValueError('introspection requires an explicit client ID and secret')
        if not 1024 <= self.max_body_bytes <= 4194304 or not 1 <= self.request_timeout <= 60:
            raise ValueError('invalid HTTP resource limits')

    @classmethod
    def from_env(cls):
        return cls(resource_url=os.environ['CONTITEXT_RESOURCE_URL'], issuer_url=os.environ.get('CONTITEXT_ISSUER_URL') or None,
            introspection_url=os.environ.get('CONTITEXT_INTROSPECTION_URL'),
            introspection_client_id=os.environ.get('CONTITEXT_INTROSPECTION_CLIENT_ID'),
            introspection_client_secret=os.environ.get('CONTITEXT_INTROSPECTION_CLIENT_SECRET'),
            allowed_hosts=tuple(filter(None, os.environ.get('CONTITEXT_ALLOWED_HOSTS', '').split(','))),
            allowed_origins=tuple(filter(None, os.environ.get('CONTITEXT_ALLOWED_ORIGINS', '').split(','))))


class CoreAccessToken(AccessToken):
    identity: PrincipalIdentity


class RemoteVerifier:
    def __init__(self, factory, settings: RemoteSettings, client: httpx.AsyncClient):
        self.factory, self.settings, self.client = factory, settings, client

    def database_token(self, token):
        with self.factory() as session:
            row = session.execute(select(Credential, Principal).join(Principal).where(
                Credential.token_hash == digest(token), Credential.revoked_at.is_(None), Principal.erased_at.is_(None),
                Credential.expires_at > datetime.now(timezone.utc),
                Credential.resource == self.settings.resource_url,
            )).one_or_none()
            if row is None:
                return None
            credential, principal = row
            if not credential.workspace_ids or not credential.operations:
                return None
            from contitext.auth import credential_identity
            identity = credential_identity(principal,credential,resource=self.settings.resource_url)
            return CoreAccessToken(token=token,client_id='core-credential',scopes=['contitext'],
                expires_at=int(credential.expires_at.timestamp()),resource=credential.resource,
                subject=str(principal.id),identity=identity)

    async def verify_token(self, token: str) -> AccessToken | None:
        if not token or len(token) > 4096:
            return None
        try:
            if token.startswith('ctx_'):
                return await anyio.to_thread.run_sync(self.database_token, token)
            if not self.settings.introspection_url:
                return None
            # Only an explicitly configured URL is contacted. Redirects, ambient
            # proxies and token-supplied discovery URLs cannot redirect secrets.
            async with asyncio.timeout(5):
                async with self.client.stream('POST', self.settings.introspection_url,
                    data={'token':token,'token_type_hint':'access_token'},
                    auth=(self.settings.introspection_client_id,self.settings.introspection_client_secret),
                    follow_redirects=False) as response:
                    if response.status_code != 200:
                        return None
                    body = bytearray()
                    async for chunk in response.aiter_bytes():
                        body.extend(chunk)
                        if len(body) > 65536:
                            return None
                claims = json.loads(body)
            if not isinstance(claims,dict) or claims.get('active') is not True:
                return None
            audience = claims.get('aud')
            if isinstance(audience,str):
                audience = [audience]
            expires = claims.get('exp')
            if (claims.get('iss') != self.settings.issuer_url or not isinstance(audience,list)
                    or self.settings.resource_url not in audience or type(expires) is not int
                    or expires <= time.time() or not isinstance(claims.get('sub'),str) or not claims['sub']
                    or not isinstance(claims.get('scope',''),str)
                    or claims.get('token_type','Bearer').lower() != 'bearer'):
                return None
            identity = await anyio.to_thread.run_sync(lambda: resolve_external_grant(self.factory,
                issuer=claims['iss'],subject=claims['sub'],grant_id=UUID(claims['contitext_grant_id']),resource=self.settings.resource_url))
            return CoreAccessToken(token=token,client_id=str(claims.get('client_id','external')),
                scopes=claims.get('scope','').split(),expires_at=expires,resource=self.settings.resource_url,
                subject=claims['sub'],claims={'iss':claims['iss']},identity=identity)
        except (AuthenticationError, SQLAlchemyError, httpx.HTTPError, TimeoutError, ValueError, KeyError, TypeError, AttributeError):
            return None


def request_identity() -> PrincipalIdentity:
    token = get_access_token()
    if not isinstance(token, CoreAccessToken):
        raise AuthenticationError('authenticated request identity is required')
    return token.identity


class HTTPGuard:
    def __init__(self, app, settings: RemoteSettings, factory=None):
        self.factory = factory
        self.app = RequestBodyLimitMiddleware(app, settings.max_body_bytes)
        self.import_app = RequestBodyLimitMiddleware(app, 1048576)
        self.settings = settings

    async def __call__(self, scope, receive, send):
        if scope['type'] != 'http':
            return await self.app(scope, receive, send)
        from contitext.audit import correlation, denial_marker, denied
        from functools import partial
        from uuid import uuid4
        request_id = uuid4()
        correlation_token = correlation.set(request_id)
        marker_token = denial_marker.set({'recorded': False})
        status_code = None
        async def correlated_send(message):
            nonlocal status_code
            if message['type'] == 'http.response.start':
                status_code = message['status']
                headers = [(name, value) for name, value in message.get('headers', []) if name.lower() != b'x-request-id']
                message = {**message, 'headers': [*headers, (b'x-request-id', str(request_id).encode())]}
            await send(message)
        try:
            await self._dispatch(scope, receive, correlated_send)
            if self.factory is not None and status_code in (401, 403, 413, 421, 500, 503, 504):
                operation = 'authenticate' if status_code in (401, 403) else 'http_request'
                outcome = 'denied' if status_code in (401, 403, 421) else 'error'
                await anyio.to_thread.run_sync(partial(denied, self.factory, None, operation, outcome=outcome), abandon_on_cancel=True)
        except Exception:
            if self.factory is not None:
                await anyio.to_thread.run_sync(partial(denied, self.factory, None, 'http_request', outcome='error'), abandon_on_cancel=True)
            raise
        finally:
            denial_marker.reset(marker_token)
            correlation.reset(correlation_token)

    async def _dispatch(self, scope, receive, send):
        if scope['type'] != 'http':
            return await self.app(scope, receive, send)
        headers = dict(scope['headers'])
        origin = urlsplit(self.settings.resource_url)
        hosts = self.settings.allowed_hosts or (origin.netloc,)
        origins = self.settings.allowed_origins or (origin.scheme+'://'+origin.netloc,)
        if headers.get(b'host',b'').decode('latin1') not in hosts:
            return await JSONResponse({'error':'invalid_host'},421)(scope,receive,send)
        if b'origin' in headers and headers[b'origin'].decode('latin1') not in origins:
            return await JSONResponse({'error':'invalid_origin'},403)(scope,receive,send)
        started = False
        async def guarded_send(message):
            nonlocal started
            if message['type'] == 'http.response.start':
                started = True
            await send(message)
        try:
            import_path = scope.get('path', '').startswith('/v1/imports/') or scope.get('path') == '/v1/imports'
            timeout = 600 if import_path and scope.get('path', '').endswith('/finalize') else self.settings.request_timeout
            async with asyncio.timeout(timeout):
                await (self.import_app if import_path else self.app)(scope, receive, guarded_send)
        except TimeoutError:
            if not started:
                await JSONResponse({'error':'request_timeout','outcome':'unknown'},504)(scope,receive,send)


class ClientVersionGuard:
    """After authentication/body limits, check each stateless MCP request's declaration."""
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope['type'] == 'http':
            token = get_access_token()
            if isinstance(token, CoreAccessToken) and token.identity.purpose != 'context':
                return await JSONResponse({'error': 'insufficient_scope'}, 403)(scope, receive, send)
        if scope['type'] != 'http' or scope['method'] != 'POST':
            return await self.app(scope, receive, send)
        from mcp.types import Implementation
        from pydantic import ValidationError
        from contitext.versioning import HTTP_CLIENT, CompatibilityError, check_client
        request = Request(scope, receive)
        body = await request.body()  # HTTPGuard's bounded body middleware already ran.
        try:
            payload = json.loads(body)
        except ValueError:
            payload = None
        info = None
        try:
            if 'contitext-client-version' in request.headers:
                protocol = request.headers.get('contitext-connection-protocol', '')
                protocol = int(protocol) if protocol.isascii() and protocol.isdigit() and len(protocol) < 7 else 0
                info = Implementation(name='contitext-client', version=request.headers['contitext-client-version'],
                    contitextProtocols={'connection': {'minimum': protocol, 'maximum': protocol}})
                check_client(info)
            if isinstance(payload, dict) and payload.get('method') == 'initialize':
                params = payload.get('params')
                try:
                    declared = Implementation.model_validate(params.get('clientInfo') if isinstance(params, dict) else None)
                except ValidationError:
                    pass  # The SDK returns its normal invalid-request response.
                else:
                    check_client(declared)
                    if info is None:
                        info = declared
        except CompatibilityError as error:
            identifier = payload.get('id') if isinstance(payload, dict) else None
            if type(identifier) not in (str, int):
                identifier = None
            return await JSONResponse({'jsonrpc': '2.0', 'id': identifier,
                'error': {'code': -32001, 'message': str(error), 'data': error.details}})(scope, receive, send)
        replayed = False
        async def replay():
            nonlocal replayed
            if not replayed:
                replayed = True
                return {'type': 'http.request', 'body': body, 'more_body': False}
            return await receive()
        token = HTTP_CLIENT.set(info)
        try:
            await self.app(scope, replay, send)
        finally:
            HTTP_CLIENT.reset(token)


def create_remote_app(factory, settings: RemoteSettings, *, introspection_client=None):
    from contitext.mcp_server import create_mcp_server
    client = introspection_client or httpx.AsyncClient(timeout=5,trust_env=False,follow_redirects=False)
    verifier = RemoteVerifier(factory,settings,client)
    origin = urlsplit(settings.resource_url)
    service = ContextService(Repository(factory,compatibility_workspace='',max_event_read_bytes=262144))
    from contitext.instance import instance_id
    server = create_mcp_server(service, request_identity,
        instance_id=instance_id(factory), run_in_threads=True, token_verifier=verifier,
        # The SDK requires an issuer value; without an external issuer it is never
        # advertised (see resource_metadata below) and no authorization routes exist.
        auth=AuthSettings(issuer_url=settings.issuer_url or origin.scheme+'://'+origin.netloc,resource_server_url=settings.resource_url,
                          required_scopes=['contitext'],validate_token_resource=True),
        stateless_http=True,json_response=True,max_request_body_size=settings.max_body_bytes,
        transport_security=TransportSecuritySettings(allowed_hosts=list(settings.allowed_hosts or (origin.netloc,)),
            allowed_origins=list(settings.allowed_origins or (origin.scheme+'://'+origin.netloc,))))
    @server.custom_route('/v1/export/{workspace}/{project}', methods=['GET'])
    async def export(request: Request):
        from functools import partial
        from contitext.auth import GrantDeniedError, ProjectNotFoundError
        from contitext.limits import ResourceLimitError
        from contitext.portable import export_project
        token=get_access_token()
        if not isinstance(token,CoreAccessToken):
            return JSONResponse({'error':'authentication_required'},401)
        if 'contitext' not in token.scopes:
            return JSONResponse({'error':'insufficient_scope'},403)
        if token.identity.purpose != 'context':
            return JSONResponse({'error':'insufficient_scope'},403)
        try:
            from contitext.management_http import _pins
            from contitext.management_v1 import ManagementConflictError
            pins = await anyio.to_thread.run_sync(partial(_pins, factory, token.identity, request.headers))
            result=await anyio.to_thread.run_sync(partial(export_project,factory,token.identity,
                request.path_params['workspace']+'/'+request.path_params['project'],
                cursor=request.query_params.get('cursor'),limit=int(request.query_params.get('limit','100'))),abandon_on_cancel=True)
            return JSONResponse(result, headers=pins)
        except ManagementConflictError:
            return JSONResponse({'error':'connection_identity_changed'},409)
        except ProjectNotFoundError:
            return JSONResponse({'error':'project_not_found'},404)
        except GrantDeniedError:
            return JSONResponse({'error':'insufficient_scope'},403)
        except ResourceLimitError as error:
            return JSONResponse({'error':error.code},429 if error.retry_after else 413,
                headers={'Retry-After':str(error.retry_after)} if error.retry_after else {})
        except ValueError:
            return JSONResponse({'error':'invalid_export_request'},422)
        except (SQLAlchemyError, AuditUnavailableError):
            return JSONResponse({'error':'storage_unavailable'},503)

    @server.custom_route('/v1/projects/{project:path}/events', methods=['GET'])
    async def events(request: Request):
        # `contitext context log`: the timeline newest first, with the identity pins.
        from functools import partial
        from contitext.auth import GrantDeniedError, ProjectNotFoundError
        from contitext.schemas import EventKind
        token=get_access_token()
        if not isinstance(token,CoreAccessToken):
            return JSONResponse({'error':'authentication_required'},401)
        if 'contitext' not in token.scopes or token.identity.purpose != 'context':
            return JSONResponse({'error':'insufficient_scope'},403)
        try:
            limit=int(request.query_params.get('limit','20'))
            kinds=[EventKind(k).value for k in request.query_params.getlist('kind')] or None
            if not 1 <= limit <= 100:
                raise ValueError('limit')
        except ValueError:
            return JSONResponse({'error':'invalid_events_request'},422)
        try:
            from contitext.management_http import _pins
            from contitext.management_v1 import ManagementConflictError
            pins = await anyio.to_thread.run_sync(partial(_pins, factory, token.identity, request.headers))
            page=await anyio.to_thread.run_sync(partial(service.list_events,token.identity,request.path_params['project'],
                limit=limit,cursor=request.query_params.get('cursor'),kinds=kinds),abandon_on_cancel=True)
            return JSONResponse(page.model_dump(mode='json'), headers=pins)
        except ManagementConflictError:
            return JSONResponse({'error':'connection_identity_changed'},409)
        except ProjectNotFoundError:
            return JSONResponse({'error':'project_not_found'},404)
        except GrantDeniedError:
            return JSONResponse({'error':'insufficient_scope'},403)
        except ValueError:
            return JSONResponse({'error':'invalid_events_request'},422)
        except (SQLAlchemyError, AuditUnavailableError):
            return JSONResponse({'error':'storage_unavailable'},503)

    async def permission_audit(request, *, project):
        from functools import partial
        from contitext.auth import GrantDeniedError, ProjectNotFoundError
        token = get_access_token()
        if not isinstance(token, CoreAccessToken):
            return JSONResponse({'error': 'authentication_required'}, 401)
        if 'contitext' not in token.scopes:
            return JSONResponse({'error': 'insufficient_scope'}, 403)
        target = request.path_params['workspace']
        method = service.audit_workspace
        if project:
            target += '/' + request.path_params['project']
            method = service.audit_project
        try:
            result = await anyio.to_thread.run_sync(partial(method, token.identity, target,
                limit=int(request.query_params.get('limit', '100')), cursor=request.query_params.get('cursor')), abandon_on_cancel=True)
            return JSONResponse(result.model_dump(mode='json'))
        except GrantDeniedError:
            return JSONResponse({'error': 'insufficient_scope'}, 403)
        except ProjectNotFoundError:
            return JSONResponse({'error': 'audit_target_not_found'}, 404)
        except ValueError:
            return JSONResponse({'error': 'invalid_audit_request'}, 422)
        except (SQLAlchemyError, AuditUnavailableError):
            return JSONResponse({'error': 'audit_storage_unavailable'}, 503)

    @server.custom_route('/v1/audit/projects/{workspace}/{project}', methods=['GET'])
    async def project_audit(request: Request):
        return await permission_audit(request, project=True)

    @server.custom_route('/v1/audit/workspaces/{workspace}', methods=['GET'])
    async def workspace_audit(request: Request):
        return await permission_audit(request, project=False)

    @server.custom_route('/version', methods=['GET'])
    async def running_version(request: Request):
        from contitext.versioning import compatibility_document
        return JSONResponse(compatibility_document())

    @server.custom_route('/health/ready', methods=['GET'])
    async def ready(request: Request):
        ok = await anyio.to_thread.run_sync(service.ready)
        return JSONResponse({'ok':ok},status_code=200 if ok else 503)
    from contitext.management_http import install_remote
    install_remote(server,factory)
    from contitext.lifecycle_http import install_remote as install_lifecycle
    install_lifecycle(server,factory)
    from contitext.import_worker import ImportWorker
    from contitext.import_http import install_remote as install_imports
    import_worker = ImportWorker(factory)
    install_imports(server, factory, import_worker)
    app = server.streamable_http_app()
    from mcp.server.auth.middleware.bearer_auth import RequireAuthMiddleware
    for route in app.routes:
        if getattr(route, 'path', None) == server.settings.streamable_http_path:
            if not isinstance(route.app, RequireAuthMiddleware):
                raise RuntimeError('MCP compatibility checks require the authenticated route')
            route.app.app = ClientVersionGuard(route.app.app)
    # The SDK's AnyHttpUrl normalizes a host-only issuer by adding '/'. Issuer
    # identifiers must remain exact in discovery, introspection and Core mapping.
    from mcp.server.auth.routes import cors_middleware
    from starlette.routing import Route
    async def resource_metadata(request: Request):
        metadata = {'resource': settings.resource_url,
            'scopes_supported': ['contitext'], 'bearer_methods_supported': ['header']}
        if settings.issuer_url:
            metadata['authorization_servers'] = [settings.issuer_url]
        return JSONResponse(metadata)
    app.router.routes.insert(0, Route('/.well-known/oauth-protected-resource/mcp',
        endpoint=cors_middleware(resource_metadata, ['GET', 'OPTIONS']), methods=['GET', 'OPTIONS']))
    original_lifespan = app.router.lifespan_context
    @asynccontextmanager
    async def lifespan(application):
        try:
            from contitext.updates import monitoring
            async with monitoring(), import_worker.lifespan(), original_lifespan(application):
                yield
        finally:
            if introspection_client is None:
                await client.aclose()
    app.router.lifespan_context = lifespan
    app.add_middleware(HTTPGuard,settings=settings,factory=factory)
    return app


def app_from_env():
    from contitext.config import Settings
    settings = Settings.from_env(require_auth=False)
    from sqlalchemy import create_engine
    engine = create_engine(settings.database_url,pool_pre_ping=True,pool_size=5,max_overflow=5,pool_timeout=5,
        connect_args={'connect_timeout':5,'options':'-c statement_timeout=10000 -c lock_timeout=5000'})
    from contitext.database_roles import require_runtime_role
    try:
        require_runtime_role(engine)
        app = create_remote_app(create_session_factory(engine),RemoteSettings.from_env())
    except BaseException:
        engine.dispose()
        raise
    previous = app.router.lifespan_context
    @asynccontextmanager
    async def lifespan(application):
        try:
            async with previous(application):
                yield
        finally:
            engine.dispose()
    app.router.lifespan_context = lifespan
    return app
