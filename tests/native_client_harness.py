"""Opt-in native Codex MCP acceptance; no model turn or user configuration writes."""
import asyncio
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import socket
import subprocess
import threading
import time

import httpx


def content(result):
    if result.get('structuredContent') is not None:
        return result['structuredContent']
    return json.loads(result['content'][0]['text'])


class NativeCodex:
    def __init__(self, directory, config):
        self.directory = directory
        self.config = config
        self.pending = {}
        self.sequence = 0

    async def __aenter__(self):
        self.directory.mkdir(mode=0o700)
        lines = []
        for name, entry in self.config['mcpServers'].items():
            lines += [f'[mcp_servers.{json.dumps(name)}]',
                      'command = '+json.dumps(entry['command']),
                      'args = '+json.dumps(entry['args']), 'startup_timeout_sec = 30']
        path = self.directory/'config.toml'
        path.write_text('\n'.join(lines)+'\n')
        path.chmod(0o600)
        env = dict(os.environ)
        # Use the documented configuration root only in this disposable child.
        env['CODEX_HOME'] = str(self.directory)
        self.log = (self.directory/'native.log').open('w')
        os.chmod(self.log.name, 0o600)
        self.process = await asyncio.create_subprocess_exec(
            'codex', '--no-daemon', 'app-server', '--stdio',
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=self.log, env=env, cwd=self.directory)
        self.reader = asyncio.create_task(self.read())
        try:
            await self.call('initialize', {'clientInfo': {'name': 'core_acceptance', 'version': '0.10'},
                                          'capabilities': {'experimentalApi': True}})
            self.process.stdin.write(b'{"method":"initialized","params":{}}\n')
            await self.process.stdin.drain()
        except BaseException:
            await self.__aexit__(None, None, None)
            raise
        return self

    async def read(self):
        while line := await self.process.stdout.readline():
            try:
                result = json.loads(line)
            except ValueError:
                continue
            future = self.pending.pop(result.get('id'), None)
            if future is not None and not future.done():
                future.set_result(result)
        for future in self.pending.values():
            if not future.done():
                future.set_exception(RuntimeError('Native app-server closed'))

    async def call(self, method, params):
        self.sequence += 1
        identifier = self.sequence
        future = asyncio.get_running_loop().create_future()
        self.pending[identifier] = future
        self.process.stdin.write((json.dumps({'id': identifier, 'method': method, 'params': params})+'\n').encode())
        await self.process.stdin.drain()
        try:
            response = await asyncio.wait_for(future, 45)
        finally:
            self.pending.pop(identifier, None)
        if 'error' in response:
            raise RuntimeError(method+': '+str(response['error']))
        return response['result']

    async def start(self):
        result = await self.call('thread/start', {'cwd': str(self.directory), 'ephemeral': True,
                                                'sandbox': 'read-only', 'approvalPolicy': 'never'})
        return result['thread']['id']

    async def tool(self, thread, server, name, arguments):
        return await self.call('mcpServer/tool/call', {'threadId': thread, 'server': server,
                                                     'tool': name, 'arguments': arguments})

    async def restored(self, thread, server, name, arguments):
        start = time.monotonic()
        last = None
        while time.monotonic()-start < 35:
            last = await self.tool(thread, server, name, arguments)
            if not last.get('isError'):
                return content(last), round(time.monotonic()-start, 3)
            await asyncio.sleep(.3)
        raise AssertionError('Native recovery exceeded deadline: '+str(last))

    async def __aexit__(self, *exc):
        if self.process.returncode is None:
            self.process.terminate()
            try:
                await asyncio.wait_for(self.process.wait(), 10)
            except TimeoutError:
                self.process.kill()
                await self.process.wait()
        self.reader.cancel()
        await asyncio.gather(self.reader, return_exceptions=True)
        self.log.close()


@contextmanager
def fault_proxy(upstream):
    """Fault only a disposable loopback Core, preserving its resource Host."""
    assert upstream.startswith('http://127.0.0.1:')
    state = {'mode': 'online', 'dropped': False, 'blackhole_seen': False}
    origin = upstream.removesuffix('/mcp')

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def forward(self):
            raw = self.rfile.read(int(self.headers.get('Content-Length', 0)))
            mode = state['mode']
            if mode == 'blackhole':
                state['blackhole_seen'] = True
                time.sleep(22)
            if mode in {'offline', 'blackhole'}:
                try:
                    self.connection.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
                self.connection.close()
                return
            with httpx.Client(trust_env=False, timeout=25) as client:
                response = client.request(self.command, origin+self.path, content=raw,
                    headers={k: v for k, v in self.headers.items()
                             if k.lower() not in {'host', 'connection', 'content-length'}})
            try:
                body = json.loads(raw)
            except ValueError:
                body = {}
            if (mode == 'lose-ack' and body.get('method') == 'tools/call'
                    and body.get('params', {}).get('name') == 'context_record'):
                assert response.status_code == 200
                state.update(mode='offline', dropped=True)
                self.connection.shutdown(socket.SHUT_RDWR)
                self.connection.close()
                return
            self.send_response(response.status_code)
            for key, value in response.headers.items():
                if key.lower() not in {'transfer-encoding', 'connection', 'content-length', 'content-encoding'}:
                    self.send_header(key, value)
            self.send_header('Content-Length', str(len(response.content)))
            self.end_headers()
            try:
                self.wfile.write(response.content)
            except (BrokenPipeError, ConnectionResetError):
                pass

        do_GET = do_POST = do_DELETE = forward

    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f'http://127.0.0.1:{server.server_port}/mcp', state
    finally:
        server.shutdown()
        server.server_close()
        thread.join(5)


class Report:
    def __init__(self):
        self.data = {'client': subprocess.check_output(['codex', '--version'], text=True).strip(),
                     'mode': 'native app-server MCP RPC; no model turn', 'checks': []}

    def passed(self, name, **details):
        self.data['checks'].append({'name': name, **details})
        if target := os.environ.get('CONTITEXT_NATIVE_REPORT'):
            path = Path(target)
            path.write_text(json.dumps(self.data, indent=2)+'\n')
            path.chmod(0o600)
        print(name, flush=True)
