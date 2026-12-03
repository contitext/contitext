"""Complete, bounded pages of authorized data, including large legacy events."""
from __future__ import annotations

import base64
from datetime import datetime
import json
from uuid import UUID

from sqlalchemy import select, text, tuple_

from contitext.audit import audited_function, transaction
from contitext.locking import acquire_project_transaction_lock
from contitext.models import ContextEvent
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
def export_project(factory,principal,project_id,*,cursor=None,limit=100):
    principal.require_operation('export')
    if not 1<=limit<=100:raise ValueError('export limit must be between 1 and 100')
    with transaction(factory,principal,'export') as session:
        session.execute(text("SET LOCAL TIME ZONE 'UTC'"))
        project=ProjectResolver('').resolve(session,principal,project_id,operation='export')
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
        result={'format':FORMAT,'project':{'id':str(project.id),'reference':project.reference,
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
            summary=session.execute(text("""SELECT octet_length(body),length(body),substring(body FROM :offset+1 FOR :count)
                FROM (SELECT (to_jsonb(e)||jsonb_build_object('project_id',CAST(:reference AS text),'provenance',CASE WHEN e.authentication IS NULL THEN 'legacy_caller_supplied' ELSE 'authenticated' END))::text AS body
                      FROM context_events e WHERE event_id=:event) AS encoded"""),parameters).one()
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
            event=Repository._event_result(session.get(ContextEvent,row.event_id),project.reference).model_dump(mode='json')
            event_size=len(json.dumps(event,ensure_ascii=False).encode())
            # Reserve space for a cursor and one bounded fragment on the next row.
            if size+event_size>MAX_PAGE_BYTES//2:
                break
            result['events'].append(event);size+=event_size;last=(row.created_at,row.event_id)
        if len(rows)>len(result['events']):result['next_cursor']=continuation(last)
        return result
