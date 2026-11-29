import assert from 'node:assert/strict';
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { spawnSync } from 'node:child_process';

const source = fileURLToPath(new URL('..', import.meta.url));
const directory = mkdtempSync(join(tmpdir(), 'contitext-npm-package-'));
const run = (command, args, options = {}) => {
  const result = spawnSync(command, args, { encoding: 'utf8', timeout: 180000, ...options });
  assert.equal(result.status, 0, `${command}: ${result.error ?? result.stderr}`);
  return result.stdout;
};
try {
  const [packed] = JSON.parse(run('npm', ['pack', '--json', '--pack-destination', directory], { cwd: source }));
  assert.deepEqual(packed.files.map(file => file.path).sort(), [
    'LICENSE', 'NOTICE', 'README.md', 'bin/contitext.mjs', 'package.json',
  ]);
  const prefix = join(directory, 'installed');
  run('npm', ['install', '--prefix', prefix, '--ignore-scripts', '--no-audit', '--no-fund', join(directory, packed.filename)]);
  const manifest = JSON.parse(readFileSync(join(prefix, 'node_modules/contitext/package.json')));
  assert.equal(manifest.version, '0.8.4-alpha.1');
  const executable = join(prefix, 'node_modules/.bin/contitext');
  const env = { ...process.env, UV_CACHE_DIR: join(directory, 'uv-cache'), UV_NO_CONFIG: '1', UV_DEFAULT_INDEX: 'https://pypi.org/simple' };
  for (const name of Object.keys(env)) {
    if (name.startsWith('CONTITEXT_') || name === 'DATABASE_URL') delete env[name];
  }
  const options = { cwd: directory, env };
  assert.equal(run(executable, ['--version'], options).trim(), '0.8.4');
  assert.match(run(executable, ['--help'], options), /mcp/);
  const config = join(directory, 'synthetic.env');
  writeFileSync(config, '# Empty synthetic configuration\n');
  assert.match(run(executable, ['--env-file', config, '--help'], options), /mcp/);
  console.log('Packed contents, isolated install and published Python CLI smoke checks passed.');
} finally {
  rmSync(directory, { recursive: true, force: true });
}
