"""Exercise the public CLI without relying on a source-checkout working directory."""

import json
from pathlib import Path
import socket
import subprocess
import sys
import time
from urllib.error import URLError
from urllib.request import urlopen

import pytest
from sqlalchemy import create_engine, text

from contitext import __version__


TEST_AUTH = json.dumps({
    "cli-test-only": {"principal_id": "55555555-5555-4555-8555-555555555555", "name": "CLI Owner"},
})
BIN_DIR = Path(sys.executable).parent


def cli(*args, cwd, env=None):
    executable = BIN_DIR / "contitext"
    assert executable.is_file(), "The package console script must be installed"
    return subprocess.run(
        [executable, *args], cwd=cwd, env=env, capture_output=True, text=True, timeout=20,
    )


@pytest.mark.parametrize("command", [
    [], ["sharing"], ["sharing", "workspace"], ["sharing", "project"], ["sharing", "project", "grant"], ["export"], ["project"],
    ["client-config"], ["mcp"], ["mcp-smoke"], ["connection"], ["server"], ["server", "install"], ["server", "status"],
    ["server", "upgrade"], ["server", "user"], ["server", "user", "add"], ["server", "credential", "issue"], ["server", "run"],
])
def test_help_requires_no_configuration(command, tmp_path, clean_environment):
    result = cli(*command, "--help", cwd=tmp_path)
    assert result.returncode == 0, result.stderr
    assert "usage: contitext" in result.stdout
    assert not result.stderr


def test_version_matches_package(tmp_path, clean_environment):
    result = cli("--version", cwd=tmp_path)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == __version__


@pytest.mark.parametrize("args", [
    ["use", "demo"], ["!!", "contitext", "status"], ["contitext:", "status"], ["ctx", "status"], ["server", "delete"],
    ["server", "run", "--port", "not-a-port"], ["mcp", "--unknown"],
])
def test_invalid_commands_fail_before_starting_services(args, tmp_path, clean_environment):
    result = cli(*args, cwd=tmp_path)
    assert result.returncode == 2
    assert "error:" in result.stderr
    assert "Traceback" not in result.stderr


def test_server_upgrade_and_users_use_the_configured_database(
    migrated_database_url, monkeypatch, tmp_path,
):
    monkeypatch.setenv("DATABASE_URL", migrated_database_url)
    migrated = cli('--json', "server", "upgrade", cwd=tmp_path)
    assert migrated.returncode == 0, migrated.stderr
    assert json.loads(migrated.stdout)["status"] == "ok"
    added = cli('--json', "server", "user", "add", "CLI Owner", "--human", "--workspace", "legacy", "--role", "owner", cwd=tmp_path)
    assert added.returncode == 0, added.stderr
    listed = json.loads(cli('--json', "server", "user", "list", cwd=tmp_path).stdout)
    assert [u["workspaces"] for u in listed["users"] if u["user"] == "CLI Owner"] == [["legacy (owner)"]]
    engine = create_engine(migrated_database_url)
    try:
        with engine.connect() as connection:
            assert connection.execute(text("SELECT count(*) FROM scope_bindings")).scalar_one() == 0
    finally:
        engine.dispose()


