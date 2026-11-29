#!/usr/bin/env -S node --
import { spawn } from 'node:child_process';

// Match the official Python 3.12 / PyPI 0.8.4 MCP launcher.
const child = spawn('uvx', ['--python', '3.12', '--from', 'contitext==0.8.4', 'contitext', ...process.argv.slice(2)], {
  stdio: 'inherit',
  shell: false,
});
const forward = signal => child.kill(signal);
const onInterrupt = () => forward('SIGINT');
const onTerminate = () => forward('SIGTERM');
process.on('SIGINT', onInterrupt);
process.on('SIGTERM', onTerminate);
const cleanup = () => {
  process.removeListener('SIGINT', onInterrupt);
  process.removeListener('SIGTERM', onTerminate);
};
child.once('error', error => {
  cleanup();
  console.error(error.code === 'ENOENT'
    ? 'contitext: uvx is required. Install uv from https://docs.astral.sh/uv/getting-started/installation/ and make uvx available on PATH.'
    : `contitext: could not start uvx: ${error.message}`);
  process.exitCode = error.code === 'ENOENT' ? 127 : 1;
});
child.once('exit', (code, signal) => {
  cleanup();
  if (signal) process.kill(process.pid, signal);
  else process.exitCode = code ?? 1;
});
