import importlib.util
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location('release_metadata', Path(__file__).resolve().parents[1] / 'scripts/check_release_metadata.py')
release = importlib.util.module_from_spec(spec)
spec.loader.exec_module(release)


@pytest.mark.parametrize('heading,tag,valid', [
    ('## 0.10.2 — 2026-12-04', 'v0.10.2', True),
    ('## Unreleased — 0.10.2', 'v0.10.2', False),
    ('## 0.10.1 — 2026-12-04', 'v0.10.2', False),
    ('## 0.10.2 — 2026-02-30', 'v0.10.2', False),
    ('## 0.10.2 — 2026-12-04', 'v0.10.1', False),
    ('## 0.10.2 — 2026-12-04\n## Unreleased — 0.10.2', 'v0.10.2', False),
])
def test_release_requires_matching_dated_changelog(tmp_path, heading, tag, valid):
    (tmp_path / 'pyproject.toml').write_text('[project]\nversion = "0.10.2"\n')
    (tmp_path / 'CHANGELOG.md').write_text('# Changelog\n\n' + heading + '\n')
    if valid:
        release.check(tmp_path, tag)
    else:
        with pytest.raises(ValueError):
            release.check(tmp_path, tag)
