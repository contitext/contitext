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


@pytest.mark.parametrize('document', ['README.md', 'docs/upgrading.md', 'docs/nested/installation.md'])
@pytest.mark.parametrize('prose', [
    'The unreleased 0.10.2 candidate changes defaults.',
    'The **unreleased**\n`0.10.2` release.',
    'UNRELEASED Contitext v0.10.2.',
    'Unreleased — 0.10.2',
    'In the 0.10.2 candidate, checks are opt-in.',
    'The v0.10.2 release candidate is available for testing.',
    '0.10.2: Unreleased',
])
def test_release_rejects_current_candidate_wording(tmp_path, document, prose):
    (tmp_path / 'pyproject.toml').write_text('[project]\nversion = "0.10.2"\n')
    (tmp_path / 'CHANGELOG.md').write_text('## 0.10.2 — 2026-12-04\n')
    path = tmp_path / document
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(prose)
    with pytest.raises(ValueError, match='finalize current release wording') as error:
        release.check(tmp_path, 'v0.10.2')
    assert document in str(error.value)


@pytest.mark.parametrize('prose', [
    'Since 0.10.2, checks are opt-in.',
    'The 0.10.1 candidate was tested before release.',
    'The unreleased 0.11.0 candidate is planned.',
    'The unreleased 0.10.20 candidate is planned.',
    'Unreleased v0.10.20.',
    '## Unreleased\n\nFuture work is planned.',
])
def test_release_allows_history_future_work_and_version_boundaries(tmp_path, prose):
    (tmp_path / 'pyproject.toml').write_text('[project]\nversion = "0.10.2"\n')
    (tmp_path / 'CHANGELOG.md').write_text('## 0.10.2 — 2026-12-04\n')
    (tmp_path / 'README.md').write_text(prose)
    release.check(tmp_path, 'v0.10.2')
