#!/usr/bin/env python3
"""Package a published Core source through its actual verified HTTP connection.

Use an EMPTY disposable DATABASE_URL ending in _test. No production profile,
credential, project or deployment is read or changed. The source is not migrated
by the candidate CLI; this checks the published portable export boundary.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import time
from uuid import uuid4


def serve(port):
    import uvicorn
    from sqlalchemy import create_engine
    from contitext.db import create_session_factory
    from contitext.remote import RemoteSettings, create_remote_app
    factory = create_session_factory(create_engine(os.environ['DATABASE_URL']))
    app = create_remote_app(factory, RemoteSettings(resource_url=f'http://127.0.0.1:{port}/mcp', issuer_url='https://issuer.example'))
    uvicorn.run(app, host='127.0.0.1', port=port, log_level='critical')


def run(args):
    import httpx
    from sqlalchemy import create_engine, text
    from sqlalchemy.engine import make_url
    from contitext.package_cli import Remote
    from contitext.package_source import prepare
    from contitext.packages import verified_package, write_package
    url = make_url(os.environ['DATABASE_URL'])
    if not url.database or not url.database.endswith('_test'):
        raise SystemExit('Only an empty disposable database ending in _test is accepted')
    directory = args.directory.absolute()
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    subprocess.run([str(args.baseline_python), '-I', str(Path(__file__).with_name('check_09_upgrade.py')),
        '--seed', '--baseline', args.baseline, '--directory', str(directory)], check=True, timeout=120)
    state = json.loads((directory/'state.json').read_text())
    with socket.socket() as sock:
        sock.bind(('127.0.0.1',0))
        port = sock.getsockname()[1]
    resource = f'http://127.0.0.1:{port}/mcp'
    engine = create_engine(os.environ['DATABASE_URL'])
    with engine.begin() as connection:
        instance = str(connection.scalar(text('SELECT instance_id FROM core_instance WHERE singleton=1')))
        connection.execute(text('UPDATE credentials SET resource=:resource WHERE principal_id=:principal'),
                           {'resource':resource, 'principal':state['owner']})
        # A historical large event exercises the published source's fragment path.
        connection.execute(text("UPDATE context_events SET payload=jsonb_build_object('summary',repeat('quote \" 日本語',60000)) WHERE event_id=:event"),
                           {'event':state['events'][0]})
    credential = directory/'credential.json'
    credential.write_text(json.dumps({'token':state['token']})); credential.chmod(0o600)
    profile = {'url':resource, 'credential_file':str(credential), '_contitext': {
        'connection_id':str(uuid4()), 'instance_id':instance, 'principal_id':state['owner']}}
    with (directory/'source.log').open('wb') as log:
        process = subprocess.Popen([str(args.baseline_python), '-I', str(Path(__file__).resolve()), '--serve', '--port', str(port)], stdout=log, stderr=log)
        try:
            deadline = time.monotonic()+15
            while time.monotonic()<deadline:
                if process.poll() is not None:
                    raise RuntimeError('published source did not start; inspect its private log')
                try:
                    if httpx.get(resource.replace('/mcp','/health/ready'), timeout=.5, trust_env=False).status_code==200:
                        break
                except httpx.HTTPError:
                    pass
                time.sleep(.05)
            else:
                raise RuntimeError('published source startup timeout')
            source = Remote('published-source', profile)
            try:
                metadata, high, events = prepare(source.export, 'team/project', instance)
                path = directory/'published.ctxpkg'
                report = write_package(path, metadata, events, high_water=high, producer_version='0.11.0')
                source.confirm()
                with verified_package(path) as (archive, manifest, _):
                    records = [json.loads(line) for line in archive.read('events.jsonl').splitlines()]
                    assert manifest['events']['count']==5
                    assert [e['event_id'] for e in records]==state['events']
                    assert len(records[0]['payload']['summary'])>500000
                    from contitext.schemas import EventAuthentication
                    def evidence(value):
                        return EventAuthentication.model_validate(value) if value is not None else None
                    assert {e['event_id']:evidence(e['authentication']) for e in records}=={
                        key:evidence(value) for key,value in state['authentication'].items()}
                result = {'source_version':args.baseline, 'verified_named_identity':True,
                    'large_fragment_complete':True, 'event_count':manifest['events']['count'],
                    'sha256':manifest['events']['sha256'], 'content_sha256':manifest['events']['content_sha256']}
                (directory/'source-report.json').write_text(json.dumps(result, indent=2)+'\n')
                print(json.dumps(result))
            finally:
                source.close()
        finally:
            process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill(); process.wait(timeout=5)
            engine.dispose()


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--serve', action='store_true')
    parser.add_argument('--port', type=int)
    parser.add_argument('--baseline-python', type=Path)
    parser.add_argument('--baseline', choices=['0.10.0','0.10.4'])
    parser.add_argument('--directory', type=Path)
    args = parser.parse_args()
    if args.serve:
        serve(args.port)
    else:
        if not args.baseline_python or not args.directory or not args.baseline:
            parser.error('--baseline-python, --baseline and --directory are required')
        run(args)
