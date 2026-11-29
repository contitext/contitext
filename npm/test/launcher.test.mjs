import { test } from 'node:test';
import assert from 'node:assert/strict';
import { mkdtempSync, writeFileSync, rmSync, realpathSync, symlinkSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { spawn, spawnSync } from 'node:child_process';
import { once } from 'node:events';

const cli = fileURLToPath(new URL('../bin/contitext.mjs', import.meta.url));
function fixture(t, body) {
  const dir = mkdtempSync(join(tmpdir(), 'contitext-npm-test-'));
  t.after(() => rmSync(dir, { recursive: true, force: true }));
  symlinkSync(process.execPath, join(dir, 'node'));
  if (body) writeFileSync(join(dir, 'uvx'), `#!${process.execPath} --\n${body}`, { mode: 0o755 });
  return { cwd: dir, env: { ...process.env, PATH: dir, CONTITEXT_TEST_SENTINEL: 'synthetic' } };
}

test('preserves argument boundaries, cwd, environment and both stdio channels', t => {
  const options = fixture(t, `
    const { readFileSync } = require('node:fs');
    console.log(JSON.stringify({ args: process.argv.slice(2), cwd: process.cwd(), env: process.env.CONTITEXT_TEST_SENTINEL, input: readFileSync(0, 'utf8') }));
    console.error('synthetic stderr');
  `);
  const args = ['--env-file', '/path with spaces/private.env', 'mcp', '$(echo unsafe); *'];
  const result = spawnSync(cli, args, { ...options, encoding: 'utf8', input: 'synthetic stdin' });
  assert.equal(result.status, 0, result.stderr);
  assert.deepEqual(JSON.parse(result.stdout), {
    args: ['--python', '3.12', '--from', 'contitext==0.8.4', 'contitext', ...args],
    cwd: realpathSync(options.cwd),
    env: 'synthetic', input: 'synthetic stdin',
  });
  assert.equal(result.stderr, 'synthetic stderr\n');
});

test('returns child failure exit status', t => {
  const options = fixture(t, 'process.exit(17);');
  const result = spawnSync(process.execPath, [cli, '--version'], { ...options, encoding: 'utf8' });
  assert.equal(result.status, 17);
  assert.equal(result.stdout, '');
});

test('reports missing uvx on stderr without polluting MCP stdout', t => {
  const options = fixture(t);
  const result = spawnSync(process.execPath, [cli, 'mcp'], { ...options, encoding: 'utf8' });
  assert.equal(result.status, 127);
  assert.equal(result.stdout, '');
  assert.match(result.stderr, /uvx is required/);
});

test('forwards shutdown to the child', { timeout: 10000 }, async t => {
  const options = fixture(t, `
    process.on('SIGTERM', () => { console.error('child stopped'); process.exit(0); });
    console.log('ready');
    setInterval(() => {}, 1000);
  `);
  const child = spawn(process.execPath, [cli, 'mcp'], options);
  t.after(() => { if (child.exitCode === null) child.kill('SIGKILL'); });
  let stderr = '';
  child.stderr.on('data', data => { stderr += data; });
  await once(child.stdout, 'data');
  const closed = once(child, 'close');
  child.kill('SIGTERM');
  const [code, signal] = await closed;
  assert.equal(code, 0);
  assert.equal(signal, null);
  assert.equal(stderr, 'child stopped\n');
});

test('preserves a child terminating signal', t => {
  const options = fixture(t, "process.kill(process.pid, 'SIGTERM');");
  const result = spawnSync(process.execPath, [cli, 'mcp'], options);
  assert.equal(result.status, null);
  assert.equal(result.signal, 'SIGTERM');
});
