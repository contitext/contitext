"""Authenticated import HTTP contract, shared by REST and remote MCP hosting."""
from functools import partial
from uuid import UUID

import anyio
from pydantic import BaseModel, ConfigDict, Field, StrictBool
from sqlalchemy.exc import SQLAlchemyError
from starlette.requests import Request
from starlette.responses import JSONResponse

from contitext.audit import AuditUnavailableError
from contitext.auth import AuthenticationError, GrantDeniedError, ProjectNotFoundError
from contitext.imports import BATCH_BYTES, ImportConflict, ImportService
from contitext.limits import ResourceLimitError
from contitext.management_http import _pins
from contitext.management_v1 import ManagementConflictError
from contitext.packages import json_object
from contitext.service import WriterFencedError

ROOT = '/v1/imports'
ROUTES = (('POST', ROOT, 'create'), ('GET', ROOT+'/{import_id}', 'status'),
          ('PUT', ROOT+'/{import_id}/batches/{sequence}', 'upload'),
          ('POST', ROOT+'/{import_id}/finalize', 'finalize'),
          ('POST', ROOT+'/{import_id}/activate', 'queue'),
          ('DELETE', ROOT+'/{import_id}', 'abort'))


class CreateImport(BaseModel):
    model_config = ConfigDict(extra='forbid')
    import_id: UUID
    destination: str = Field(min_length=3, max_length=257)
    manifest: dict
    display_name: str | None = Field(default=None, min_length=1, max_length=256)
    dry_run: StrictBool = False


async def handle(request, identity, factory, worker, action, *, expires_at=None):
    headers = {}
    try:
        headers = await anyio.to_thread.run_sync(partial(_pins, factory, identity, request.headers))
        if request.query_params:
            raise ValueError('unexpected import arguments')
        body = bytearray()
        maximum = BATCH_BYTES if action == 'upload' else 70000 if action == 'create' else 0
        async for chunk in request.stream():
            if len(body) + len(chunk) > maximum:
                return JSONResponse({'error': 'import_request_too_large'}, 413, headers=headers)
            body.extend(chunk)
        arguments, keywords = [], {}
        if action == 'create':
            parsed = CreateImport.model_validate(json_object(bytes(body)))
            arguments = [parsed.import_id, parsed.destination, parsed.manifest]
            keywords = {'display_name': parsed.display_name, 'dry_run': parsed.dry_run}
        else:
            identifier = UUID(request.path_params['import_id'])
            arguments = [identifier]
            if action == 'queue':
                keywords = {'worker_id': worker.instance_id, 'expires_at': expires_at}
            if action == 'upload':
                encoding = {'application/x-ndjson': 'jsonl', 'application/vnd.contitext.event-fragment+json': 'fragment'}.get(request.headers.get('content-type'))
                if encoding is None:
                    raise ValueError('unsupported import batch content type')
                arguments += [int(request.path_params['sequence']), bytes(body), request.headers.get('x-content-sha256', '')]
                keywords = {'encoding': encoding}
        result = await anyio.to_thread.run_sync(partial(getattr(ImportService(factory), action), identity,
            *arguments, **keywords), abandon_on_cancel=True)
        if action == 'queue' and result['state'] == 'activating':
            # Only an authorized, committed queue request may supply a worker
            # identity. Rejected callers cannot overwrite another import's lease.
            worker.submit(identity, identifier, expires_at=expires_at)
            return JSONResponse(result, 202, headers=headers)
        return JSONResponse(result, headers=headers)
    except AuthenticationError:
        status, code = 401, 'authentication_required'
    except GrantDeniedError:
        status, code = 403, 'insufficient_scope'
    except ProjectNotFoundError:
        status, code = 404, 'import_target_not_found'
    except ManagementConflictError:
        status, code = 409, 'connection_identity_changed'
    except ImportConflict as error:
        status, code = 409, str(error)
    except ResourceLimitError as error:
        status, code = 429 if error.retry_after else 413, error.code
    except ValueError:
        status, code = 422, 'invalid_import_request'
    except (AuditUnavailableError, WriterFencedError, SQLAlchemyError):
        status, code = 503, 'import_unavailable'
    return JSONResponse({'error': code}, status, headers=headers)


def install_rest(app, factory, principal, worker):
    from fastapi import Depends
    def endpoint(action):
        async def call(request: Request, identity=Depends(principal)):
            return await handle(request, identity, factory, worker, action)
        call.__name__ = 'import_' + action
        return call
    for method, path, action in ROUTES:
        app.add_api_route(path, endpoint(action), methods=[method])


def install_remote(server, factory, worker):
    from mcp.server.auth.middleware.auth_context import get_access_token
    from contitext.remote import CoreAccessToken
    def endpoint(action):
        async def call(request):
            token = get_access_token()
            if not isinstance(token, CoreAccessToken):
                return JSONResponse({'error': 'authentication_required'}, 401)
            if 'contitext' not in token.scopes:
                return JSONResponse({'error': 'insufficient_scope'}, 403)
            return await handle(request, token.identity, factory, worker, action, expires_at=token.expires_at)
        return call
    for method, path, action in ROUTES:
        server.custom_route(path, methods=[method])(endpoint(action))
