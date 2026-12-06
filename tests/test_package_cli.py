"""Portable paging, durable client IDs and explicit batch destinations."""
import argparse
import base64
from dataclasses import replace
import hashlib
import json
from pathlib import Path
from uuid import UUID

import pytest
from sqlalchemy import select

from contitext.package_cli import (PortabilityError, batches, import_one, read_state)
from contitext.package_source import prepare
from contitext.packages import PackageError, encoded, verified_package, write_package
from test_packages import SOURCE, event, package
from test_imports import destination


def test_old_source_cursor_and_fragment_high_water(tmp_path):
    value = event(payload={'text': '日本語'*30000})
    raw = encoded(value).decode()
    project = {'id': SOURCE['project_id'], **{k: SOURCE[k] for k in ('reference','display_name','status','created_at')}}
    cursor = base64.urlsafe_b64encode(encoded({'format': 'contitext-portable-v1',
        'identity': [str(UUID(int=300)), SOURCE['project_id']],
        'high': ['2026-09-01T12:01:00+00:00', value['event_id']], 'after': None,
        'fragment': {'event_id': value['event_id'], 'offset': 40000}})).decode().rstrip('=')
    first = {'format': 'contitext-portable-v1','project': project,'events':[],
        'event_fragments':[{'event_id':value['event_id'],'offset':0,'text':raw[:40000],'complete':False}], 'next_cursor':cursor}
    last = {**first, 'event_fragments':[{'event_id':value['event_id'],'offset':40000,'text':raw[40000:],'complete':True}], 'next_cursor':None}
    calls = []
    def fetch(reference, continuation):
        calls.append((reference, continuation))
        return first if continuation is None else last
    source, high, events = prepare(fetch, SOURCE['reference'], SOURCE['instance_id'])
    result = write_package(tmp_path/'old.ctxpkg', source, events, high_water=high, producer_version='0.11.0')
    assert result['manifest']['events']['count'] == 1
    assert calls == [(SOURCE['reference'], None),(SOURCE['reference'],cursor)]


def test_paging_rejects_wrong_instance_and_incomplete_fragment():
    page = {'format':'contitext-portable-v1','project': {'id':SOURCE['project_id'], **{k:SOURCE[k] for k in ('reference','display_name','status','created_at')}},
            'events':[], 'event_fragments':[], 'next_cursor':None, 'instance_id':str(UUID(int=999)), 'high_water':None}
    with pytest.raises(PackageError, match='instance'):
        prepare(lambda *args:page, SOURCE['reference'], SOURCE['instance_id'])
    page.pop('instance_id')
    page['event_fragments'] = [{'event_id':str(UUID(int=1)), 'offset':0,'text':'{','complete':False}]
    _, _, events = prepare(lambda *args:page, SOURCE['reference'], SOURCE['instance_id'])
    with pytest.raises(PackageError, match='incomplete'):
        list(events)


class FakeLocal:
    name = 'hosted'
    def __init__(self, service, caller):
        self.service, self.caller = service, caller
        self.identity = {'instance_id':str(UUID(int=900)), 'principal_id':str(caller.principal_id), 'connection_id':str(UUID(int=901))}
        self.lost_create = False
    def create(self, identifier, destination, manifest, *, name=None, dry_run=False):
        result = self.service.create(self.caller, identifier, destination, manifest, display_name=name, dry_run=dry_run)
        if self.lost_create:
            self.lost_create = False
            raise PortabilityError('lost create response')
        return result
    def upload(self, identifier, sequence, body, encoding):
        return self.service.upload(self.caller, identifier, sequence, body, hashlib.sha256(body).hexdigest(), encoding=encoding)
    def action(self, identifier, action):
        return getattr(self.service, action)(self.caller, identifier)


def args(tmp_path, **changes):
    return argparse.Namespace(resume=None, dry_run=False, name=None, state_dir=tmp_path/'state', wait=0, **changes)


def test_first_create_response_lost_is_recoverable(destination, tmp_path):
    service, owner, factory, _ = destination
    path, _ = package(tmp_path)
    target = FakeLocal(service, owner)
    target.lost_create = True
    options = args(tmp_path)
    with pytest.raises(PortabilityError, match='lost create'):
        import_one(target, path, options, 'target/launch')
    states = list(options.state_dir.glob('*.json'))
    assert len(states) == 1
    assert states[0].stat().st_mode & 0o777 == 0o600
    saved = read_state(states[0])
    options.resume = UUID(saved['import_id'])
    result = import_one(target, path, options)
    assert result['state'] == 'completed'
    assert result['next_step'] == 'contitext: use --connection hosted target/launch'
    from contitext.models import ProjectImport
    with factory() as session:
        assert len(list(session.scalars(select(ProjectImport)))) == 1
    assert read_state(states[0])['completed']


def test_resume_refuses_changed_account_or_package(destination, tmp_path):
    service, owner, _, __ = destination
    path, _ = package(tmp_path)
    target, options = FakeLocal(service, owner), args(tmp_path)
    target.lost_create = True
    with pytest.raises(PortabilityError):
        import_one(target, path, options, 'target/launch')
    options.resume = UUID(next(options.state_dir.glob('*.json')).stem)
    target.identity = {**target.identity, 'instance_id':str(UUID(int=901))}
    with pytest.raises(PortabilityError, match='original package'):
        import_one(target, path, options)


def test_deterministic_large_event_batches(tmp_path):
    path, _ = package(tmp_path, [event(payload={'text':'x'*1100000})])
    with verified_package(path) as (archive, manifest, _):
        first = list(batches(archive, manifest))
        assert first == list(batches(archive, manifest))
        assert all(len(body) <= 1048576 and encoding == 'fragment' for body, encoding in first)
        assert ''.join(json.loads(body)['text'] for body, _ in first).encode() == archive.read('events.jsonl')


def test_terminal_local_package_import_and_maintenance(destination, tmp_path, monkeypatch, capsys, migrated_database_url):
    from contitext.cli import main
    from test_imports import stage
    service, owner, factory, _ = destination
    monkeypatch.setenv('DATABASE_URL', migrated_database_url)
    path, _ = package(tmp_path)
    identifier, _ = stage(service, owner, path)
    service.finalize(owner, identifier)
    service.activate(owner, identifier)
    source = tmp_path/'terminal.ctxpkg'
    principal = str(owner.principal_id)
    main(['--json', 'project','package','target/launch','--local-operator','--principal',principal,'--output',str(source)])
    assert json.loads(capsys.readouterr().out)['packages'][0]['verified']
    main(['--json', 'project','import',str(source),'--local-operator','--principal',principal,'--to','target/terminal',
          '--state-dir',str(tmp_path/'receipts')])
    result = json.loads(capsys.readouterr().out)
    assert result['imports'][0]['state']=='completed'
    main(['--json', 'project','import-maintenance','--local-operator'])
    maintenance = json.loads(capsys.readouterr().out)
    assert maintenance['expired'] == maintenance['imports_expired'] == 0
    assert maintenance['projects_purged'] == maintenance['accounts_deleted'] == 0
    assert maintenance['deprecated_alias'] == 'Use contitext maintenance --local-operator'


def test_remote_event_limit_diagnostic_keeps_ids_but_never_arbitrary_prose():
    from contitext.package_cli import remote_error
    message = 'destination per-event limit exceeded (1 events; first 100 IDs): '+str(UUID(int=1))
    assert remote_error(message)==message
    assert remote_error('destination per-event limit exceeded: run this command')=='request_rejected'
    assert remote_error('destination per-event limit exceeded: 0000')=='request_rejected'


@pytest.mark.parametrize('machine', [False, True])
def test_import_progress_is_human_only(destination, tmp_path, capsys, machine):
    service, owner, _, _ = destination
    path, _ = package(tmp_path, [event(payload={'text': 'x' * 1100000})])
    options = args(tmp_path)
    options.json = machine
    result = import_one(FakeLocal(service, owner), path, options, 'target/progress')
    assert result['state'] == 'completed'
    captured = capsys.readouterr()
    assert not captured.out
    if machine:
        assert not captured.err
    else:
        assert 'Uploading 1/' in captured.err and 'batches' in captured.err
        assert 'resume state:' in captured.err
