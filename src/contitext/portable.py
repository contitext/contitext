"""Complete, bounded pages of authorized data, including large legacy events."""
from __future__ import annotations

import base64
from datetime import datetime
import json
from uuid import UUID

from sqlalchemy import select, text, tuple_

from contitext.audit import audited_function, transaction
from contitext.locking import acquire_project_transaction_lock
from contitext.models import ContextEvent, CoreInstance
from contitext.origins import PORTABLE_BODY
from contitext.namespaces import ProjectResolver
from contitext.repository import Repository

FORMAT='contitext-portable-v1'
MAX_PAGE_BYTES=1048576
FRAGMENT_CHARACTERS=32768


def point(value):
    stamp,identifier=datetime.fromisoformat(value[0]),UUID(value[1])
    if stamp.tzinfo is None:raise ValueError
    return stamp,identifier


@audited_function('export')
def export_project(factory,principal,project_id,*,cursor=None,limit=100,local_operator=False):
    principal.require_operation('export')
    if not 1<=limit<=100:raise ValueError('export limit must be between 1 and 100')
    with transaction(factory,principal,'export') as session:
        session.execute(text("SET LOCAL TIME ZONE 'UTC'"))
        project=(operator_project(session,principal,project_id) if local_operator else
                 ProjectResolver('').resolve(session,principal,project_id,operation='export'))
        identity=[str(principal.principal_id),str(project.id)]
        after=fragment=None
        if cursor:
            try:
                if len(cursor)>4096:raise ValueError
                value=json.loads(base64.b64decode(cursor+'='*(-len(cursor)%4),altchars=b'-_',validate=True))
                if value['identity']!=identity or value['format']!=FORMAT:raise ValueError
                high=point(value['high'])
                after=point(value['after']) if value['after'] else None
                if after and after>high:raise ValueError
                fragment=value.get('fragment')
                if fragment:
                    UUID(fragment['event_id'])
                    if type(fragment['offset']) is not int or not 0<fragment['offset']<2**31:raise ValueError
            except (ValueError,TypeError,KeyError,AttributeError,IndexError):
                raise ValueError('invalid export cursor') from None
        else:
            acquire_project_transaction_lock(session,project.id)
            latest=session.execute(select(ContextEvent.created_at,ContextEvent.event_id).where(
                ContextEvent.project_id==project.id).order_by(ContextEvent.created_at.desc(),ContextEvent.event_id.desc()).limit(1)).first()
            high=tuple(latest) if latest else None
        result={'format':FORMAT,'instance_id':str(session.get(CoreInstance,1).instance_id),
            'high_water':{'created_at':high[0].isoformat(),'event_id':str(high[1])} if high else None,
            'project':{'id':str(project.id),'reference':project.reference,
            'workspace_id':str(project.workspace.id),'display_name':project.project.display_name,
            'status':project.project.status,'created_at':project.project.created_at.isoformat()},
            'events':[],'event_fragments':[],'next_cursor':None}
        if high is None:return result
        def continuation(last,pending=None):
            data={'format':FORMAT,'identity':identity,'high':[high[0].isoformat(),str(high[1])],
                'after':[last[0].isoformat(),str(last[1])] if last else None,'fragment':pending}
            return base64.urlsafe_b64encode(json.dumps(data,separators=(',',':')).encode()).decode().rstrip('=')
        # Read only IDs and timestamps until the database proves an event small.
        query=select(ContextEvent.event_id,ContextEvent.created_at).where(ContextEvent.project_id==project.id,
            tuple_(ContextEvent.created_at,ContextEvent.event_id)<=high).order_by(ContextEvent.created_at,ContextEvent.event_id).limit(limit+1)
        if after:query=query.where(tuple_(ContextEvent.created_at,ContextEvent.event_id)>after)
        rows=list(session.execute(query))
        if fragment and (not rows or str(rows[0].event_id)!=fragment['event_id']):
            raise ValueError('invalid export continuation')
        size=len(json.dumps(result,ensure_ascii=False).encode())
        last=after
        for row in rows[:limit]:
            parameters={'event':row.event_id,'reference':project.reference,'offset':fragment['offset'] if fragment else 0,'count':FRAGMENT_CHARACTERS}
            body_query=f'''SELECT {PORTABLE_BODY} AS document FROM context_events e
                LEFT JOIN context_event_origins o ON o.event_id=e.event_id WHERE e.event_id=:event'''
            summary=session.execute(text(f'''SELECT octet_length(document::text),length(document::text),
                substring(document::text FROM :offset+1 FOR :count) FROM ({body_query}) AS encoded'''),parameters).one()
            event_bytes,characters,piece=summary
            if fragment or event_bytes>MAX_PAGE_BYTES//4:
                offset=parameters['offset']
                if offset>=characters:raise ValueError('invalid export continuation')
                complete=offset+len(piece)==characters
                result['event_fragments'].append({'event_id':str(row.event_id),'offset':offset,
                    'text':piece,'complete':complete})
                last=(row.created_at,row.event_id) if complete else last
                pending=None if complete else {'event_id':str(row.event_id),'offset':offset+len(piece)}
                result['next_cursor']=continuation(last,pending) if pending or last!=high else None
                return result
            event=session.scalar(text(body_query),parameters)
            event_size=len(json.dumps(event,ensure_ascii=False).encode())
            # Reserve space for a cursor and one bounded fragment on the next row.
            if size+event_size>MAX_PAGE_BYTES//2:
                break
            result['events'].append(event);size+=event_size;last=(row.created_at,row.event_id)
        if len(rows)>len(result['events']):result['next_cursor']=continuation(last)
        return result


def operator_project(session, principal, reference):
    """Explicit database operator path with the same live project visibility.

    Only the terminal adapter supplies this flag. Remote callers cannot request
    it. It bypasses credential enrollment, never membership, erasure, suspension,
    actor restrictions or the collaboration reader's export prohibition.
    """
    from contitext.auth import GrantDeniedError, ProjectNotFoundError, active_principal
    from contitext.authority import generation_matches
    from contitext.models import Project, ProjectACL, Workspace, WorkspaceMember, WorkspacePolicy
    from contitext.namespaces import ResolvedProject
    from contitext.audit import authorized_target
    from contitext.limits import admit
    actor = active_principal(session, principal.principal_id)
    if actor.actor_kind not in ('human', 'legacy'):
        raise GrantDeniedError('delegated actors cannot export')
    workspace, slug = ProjectResolver('').split(reference)
    query = (select(Project, Workspace, ProjectACL.role).join(Workspace)
        .join(WorkspaceMember, (WorkspaceMember.workspace_id == Workspace.id) & (WorkspaceMember.principal_id == actor.id))
        .join(ProjectACL, (ProjectACL.project_id == Project.id) & (ProjectACL.principal_id == actor.id))
        .outerjoin(WorkspacePolicy, WorkspacePolicy.workspace_id == Workspace.id)
        .where(Workspace.slug == workspace, Project.slug == slug, WorkspacePolicy.suspended_at.is_(None),
               generation_matches(ProjectACL, WorkspaceMember))
        .with_for_update(read=True, of=(Workspace, WorkspaceMember, ProjectACL)))
    row = session.execute(query).one_or_none()
    if row is None or (row[1].authorization_policy == 'collaboration-v1' and (actor.actor_kind != 'human' or row[2] == 'reader')):
        raise ProjectNotFoundError('project not found')
    from contitext.lifecycle import require_available
    require_available(row[1], row[0], reference)
    result = ResolvedProject(row[0], row[1], row[2], reference)
    authorized_target(session, result)
    admit(session, row[1].id)
    return result
