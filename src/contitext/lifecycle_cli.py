"""Deliberate terminal lifecycle operations with identity-pinned requests."""
from contitext.cli_output import emit

import asyncio
import json
import sys
from uuid import UUID, uuid4
from urllib.parse import urlsplit

import httpx

from contitext.connections import selected_for_cli, selection_metadata
from contitext.lifecycle import Change
from contitext.namespaces import validate_slug
from contitext.outbox import atomic_json
from contitext.resolution import ResolutionError
from contitext.session_client import http_token


class LifecycleCLIError(ResolutionError):
    pass


def confirm_exact(reference, supplied=None, *, label='Confirm', option='--confirm', typed=None, noun='project name'):
    """Require the name the person used (or the full reference) to be repeated exactly."""
    shown = typed or reference
    accepted = {reference, shown}
    if supplied is not None:
        if supplied not in accepted:
            raise LifecycleCLIError(f'{option} must repeat the {noun} {shown}; nothing changed')
        return reference
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        raise LifecycleCLIError(f'nothing changed. To confirm without a question, add: {option} {shown}')
    print(f'{label} by typing {shown}: ', end='', file=sys.stderr, flush=True)
    if input().strip() not in accepted:
        raise LifecycleCLIError('the name did not match; nothing changed')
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

    def request(self, method, path, *, params=None, body=None, errors=None):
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
                            'management_unavailable':'management is temporarily unavailable',
                            'collaboration_policy_required':'this workspace was created before sharing and renaming '
                                'existed; on the server, run: contitext server workspace upgrade'}
                        codes.update(errors or {})
                        hint = codes.get(value.get('error'),'management request failed; preserve the operation ID and saved request')
                        # The server's own short reason, when it gives one, says what to change.
                        reason = value.get('message') if isinstance(value.get('message'), str) else None
                        if reason and value.get('error') in {'invalid_management_request', 'management_revision_or_operation_conflict',
                                                             'ownership_transfer_required', 'project_archived', 'project_deleted'}:
                            reason = ''.join(c for c in reason if c.isprintable())[:300]
                            hint = f'the server refused: {reason}' if value.get('error') == 'invalid_management_request' else reason
                        raise LifecycleCLIError(hint)
                    if not isinstance(value,dict):
                        raise ValueError
                    return value
        except TunnelError as error:
            raise LifecycleCLIError(f'{error}; nothing was sent') from None
        except LifecycleCLIError:
            raise  # A definite answer; ResolutionError is a ValueError, so keep it from the catch-all below.
        except (httpx.HTTPError, ValueError):
            raise LifecycleCLIError('management response was not confirmed; preserve the exact saved request before retrying') from None


def add_arguments(commands):
    account=commands.add_parser('account',help='Request self-service account deletion with an explicit human management credential.')
    sub=account.add_subparsers(dest='action',required=True)
    deletion=sub.add_parser('delete');deletion.set_defaults(lifecycle=True)
    deletion.add_argument('--connection');deletion.add_argument('--confirm');deletion.add_argument('--dry-run',action='store_true')
    deletion.add_argument('--operation-id',type=UUID)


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
    if args.command=='account' and not getattr(args,'resume_operation',None):
        # Like the project commands: the management connection paired with the chosen one.
        from contitext.project_cli import management_connection
        args.connection=management_connection(args,'account')[0]
    name,entry,profile=selected_for_cli(args)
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
            describe=getattr(args,'describe',None)
            if describe and not getattr(args,'json',False):
                if args.confirm is None:  # Only before a question; --confirm already said yes.
                    print('\n'.join(describe(state)),file=sys.stderr)
            else:
                emit(args, {**prefix, **state}, preview=True)
            typed=getattr(args,'typed',None)
            confirm_exact(reference,args.confirm,label='Confirm',typed=typed)
            if args.action=='purge':confirm_exact(reference,args.purge_confirm,
                label='Purging cannot be undone; confirm again',option='--purge-confirm',typed=typed)
        operation=args.operation_id or uuid4()
        body=Change(operation_id=operation,expected_revision=state['lifecycle_revision'],
            expected_membership_revision=state['membership_revision'],expected_access_revision=state['access_revision'],
            confirm=reference if destructive else None,purge_confirm=reference if args.action=='purge' else None,
            remove_members=getattr(args,'remove_members',False)).model_dump(mode='json')
        path+='/'+args.action
    saved=saved_request(args.connections_file,profile['_contitext'],reference,args.action,operation,body)
    try:
        result=remote.request('POST',path,body=body)
    except LifecycleCLIError as error:
        if 'not confirmed' in str(error):
            raise LifecycleCLIError(f'{error}; the request is saved in {saved}') from None
        raise
    if result.get('operation_id',result.get('deletion_id'))!=str(operation):
        raise LifecycleCLIError(f'operation response was not confirmed; the request is saved in {saved}')
    return {**prefix,**result,'saved_request':str(saved)}
