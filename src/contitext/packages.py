"""Versioned, bounded project packages. Package claims are never local authority."""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import struct
import tempfile
from typing import Any, Literal
from uuid import UUID
import zipfile

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from contitext.schemas import EventAuthentication, EventMetadata

FORMAT = 'contitext-package-v1'
EVENT_FORMAT = 'contitext-portable-v1'
CONTENT_FORMAT = 'contitext-content-v1'
MAX_BYTES = 2 * 1024**3
MAX_MANIFEST = 65536
MAX_DEPTH = 64
KINDS = ('note', 'decision', 'question', 'checkpoint', 'handoff')
SHA = r'^[0-9a-f]{64}$'


class PackageError(ValueError):
    """Fixed diagnostics only: do not echo private event content."""


def _pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise PackageError('duplicate JSON key')
        result[key] = value
    return result


def json_object(data):
    try:
        value = json.loads(data, object_pairs_hook=_pairs,
                           parse_constant=lambda _: (_ for _ in ()).throw(PackageError('non-finite JSON number')))
        if not isinstance(value, dict):
            raise PackageError('expected one JSON object')
        pending = [(value, 0)]
        while pending:
            item, depth = pending.pop()
            if depth > MAX_DEPTH:
                raise PackageError('JSON nesting limit exceeded')
            if isinstance(item, dict):
                pending.extend((v, depth + 1) for v in item.values())
            elif isinstance(item, list):
                pending.extend((v, depth + 1) for v in item)
        # Also rejects escaped lone surrogates and finite-looking numeric overflow.
        encoded(value)
        return value
    except (ValueError, UnicodeError, RecursionError, OverflowError) as exc:
        if isinstance(exc, PackageError):
            raise
        raise PackageError('invalid JSON encoding') from None


def encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False).encode('utf-8')


def timestamp(value):
    try:
        result = datetime.fromisoformat(value.replace('Z', '+00:00'))
        if result.tzinfo is None:
            raise ValueError
        return result.astimezone(timezone.utc)
    except (ValueError, TypeError, AttributeError):
        raise PackageError('timestamp must have a timezone') from None


def point(event):
    return timestamp(event['created_at']), UUID(event['event_id']).int


def same_point(left, right):
    return point(left) == point(right) if left is not None and right is not None else left is right


class StrictModel(BaseModel):
    model_config = ConfigDict(extra='forbid')


class Origin(StrictModel):
    source_instance_id: UUID
    source_event_id: UUID
    source_principal_id: UUID
    source_provenance: Literal['authenticated', 'legacy_caller_supplied', 'imported']
    source_authentication: EventAuthentication | None

    @model_validator(mode='after')
    def consistent(self):
        if self.source_authentication is not None:
            if (self.source_provenance != 'authenticated' or
                    self.source_authentication.principal_id != self.source_principal_id):
                raise ValueError('inconsistent origin attribution')
        elif self.source_provenance == 'authenticated':
            raise ValueError('authenticated origin requires original evidence')
        return self


class PackageEvent(StrictModel):
    event_id: UUID
    project_id: str = Field(min_length=3, max_length=257)
    principal_id: UUID
    scope_id: str
    session_id: str
    agent_id: str
    source_kind: str
    source_id: str
    event_kind: Literal['note', 'decision', 'question', 'checkpoint', 'handoff']
    payload: dict[str, Any]
    idempotency_key: str = Field(min_length=1)
    event_metadata: EventMetadata | None
    created_at: str
    authentication: EventAuthentication | None
    provenance: Literal['authenticated', 'legacy_caller_supplied', 'imported']
    origin: Origin | None = None

    @field_validator('created_at')
    @classmethod
    def aware(cls, value):
        timestamp(value)
        return value

    @model_validator(mode='after')
    def attribution(self):
        if self.provenance == 'imported':
            if self.origin is None or self.authentication is not None:
                raise ValueError('imported history requires origin, not local authentication')
        elif self.origin is not None:
            raise ValueError('only imported history has an origin')
        elif self.provenance == 'authenticated':
            if self.authentication is None or self.authentication.principal_id != self.principal_id:
                raise ValueError('authentication principal mismatch')
        elif self.authentication is not None:
            raise ValueError('legacy history cannot assert authentication')
        meta = self.event_metadata
        if meta and ((meta.supersedes and meta.resolves) or (meta.candidate and (meta.supersedes or meta.resolves))):
            raise ValueError('invalid lifecycle relation')
        return self


class Source(StrictModel):
    instance_id: UUID
    project_id: UUID
    reference: str
    display_name: str = Field(min_length=1)
    status: str
    created_at: str

    @field_validator('reference')
    @classmethod
    def qualified(cls, value):
        from contitext.namespaces import ProjectResolver
        ProjectResolver('').split(value)
        return value

    @field_validator('created_at')
    @classmethod
    def aware(cls, value):
        timestamp(value)
        return value


class Watermark(StrictModel):
    created_at: str
    event_id: UUID

    @field_validator('created_at')
    @classmethod
    def aware(cls, value):
        timestamp(value)
        return value


class EventStatistics(StrictModel):
    count: int = Field(ge=0, le=MAX_BYTES, strict=True)
    bytes: int = Field(ge=0, le=MAX_BYTES, strict=True)
    max_event_bytes: int = Field(ge=0, le=MAX_BYTES, strict=True)
    kinds: dict[str, int]
    first_created_at: str | None
    last_created_at: str | None
    sha256: str = Field(pattern=SHA)
    content_sha256: str = Field(pattern=SHA)

    @model_validator(mode='after')
    def counts(self):
        if set(self.kinds) != set(KINDS) or any(type(v) is not int or v < 0 for v in self.kinds.values()):
            raise ValueError('invalid event kind counts')
        if sum(self.kinds.values()) != self.count or self.max_event_bytes > self.bytes:
            raise ValueError('inconsistent event counts')
        if not self.count:
            if self.bytes or self.max_event_bytes or self.first_created_at is not None or self.last_created_at is not None:
                raise ValueError('invalid empty history')
        elif not self.bytes or not self.max_event_bytes or self.first_created_at is None or self.last_created_at is None:
            raise ValueError('incomplete history statistics')
        else:
            if timestamp(self.first_created_at) > timestamp(self.last_created_at):
                raise ValueError('invalid timestamp range')
        return self


class Producer(StrictModel):
    name: str = Field(min_length=1, max_length=128)
    version: str = Field(min_length=1, max_length=128)


class Manifest(StrictModel):
    format: Literal['contitext-package-v1']
    event_format: Literal['contitext-portable-v1']
    content_format: Literal['contitext-content-v1']
    created_at: str
    producer: Producer
    source: Source
    high_water: Watermark | None
    events: EventStatistics

    @field_validator('created_at')
    @classmethod
    def aware(cls, value):
        timestamp(value)
        return value

    @model_validator(mode='after')
    def complete(self):
        if bool(self.events.count) != bool(self.high_water):
            raise ValueError('high-water does not match empty/nonempty history')
        if self.high_water and timestamp(self.high_water.created_at) != timestamp(self.events.last_created_at):
            raise ValueError('high-water timestamp mismatch')
        return self


def manifest_document(value):
    try:
        if len(encoded(value)) > MAX_MANIFEST:
            raise PackageError('manifest exceeds 64 KiB')
        return Manifest.model_validate(value).model_dump(mode='json')
    except ValueError:
        raise PackageError('invalid package manifest') from None


def content_line(event, reverse=lambda value: value):
    value = {key: item for key, item in event.items() if key not in
             {'project_id', 'principal_id', 'event_id', 'authentication', 'provenance', 'origin'}}
    value['created_at'] = timestamp(value['created_at']).isoformat(timespec='microseconds')
    if value.get('event_metadata') is not None:
        value['event_metadata'] = dict(value['event_metadata'])
        for relation in ('supersedes', 'resolves'):
            if value['event_metadata'].get(relation) is not None:
                value['event_metadata'][relation] = reverse(str(UUID(value['event_metadata'][relation])))
    return encoded(value) + b'\n'


class EventIndex:
    """Private disk index for duplicate/lifecycle validation and ordinal lookups."""
    def __init__(self, directory):
        path = Path(directory) / 'index.sqlite'
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        os.close(fd)
        self.db = sqlite3.connect(path)
        self.db.executescript('''PRAGMA journal_mode=OFF; PRAGMA temp_store=FILE;
            CREATE TABLE events(id TEXT PRIMARY KEY, idem TEXT UNIQUE, ordinal INTEGER UNIQUE,
            kind TEXT, task TEXT, candidate INTEGER, relation TEXT, target TEXT);
            CREATE INDEX event_targets ON events(target);''')

    def close(self):
        self.db.close()

    def add(self, event, ordinal):
        meta = event.get('event_metadata') or {}
        relation = 'supersedes' if meta.get('supersedes') else 'resolves' if meta.get('resolves') else None
        try:
            self.db.execute('INSERT INTO events VALUES (?,?,?,?,?,?,?,?)', (
                str(UUID(event['event_id'])), event['idempotency_key'], ordinal, event['event_kind'],
                meta.get('task_id'), bool(meta.get('candidate', False)), relation,
                str(UUID(meta[relation])) if relation else None))
        except sqlite3.IntegrityError:
            raise PackageError('duplicate event ID or idempotency key') from None

    def validate_relations(self):
        invalid = self.db.execute('''SELECT 1 FROM events e JOIN events t ON e.target=t.id
            WHERE t.candidate OR e.task IS NOT t.task OR
            (e.relation='supersedes' AND (e.kind<>'decision' OR t.kind<>'decision')) OR
            (e.relation='resolves' AND (e.kind<>'note' OR t.kind<>'question')) LIMIT 1''').fetchone()
        duplicates = self.db.execute('''SELECT 1 FROM events WHERE target IS NOT NULL
            GROUP BY relation,target HAVING count(*)>1 LIMIT 1''').fetchone()
        cycle = self.db.execute('''WITH RECURSIVE safe(id) AS (
            SELECT e.id FROM events e LEFT JOIN events t ON e.target=t.id WHERE t.id IS NULL
            UNION SELECT e.id FROM events e JOIN safe s ON e.target=s.id)
            SELECT 1 FROM events WHERE id NOT IN (SELECT id FROM safe) LIMIT 1''').fetchone()
        if invalid or duplicates or cycle:
            raise PackageError('incompatible or cyclic lifecycle references')
        self.db.commit()

    def ordinal(self, identifier):
        row = self.db.execute('SELECT ordinal FROM events WHERE id=?', (identifier,)).fetchone()
        return row[0] if row else None

    def source_id(self, ordinal):
        row = self.db.execute('SELECT id FROM events WHERE ordinal=?', (ordinal,)).fetchone()
        return row[0] if row else None

    def context_ids(self):
        result = {}
        for key, kind in (('status', 'checkpoint'), ('latest_handoff', 'handoff')):
            row = self.db.execute('SELECT id FROM events WHERE kind=? AND candidate=0 ORDER BY ordinal DESC LIMIT 1', (kind,)).fetchone()
            result[key] = row[0] if row else None
        return result

    def outside(self, limit=100):
        query = 'FROM events e LEFT JOIN events t ON e.target=t.id WHERE e.target IS NOT NULL AND t.id IS NULL'
        count = self.db.execute('SELECT count(*) ' + query).fetchone()[0]
        rows = self.db.execute('SELECT e.id,e.relation,e.target ' + query + ' ORDER BY e.ordinal LIMIT ?', (limit,))
        return {'count': count, 'sample': [dict(event_id=i, relation=r, target=t) for i, r, t in rows],
                'sample_limit': limit}


def scan(lines, index, *, reference, expected=None):
    total = count = maximum = 0
    kinds = dict.fromkeys(KINDS, 0)
    raw, content = hashlib.sha256(), hashlib.sha256()
    first = last = previous = None
    for line in lines:
        if not isinstance(line, bytes) or not line.endswith(b'\n') or line.endswith(b'\r\n') or line == b'\n':
            raise PackageError('events must be complete UTF-8 JSONL lines')
        total += len(line)
        if total > MAX_BYTES or (expected and total > expected['bytes']):
            raise PackageError('event stream exceeds declared size')
        try:
            event = json_object(line.decode('utf-8'))
            PackageEvent.model_validate(event)
            current = point(event)
        except (ValueError, UnicodeError):
            raise PackageError('invalid portable event') from None
        if event['project_id'] != reference or (previous is not None and current <= previous):
            raise PackageError('event project or ordering mismatch')
        count += 1
        if expected and count > expected['count']:
            raise PackageError('event count exceeds manifest')
        index.add(event, count)
        raw.update(line)
        content.update(content_line(event))
        kinds[event['event_kind']] += 1
        maximum = max(maximum, len(line))
        first = first or event['created_at']
        last, previous = event, current
    index.validate_relations()
    result = dict(count=count, bytes=total, max_event_bytes=maximum, kinds=kinds,
                  first_created_at=first, last_created_at=last['created_at'] if last else None,
                  sha256=raw.hexdigest(), content_sha256=content.hexdigest())
    if expected and result != expected:
        raise PackageError('event statistics or checksum mismatch')
    return result, {'created_at': last['created_at'], 'event_id': last['event_id']} if last else None


def bounded_lines(stream, max_line=MAX_BYTES):
    while line := stream.readline(max_line + 1):
        if len(line) > max_line:
            raise PackageError('event line exceeds declared maximum')
        yield line


@contextmanager
def open_package(path):
    """Keep the same descriptor open through validation and subsequent upload."""
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
        with os.fdopen(descriptor, 'rb') as file:
            if not stat.S_ISREG(os.fstat(file.fileno()).st_mode):
                raise PackageError('package must be a regular file')
            _check_directory(file)
            archive = zipfile.ZipFile(file)
            try:
                yield from _open_archive(archive)
            finally:
                archive.close()
    except (zipfile.BadZipFile, NotImplementedError, UnicodeError, EOFError):
        raise PackageError('invalid or truncated ZIP package') from None


def _check_directory(file):
    """Bound central-directory parsing before ZipFile allocates its entry list."""
    file.seek(0, 2)
    size = file.tell()
    if not 22 <= size <= MAX_BYTES + MAX_MANIFEST:
        raise PackageError('package file size limit exceeded')
    file.seek(max(0, size - 65557))
    tail = file.read(65557)
    offset = tail.rfind(b'PK\x05\x06')
    if offset < 0 or len(tail) - offset < 22:
        raise PackageError('missing ZIP directory')
    _, disk, start_disk, local_count, count, length, start, comment = struct.unpack('<4s4H2LH', tail[offset:offset + 22])
    if (disk or start_disk or local_count != 2 or count != 2 or length > 4096
            or offset + 22 + comment != len(tail) or start + length != size - len(tail) + offset):
        raise PackageError('unsupported ZIP directory')
    file.seek(0)


def _open_archive(archive):
    entries = archive.infolist()
    if [item.filename for item in entries] != ['manifest.json', 'events.jsonl']:
        raise PackageError('package must contain exactly manifest.json then events.jsonl')
    size = 0
    for item in entries:
        if item.orig_filename != item.filename:
            raise PackageError('invalid ZIP entry name')
        mode = item.external_attr >> 16
        if (item.is_dir() or stat.S_ISLNK(mode) or (stat.S_IFMT(mode) not in (0, stat.S_IFREG))
                or item.flag_bits & 1 or item.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)):
            raise PackageError('unsupported ZIP entry')
        size += item.file_size
        if size > MAX_BYTES or item.file_size > max(1, item.compress_size) * 100:
            raise PackageError('package size or compression ratio limit exceeded')
    if entries[0].file_size > MAX_MANIFEST:
        raise PackageError('manifest exceeds 64 KiB')
    manifest = manifest_document(json_object(archive.read(entries[0]).decode('utf-8')))
    if entries[1].file_size != manifest['events']['bytes']:
        raise PackageError('ZIP event size differs from manifest')
    yield archive, manifest


@contextmanager
def verified_package(path):
    with open_package(path) as (archive, manifest), tempfile.TemporaryDirectory(prefix='contitext-verify-') as directory:
        index = EventIndex(directory)
        try:
            with archive.open('events.jsonl') as stream:
                statistics, high = scan(bounded_lines(stream, manifest['events']['max_event_bytes']), index,
                                        reference=manifest['source']['reference'], expected=manifest['events'])
            if not same_point(high, manifest['high_water']):
                raise PackageError('last event differs from high-water mark')
            yield archive, manifest, index
        finally:
            index.close()


def verify_package(path):
    with verified_package(path) as (_, manifest, index):
        return {'verified': True, 'manifest': manifest, 'outside_references': index.outside(),
                'authorship_verified': False, 'later_appends_excluded': True}


def write_package(path, source, events, *, high_water, producer_version):
    """Stream to private temporary files; publish only a fully verified archive."""
    destination = Path(path).absolute()
    if destination.exists() or destination.is_symlink():
        raise PackageError(f'{destination} already exists; an export never overwrites a file. Choose another --output')
    with tempfile.TemporaryDirectory(prefix='.contitext-package-', dir=destination.parent) as directory:
        raw = Path(directory) / 'events.jsonl'
        fd = os.open(raw, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(fd, 'wb') as out:
            def lines():
                for event in events:
                    line = encoded(event) + b'\n'
                    out.write(line)
                    yield line
            index = EventIndex(directory)
            try:
                statistics, actual_high = scan(lines(), index, reference=source['reference'])
            finally:
                index.close()
        if not same_point(actual_high, high_water):
            raise PackageError('export did not reach its high-water mark')
        manifest = manifest_document(dict(format=FORMAT, event_format=EVENT_FORMAT, content_format=CONTENT_FORMAT,
            created_at=datetime.now(timezone.utc).isoformat(), producer={'name': 'contitext', 'version': producer_version},
            source=source, high_water=high_water, events=statistics))
        if len(encoded(manifest)) + statistics['bytes'] > MAX_BYTES:
            raise PackageError('package uncompressed size limit exceeded')
        temporary = Path(directory) / 'package.ctxpkg'
        fd = os.open(temporary, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(fd, 'w+b') as stream:
            with zipfile.ZipFile(stream, 'w', compression=zipfile.ZIP_STORED) as archive:
                archive.writestr('manifest.json', encoded(manifest))
                archive.write(raw, 'events.jsonl')
            stream.flush()
            os.fsync(stream.fileno())
        report = verify_package(temporary)
        # Atomic, same-filesystem publication without overwriting a concurrent file.
        os.link(temporary, destination)
        temporary.unlink()
        descriptor = os.open(destination.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
        return report
