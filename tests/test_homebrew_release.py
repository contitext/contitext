"""Release metadata must not create unpinned or injectable Homebrew resources."""
import importlib.util
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile

import pytest

spec = importlib.util.spec_from_file_location("update_homebrew", Path(__file__).parents[1] / "scripts/update_homebrew.py")
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def artifact(**changes):
    return {"urls": [{"packagetype": "sdist", "url": "https://files.pythonhosted.org/packages/ab/pkg-1.0.tar.gz", "digests": {"sha256": "a" * 64}, **changes}]}


@pytest.mark.parametrize("version", ["0.8.4rc1", "v0.8.4", "0.8", "1.0.0;echo bad", "1.0.0\n"])
def test_only_stable_version_can_generate_release_formula(version):
    with pytest.raises(ValueError):
        module.stable_version(version)


def test_pypi_source_must_be_unique_checksummed_and_trusted():
    assert module.source(artifact())[1] == "a" * 64
    for changes in ({"url": "http://files.pythonhosted.org/a"}, {"url": "https://evil.example/a"},
                    {"url": 'https://files.pythonhosted.org/packages/#{bad}.tar.gz'},
                    {"digests": {"sha256": "bad"}}, {"yanked": True}):
        with pytest.raises(ValueError):
            module.source(artifact(**changes))
    duplicate = artifact(); duplicate["urls"] *= 2
    with pytest.raises(ValueError):
        module.source(duplicate)


def test_runtime_requirements_use_system_driver_and_exclude_dev_extras():
    info = {"info": {"requires_dist": ["psycopg[binary]>=3.2.10,<4", "mcp>=1.30,<2", 'pytest>=8; extra == "test"']}}
    requirements = module.requirements(info)
    assert requirements == ["psycopg[c]<4,>=3.2.10", "mcp<2,>=1.30"]


def test_resolver_output_must_have_exact_consistent_pins():
    assert module.pins("# generated\npsycopg[c]==3.3.4\n") == {"psycopg": "3.3.4"}
    for text in ("thing>=1", "thing==1.*", "thing @ https://example.com/a", "thing==1\nthing==2"):
        with pytest.raises(ValueError):
            module.pins(text)


def test_formula_has_no_implicit_service_database_or_agent_configuration():
    text = module.render(artifact(), {})
    assert '@URL@' not in text and '@RESOURCES@' not in text
    assert 'virtualenv_install_with_resources' in text
    assert 'psycopg[c]' in text
    for forbidden in ('service do', 'def post_install', 'admin seed', 'hooks install', 'migrate'):
        assert forbidden not in text


def candidate_archive(tmp_path, metadata, member='contitext-0.10.2/PKG-INFO'):
    archive = tmp_path / 'candidate #{unsafe}.tar.gz'
    with tarfile.open(archive, 'w:gz') as package:
        info = tarfile.TarInfo(member)
        data = metadata.encode()
        info.size = len(data)
        package.addfile(info, io.BytesIO(data))
    return archive


def test_candidate_formula_resolves_its_own_dependency_bounds(tmp_path, monkeypatch):
    archive = candidate_archive(tmp_path, 'Metadata-Version: 2.4\nName: contitext\nVersion: 0.10.2\n'
        'Requires-Dist: opentelemetry-api>=1.44,<1.46\nRequires-Dist: psycopg[binary]>=3.2.10,<4\n'
        'Requires-Dist: pytest>=8; extra == "test"\n\n')
    def resolve(info, directory):
        assert module.requirements(info) == ['opentelemetry-api<1.46,>=1.44', 'psycopg[c]<4,>=3.2.10']
        return {'opentelemetry-api': '1.45.3'}
    def metadata(name, version):
        # No published Contitext metadata may supply candidate requirements.
        assert (name, version) == ('opentelemetry-api', '1.45.3')
        return artifact()
    monkeypatch.setattr(module, 'resolve', resolve)
    monkeypatch.setattr(module, 'metadata', metadata)
    output = tmp_path / 'formula.rb'
    monkeypatch.setattr(sys, 'argv', ['update_homebrew.py', '0.10.2', '--candidate-sdist', str(archive), '--output', str(output)])
    module.main()
    formula = output.read_text()
    assert f'url "{archive.as_uri()}"' in formula
    assert hashlib.sha256(archive.read_bytes()).hexdigest() in formula
    assert '#{unsafe}' not in formula
    assert 'resource "opentelemetry-api"' in formula
    with pytest.raises(ValueError):
        module.source(artifact(url=archive.as_uri()))


@pytest.mark.parametrize('metadata,member', [
    ('Name: other\nVersion: 0.10.2\n', 'contitext-0.10.2/PKG-INFO'),
    ('Name: contitext\nVersion: 0.10.1\n', 'contitext-0.10.2/PKG-INFO'),
    ('Name: contitext\nVersion: 0.10.2\nDynamic: Requires-Dist\n', 'contitext-0.10.2/PKG-INFO'),
    ('Name: contitext\nVersion: 0.10.2\n', 'elsewhere/PKG-INFO'),
])
def test_candidate_metadata_must_describe_the_exact_built_release(tmp_path, metadata, member):
    with pytest.raises(ValueError):
        module.candidate_metadata(candidate_archive(tmp_path, metadata, member), '0.10.2')


def test_upgrade_rehearsal_supports_schema_changes_and_repeated_releases(tmp_path):
    script = Path(__file__).parents[1] / 'scripts/prepare_homebrew_acceptance.py'
    target = tmp_path / 'acceptance.sh'
    target.write_text('''"$python" "$GITHUB_WORKSPACE/scripts/data_snapshot.py" "$root/before.json"
brew upgrade --build-from-source jessysw/tap/contitext
cmp "$root/private.env" "$root/private.env.original"
"$cli" --env-file "$root/private.env" doctor
"$python" "$GITHUB_WORKSPACE/scripts/data_snapshot.py" "$root/after.json"
cmp "$root/before.json" "$root/after.json"
"$cli" --env-file "$root/private.env" mcp-smoke
"$python" "$(brew --prefix contitext)/share/contitext/scripts/check_hook_installation.py" --connection "$root/client.json" --project personal/demo --directory "$root/hooks"
"$cli" client-config --config-file "$root/private.env" --executable "$cli" > "$root/client.json"
''')
    subprocess.run([sys.executable, str(script), str(target)], check=True)
    prepared = target.read_bytes()
    lines = prepared.decode().splitlines()
    assert 'upgrade-check --snapshot' in lines[0]
    assert lines[1].startswith('brew upgrade')
    assert lines[2] == 'cmp "$root/private.env" "$root/private.env.original"'
    assert lines[3].endswith(' migrate')
    # 0.13 refuses configuration-file tokens: compare, import once, then use a trimmed copy.
    assert lines[4].startswith("grep -vE '^(CONTITEXT_AUTH_TOKENS|CONTITEXT_AUTH_MODE)='")
    assert 'private-0.13.env" upgrade-check --compare' in lines[6]
    assert lines[7].endswith('"$root/private.env" credential import-config')
    assert 'private-0.13.env" doctor' in lines[9] and 'private-0.13.env" mcp-smoke' in lines[10]
    assert '--connection "$root/client-0.13.json"' in lines[11]
    subprocess.run([sys.executable, str(script), str(target)], check=True)
    assert target.read_bytes() == prepared
    target.write_text('unexpected upstream script\n')
    result = subprocess.run([sys.executable, str(script), str(target)], capture_output=True)
    assert result.returncode != 0
    assert target.read_text() == 'unexpected upstream script\n'


@pytest.mark.parametrize('supports_json', [False, True])
def test_tap_configuration_is_json_for_old_baselines_and_clean_new_installs(tmp_path, supports_json):
    script = Path(__file__).parents[1] / 'scripts/prepare_homebrew_acceptance.py'
    target = tmp_path / 'acceptance.sh'
    target.write_text('''"$cli" --env-file "$root/private.env" upgrade-check --snapshot "$root/before.json"
"$cli" --env-file "$root/private.env" migrate
"$cli" --env-file "$root/private.env" doctor
"$cli" --env-file "$root/private.env" upgrade-check --compare "$root/before.json"
"$cli" --env-file "$root/private.env" mcp-smoke
"$python" "$(brew --prefix contitext)/share/contitext/scripts/check_hook_installation.py" --connection "$root/client.json" --project personal/demo --directory "$root/hooks"
"$cli" client-config --config-file "$root/private.env" --executable "$cli" > "$root/client.json"
''')
    subprocess.run([sys.executable, str(script), str(target)], check=True)
    block = target.read_text().split('client_config_help=', 1)[1]
    stub = tmp_path / 'cli.py'
    stub.write_text('''import json, os, sys
args = sys.argv[1:]
supports_json = os.environ['SUPPORTS_JSON'] == '1'
assert args[0] == 'client-config'
if '--help' in args:
    print('Options: --config-file --executable' + (' --json' if supports_json else ''))
else:
    assert ('--json' in args) == supports_json, args
    print(json.dumps({'mcpServers': {'contitext': {'command': 'test-only'}}}))
''')
    wrapper = tmp_path / 'contitext'
    wrapper.write_text('#!/bin/bash\nexec "$TEST_PYTHON" "$TEST_CLI" "$@"\n')
    wrapper.chmod(0o700)
    env = dict(os.environ, cli=str(wrapper), root=str(tmp_path),
               TEST_PYTHON=sys.executable, TEST_CLI=str(stub),
               SUPPORTS_JSON='1' if supports_json else '0')
    subprocess.run(['bash', '-eu', '-o', 'pipefail', '-c', 'client_config_help=' + block],
                   env=env, check=True, capture_output=True)
    assert json.loads((tmp_path / 'client.json').read_text()) == {
        'mcpServers': {'contitext': {'command': 'test-only'}}}
