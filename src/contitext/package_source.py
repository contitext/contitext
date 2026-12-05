"""Stream portable-v1 pages, including the documented 0.10 cursor shape."""
import base64
from uuid import UUID

from contitext.packages import MAX_BYTES, PackageError, json_object, same_point


def prepare(fetch, reference, instance_id):
    first = fetch(reference, None)
    if first.get('format') != 'contitext-portable-v1':
        raise PackageError('source does not support contitext-portable-v1')
    project = first['project']
    if project['reference'] != reference:
        raise PackageError('source returned a different project reference')
    if 'instance_id' in first and first['instance_id'] != instance_id:
        raise PackageError('source instance changed; enroll the intended connection')
    source = {'instance_id': instance_id, 'project_id': project['id'], 'reference': reference,
              **{key: project[key] for key in ('display_name', 'status', 'created_at')}}
    if 'high_water' in first:
        high = first['high_water']
    elif first.get('next_cursor'):
        # 0.10 exports predate an explicit high_water field. This read-only
        # decoder never edits a cursor or invents a continuation request.
        cursor = first['next_cursor']
        if not isinstance(cursor, str) or len(cursor) > 4096:
            raise PackageError('invalid source export cursor')
        try:
            value = json_object(base64.b64decode(cursor + '=' * (-len(cursor) % 4), altchars=b'-_', validate=True))
            if value['format'] != 'contitext-portable-v1' or value['identity'][1] != project['id']:
                raise ValueError
            high = {'created_at': value['high'][0], 'event_id': value['high'][1]}
        except (ValueError, TypeError, KeyError, IndexError):
            raise PackageError('source export high-water mark is unavailable') from None
    else:
        events = first.get('events', [])
        high = {key: events[-1][key] for key in ('created_at', 'event_id')} if events else None

    def events():
        page, pending, pending_id, offset, total = first, [], None, 0, 0
        previous_cursor = None
        while True:
            if (page.get('format') != first['format'] or page.get('project') != project or
                ('instance_id' in page and page['instance_id'] != instance_id) or
                ('high_water' in page and not same_point(page['high_water'], high))):
                raise PackageError('source snapshot identity changed while packaging')
            if pending and page.get('events'):
                raise PackageError('source interrupted a fragmented event')
            for event in page.get('events', []):
                yield event
            for part in page.get('event_fragments', []):
                if (not isinstance(part, dict) or set(part) != {'event_id', 'offset', 'text', 'complete'} or
                    type(part['offset']) is not int or type(part['complete']) is not bool or
                    not isinstance(part['text'], str) or not part['text']):
                    raise PackageError('invalid source fragment')
                if not pending:
                    pending_id = str(UUID(part['event_id']))
                if part['event_id'] != pending_id or part['offset'] != offset:
                    raise PackageError('source fragments are out of order')
                total += len(part['text'].encode('utf-8'))
                if total > MAX_BYTES:
                    raise PackageError('source event is too large')
                pending.append(part['text'])
                offset += len(part['text'])
                if part['complete']:
                    event = json_object(''.join(pending))
                    if event.get('event_id') != pending_id:
                        raise PackageError('source fragment identity mismatch')
                    yield event
                    pending, pending_id, offset, total = [], None, 0, 0
            cursor = page.get('next_cursor')
            if cursor is None:
                if pending:
                    raise PackageError('source ended with an incomplete event')
                return
            if not isinstance(cursor, str) or len(cursor) > 4096 or cursor == previous_cursor:
                raise PackageError('source export did not advance')
            previous_cursor = cursor
            page = fetch(reference, cursor)
    return source, high, events()
