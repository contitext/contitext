"""Deliberate terminal lifecycle operations with identity-pinned requests."""
from contitext.cli_output import emit

import argparse
from datetime import datetime, timezone
import asyncio
import json
import sys
from pathlib import Path
from uuid import UUID, uuid4
from urllib.parse import urlsplit

import httpx

from contitext.connections import inspect_profile, selected_for_cli, entry_for, selection_metadata
from contitext.lifecycle import Change
from contitext.namespaces import validate_slug
from contitext.outbox import atomic_json
from contitext.resolution import ResolutionError
from contitext.session_client import http_token


class LifecycleCLIError(ResolutionError):
    pass


def confirm_exact(reference, supplied=None, *, label='Confirm', option='--confirm'):
    if supplied is not None:
        if supplied != reference:
            raise LifecycleCLIError('confirmation must equal the exact reference')
        return reference
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        raise LifecycleCLIError(f'non-interactive operation refused; pass {option} {reference} explicitly')
    print(f'{label} by typing {reference}: ', end='', file=sys.stderr, flush=True)
    if input() != reference:
        raise LifecycleCLIError('confirmation did not match; nothing changed')
    return reference


class Remote:
    def __init__(self, profile):
        from contitext.urls import secure_url
        resource = urlsplit(secure_url(profile.get('url', '')))
        if resource.path != '/mcp' or resource.query or resource.fragment:
            raise LifecycleCLIError('lifecycle management requires an enrolled HTTP /mcp connection')
        self.profile = profile
        self.base = resource.scheme+'://'+resource.netloc
        pins = profile['_contitext']
        self.headers = {'Authorization': 'Bearer '+http_token(profile),
            'x-contitext-instance': pins['instance_id'], 'x-contitext-principal': pins['principal_id']}

    def request(self, method, path, *, params=None, body=None):
        from contitext.tunnel import TunnelError, base_url, endpoint
        try:
            with endpoint(self.profile) as (url, routing), \
                    httpx.Client(trust_env=False, follow_redirects=False, timeout=httpx.Timeout(30,connect=5)) as client:
                with client.stream(method, base_url(url)+path, headers={**self.headers, **routing}, params=params, json=body) as response:
                    data = bytearray()
                    for chunk in response.iter_bytes(chunk_size=16384):
                        data.extend(chunk)
                        if len(data)>1048576:
                            raise LifecycleCLIError('management response exceeds the supported limit')
                    if any(response.headers.get(k)!=v for k,v in self.headers.items() if k.startswith('x-contitext-')):
                        raise LifecycleCLIError('connection identity was not confirmed; preserve the saved request and check the connection')
                    value = json.loads(data)
                    if response.status_code != 200:
                        # Never print server-supplied context, URLs or credentials.
                        codes = {'authentication_required':'sign in again', 'insufficient_scope':'use an explicitly granted human management credential',
                            'management_target_not_found':'target is unavailable to this caller',
                            'ownership_transfer_required':'resolve the ownership dependencies shown by preview',
                            'management_revision_or_operation_conflict':'review a fresh preview; do not change an uncertain saved request',
                            'invalid_management_request':'check the exact confirmation, revisions and server configuration',
                            'management_unavailable':'management is temporarily unavailable'}
                        raise LifecycleCLIError(codes.get(value.get('error'),'management request failed; preserve the operation ID and saved request'))
                    if not isinstance(value,dict):
                        raise ValueError
                    return value
        except TunnelError as error:
            raise LifecycleCLIError(f'{error}; nothing was sent') from None
        except (httpx.HTTPError, ValueError):
            raise LifecycleCLIError('management response was not confirmed; preserve the exact saved request before retrying') from None


def add_resource_arguments(actions, kind):
    for action in (('archive','unarchive','delete','restore','purge') if kind=='project' else ('delete','restore','purge')):
        parser=actions.add_parser(action,help='Manage lifecycle through the authenticated human management API.')
        parser.set_defaults(lifecycle=True)
        parser.add_argument('reference')
        parser.add_argument('--connection')
        parser.add_argument('--dry-run',action='store_true')
        parser.add_argument('--confirm')
        parser.add_argument('--purge-confirm',help='Second exact confirmation for permanent purge.')
        parser.add_argument('--operation-id',type=UUID)
        parser.add_argument('--resume-operation',type=UUID,help='Retry the exact previously confirmed and saved request.')
        if kind=='workspace':parser.add_argument('--remove-members',action='store_true')
    trash=actions.add_parser('trash',help='List owner-visible trash.')
    sub=trash.add_subparsers(dest='trash_action',required=True)
    listing=sub.add_parser('list');listing.set_defaults(lifecycle=True)
    listing.add_argument('--connection');listing.add_argument('--cursor')


def add_arguments(commands):
    account=commands.add_parser('account',help='Request self-service account deletion with an explicit human management credential.')
    sub=account.add_subparsers(dest='action',required=True)
    deletion=sub.add_parser('delete');deletion.set_defaults(lifecycle=True)
    deletion.add_argument('--connection');deletion.add_argument('--confirm');deletion.add_argument('--dry-run',action='store_true')
    deletion.add_argument('--operation-id',type=UUID)
    for action in ('inspect-deletion', 'cancel-deletion', 'retry-deletion'):
        operator = sub.add_parser(action, help='Trusted local operator inspection/recovery of a deletion request.')
        operator.set_defaults(lifecycle=True)
        operator.add_argument('--local-operator', action='store_true', default=argparse.SUPPRESS)
        operator.add_argument('--principal', type=UUID, required=True)
        operator.add_argument('--deletion-id', type=UUID, required=True)
        operator.add_argument('--actor', required=True)
        operator.add_argument('--operation-id', type=UUID, required=True)
    maintenance=commands.add_parser('maintenance',help='Run bounded trash, account-deletion and import-expiry maintenance.')
    maintenance.set_defaults(lifecycle=True)
    maintenance.add_argument('--local-operator',action='store_true',default=argparse.SUPPRESS)
    maintenance.add_argument('--limit',type=int,default=100)


def saved_request(registry, identity, reference, action, operation, body):
    directory=registry.parent/'lifecycle-requests'
    directory.mkdir(mode=0o700,parents=True,exist_ok=True)
    from contitext.outbox import private_directory
    from contitext.resolution import read_local_json, mapping_lock
    private_directory(directory)
    path=directory/(str(operation)+'.json')
    value={'version':1,'identity':identity,'reference':reference,'action':action,'request':body}
    with mapping_lock(path):
        if path.exists():
            if read_local_json(path,private=True)!=value:
                raise LifecycleCLIError('operation ID already has a different saved request; inspect that request before continuing')
        else:atomic_json(path,value)
    return path


def remote_list(profile, *, archived=False, trash=False, workspace=False, cursor=None):
    params={'archived':str(archived).lower(),'trash':str(trash).lower()}
    if cursor:params['cursor']=cursor
    return Remote(profile).request('GET','/v1/management/'+('workspaces' if workspace else 'projects')+'/lifecycle',params=params)


def run(args):
    operator_action = args.command == 'account' and args.action in {'inspect-deletion', 'cancel-deletion', 'retry-deletion'}
    if args.command=='maintenance' or operator_action:
        if not args.local_operator:raise LifecycleCLIError('maintenance requires --local-operator')
        from contitext.config import Settings
        from contitext.db import create_database_engine,create_session_factory,require_current_schema
        from contitext.maintenance import maintain
        config=Settings.from_env(require_auth=False);engine=create_database_engine(config.database_url)
        try:
            require_current_schema(engine)
            factory = create_session_factory(engine)
            if operator_action:
                from contitext.operator_v1 import OperatorV1
                from contitext.account_deletion import CancelAccountRequest, erasure_key
                key = erasure_key() if args.action == 'retry-deletion' else None
                operator = OperatorV1(factory, allowed_actors={args.actor}, erasure_key=key)
                request = CancelAccountRequest(actor=args.actor, operation_id=str(args.operation_id),
                    principal_id=args.principal, deletion_id=args.deletion_id)
                method = getattr(operator, args.action.split('-')[0] + '_account_deletion')
                return method(request)
            return maintain(factory,limit=args.limit)
        finally:engine.dispose()
    if args.local_operator:raise LifecycleCLIError('lifecycle commands require a human management connection; operator purge remains separately available')
    selected=selected_for_cli(args)
    if selected is None:raise LifecycleCLIError('choose an enrolled connection')
    name,entry,profile=selected
    remote=Remote(profile)
    from contitext.management_identity import inspect_management
    asyncio.run(inspect_management(profile,timeout=5))
    prefix=selection_metadata(name,profile)
    if getattr(args, 'resume_operation', None):
        from contitext.resolution import read_local_json
        saved = args.connections_file.parent/'lifecycle-requests'/(str(args.resume_operation)+'.json')
        value = read_local_json(saved, private=True)
        if value.get('identity') != profile['_contitext'] or value.get('reference') != args.reference or value.get('action') != args.action:
            raise LifecycleCLIError('saved operation belongs to another target, identity or action')
        body = Change.model_validate(value['request']).model_dump(mode='json')
        if body['operation_id'] != str(args.resume_operation): raise LifecycleCLIError('saved operation ID differs')
        parts = args.reference.split('/')
        if len(parts) != (1 if args.command == 'workspace' else 2): raise LifecycleCLIError('invalid reference')
        path = '/v1/management/'+('workspaces/' if args.command == 'workspace' else 'projects/')+'/'.join(validate_slug(x) for x in parts)+'/'+args.action
        return {**prefix, **remote.request('POST', path, body=body), 'saved_request': str(saved)}
    if args.action=='trash':
        return {**prefix,**remote_list(profile,trash=True,workspace=args.command=='workspace',cursor=args.cursor)}
    if args.command=='account':
        path='/v1/management/account/deletion'
        state=remote.request('GET',path)
        if args.dry_run:return {**prefix,**state}
        emit(args, {**prefix, **state}, preview=True)
        if state['blockers']:raise LifecycleCLIError('resolve the listed ownership dependencies before requesting account deletion')
        reference=state['principal_id'];confirm_exact(reference,args.confirm)
        operation=args.operation_id or uuid4()
        body={'operation_id':str(operation),'confirm':reference}
    else:
        reference=args.reference
        parts=reference.split('/')
        if len(parts)!=(1 if args.command=='workspace' else 2):raise LifecycleCLIError('use an exact workspace slug or workspace/project reference')
        path='/v1/management/'+('workspaces/' if args.command=='workspace' else 'projects/')+'/'.join(validate_slug(x) for x in parts)
        destructive=args.action not in ('archive','unarchive')
        operation_name='workspace_delete' if args.command=='workspace' else 'project_delete' if destructive else 'project_archive'
        state=remote.request('GET',path+'/lifecycle',params={'operation':operation_name})
        if args.dry_run:return {**prefix,**state}
        if destructive:
            emit(args, {**prefix, **state}, preview=True)
            confirm_exact(reference,args.confirm)
            if args.action=='purge':confirm_exact(reference,args.purge_confirm,label='Permanently purge; confirm again',option='--purge-confirm')
        operation=args.operation_id or uuid4()
        body=Change(operation_id=operation,expected_revision=state['lifecycle_revision'],
            expected_membership_revision=state['membership_revision'],expected_access_revision=state['access_revision'],
            confirm=reference if destructive else None,purge_confirm=reference if args.action=='purge' else None,
            remove_members=getattr(args,'remove_members',False)).model_dump(mode='json')
        path+='/'+args.action
    saved=saved_request(args.connections_file,profile['_contitext'],reference,args.action,operation,body)
    print(f'Saved operation {operation}: {saved}',file=sys.stderr)
    result=remote.request('POST',path,body=body)
    if result.get('operation_id',result.get('deletion_id'))!=str(operation):
        raise LifecycleCLIError('operation response was not confirmed; preserve the saved request')
    return {**prefix,**result,'saved_request':str(saved)}
