"""Exercise the installed operator tool against disposable published Core images.

Creates only new synthetic projects. Never point this script at an existing
installation. Docker resources created here are removed, including their volumes.
Private receipts remain in the requested new directory.
"""
import argparse
import json
import os
from pathlib import Path
import secrets
import shutil
import socket
from types import SimpleNamespace

from contitext import server_ops as ops


def free_port():
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        return sock.getsockname()[1]


def check(root):
    root.mkdir(mode=0o700)
    fresh, previous = root/'fresh', root/'previous'
    created = []
    try:
        installed = ops.install_server(SimpleNamespace(directory=fresh, project='personal/operator-test',
            target='0.12.0', port=free_port(), apply=True))
        if (fresh/'compose.yaml').exists():
            created.append(fresh)
        assert installed['ok'], installed.get('error')
        previous.mkdir(mode=0o700)
        for name in ('.env', 'erasure.key'):
            shutil.copyfile(fresh/name, previous/name)
            (previous/name).chmod(0o600)
        config = json.loads((fresh/'compose.yaml').read_text())
        config['name'] = 'contitext-operator-test-' + secrets.token_hex(6)
        config['services']['app']['image'] = ops.IMAGE + ':0.11.0'
        config['services']['app']['ports'] = [f'127.0.0.1:{free_port()}:8000']
        # Inactive readers must also receive the new pin, without being started.
        config['services']['reader'] = {
            'profiles': ['reader'], 'image': ops.IMAGE + ':0.11.0', 'env_file': ['.env'],
            'entrypoint': ['contitext'], 'command': ['export', '--output', '/tmp/reader'],
            'user': f'{os.getuid()}:{os.getgid()}',
        }
        ops.private(previous/'compose.yaml', json.dumps(config))
        created.append(previous)
        ops.compose(previous, 'pull', 'app')
        ops.compose(previous, 'up', '-d', '--wait', 'postgres')
        for command in (['migrate'], ['admin', 'seed', '--if-empty']):
            ops.compose(previous, 'run', '--rm', '--no-deps', '-T', 'app', *command)
        ops.compose(previous, 'up', '-d', '--wait', 'app')
        ops.compose(previous, 'exec', '-T', 'app', 'contitext', 'mcp-smoke')
        args = SimpleNamespace(server_action='upgrade', target='0.12.0', directory=previous,
            apply=False, dry_run=True, writers_stopped=False, json=True)
        assert ops.run(args)['status'] == 'preview'
        assert not (previous/'.contitext-upgrades').exists()
        args.apply, args.dry_run, args.writers_stopped = True, False, True
        upgraded = ops.run(args)
        assert upgraded['ok'], upgraded
        attempt = Path(upgraded['receipt']).parent
        for name in ('restored.json', 'rehearsed.json', 'after.json'):
            report = json.loads((attempt/name).read_text())
            assert report['comparison'] == {'matches': True, 'different': []}
        override = json.loads((previous/'compose.override.yaml').read_text())
        assert override['services']['reader']['image'] == upgraded['image']
        assert ops.compose(previous, '--profile', '*', 'ps', '-q', 'reader') == ''
        ops.compose(previous, 'exec', '-T', 'app', 'contitext', 'mcp-smoke')
        maintenance = json.loads(ops.compose(previous, 'exec', '-T', 'app', 'contitext', '--json', 'maintenance', '--local-operator'))
        assert not maintenance['errors'] and not maintenance['accounts_blocked']
        assert ops.run(args)['status'] == 'up_to_date'
        print('Operator rehearsal: fresh install, 0.11 → 0.12 upgrade, backup restore, inactive reader, MCP and maintenance passed.')
    finally:
        for directory in reversed(created):
            ops.compose(directory, '--profile', '*', 'down', '--volumes', '--remove-orphans')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--directory', type=Path, required=True, help='New private test directory (must not exist).')
    args = parser.parse_args()
    check(args.directory.absolute())
