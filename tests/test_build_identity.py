"""Exercise real checkout identity, source modifications and archive rebuilds."""
import importlib.util
import json
from pathlib import Path
import shutil
import subprocess


def backend(root):
    spec = importlib.util.spec_from_file_location('candidate_build', root / 'build_backend.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_stamp_survives_archive_rebuild_without_inheriting_parent_checkout(tmp_path, monkeypatch):
    source = tmp_path / 'checkout'
    source.mkdir()
    shutil.copyfile(Path(__file__).parents[1] / 'build_backend.py', source / 'build_backend.py')
    (source / 'pyproject.toml').write_text('[project]\nversion="1.2.3"\n')
    (source / 'src/contitext').mkdir(parents=True)
    (source / 'integrations').mkdir()
    (source / 'integrations/PROJECT-CONTEXT-PROTOCOL.md').write_text('# Test protocol\n')
    (source / '.gitignore').write_text('src/contitext/_build_info.json\nsrc/contitext/agent_protocol.md\n__pycache__/\narchive/\n')
    def git(*args):
        return subprocess.check_output(['git', *args], cwd=source, text=True, stderr=subprocess.DEVNULL).strip()
    git('init'); git('add', '.')
    git('-c', 'user.name=Build test', '-c', 'user.email=build@example.invalid', 'commit', '-m', 'Synthetic source')
    monkeypatch.setenv('SOURCE_DATE_EPOCH', '1700000000')
    build = backend(source)
    build.stamp()
    assert (source / 'src/contitext/agent_protocol.md').read_text() == '# Test protocol\n'
    stamp = json.loads(build.STAMP.read_text())
    assert stamp == {'version': '1.2.3', 'commit': git('rev-parse', 'HEAD'),
        'built_at': '2023-11-14T22:13:20Z', 'dirty': False}
    (source / 'new_code.py').write_text('uncommitted = True\n')
    build.stamp()
    assert json.loads(build.STAMP.read_text())['dirty'] is True
    archive = source / 'archive'
    shutil.copytree(source, archive, ignore=shutil.ignore_patterns('.git', 'archive', '__pycache__'))
    archived = backend(archive)
    original = archived.STAMP.read_bytes()
    monkeypatch.setenv('SOURCE_DATE_EPOCH', '1800000000')
    archived.stamp()
    assert archived.STAMP.read_bytes() == original
    archived.STAMP.unlink()
    archived.stamp()
    assert json.loads(archived.STAMP.read_text())['commit'] is None
