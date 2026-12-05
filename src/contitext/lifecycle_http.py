"""Authenticated preview management surface for lifecycle; no MCP tools."""
from functools import partial
from uuid import UUID

import anyio
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from starlette.requests import Request
from starlette.responses import JSONResponse

from contitext import audit
from contitext.account_deletion import AccountRequest, preview as account_preview, request_deletion
from contitext.auth import AuthenticationError, GrantDeniedError, ProjectNotFoundError, active_principal
from contitext.lifecycle import Change, LifecycleV1, LifecycleUnavailable
from contitext.management_http import _pins
from contitext.management_v1 import ManagementConflictError, OwnershipDependencyError
from contitext.limits import ResourceLimitError
from contitext.models import Credential, ExternalGrant, ExternalIdentity
from contitext.repository import IdempotencyConflictError
from contitext.service import WriterFencedError

ROOT = '/v1/management'
ROUTES = [
    ('GET', ROOT+'/workspaces/lifecycle', 'workspace_list', None),
    ('GET', ROOT+'/projects/{workspace}/{project}/state', 'state', None),
    ('GET', ROOT+'/projects/lifecycle', 'list', None),
    ('GET', ROOT+'/projects/{workspace}/{project}/lifecycle', 'preview', None),
    ('GET', ROOT+'/workspaces/{workspace}/lifecycle', 'workspace_preview', None),
    ('GET', ROOT+'/account/deletion', 'account_preview', None),
    ('POST', ROOT+'/account/deletion', 'account_delete', AccountRequest),
    ('POST', ROOT+'/credential/revoke-self', 'revoke_self', None),
]
for kind, actions in (('projects', ('archive','unarchive','delete','restore','purge')), ('workspaces', ('delete','restore','purge'))):
    for action in actions:
        path = ROOT+'/'+kind+'/{workspace}'+('/{project}' if kind == 'projects' else '')+'/'+action
        ROUTES.append(('POST', path, ('workspace_' if kind == 'workspaces' else '')+action, Change))


def revoke_self(factory, identity):
    """A credential may revoke itself, never another credential or principal."""
    from datetime import datetime, timezone
    with factory.begin() as session:
        active_principal(session, identity.principal_id)
        table = {'database': Credential, 'external': ExternalGrant}.get(identity.credential_kind)
        if table is None or identity.credential_id is None:
            raise GrantDeniedError('configuration credentials must be revoked by their operator')
        query = select(table).where(table.id == identity.credential_id)
        if table is Credential:
            query = query.where(table.principal_id == identity.principal_id)
        else:
            query = query.join(ExternalIdentity).where(ExternalIdentity.principal_id == identity.principal_id)
        row = session.scalar(query.with_for_update(of=table))
        if row is None or (row.resource is not None and row.resource != identity.resource):
            raise GrantDeniedError('credential ownership changed')
        row.revoked_at = row.revoked_at or datetime.now(timezone.utc)
        audit.success(session, identity, 'credential_revoke_self', subject_credential_id=row.id, subject_credential_kind=identity.credential_kind)
        return {'credential_id': str(row.id), 'revoked': True}


async def handle(request, identity, factory, action, model):
    headers = {}
    try:
        headers = await anyio.to_thread.run_sync(partial(_pins, factory, identity, request.headers))
        api = LifecycleV1(factory)
        params = dict(request.query_params)
        if len(request.query_params.multi_items()) != len(params):
            raise ValueError('duplicate query argument')
        payload = None
        if model:
            body = bytearray()
            async for chunk in request.stream():
                body.extend(chunk)
                if len(body) > 16384:
                    raise ValueError('lifecycle request is too large')
            payload = model.model_validate_json(bytes(body))
            if params:
                raise ValueError('unexpected query arguments')
        reference = request.path_params.get('workspace', '')
        if 'project' in request.path_params:
            reference += '/'+request.path_params['project']
        if action == 'state':
            if params: raise ValueError('unexpected query arguments')
            call = partial(api.project_state, identity, reference)
        elif action == 'workspace_list':
            if not set(params) <= {'trash', 'archived', 'limit', 'cursor'} or params.get('trash') != 'true' or params.get('archived', 'false') != 'false':
                raise ValueError('invalid workspace trash list arguments')
            call = partial(api.workspaces, identity, limit=int(params.get('limit','100')), after=params.get('cursor'))
        elif action == 'list':
            if not set(params) <= {'archived','trash','limit','cursor'} or any(params.get(x, 'false') not in ('true','false') for x in ('archived','trash')):
                raise ValueError('invalid lifecycle list arguments')
            call = partial(api.projects, identity, archived=params.get('archived')=='true', trash=params.get('trash')=='true',
                limit=int(params.get('limit','100')), after=params.get('cursor'))
        elif action in ('preview','workspace_preview'):
            if not set(params) <= {'operation'}:
                raise ValueError('invalid lifecycle preview arguments')
            operation = params.get('operation', 'workspace_delete' if action=='workspace_preview' else 'project_delete')
            if operation not in ({'workspace_delete'} if action=='workspace_preview' else {'project_delete','project_archive'}):
                raise ValueError('invalid lifecycle operation')
            call = partial(api.preview, identity, reference, workspace=action=='workspace_preview', operation=operation)
        elif action == 'account_preview':
            if params:
                raise ValueError('unexpected query arguments')
            call = partial(account_preview, api, identity)
        elif action == 'account_delete':
            call = partial(request_deletion, api, identity, payload)
        elif action == 'revoke_self':
            if params:
                raise ValueError('self-revocation takes no arguments')
            async for chunk in request.stream():
                if chunk:raise ValueError('self-revocation takes no arguments')
            if api.fence and api.fence.exists():
                raise WriterFencedError('writes are fenced by the operator')
            call = partial(revoke_self, factory, identity)
        else:
            workspace = action.startswith('workspace_')
            call = partial(api.change, identity, reference, action.removeprefix('workspace_'), payload, workspace=workspace)
        result = await anyio.to_thread.run_sync(call, abandon_on_cancel=True)
        return JSONResponse(result, headers=headers)
    except AuthenticationError:
        status, code, message = 401, 'authentication_required', 'Sign in with an active credential.'
    except GrantDeniedError:
        status, code, message = 403, 'insufficient_scope', 'Use a human management credential explicitly granted this operation.'
    except ProjectNotFoundError:
        status, code, message = 404, 'management_target_not_found', 'Management target not found.'
    except (ManagementConflictError, IdempotencyConflictError) as error:
        status, code, message = 409, 'management_revision_or_operation_conflict', str(error)
    except OwnershipDependencyError as error:
        status, code, message = 409, 'ownership_transfer_required', str(error)
    except LifecycleUnavailable as error:
        status, code, message = 410, error.code, str(error)
    except (ValidationError, ValueError) as error:
        status, code, message = 422, 'invalid_management_request', 'Invalid lifecycle request.' if isinstance(error, ValidationError) else str(error)
    except ResourceLimitError as error:
        status, code, message = 429 if error.retry_after else 413, error.code, 'Workspace request or storage limit reached.'
    except (audit.AuditUnavailableError, WriterFencedError, SQLAlchemyError, OSError):
        status, code, message = 503, 'management_unavailable', 'Lifecycle management is temporarily unavailable.'
    await anyio.to_thread.run_sync(partial(audit.denied, factory, identity, 'lifecycle_request',
        outcome='denied' if status in (401,403,404) else 'error'), abandon_on_cancel=True)
    return JSONResponse({'error': code, 'message': message}, status_code=status, headers=headers)


def install_rest(app, factory, principal):
    from fastapi import Depends
    def endpoint(action, model):
        async def call(request: Request, identity=Depends(principal)):
            return await handle(request, identity, factory, action, model)
        call.__name__ = 'lifecycle_'+action
        return call
    for method, path, action, model in ROUTES:
        extra = {'requestBody': {'required': True, 'content': {'application/json': {'schema': model.model_json_schema()}}}} if model else None
        app.add_api_route(path, endpoint(action,model), methods=[method], openapi_extra=extra)


def install_remote(server, factory):
    from mcp.server.auth.middleware.auth_context import get_access_token
    from contitext.remote import CoreAccessToken
    def endpoint(action, model):
        async def call(request):
            token = get_access_token()
            if not isinstance(token, CoreAccessToken):
                return JSONResponse({'error': 'authentication_required'}, 401)
            if 'contitext' not in token.scopes:
                return JSONResponse({'error': 'insufficient_scope'}, 403)
            return await handle(request, token.identity, factory, action, model)
        return call
    for method, path, action, model in ROUTES:
        server.custom_route(path, methods=[method])(endpoint(action,model))
