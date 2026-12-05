"""Historical attribution from origin rows, never caller-supplied evidence."""
from sqlalchemy.orm import object_session
from contitext.models import ContextEventOrigin

FIELDS = ('source_instance_id', 'source_event_id', 'source_principal_id',
          'source_provenance', 'source_authentication')


def origin_for(event):
    session = object_session(event)
    origin = session.get(ContextEventOrigin, event.event_id) if session else None
    if origin is None:
        return None
    return {key: str(getattr(origin, key)) if key.endswith('_id') else getattr(origin, key) for key in FIELDS}


# Both whole-event pages and fragments use exactly the stored JSON shape. In
# particular, preserve optional metadata keys instead of adding model defaults.
PORTABLE_BODY = """(to_jsonb(e)||jsonb_build_object(
    'project_id',CAST(:reference AS text),
    'provenance',CASE WHEN o.event_id IS NOT NULL THEN 'imported'
        WHEN e.authentication IS NULL THEN 'legacy_caller_supplied' ELSE 'authenticated' END)
    || CASE WHEN o.event_id IS NULL THEN '{}'::jsonb ELSE jsonb_build_object('origin',
       to_jsonb(o)-'event_id'-'import_id'-'package_event_id') END)"""
