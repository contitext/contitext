"""Shared bounded HTTP adapter for authenticated sharing; never an MCP tool."""
from functools import partial
from uuid import UUID

import anyio
from pydantic import ValidationError
from sqlalchemy.exc import SQLAlchemyError
from starlette.requests import Request as HTTPRequest
from starlette.responses import JSONResponse

from contitext.audit import AuditUnavailableError, denied
from contitext.auth import AuthenticationError,GrantDeniedError,ProjectNotFoundError
from contitext.limits import ResourceLimitError
from contitext.management_v1 import (CollaborationPolicyRequired,ManagementV1,MembershipChange,ProjectAccessChange,ProjectLeave,ProjectRename,Request,
    ManagementConflictError,OwnershipDependencyError,Receipt,AccessState,People)
from contitext.models import CoreInstance
from contitext.repository import IdempotencyConflictError
from contitext.service import WriterFencedError

ROOT='/v1/management'
ROUTES=(
    ('GET',ROOT+'/workspaces/{workspace}/members','members',None),
    ('PUT',ROOT+'/workspaces/{workspace}/members','change_member',MembershipChange),
    ('GET',ROOT+'/workspaces/{workspace}/self','workspace_self',None),
    ('GET',ROOT+'/workspaces/{workspace}/people','people',None),
    ('POST',ROOT+'/workspaces/{workspace}/leave','leave_workspace',Request),
    ('GET',ROOT+'/projects/{workspace}/{project}/access','access',None),
    ('PUT',ROOT+'/projects/{workspace}/{project}/access','change_access',ProjectAccessChange),
    ('GET',ROOT+'/projects/{workspace}/{project}/self','project_self',None),
    ('POST',ROOT+'/projects/{workspace}/{project}/leave','leave_project',ProjectLeave),
    ('PUT',ROOT+'/projects/{workspace}/{project}/name','rename_project',ProjectRename),
)


def _pins(factory,identity,headers):
    with factory() as session:
        instance=session.get(CoreInstance,1)
        if instance is None:raise AuditUnavailableError('instance identity is unavailable')
        actual={'x-contitext-instance':str(instance.instance_id),'x-contitext-principal':str(identity.principal_id)}
    for name,value in actual.items():
        if name in headers and headers[name]!=value:
            raise ManagementConflictError('connection identity changed; enroll the intended instance and account')
    return actual


async def handle(request,identity,factory,action,model):
    headers={}
    try:
        headers=await anyio.to_thread.run_sync(partial(_pins,factory,identity,request.headers))
        target=request.path_params['workspace']
        if 'project' in request.path_params:target+='/'+request.path_params['project']
        arguments={}
        if model is not None:
            body=bytearray()
            async for chunk in request.stream():
                body.extend(chunk)
                if len(body)>16384:raise ValueError('management request is too large')
            arguments['request']=model.model_validate_json(bytes(body))
            if request.query_params:raise ValueError('unexpected management arguments')
        elif action in ('members','access'):
            allowed={'limit','cursor'}|({'recipient_id'} if action=='access' else set())
            if not set(request.query_params)<=allowed:raise ValueError('unexpected management arguments')
            arguments={'limit':int(request.query_params.get('limit','100')),'cursor':request.query_params.get('cursor')}
            if 'recipient_id' in request.query_params:arguments['recipient_id']=UUID(request.query_params['recipient_id'])
        elif action=='people':
            if set(request.query_params)!={'name'}:raise ValueError('unexpected management arguments')
            arguments={'name':request.query_params['name']}
        elif request.query_params:raise ValueError('unexpected management arguments')
        method=getattr(ManagementV1(factory),action)
        result=await anyio.to_thread.run_sync(partial(method,identity,target,**arguments),abandon_on_cancel=True)
        return JSONResponse(result.model_dump(mode='json'),headers=headers)
    except AuthenticationError:
        status,code=401,'authentication_required'
    except CollaborationPolicyRequired:
        status,code=403,'collaboration_policy_required'
    except GrantDeniedError:
        status,code=403,'insufficient_scope'
    except ProjectNotFoundError:
        status,code=404,'management_target_not_found'
    except (ManagementConflictError,IdempotencyConflictError):
        status,code=409,'management_revision_or_operation_conflict'
    except OwnershipDependencyError:
        status,code=409,'ownership_transfer_required'
    except (ValidationError,ValueError):
        status,code=422,'invalid_management_request'
    except ResourceLimitError as error:
        status,code=429 if error.retry_after else 413,error.code
    except (AuditUnavailableError,WriterFencedError,SQLAlchemyError):
        status,code=503,'management_unavailable'
    # Domain failures have already recorded a bounded receipt. Transport-only
    # validation/pin failures are captured here without request body or headers.
    await anyio.to_thread.run_sync(partial(denied,factory,identity,'management_request',
        outcome='denied' if status in (401,403,404) else 'error'),abandon_on_cancel=True)
    return JSONResponse({'error':code},status,headers=headers)


def _workspaces(factory, identity):
    """Workspaces this credential may act in, for choosing where new projects go."""
    from sqlalchemy import select
    from contitext.models import Workspace, WorkspaceMember
    with factory() as session:
        rows = session.execute(select(Workspace.id, Workspace.slug, WorkspaceMember.role)
            .join(WorkspaceMember, WorkspaceMember.workspace_id == Workspace.id)
            .where(WorkspaceMember.principal_id == identity.principal_id).order_by(Workspace.slug))
        return [{'workspace': slug, 'role': role} for workspace_id, slug, role in rows
                if identity.workspace_ids is None or workspace_id in identity.workspace_ids]


async def identity_document(request, identity, factory):
    try:
        pins = await anyio.to_thread.run_sync(partial(_pins, factory, identity, request.headers))
        workspaces = await anyio.to_thread.run_sync(partial(_workspaces, factory, identity))
    except ManagementConflictError:
        return JSONResponse({'error': 'connection_identity_changed'}, 409)
    return JSONResponse({'verified': True, 'connection_protocol': 1,
        'instance_id': pins['x-contitext-instance'], 'principal_id': pins['x-contitext-principal'],
        'purpose': identity.purpose, 'name': identity.name, 'workspaces': workspaces}, headers=pins)


def install_rest(app,factory,principal):
    from fastapi import Depends
    @app.get(ROOT + '/identity')
    async def management_identity(request: HTTPRequest, identity=Depends(principal)):
        return await identity_document(request, identity, factory)
    def endpoint(action,model):
        async def call(request: HTTPRequest,identity=Depends(principal)):
            return await handle(request,identity,factory,action,model)
        call.__name__='management_'+action
        return call
    for method,path,action,model in ROUTES:
        extra={'requestBody':{'required':True,'content':{'application/json':{'schema':model.model_json_schema()}}}} if model else None
        response=Receipt if model else People if action=='people' else AccessState
        app.add_api_route(path,endpoint(action,model),methods=[method],response_model=response,openapi_extra=extra)


def install_remote(server,factory):
    from mcp.server.auth.middleware.auth_context import get_access_token
    from contitext.remote import CoreAccessToken
    @server.custom_route(ROOT + '/identity', methods=['GET'])
    async def management_identity(request):
        token = get_access_token()
        if not isinstance(token, CoreAccessToken):
            return JSONResponse({'error': 'authentication_required'}, 401)
        if 'contitext' not in token.scopes:
            return JSONResponse({'error': 'insufficient_scope'}, 403)
        return await identity_document(request, token.identity, factory)
    def endpoint(action,model):
        async def call(request):
            token=get_access_token()
            if not isinstance(token,CoreAccessToken):return JSONResponse({'error':'authentication_required'},401)
            if 'contitext' not in token.scopes:return JSONResponse({'error':'insufficient_scope'},403)
            return await handle(request,token.identity,factory,action,model)
        return call
    for method,path,action,model in ROUTES:
        server.custom_route(path,methods=[method])(endpoint(action,model))
