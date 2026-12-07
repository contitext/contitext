"""Private conversation routes. Defaults only apply before a route is selected.

The one-shot selection helper uses the same Core MCP operations as an agent;
it is not a multiplexing MCP endpoint. Independent connectors enforce the result.
"""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import hashlib
import json
from datetime import datetime
from pathlib import Path
from uuid import UUID, uuid4

from contitext.resolution import ResolutionError, mapping_lock, read_local_json, load_connection
from contitext.outbox import atomic_json, private_directory
from contitext.session_client import call, connect, UnboundScope


class RouteError(ResolutionError):
    pass


def route_path(directory, scope, *, create=False):
    if not isinstance(scope, str) or not scope.strip() or len(scope) > 512:
        raise RouteError('a stable conversation scope of 1–512 characters is required')
    if create:
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    private_directory(directory)
    return directory/(hashlib.sha256(scope.encode()).hexdigest()+'.json')


def directory_for(connection):
    source = connection.get('_contitext_path')
    if source is None:
        raise RouteError('verified profile path is required for conversation routing')
    return Path(source).parent/'.contitext-routes'


def load_route(path, scope):
    if not path.exists() and not path.is_symlink():
        return None
    route = read_local_json(path, private=True)
    if set(route) - {'retired'} != {'version','scope_id','revision','identity','profile','binding'} or route['version'] != 1:
        raise RouteError('unsupported conversation route; select explicitly after restoring private state')
    try:
        assert route.get('retired') in (None, 'connection_removed')
        assert route['scope_id'] == scope
        UUID(route['revision'])
        assert set(route['identity']) == {'connection_id','instance_id','principal_id'}
        for value in route['identity'].values(): UUID(value)
        assert isinstance(route['profile'],str) and Path(route['profile']).is_absolute()
        binding=route['binding']
        assert all(isinstance(binding[k],str) and binding[k] for k in
                   ('scope_id','session_id','principal_id','project_id','updated_at'))
        assert binding['scope_id']==scope and binding['principal_id']==route['identity']['principal_id']
    except (AssertionError, ValueError, TypeError, KeyError, AttributeError):
        raise RouteError('invalid conversation route; restore private state or select explicitly') from None
    return route


def current(registry, scope):
    directory=registry.parent/'.contitext-routes'
    if not directory.exists() and not directory.is_symlink():
        return {'state':'unselected','revision':'unbound','route':None}
    path=route_path(directory,scope)
    with mapping_lock(path):
        route=load_route(path,scope)
    result = {'state':'selected' if route else 'unselected',
              'revision':route['revision'] if route else 'unbound','route':route}
    if route is not None and route.get('retired'):
        return {**result, 'state':'removed', 'message':'Connection removed; explicit use is required. Pending writes retain their original destination.'}
    if route is not None:
        from contitext.connections import resolve_selection, selection_metadata
        (name, _, profile), source = resolve_selection(registry, route=route)
        result.update(selection_metadata(name, profile, source, route['binding']['project_id']))
    return result


def resolve(registry, scope, name=None):
    """Read-only selection for list/create/use, without probing or binding."""
    from contitext.connections import resolve_selection, selection_metadata
    observed = current(registry, scope)
    (name, _, profile), source = resolve_selection(registry, name, observed['route'])
    return {**selection_metadata(name, profile, source), 'revision': observed['revision']}


def effective_connection(profile, scope):
    """Lifecycle workers follow only an already-persisted conversation choice."""
    connection=load_connection(profile)
    if '_contitext' not in connection:
        return connection
    path=route_path(directory_for(connection),scope)
    with mapping_lock(path):
        route=load_route(path,scope)
        if route is not None and route.get('retired'):
            raise RouteError('connection was removed; select a new target explicitly')
        if route is None:
            raise RouteError('explicit conversation selection is required before lifecycle capture')
        selected=load_connection(Path(route['profile']))
        if selected.get('_contitext') != route['identity']:
            raise RouteError('selected profile identity changed')
        return selected


def pinned_route(connection, scope, binding=None):
    path=route_path(directory_for(connection),scope)
    route=load_route(path,scope)
    if route is None or route.get('retired') or route['identity'] != connection['_contitext']:
        raise RouteError('this connection is not selected for the conversation; use explicit route selection')
    if binding is not None and binding != route['binding']:
        raise RouteError('the conversation binding changed; explicitly select it before writing')
    return path,route


@asynccontextmanager
async def guard(client, connection, scope, *, project=None, binding=None, timeout=15):
    """Fence switching against local calls; check server authority every time."""
    if '_contitext' not in connection:
        yield None
        return
    path=route_path(directory_for(connection),scope)
    with mapping_lock(path):
        _,route=pinned_route(connection,scope,binding)
        if project is not None and project != route['binding']['project_id']:
            raise RouteError('request project differs from the selected conversation binding')
        async with asyncio.timeout(timeout):
            actual=await call(client,'project_current',{'scope_id':scope})
        if actual != route['binding']:
            raise RouteError('server binding changed; explicitly select it before continuing')
        yield route


def _handoff(path, route):
    from contitext.schemas import HandoffRequest
    body=read_local_json(path,private=True)
    try:
        request=HandoffRequest.model_validate(body)
    except ValueError:
        raise RouteError('invalid private handoff request') from None
    binding=route['binding']
    if (request.scope_id != route['scope_id'] or request.project_id != binding['project_id']
            or request.agent_id != route['identity']['principal_id']
            or request.expected_binding_updated_at is None
            or request.expected_binding_updated_at != datetime.fromisoformat(binding['updated_at'].replace('Z','+00:00'))):
        raise RouteError('handoff must confirm the original scope, principal, project and binding revision')
    return request.model_dump(mode='json',exclude_none=True)


async def require_routing(client):
    tools={tool.name:tool for tool in (await client.list_tools()).tools}
    if any(name not in tools or 'expected_binding_updated_at' not in tools[name].inputSchema.get('properties',{})
           for name in ('context_record','context_handoff')):
        raise RouteError('server lacks binding-revision fencing required for verified routing')


async def select(registry, name, scope, session, project, revision, *, handoff=None, no_unsaved_work=False):
    from contitext.connections import resolve_selection, selection_metadata
    if not isinstance(session,str) or not session.strip() or len(session)>512:
        raise RouteError('a stable session identifier is required')
    path=route_path(registry.parent/'.contitext-routes',scope,create=True)
    # Match removal's registry-before-route lock order. No enrollment can be
    # removed between target verification and publishing a new route.
    with mapping_lock(registry), mapping_lock(path):
        old=load_route(path,scope)
        if revision != (old['revision'] if old else 'unbound'):
            raise RouteError('conversation route changed; reread it before selecting')
        try:
            (name,entry,target), source = resolve_selection(registry, name, old)
        except ResolutionError as error:
            raise RouteError(str(error)) from None
        same_target=old is not None and old['identity']==target['_contitext'] and old['binding']['project_id']==project
        if old is not None and not same_target and not no_unsaved_work and handoff is None:
            raise RouteError('save material unsaved work in a handoff, or explicitly attest there is none')
        if no_unsaved_work and handoff is not None:
            raise RouteError('choose either a handoff or no unsaved work')
        receipt=None
        target_binding=None
        phase='old_binding'
        try:
            async with asyncio.timeout(30):
                if old is not None and old.get('retired'):
                    if not no_unsaved_work or handoff is not None:
                        raise RouteError('removed connection cannot receive a handoff; preserve unsaved work before selecting')
                if old is not None and not old.get('retired'):
                    previous=load_connection(Path(old['profile']))
                    if previous.get('_contitext') != old['identity']:
                        raise RouteError('original profile identity changed; old route remains selected')
                    async with connect(previous) as client:
                        await require_routing(client)
                        actual=await call(client,'project_current',{'scope_id':scope})
                        if actual != old['binding'] and not no_unsaved_work:
                            raise RouteError('old binding changed; unsaved work requires explicit reconciliation')
                        if handoff is not None:
                            request=_handoff(handoff,old)
                            phase='old_handoff'
                            receipt=await call(client,'context_handoff',request)
                phase='target_read'
                async with connect(target) as client:
                    await require_routing(client)
                    context=await call(client,'context_get',{'project_id':project})
                    canonical=context['overview']['project_id']
                    try:
                        target_binding=await call(client,'project_current',{'scope_id':scope})
                    except UnboundScope:
                        target_binding=None
                    if target_binding is None or target_binding['project_id'] != canonical:
                        phase='target_bind'
                        target_binding=await call(client,'project_bind',
                            {'scope_id':scope,'session_id':session,'project_id':project})
                    phase='target_read'
                    context=await call(client,'context_get',{'project_id':target_binding['project_id']})
                    if await call(client,'project_current',{'scope_id':scope}) != target_binding:
                        raise RouteError('destination binding changed during selection')
                    route={'version':1,'scope_id':scope,'revision':str(uuid4()),
                           'identity':target['_contitext'],'profile':entry['profile'],'binding':target_binding}
                    phase='publish_route'
                    atomic_json(path,route)
                    return {**selection_metadata(name,target,source,target_binding['project_id']),
                            'route':route,'context':context,
                            'previous_handoff_event_id':receipt['event_id'] if receipt else None}
        except Exception:
            # Core writes cannot be rolled back across independent servers. Keep
            # the old route and report partial effects for exact-key reconciliation.
            try:
                observed=load_route(path,scope)
                unchanged=observed==old
                observed_revision=observed['revision'] if observed else 'unbound'
            except (OSError,ResolutionError):
                unchanged=None
                observed_revision=None
            raise RouteError(json.dumps({'code':'route_selection_failed','phase':phase,
                'route_unchanged':unchanged,'observed_revision':observed_revision,'previous_revision':revision,
                'previous_handoff_event_id':receipt['event_id'] if receipt else None,
                'target_identity':target['_contitext'],'target_binding':target_binding,
                'outcome_may_be_unknown':phase in {'old_handoff','target_bind','publish_route'},
                'next_action':'Inspect original/destination bindings; retry an uncertain handoff only with its identical request and idempotency key.'})) from None


def add_arguments(actions):
    # Used by chat commands and agent integrations; not listed in help.
    parser=actions.add_parser('route',description='Inspect or select a conversation route; the default never overrides an active route.')
    sub=parser.add_subparsers(dest='route_action',required=True)
    for action in ('archive', 'unarchive', 'projects', 'state'):
        parser = sub.add_parser(action)
        parser.add_argument('--scope-id', required=True)
        if action != 'state': parser.add_argument('--connection')
        if action in ('archive', 'unarchive'): parser.add_argument('--project', required=True)
        if action == 'projects':
            parser.add_argument('--all', action='store_true')
            parser.add_argument('--archived', action='store_true')
    show=sub.add_parser('current');show.add_argument('--scope-id',required=True)
    resolution=sub.add_parser('resolve',help='Read-only connection choice for list/create/use.')
    resolution.add_argument('--scope-id',required=True);resolution.add_argument('--connection')
    use=sub.add_parser('select');use.add_argument('--connection')
    use.add_argument('--scope-id',required=True);use.add_argument('--session-id',required=True)
    use.add_argument('--project',required=True);use.add_argument('--expect-revision',required=True)
    work=use.add_mutually_exclusive_group()
    work.add_argument('--handoff-file',type=Path)
    work.add_argument('--no-unsaved-work',action='store_true')


def manage(args):
    if args.route_action in {'archive', 'unarchive', 'projects', 'state'}:
        return lifecycle_helper(args)
    if args.route_action=='current':return current(args.connections_file,args.scope_id)
    if args.route_action=='resolve':return resolve(args.connections_file,args.scope_id,args.connection)
    return asyncio.run(select(args.connections_file,args.connection,args.scope_id,args.session_id,
        args.project,args.expect_revision,handoff=args.handoff_file,no_unsaved_work=args.no_unsaved_work))


def lifecycle_helper(args):
    """Installed helper only; never expose destructive mutations to chat."""
    from types import SimpleNamespace
    from contitext.connections import resolve_selection, selection_metadata, remote_project, all_projects
    from contitext.lifecycle_cli import Remote, run
    if args.route_action == 'projects' and args.all:
        if args.connection: raise RouteError('--all cannot select a connection')
        return asyncio.run(all_projects(SimpleNamespace(**{**vars(args), 'action':'list'})))
    observed = current(args.connections_file, args.scope_id)
    if args.route_action == 'state':
        route = observed['route']
        if route is None: raise RouteError('explicit use is required before project status')
        (name, entry, profile), source = resolve_selection(args.connections_file, route=route)
        async def checked():
            async with connect(profile) as client:
                binding = await call(client, 'project_current', {'scope_id':args.scope_id})
                if binding != route['binding']: raise RouteError('server binding changed; explicitly select the project')
        asyncio.run(checked())
        reference = route['binding']['project_id']
        result = Remote(profile).request('GET', '/v1/management/projects/'+reference+'/state')
        return {**selection_metadata(name, profile, source, reference), **result}
    (name, entry, profile), source = resolve_selection(args.connections_file, args.connection, observed['route'])
    if args.route_action == 'projects':
        result = asyncio.run(remote_project(SimpleNamespace(action='list', archived=args.archived), profile))
        return {**selection_metadata(name, profile, source), **result}
    values = SimpleNamespace(command='project', action=args.route_action, reference=args.project, connection=name,
        connections_file=args.connections_file, local_operator=False, dry_run=False, confirm=None, purge_confirm=None,
        operation_id=None, remove_members=False)
    return run(values)
