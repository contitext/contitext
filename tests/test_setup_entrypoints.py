import json
from pathlib import Path
from types import SimpleNamespace
import pytest

from contitext.cli import main
from contitext import agents_cli, upgrade_usage
from test_upgrade_safety import inventory, config


def test_setup_is_offline_human_and_json(capsys):
    main([])
    text = capsys.readouterr().out
    assert 'server upgrade' in text and 'ACP' in text and 'agents install' in text
    main(['--json', 'setup'])
    assert len(json.loads(capsys.readouterr().out)['tasks']) == 6


def test_packaged_agent_install_preview_and_refresh(tmp_path):
    home = tmp_path/'home'; home.mkdir()
    config = tmp_path/'config.json'; config.write_text('{"command":"/bin/true"}')
    args = SimpleNamespace(config=config, home=home, target=['codex', 'claude'],
        connections_file=tmp_path/'connections.json', replace_server=[], yaml_python=None,
        opencode_major=2, dry_run=True)
    result = agents_cli.run(args)
    assert result['changed'] and list(home.iterdir()) == []
    args.dry_run = False
    assert agents_cli.run(args)['changed']
    assert agents_cli.run(args)['changed'] == []
    assert 'version_helper' in (home/'.codex/AGENTS.md').read_text()


def test_agent_install_errors_preserve_json_stdout(tmp_path, capsys):
    config = tmp_path/'broken.json'
    config.write_text('{"token":"must-not-leak"')
    with pytest.raises(SystemExit) as error:
        main(['agents', 'install', '--config', str(config), '--home', str(tmp_path),
              '--target', 'codex', '--json'])
    assert error.value.code == 2
    captured = capsys.readouterr()
    assert json.loads(captured.out)['error']
    assert 'must-not-leak' not in captured.out and not captured.err


def test_upgrade_inventory_accepts_jsonc_and_yaml(inventory):
    home, python = inventory
    entry = config(home, python)
    zed = home/'.config/zed/settings.json'; zed.parent.mkdir(parents=True)
    zed.write_text('{// preserve comments\n"context_servers": {"contitext": '+json.dumps(entry)+',},}')
    hermes = home/'.hermes/config.yaml'; hermes.parent.mkdir()
    import yaml
    hermes.write_text(yaml.safe_dump({'mcp_servers': {'contitext': entry}}))
    assert upgrade_usage.inspect_usage(home)['status'] == 'connector_only'
    zed.write_text('{"context_servers": {}, "context_servers": {}}')
    assert upgrade_usage.inspect_usage(home)['status'] == 'unknown'
