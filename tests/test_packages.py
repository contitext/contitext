"""Offline package integrity and resource limits; no database or network."""
import copy
import hashlib
import json
from pathlib import Path
import stat
import struct
from uuid import UUID
import zipfile

import pytest

from contitext.packages import (PackageError, content_line, encoded, json_object,
                                verify_package, write_package)


SOURCE = dict(instance_id=str(UUID(int=100)), project_id=str(UUID(int=200)),
              reference='team/launch', display_name='Launch', status='active',
              created_at='2026-09-01T12:00:00Z')


def event(number=1, **changes):
    return dict(event_id=str(UUID(int=number)), project_id='team/launch',
                principal_id=str(UUID(int=300)), scope_id='test:scope', session_id='session',
                agent_id='agent', source_kind='test', source_id=str(number),
                event_kind='note', payload={'text': 'History 日本語'}, idempotency_key=str(number),
                event_metadata=None, created_at='2026-09-01T12:01:00Z',
                authentication=None, provenance='legacy_caller_supplied') | changes


def package(tmp_path, events=None):
    events = [event()] if events is None else events
    high = {key: events[-1][key] for key in ('created_at', 'event_id')} if events else None
    path = tmp_path / 'launch.ctxpkg'
    report = write_package(path, SOURCE, iter(events), high_water=high, producer_version='0.11.0')
    return path, report


def rewrite(path, *, manifest=None, data=None, entries=None, compression=zipfile.ZIP_STORED):
    with zipfile.ZipFile(path) as source:
        header = json.loads(source.read('manifest.json'))
        body = source.read('events.jsonl')
    if manifest:
        manifest(header)
    if data:
        body = data(body)
    with zipfile.ZipFile(path, 'w', compression=compression) as target:
        for name, value in entries or [('manifest.json', encoded(header)), ('events.jsonl', body)]:
            target.writestr(name, value)


@pytest.mark.parametrize('events', [[], [event()], [event(1), event(2)]])
def test_complete_private_package_and_empty_project(tmp_path, events):
    path, report = package(tmp_path, events)
    assert path.stat().st_mode & 0o077 == 0
    assert report == verify_package(path)
    assert report['verified'] and not report['authorship_verified']
    assert report['manifest']['events']['count'] == len(events)
    assert report['manifest']['events']['content_sha256'] == hashlib.sha256(
        b''.join(content_line(e) for e in events)).hexdigest()
    with zipfile.ZipFile(path) as archive:
        assert archive.namelist() == ['manifest.json', 'events.jsonl']
        assert all(i.compress_type == zipfile.ZIP_STORED for i in archive.infolist())
    assert not list(tmp_path.glob('.contitext-package-*'))


@pytest.mark.parametrize('field,value', [
    ('count', 2), ('bytes', 1), ('max_event_bytes', 1), ('sha256', '0' * 64),
    ('content_sha256', '0' * 64), ('first_created_at', '2026-08-01T00:00:00Z'),
    ('last_created_at', '2026-10-01T00:00:00Z'),
    ('kinds', dict(note=0, decision=1, question=0, checkpoint=0, handoff=0)),
])
def test_manifest_mismatch_rejected(tmp_path, field, value):
    path, _ = package(tmp_path)
    rewrite(path, manifest=lambda m: m['events'].__setitem__(field, value))
    with pytest.raises(PackageError):
        verify_package(path)


@pytest.mark.parametrize('field', ['format', 'event_format', 'content_format'])
def test_unknown_format_rejected(tmp_path, field):
    path, _ = package(tmp_path)
    rewrite(path, manifest=lambda m: m.__setitem__(field, 'unknown'))
    with pytest.raises(PackageError):
        verify_package(path)


@pytest.mark.parametrize('events', [
    [event(2), event(1)],
    [event(1), event(1, idempotency_key='different')],
    [event(1), event(2, idempotency_key='1')],
    [event(project_id='other/launch')],
    [event(created_at='2026-09-01T00:00:00')],
    [event(provenance='authenticated')],
    [event(provenance='imported')],
])
def test_invalid_history_never_publishes_partial_file(tmp_path, events):
    with pytest.raises(PackageError):
        package(tmp_path, events)
    assert not list(tmp_path.iterdir())


def test_interrupted_export_leaves_no_output_and_refuses_overwrite(tmp_path):
    def interrupted():
        yield event()
        raise ConnectionError('synthetic failure')
    target = tmp_path / 'result.ctxpkg'
    with pytest.raises(ConnectionError):
        write_package(target, SOURCE, interrupted(), high_water=None, producer_version='0.11.0')
    assert not list(tmp_path.iterdir())
    target.write_text('retain this file')
    with pytest.raises(PackageError, match='exists'):
        write_package(target, SOURCE, [], high_water=None, producer_version='0.11.0')
    assert target.read_text() == 'retain this file'


@pytest.mark.parametrize('name', ['../secret', '/secret', 'directory/', 'extra.txt'])
def test_archive_paths_and_extra_entries_rejected(tmp_path, name):
    path, _ = package(tmp_path)
    with zipfile.ZipFile(path, 'a') as archive:
        archive.writestr(name, b'never extracted')
    with pytest.raises(PackageError):
        verify_package(path)
    assert sorted(p.name for p in tmp_path.iterdir()) == ['launch.ctxpkg']


def test_symlink_and_reversed_entries_rejected(tmp_path):
    path, _ = package(tmp_path)
    with zipfile.ZipFile(path) as source:
        manifest, data = source.read('manifest.json'), source.read('events.jsonl')
    link = zipfile.ZipInfo('events.jsonl')
    link.create_system = 3
    link.external_attr = (stat.S_IFLNK | 0o777) << 16
    rewrite(path, entries=[('manifest.json', manifest), (link, data)])
    with pytest.raises(PackageError):
        verify_package(path)
    with zipfile.ZipFile(path, 'w') as archive:
        archive.writestr('events.jsonl', data)
        archive.writestr('manifest.json', manifest)
    with pytest.raises(PackageError):
        verify_package(path)


def test_repetitive_legitimate_content_and_compression_bomb(tmp_path):
    path, _ = package(tmp_path, [event(payload={'text': 'x' * 300000})])
    assert verify_package(path)['verified']
    rewrite(path, compression=zipfile.ZIP_DEFLATED)
    with pytest.raises(PackageError, match='ratio'):
        verify_package(path)


def test_truncation_and_oversized_directory_rejected_before_zip_allocations(tmp_path, monkeypatch):
    path, _ = package(tmp_path)
    original = path.read_bytes()
    path.write_bytes(original[:-12])
    with pytest.raises(PackageError):
        verify_package(path)
    data = bytearray(original)
    offset = data.rfind(b'PK\x05\x06')
    struct.pack_into('<H', data, offset + 10, 65535)
    path.write_bytes(data)
    monkeypatch.setattr(zipfile, 'ZipFile', lambda *a, **kw: pytest.fail('must bound directory first'))
    with pytest.raises(PackageError, match='directory'):
        verify_package(path)


@pytest.mark.parametrize('data', [b'{"x":1,"x":2}', b'{"x":NaN}', b'{"x":1e999}',
                                 b'{"x":"\xff"}', b'[]', b'{"x":"\\ud800"}'])
def test_strict_json(data):
    with pytest.raises(PackageError):
        json_object(data)


def test_lifecycle_validation_and_external_reference_report(tmp_path):
    question = event(1, event_kind='question')
    answer = event(2, event_metadata={'resolves': question['event_id']})
    path, report = package(tmp_path, [question, answer])
    assert report['outside_references']['count'] == 0
    path.unlink()
    with pytest.raises(PackageError, match='lifecycle'):
        package(tmp_path, [question, answer, event(3, event_metadata={'resolves': question['event_id']})])
    path, report = package(tmp_path, [event(event_metadata={'resolves': str(UUID(int=999))})])
    assert report['outside_references']['count'] == 1


def test_semantic_digest_normalizes_only_intentional_changes():
    original = event(2, event_metadata={'resolves': str(UUID(int=1))})
    imported = copy.deepcopy(original)
    imported.update(project_id='destination/project', principal_id=str(UUID(int=500)),
                    event_id=str(UUID(int=600)), provenance='imported', origin={'historical': 'ignored'})
    imported['event_metadata']['resolves'] = str(UUID(int=700))
    assert content_line(original) == content_line(imported, lambda _: str(UUID(int=1)))
    imported['payload']['text'] = 'changed'
    assert content_line(original) != content_line(imported, lambda _: str(UUID(int=1)))


def test_regular_file_and_context_failures_are_not_misreported(tmp_path):
    import os
    from contitext.packages import verified_package
    fifo = tmp_path/'pipe.ctxpkg'
    os.mkfifo(fifo)
    with pytest.raises(PackageError, match='regular file'):
        verify_package(fifo)
    path, _ = package(tmp_path)
    with pytest.raises(RuntimeError, match='remote authorization unavailable'):
        with verified_package(path):
            raise RuntimeError('remote authorization unavailable')


def test_converter_producer_is_not_an_authorship_claim(tmp_path):
    path, _ = package(tmp_path)
    rewrite(path, manifest=lambda m:m['producer'].update(name='independent-converter'))
    assert verify_package(path)['authorship_verified'] is False
