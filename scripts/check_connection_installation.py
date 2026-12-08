"""Verify generated named connector entries using the installed wheel.

Use an explicit disposable-deployment profile, outside the source checkout.
"""
import argparse
import asyncio
import json
from pathlib import Path
import subprocess
import sys
from uuid import uuid4

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from contitext.connections import inspect_profile
from contitext.resolution import load_connection

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('--connection', type=Path, required=True)
parser.add_argument('--directory', type=Path, required=True)
parser.add_argument('--project', required=True)
args = parser.parse_args()
args.directory.mkdir(mode=0o700)
registry = args.directory/'connections.json'


def cli(*arguments):
    result = subprocess.run([sys.executable, '-I', '-m', 'contitext.cli', '--json',
        '--connections-file', str(registry), *arguments], check=True, capture_output=True, text=True)
    return json.loads(result.stdout)


async def available(client, name, arguments):
    async with asyncio.timeout(20):
        while True:
            result = await client.call_tool(name, arguments)
            if not result.isError:
                return result.structuredContent
            await asyncio.sleep(.1)


async def verify():
    identity = await inspect_profile(load_connection(args.connection))
    assert identity['verified']
    for name in ('first', 'second'):
        cli('connection', 'add', name, '--profile', str(args.connection),
            '--expect-instance', identity['instance_id'], '--expect-principal', identity['principal_id'])
    config = cli('connection', 'client-config')['mcpServers']
    scope = 'installed-named-' + uuid4().hex
    selected=cli('connection','route','select','--connection','first','--scope-id',scope,
                 '--session-id',scope,'--project',args.project,'--expect-revision','unbound')
    bound=selected['route']['binding']
    with (args.directory/'connector-diagnostics.log').open('w') as errors:
        async with stdio_client(StdioServerParameters(**config['contitext-first']), errlog=errors) as (r, w):
            async with ClientSession(r, w) as client:
                await client.initialize()
                assert len((await client.list_tools()).tools) == 8
                await available(client, 'project_list', {})
                assert (await client.call_tool('project_bind',
                    {'scope_id':scope, 'session_id':scope, 'project_id':args.project})).isError
                assert not (await client.call_tool('context_get',
                    {'project_id':bound['project_id'],'route_scope_id':scope})).isError
                cli('connection', 'default', 'second')
                cli('connection', 'rename', 'first', 'renamed')
                renamed = cli('connection', 'client-config')['mcpServers']['contitext-renamed']
                assert renamed == config['contitext-first']
                assert await available(client, 'project_current', {'scope_id':scope}) == bound
                # New startup still uses the immutable profile path after rename.
                async with stdio_client(StdioServerParameters(**renamed), errlog=errors) as (r2, w2):
                    async with ClientSession(r2, w2) as second:
                        await second.initialize()
                        assert await available(second, 'project_current', {'scope_id':scope}) == bound
                async with stdio_client(StdioServerParameters(**config['contitext-second']), errlog=errors) as (r3, w3):
                    async with ClientSession(r3,w3) as inactive:
                        await inactive.initialize()
                        await available(inactive,'project_list',{})
                        assert (await inactive.call_tool('context_get',
                            {'project_id':bound['project_id'],'route_scope_id':scope})).isError
    print('Installed named connector: authenticated enrollment, generated launch, default/alias invariance and restart passed')


asyncio.run(verify())
