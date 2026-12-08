from pathlib import Path

import pytest

from contitext import user_paths
from contitext.connections import default_registry


def test_default_locations_follow_the_home_directory(monkeypatch, tmp_path):
    monkeypatch.delenv('CONTITEXT_HOME', raising=False)
    monkeypatch.setenv('HOME', str(tmp_path))
    assert user_paths.config_dir() == tmp_path / '.config/contitext'
    assert user_paths.state_dir() == tmp_path / '.local/state/contitext'
    assert user_paths.cache_dir() == tmp_path / '.cache/contitext'
    assert default_registry() == tmp_path / '.config/contitext/connections.json'


def test_contitext_home_relocates_every_per_user_location(monkeypatch, tmp_path):
    base = tmp_path / 'candidate'
    monkeypatch.setenv('CONTITEXT_HOME', str(base))
    monkeypatch.setenv('HOME', str(tmp_path / 'real-home'))
    assert user_paths.config_dir() == base / 'config'
    assert user_paths.state_dir() == base / 'state'
    assert user_paths.cache_dir() == base / 'cache'
    assert default_registry() == base / 'config/connections.json'


def test_update_cache_and_import_state_use_contitext_home(monkeypatch, tmp_path):
    monkeypatch.setenv('CONTITEXT_HOME', str(tmp_path))
    monkeypatch.delenv('CONTITEXT_UPDATE_CACHE_DIR', raising=False)
    from contitext.updates import cache_path
    assert cache_path() == tmp_path / 'cache/updates.json'
    # Imports resolve their private state when they run, under CONTITEXT_HOME.
    from contitext.cli import build_parser
    assert build_parser().parse_args(['project', 'import', 'package.ctxpkg']).state_dir is None
    assert user_paths.state_dir() / 'imports' == tmp_path / 'state/imports'


def test_relative_contitext_home_is_rejected(monkeypatch):
    monkeypatch.setenv('CONTITEXT_HOME', 'relative/dir')
    with pytest.raises(user_paths.UserPathError):
        user_paths.config_dir()
    assert not Path('relative/dir').exists()
