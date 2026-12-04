"""Release gate against an installed wheel and actual native Codex app-server.

Opt in with CONTITEXT_NATIVE_CODEX=1 and a disposable PostgreSQL test database.
This does not run a model, edit user settings, or represent Zed/ACP acceptance.
"""
import asyncio
from datetime import datetime, timedelta, timezone
import os
import time
from uuid import uuid4

import pytest
from sqlalchemy import func, select

from contitext.connections import client_config, enroll, rename, select_default
from contitext.credentials import DatabaseTokenStore, issue
from contitext.erasure import ErasureRequest, ErasureTarget
from contitext.instance import instance_id
from contitext.management_v1 import ManagementV1, Request
from contitext.models import ActorDelegation, ContextEvent, Principal, Project, ProjectACL, Workspace, WorkspaceMember
from contitext.operator_v1 import OperatorV1
from contitext.routes import select as select_route
from native_client_harness import NativeCodex, Report, content, fault_proxy
from test_actors import OPS, actors
from test_connections import endpoint, peer_factory, private_json
from test_remote_mcp import running_server

pytestmark = pytest.mark.skipif(os.environ.get('CONTITEXT_NATIVE_CODEX') != '1',
                                reason='explicit installed native client acceptance only')


def test_native_routing_recovery_sharing_and_erasure(actors, migrated_database_url, monkeypatch, tmp_path):
    ids, factory, _, _ = actors
    report = Report()
    registry = tmp_path/'connections.json'
    # The second human is a writer on one project, with no access to the second.
    with factory.begin() as session:
        session.get(ProjectACL, (ids['project'], ids['other'])).role = 'writer'
        session.delete(session.get(ProjectACL, (ids['second'], ids['other'])))
        session.get(ActorDelegation, ids['service_delegation']).sponsor_principal_id = ids['other']
    with peer_factory(migrated_database_url, monkeypatch) as peer:
        with running_server(factory) as upstream, running_server(peer) as other_url:
            with fault_proxy(upstream) as (url, network):
                identities = {}
                for name in ('human', 'other', 'agent', 'service'):
                    operations = OPS | {'workspace_leave'} if name in {'human', 'other'} else OPS
                    if name == 'agent':
                        operations = OPS-{'context_record', 'context_handoff'}
                    with factory.begin() as session:
                        _, token = issue(session, ids[name], 'Synthetic native acceptance',
                            expires_at=datetime.now(timezone.utc)+timedelta(hours=1),
                            workspace_ids={ids['workspace']}, operations=operations, resource=upstream,
                            authorization_policy='collaboration-v1',
                            project_ids={ids['project']} if name in {'agent', 'service'} else None,
                            delegation_id=ids['delegation'] if name == 'agent' else ids['service_delegation'] if name == 'service' else None)
                    identities[name] = DatabaseTokenStore(factory, resource=upstream).resolve(token)
                    secret = private_json(tmp_path/(name+'-token.json'), {'token': token})
                    source = private_json(tmp_path/(name+'-source.json'), {'url': url, 'credential_file': str(secret)})
                    asyncio.run(enroll(registry, name, source, str(instance_id(factory)), str(ids[name])))
                source, owner = endpoint(peer, other_url, tmp_path, 'Other instance')
                with peer.begin() as session:
                    session.scalar(select(Project)).slug = 'project'
                    session.get(Principal, owner.principal_id).actor_kind = 'human'
                    session.get(Workspace, owner.workspace_id).authorization_policy = 'collaboration-v1'
                    session.scalar(select(ProjectACL)).membership_generation = session.get(
                        WorkspaceMember, (owner.workspace_id, owner.principal_id)).generation
                with peer.begin() as session:
                    _, peer_token = issue(session, owner.principal_id, 'Synthetic strict peer',
                        expires_at=datetime.now(timezone.utc)+timedelta(hours=1),
                        workspace_ids={owner.workspace_id}, operations=OPS, resource=other_url,
                        authorization_policy='collaboration-v1')
                private_json(tmp_path/'Other instance-token.json', {'token': peer_token})
                asyncio.run(enroll(registry, 'peer', source, str(instance_id(peer)), str(owner.principal_id)))
                assert instance_id(factory) != instance_id(peer)
                config = client_config(registry)

                async def scenario():
                    network['mode'] = 'offline'
                    async with NativeCodex(tmp_path/'codex-profile', config) as client:
                        thread = await client.start()
                        server = 'contitext-human'
                        offline = await client.tool(thread, server, 'project_list', {})
                        assert offline.get('isError') and content(offline)['outcome'] == 'not_sent'
                        report.passed('offline startup retains native MCP session')
                        network['mode'] = 'online'
                        _, seconds = await client.restored(thread, server, 'project_list', {})
                        report.passed('offline startup recovers in the same native thread', seconds=seconds)
                        route = (await select_route(registry, 'human', thread, thread, 'team/project', 'unbound'))['route']
                        binding = route['binding']
                        select_default(registry, 'peer')
                        rename(registry, 'human', 'owner-renamed')
                        scoped = {'project_id': 'team/project', 'route_scope_id': thread}
                        assert not (await client.tool(thread, server, 'context_get', scoped)).get('isError')
                        assert (await client.tool(thread, 'contitext-peer', 'context_get', scoped)).get('isError')
                        peer_thread = await client.start()
                        await select_route(registry, 'peer', peer_thread, peer_thread, 'team/project', 'unbound')
                        peer_projects, _ = await client.restored(peer_thread, 'contitext-peer', 'project_list', {})
                        assert [p['project_id'] for p in peer_projects['projects']] == ['team/project']
                        assert not (await client.tool(peer_thread, 'contitext-peer', 'context_get', {
                            'project_id': 'team/project', 'route_scope_id': peer_thread})).get('isError')
                        assert (await client.tool(thread, server, 'project_bind', {
                            'project_id': 'team/project', 'scope_id': thread, 'session_id': thread})).get('isError')
                        report.passed('equal project names, alias and CLI default cannot redirect active native route')
                        request = {'project_id': 'team/project', 'scope_id': thread, 'session_id': thread,
                            'agent_id': 'untrusted-label', 'source_kind': 'acceptance', 'source_id': 'native-lost-ack',
                            'event_kind': 'note', 'payload': {'summary': 'Native shared history'},
                            'idempotency_key': 'native-lost-ack'}
                        network['mode'] = 'offline'
                        await asyncio.sleep(7)
                        unsent = await client.tool(thread, server, 'context_record', {
                            **request, 'idempotency_key': 'native-never-queued'})
                        assert unsent.get('isError') and content(unsent)['outcome'] == 'not_sent'
                        network['mode'] = 'online'
                        current, seconds = await client.restored(thread, server, 'project_current', {'scope_id': thread})
                        assert current == binding
                        report.passed('TCP outage recovers the original binding without a write queue', seconds=seconds)
                        network['mode'] = 'lose-ack'
                        unknown = await client.tool(thread, server, 'context_record', request)
                        assert network['dropped'] and unknown.get('isError')
                        assert content(unknown)['outcome'] == 'unknown'
                        assert content(unknown)['idempotency_key'] == request['idempotency_key']
                        network['mode'] = 'online'
                        await client.restored(thread, server, 'project_current', {'scope_id': thread})
                        first = content(await client.tool(thread, server, 'context_record', request))
                        repeated = content(await client.tool(thread, server, 'context_record', request))
                        assert first['event_id'] == repeated['event_id']
                        with factory() as session:
                            assert session.scalar(select(func.count()).select_from(ContextEvent).where(
                                ContextEvent.idempotency_key == 'native-lost-ack')) == 1
                            assert session.scalar(select(func.count()).select_from(ContextEvent).where(
                                ContextEvent.idempotency_key == 'native-never-queued')) == 0
                        report.passed('commit then lost acknowledgement reconciles exactly once')
                        network['mode'] = 'blackhole'
                        started = time.monotonic()
                        stalled = await client.tool(thread, server, 'project_list', {})
                        elapsed = time.monotonic()-started
                        transport_seconds = getattr(client, 'last_tool_seconds', None) or elapsed
                        assert network['blackhole_seen'] and stalled.get('isError') and transport_seconds < 18
                        network['mode'] = 'online'
                        await client.restored(thread, server, 'project_current', {'scope_id': thread})
                        report.passed('silent blackhole respects deadline and recovers', seconds=round(transport_seconds, 3),
                                      total_turn_seconds=round(elapsed, 3))
                        human_thread = await client.start()
                        agent_thread = await client.start()
                        for name, scope in [('other', human_thread), ('agent', agent_thread)]:
                            await select_route(registry, name, scope, scope, 'team/project', 'unbound')
                            listed, _ = await client.restored(scope, 'contitext-'+name, 'project_list', {})
                            assert [p['project_id'] for p in listed['projects']] == ['team/project']
                            shared = content(await client.tool(scope, 'contitext-'+name, 'context_search', {
                                'project_id': 'team/project', 'route_scope_id': scope, 'query': 'Native shared history'}))
                            assert shared['results'][0]['event']['event_id'] == first['event_id']
                        forged = await client.tool(agent_thread, 'contitext-agent', 'context_record', {
                            **request, 'scope_id': agent_thread, 'session_id': agent_thread,
                            'agent_id': str(ids['human']), 'idempotency_key': 'forged-native-agent'})
                        assert forged.get('isError')
                        report.passed('independent native humans and readonly agent share only permitted history')
                        service_thread = await client.start()
                        await select_route(registry, 'service', service_thread, service_thread, 'team/project', 'unbound')
                        await client.restored(service_thread, 'contitext-service', 'project_list', {})
                        delegated = await client.tool(service_thread, 'contitext-service', 'context_record', {
                            **request, 'scope_id': service_thread, 'session_id': service_thread,
                            'agent_id': str(ids['human']), 'idempotency_key': 'native-service-write'})
                        assert not delegated.get('isError')
                        proof = content(delegated)['authentication']
                        assert proof['principal_id'] == str(ids['service'])
                        assert proof['sponsor_principal_id'] == str(ids['other'])
                        assert proof['workspace_policy'] == proof['credential_policy'] == 'collaboration-v1'
                        report.passed('native delegated write retains actual actor and sponsor despite forged caller label')
                        with factory.begin() as session:
                            session.get(ActorDelegation, ids['delegation']).revoked_at = datetime.now(timezone.utc)
                        revoked = await client.tool(agent_thread, 'contitext-agent', 'context_get', {
                            'project_id': 'team/project', 'route_scope_id': agent_thread})
                        assert revoked.get('isError')
                        report.passed('delegation revocation denies next call in existing native thread')
                        own = {**request, 'scope_id': human_thread, 'session_id': human_thread,
                            'idempotency_key': 'departing-native-human', 'payload': {'summary': 'Departed author history'}}
                        authored = await client.tool(human_thread, 'contitext-other', 'context_record', own)
                        assert not authored.get('isError')
                        api = ManagementV1(factory)
                        state = api.workspace_self(identities['other'], 'team')
                        api.leave_workspace(identities['other'], 'team', Request(
                            operation_id=uuid4(), expected_membership_revision=state.membership_revision))
                        assert (await client.tool(human_thread, 'contitext-other', 'context_get', {
                            'project_id': 'team/project', 'route_scope_id': human_thread})).get('isError')
                        assert (await client.tool(service_thread, 'contitext-service', 'context_get', {
                            'project_id': 'team/project', 'route_scope_id': service_thread})).get('isError')
                        with factory.begin() as session:
                            session.get(ActorDelegation, ids['service_delegation']).revoked_at = datetime.now(timezone.utc)
                        op = OperatorV1(factory, allowed_actors={'native-acceptance'}, erasure_key=b'synthetic-native-erasure-key-only')
                        preview = op.preview_erasure(ErasureTarget(actor='native-acceptance', principal_id=ids['other']))
                        assert not preview.dependencies
                        op.erase_identity(ErasureRequest(actor='native-acceptance', operation_id='native-erasure',
                            principal_id=ids['other'], expected_revision=preview.revision, local_only=True,
                            expected_dormant_project_ids=frozenset(preview.dormant_project_ids)))
                        retained = content(await client.tool(thread, server, 'context_search', {
                            'project_id': 'team/project', 'route_scope_id': thread, 'query': 'Departed author history'}))
                        assert retained['results'][0]['event']['event_id'] == content(authored)['event_id']
                        assert retained['results'][0]['event']['authentication']['principal_id'] == str(ids['other'])
                        report.passed('member leaves and erases identity; native peer retains authenticated shared history')
                asyncio.run(scenario())
