#!/usr/bin/env python3
"""Validate built archives before publishing; never print archive contents."""
import argparse
from email.parser import BytesParser
from pathlib import Path, PurePosixPath
import tarfile
import tomllib
import zipfile

p = argparse.ArgumentParser(description=__doc__)
p.add_argument('directory', type=Path)
a = p.parse_args()
version = tomllib.loads((Path(__file__).resolve().parents[1] / 'pyproject.toml').read_text())['project']['version']
root = Path(__file__).resolve().parents[1]
expected = {f'contitext-{version}.tar.gz', f'contitext-{version}-py3-none-any.whl'}
archives = {x.name: x for x in a.directory.iterdir() if x.is_file()}
assert set(archives) == expected, 'expected exactly one matching sdist and wheel'
for name, path in archives.items():
    if name.endswith('.whl'):
        with zipfile.ZipFile(path) as archive:
            names = archive.namelist()
            metadata_name, = [x for x in names if x.endswith('.dist-info/METADATA')]
            metadata = BytesParser().parsebytes(archive.read(metadata_name))
            assert metadata['Name'] == 'contitext' and metadata['Version'] == version, 'wheel metadata mismatch'
            assert '<!-- mcp-name: io.github.contitext/contitext -->' in metadata.get_payload(), 'missing Registry ownership marker'
            for source in (root / 'src/contitext').rglob('*.py'):
                assert archive.read(source.relative_to(root / 'src').as_posix()) == source.read_bytes(), 'wheel source differs from checkout'
            for source in (root / 'src/contitext/plugin_templates').glob('*.mjs'):
                assert archive.read(source.relative_to(root / 'src').as_posix()) == source.read_bytes(), 'missing or stale native plugin template'
        assert any(x.endswith('contitext/migrations/versions/0003_workspaces.py') for x in names), 'missing migration'
        assert any(x.endswith('contitext/migrations/versions/0004_context_metadata.py') for x in names), 'missing context metadata migration'
        assert any(x.endswith('contitext/migrations/versions/0006_hosting_policy.py') for x in names), 'missing hosting policy migration'
        assert any(x.endswith('contitext/migrations/versions/0007_identity_erasure.py') for x in names), 'missing identity erasure migration'
        assert any(x.endswith('contitext/erasure.py') for x in names), 'missing identity erasure interface'
        assert any(x.endswith('contitext/migrations/versions/0008_instance_identity.py') for x in names), 'missing instance identity migration'
        assert any(x.endswith('contitext/instance.py') for x in names), 'missing instance identity interface'
        assert any(x.endswith('contitext/connections.py') for x in names), 'missing named connections'
        assert any(x.endswith('contitext/routes.py') for x in names), 'missing conversation routes'
        assert any(x.endswith('contitext/state_migration.py') for x in names), 'missing explicit state migration'
        assert any(x.endswith('contitext/migrations/versions/0009_collaboration_actors.py') for x in names), 'missing actor migration'
        assert any(x.endswith('contitext/collaboration_v1.py') for x in names), 'missing collaboration interface'
        for module in ('audit.py', 'audit_views.py', 'migrations/versions/0010_authenticated_audit.py'):
            assert any(x.endswith('contitext/' + module) for x in names), 'missing audit module: ' + module
        assert any(x.endswith('contitext/sharing_cli.py') for x in names), 'missing remote sharing CLI'
        for module in ('management_v1.py', 'management_http.py', 'migrations/versions/0011_authorized_sharing.py'):
            assert any(x.endswith('contitext/' + module) for x in names), 'missing management module: ' + module
        assert any(x.endswith('contitext/authority.py') for x in names), 'missing actor authorization'
        assert any(x.endswith('contitext/upgrade.py') for x in names), 'missing upgrade command'
    else:
        with tarfile.open(path) as archive:
            members = archive.getmembers()
            assert all(not x.issym() and not x.islnk() for x in members), 'unexpected archive links'
            names = [x.name for x in members]
        assert any(x.endswith('/Dockerfile.release') for x in names), 'missing wheel image build'
        assert any(x.endswith('/compose.remote.yaml') for x in names), 'missing remote deployment example'
        assert any(x.endswith('/docs/acceptance-0.8.md') for x in names), 'missing acceptance guide'
        assert any(x.endswith('/scripts/check_distribution.py') for x in names), 'missing distribution check'
        assert any(x.endswith('/plugin_templates/opencode.mjs') for x in names), 'missing native plugin templates'
        assert any(x.endswith('/tests/fixtures/chat-commands.json') for x in names), 'missing shared chat syntax fixtures'
    for member in names:
        parts = PurePosixPath(member).parts
        assert not member.startswith('/') and '..' not in parts, 'unsafe archive path'
        assert not set(parts) & {'.git', '.venv', 'private-clients', 'reader-vault', 'backups', 'runtime'}, 'private directory in archive'
        assert all(not x.startswith('.env') or x == '.env.example' for x in parts), 'private environment in archive'
        assert not member.endswith(('.dump', '.log', '.pyc')), 'runtime data in archive'
        assert not any(x.startswith('client') and x.endswith('.json') for x in parts), 'client configuration in archive'
    print(f'{name}: checked {len(names)} archive members')
