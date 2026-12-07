"""Identity-pinned remote human management, with no database fallback or retry."""
from __future__ import annotations

import asyncio
import json
from uuid import UUID
from urllib.parse import urlsplit

import httpx

from contitext.connections import inspect_profile, selected_for_cli
from contitext.management_v1 import AccessState,Receipt,MembershipChange,ProjectAccessChange,ProjectLeave,Request
from contitext.namespaces import validate_slug
from contitext.resolution import ResolutionError
from contitext.session_client import http_token


class SharingError(ResolutionError):
    pass


def add_arguments(commands):
    parser=commands.add_parser('sharing',help='Manage remote membership and project access with a verified human connection.')
    resources=parser.add_subparsers(dest='sharing_resource',required=True)
    for kind in ('workspace','project'):
        resource=resources.add_parser(kind)
        actions=resource.add_subparsers(dest='sharing_action',required=True)
        for name in ('list','self','grant','revoke','leave'):
            action=actions.add_parser(name)
            action.add_argument('target',help='Workspace slug.' if kind=='workspace' else 'Explicit workspace/project.')
            action.add_argument('--connection',help='Named HTTP connection; otherwise use the explicit remote CLI default.')
            if name=='list':
                action.add_argument('--limit',type=int,default=100)
                action.add_argument('--cursor')
                if kind=='project':action.add_argument('--recipient',type=UUID,help='Inspect one exact active member generation before granting access.')
            if name in {'grant','revoke'}:action.add_argument('principal_id',type=UUID)
            if name=='grant':action.add_argument('--role',required=True,choices=['member','owner'] if kind=='workspace' else ['reader','writer','owner'])
            if name in {'grant','revoke','leave'}:
                action.add_argument('--operation-id',type=UUID,required=True,help='Preserve this UUID and exact request when reconciling a lost response.')
                action.add_argument('--expect-membership-revision',type=UUID,required=True)
                if kind=='project':
                    action.add_argument('--expect-access-revision',type=UUID,required=True)
                    if name!='leave':action.add_argument('--expect-member-generation',type=UUID,required=True)


def prepare(args):
    kind,action=args.sharing_resource,args.sharing_action
    if kind=='workspace':
        target=validate_slug(args.target)
        path='/v1/management/workspaces/'+target
    else:
        parts=args.target.split('/')
        if len(parts)!=2:raise SharingError('use an explicit workspace/project reference')
        path='/v1/management/projects/'+'/'.join(validate_slug(part) for part in parts)
    suffix='members' if kind=='workspace' else 'access'
    if action in {'self','leave'}:suffix=action
    path+='/'+suffix
    if action in {'list','self'}:
        params={}
        if action=='list':
            if not 1<=args.limit<=100:raise SharingError('page size must be between 1 and 100')
            params={'limit':args.limit}
            if args.cursor:params['cursor']=args.cursor
            if getattr(args,'recipient',None):params['recipient_id']=str(args.recipient)
        return 'GET',path,params,None
    values={'operation_id':args.operation_id,'expected_membership_revision':args.expect_membership_revision}
    if kind=='project':values['expected_access_revision']=args.expect_access_revision
    if action=='leave':model=Request if kind=='workspace' else ProjectLeave
    else:
        values.update(principal_id=args.principal_id,role=args.role if action=='grant' else None)
        if kind=='project':values['expected_membership_generation']=args.expect_member_generation
        model=MembershipChange if kind=='workspace' else ProjectAccessChange
    return 'POST' if action=='leave' else 'PUT',path,{},model.model_validate(values).model_dump(mode='json')


def run(args):
    method,path,params,body=prepare(args)
    if args.local_operator:raise SharingError('sharing requires an explicitly enrolled remote human connection')
    selected=selected_for_cli(args)
    if selected is None:raise SharingError('select a named connection or set an explicit remote CLI default')
    name,entry,profile=selected
    if 'url' not in profile:raise SharingError('remote sharing requires an HTTP profile; this stdio connection has no management route')
    resource=urlsplit(profile['url'])
    if resource.path!='/mcp' or resource.query or resource.fragment:
        raise SharingError('remote sharing requires a verified HTTP /mcp resource')
    pins=profile['_contitext']
    # Verify the normal authenticated catalog before sending an HTTP mutation.
    # Every HTTP request also asserts both pins server-side to close the gap.
    asyncio.run(inspect_profile(profile,timeout=5))
    headers={'Authorization':'Bearer '+http_token(profile),
        'x-contitext-instance':pins['instance_id'],'x-contitext-principal':pins['principal_id']}
    unknown='sharing response was not confirmed; the mutation outcome may be unknown; preserve the exact operation ID and request for reconciliation'
    from contitext.tunnel import TunnelError,base_url,endpoint
    try:
        with endpoint(profile) as (address,routing),httpx.Client(trust_env=False,follow_redirects=False,timeout=httpx.Timeout(20,connect=5)) as client:
            with client.stream(method,base_url(address)+path,headers={**headers,**routing},params=params,json=body) as response:
                if response.status_code in (401,403):raise SharingError('current human credential or management authority is required')
                if response.status_code==404:raise SharingError('management target is unavailable to this caller')
                if response.status_code==409:
                    limited=bytearray()
                    for chunk in response.iter_bytes(chunk_size=4096):
                        limited.extend(chunk)
                        if len(limited)>16384:break
                    try:code=json.loads(limited).get('error') if len(limited)<=16384 else None
                    except (ValueError,AttributeError):code=None
                    if code=='ownership_transfer_required':
                        raise SharingError('transfer the remaining workspace or project ownership before removing this access')
                    raise SharingError('sharing approval, identity or operation conflicts; inspect current state without automatically changing the original request')
                if response.status_code==422:raise SharingError('invalid sharing request; check the explicit revisions, generation and supported server version')
                if response.status_code!=200:raise SharingError(unknown if body else 'remote sharing read failed')
                if any(response.headers.get(key)!=value for key,value in headers.items() if key.startswith('x-contitext-')):
                    raise SharingError(unknown if body else 'connection identity changed; explicit enrollment is required')
                content=bytearray()
                for chunk in response.iter_bytes(chunk_size=16384):
                    content.extend(chunk)
                    if len(content)>1048576:raise SharingError(unknown if body else 'management response exceeded its supported size')
                result=(Receipt if body else AccessState).model_validate_json(bytes(content))
                if body:
                    subject=body.get('principal_id',pins['principal_id'])
                    if result.operation_id!=UUID(body['operation_id']) or result.subject_principal_id!=UUID(subject) or result.applied_role!=body.get('role'):
                        raise SharingError(unknown)
    except SharingError:raise
    except TunnelError as error:raise SharingError(f'{error}; nothing was sent') from None
    except Exception:
        raise SharingError(unknown if body else 'remote sharing read failed; no local database fallback') from None
    return {'connection':name,**pins,'result':result.model_dump(mode='json')}
