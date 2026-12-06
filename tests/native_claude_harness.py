"""Actual Claude Code headless MCP acceptance using an existing native login."""
import asyncio
from itertools import product
import json
import os
import shlex
import subprocess
import time
from uuid import uuid4

from native_client_harness import Report


class NativeClaude:
    def __init__(self, directory, config, *, protocol=None, helper=None):
        self.directory, self.config = directory, config
        self.sessions = {}
        self.last_tool_seconds = None
        self.protocol, self.helper = protocol, helper

    async def __aenter__(self):
        self.directory.mkdir(mode=0o700)
        self.config_path = self.directory/'mcp.json'
        self.config_path.write_text(json.dumps(self.config))
        self.config_path.chmod(0o600)
        return self

    async def start(self):
        scope = str(uuid4())
        log = (self.directory/(scope+'.stderr')).open('w')
        os.chmod(log.name, 0o600)
        allowed = ['mcp__'+server+'__*' for server in self.config['mcpServers']]
        if self.helper:
            # Models may quote absolute paths even when shlex.join does not.
            # Permit only equivalent spellings of the installed helper prefix.
            for helper in self.helper if isinstance(self.helper, list) else [self.helper]:
                tokens = shlex.split(helper)
                spellings = [(value, json.dumps(value)) if value.startswith('/') else (value,)
                             for value in tokens]
                allowed.extend('Bash('+' '.join(parts)+' *)' for parts in product(*spellings))
        system = self.protocol or (
            'You are an MCP acceptance test client. Follow each exact tool-call request. '
            'Call only the named MCP tool once using exactly the supplied JSON arguments. '
            'Do not correct, augment, retry, or replace a failed tool call. After its response, reply DONE. '
            'A failure is expected in some test cases; never invent a tool response.')
        system += '\nRuntime conversation scope_id: claude:'+scope+'; session_id: '+scope+'.'
        process = await asyncio.create_subprocess_exec(
            'claude', '-p', '--input-format', 'stream-json', '--output-format', 'stream-json', '--verbose',
            '--strict-mcp-config', '--mcp-config', str(self.config_path), '--tools', 'Bash' if self.helper else '',
            '--allowedTools', *allowed,
            '--permission-mode', 'dontAsk', '--no-session-persistence', '--session-id', scope,
            '--setting-sources', '', '--settings', '{"disableAllHooks":true}',
            '--disable-slash-commands', '--max-budget-usd', '2',
            '--system-prompt', system,
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=log,
            cwd=self.directory)
        self.sessions[scope] = (process, log)
        return scope

    async def chat(self, thread, prompt):
        process, _ = self.sessions[thread]
        process.stdin.write((json.dumps({'type': 'user', 'message': {'role': 'user', 'content': prompt}})+'\n').encode())
        await process.stdin.drain()
        uses = []
        failures = []
        async with asyncio.timeout(90):
            while line := await process.stdout.readline():
                event = json.loads(line)
                if event.get('type') == 'assistant':
                    uses.extend(block for block in event.get('message', {}).get('content', []) if block.get('type') == 'tool_use')
                if event.get('type') == 'user':
                    failures.extend(block for block in event.get('message', {}).get('content', [])
                                    if block.get('type') == 'tool_result' and block.get('is_error'))
                if event.get('type') == 'result':
                    assert not event.get('is_error'), 'Native Claude chat turn failed'
                    return event.get('result', ''), uses, failures
        raise RuntimeError('Native Claude stdout closed during command acceptance')

    async def tool(self, thread, server, name, arguments):
        process, _ = self.sessions[thread]
        tool_name = 'mcp__'+server+'__'+name
        prompt = 'Call exactly '+tool_name+' once with this JSON object:\n'+json.dumps(arguments)
        process.stdin.write((json.dumps({'type': 'user', 'message': {'role': 'user', 'content': prompt}})+'\n').encode())
        await process.stdin.drain()
        expected_id = None
        tool_result = None
        started = None
        async with asyncio.timeout(90):
            while line := await process.stdout.readline():
                event = json.loads(line)
                kind = event.get('type')
                if kind == 'assistant':
                    for block in event.get('message', {}).get('content', []):
                        if block.get('type') != 'tool_use':
                            continue
                        assert expected_id is None, 'Native client attempted multiple tool calls'
                        assert block['name'] == tool_name, 'Native client selected a different tool'
                        assert block['input'] == arguments, 'Native client changed the requested arguments'
                        expected_id = block['id']
                        started = time.monotonic()
                if kind == 'user':
                    for block in event.get('message', {}).get('content', []):
                        if block.get('type') != 'tool_result':
                            continue
                        assert expected_id and block['tool_use_id'] == expected_id
                        self.last_tool_seconds = round(time.monotonic()-started, 3)
                        data = block.get('content', [])
                        if isinstance(data, str):
                            data = [{'type': 'text', 'text': data}]
                        tool_result = {'isError': block.get('is_error', False), 'content': data}
                if kind == 'result':
                    assert not event.get('is_error'), 'Native Claude turn did not complete successfully'
                    assert expected_id and tool_result is not None, 'Native client did not return the requested MCP result'
                    # MCP errors may be represented as text by the host. Preserve
                    # the connector's typed error result rather than a model claim.
                    for block in tool_result['content']:
                        if block.get('type') == 'text':
                            try:
                                value = json.loads(block['text'])
                            except ValueError:
                                continue
                            if isinstance(value, dict) and 'code' in value and 'outcome' in value:
                                tool_result['isError'] = True
                    return tool_result
        raise RuntimeError('Native Claude stdout closed before a complete tool result')

    async def restored(self, thread, server, name, arguments):
        from native_client_harness import content
        start = time.monotonic()
        last = None
        while time.monotonic()-start < 60:
            last = await self.tool(thread, server, name, arguments)
            if not last.get('isError'):
                return content(last), round(time.monotonic()-start, 3)
            await asyncio.sleep(.3)
        raise AssertionError('Native Claude recovery exceeded deadline: '+str(last))

    async def __aexit__(self, *exc):
        for process, log in self.sessions.values():
            if process.returncode is None:
                process.terminate()
                try:
                    await asyncio.wait_for(process.wait(), 10)
                except TimeoutError:
                    process.kill()
                    await process.wait()
            log.close()


class ClaudeReport(Report):
    def __init__(self):
        self.data = {'client': subprocess.check_output(['claude', '--version'], text=True).strip(),
                     'mode': 'actual native headless model-driven MCP; exact tool arguments/results checked',
                     'checks': []}
