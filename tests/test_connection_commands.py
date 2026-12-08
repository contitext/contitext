"""`contitext connection list|add|check` as people use them; no database or network."""
from __future__ import annotations

import asyncio
import json

import pytest

from contitext import cli, connections
from contitext.cli_output import render
from contitext.resolution import ResolutionError

INSTANCE = "11111111-1111-4111-8111-111111111111"
PRINCIPAL = "22222222-2222-4222-8222-222222222222"


def test_help_lists_only_everyday_connection_actions(capsys):
    with pytest.raises(SystemExit):
        cli.main(["connection", "--help"])
    listed = capsys.readouterr().out
    for action in ("list", "add", "default", "check", "rename", "remove"):
        assert f"    {action} " in listed
    for hidden in ("route", "inspect", "migrate-state", "client-config"):
        assert f"    {hidden}" not in listed
    # Hidden actions still parse for agent integrations.
    assert cli.build_parser().parse_args(["connection", "route", "current", "--scope-id", "x"]).connection_action == "route"


@pytest.mark.parametrize("content,token", [
    ('{"token": "ctx_abc"}', "ctx_abc"),
    ("ctx_abc\n", "ctx_abc"),
])
def test_credential_files_hold_json_or_a_bare_token(content, token):
    assert connections.read_token(content) == token


@pytest.mark.parametrize("content", ['{"token": "a", "x": 1}', "two words", "", '{"token": ""}'])
def test_malformed_credential_files_are_refused(content):
    with pytest.raises(ResolutionError, match="one token"):
        connections.read_token(content)


@pytest.fixture
def https_server(tmp_path, monkeypatch):
    registry = tmp_path / "config" / "connections.json"
    registry.parent.mkdir(mode=0o700)
    credential = tmp_path / "work.json"
    credential.write_text('{"token": "ctx_work_test_only"}')
    enrolled = {}

    async def inspect(transport, timeout=5, *, management=False):
        return {"instance_id": INSTANCE, "principal_id": PRINCIPAL, "verified": True, "name": "jessy"}

    async def enroll_transport(path, name, transport, instance, principal, *, timeout, management=False):
        enrolled.update(name=name, transport=transport, pins=(instance, principal), management=management)
        return {"name": name, "state": "enrolled"}

    monkeypatch.setattr(connections, "inspect_profile", inspect)
    monkeypatch.setattr(connections, "enroll_transport", enroll_transport)
    return registry, credential, enrolled


def stored(registry):
    directory = registry.parent / "credentials"
    return sorted(directory.iterdir()) if directory.exists() else []


def test_url_without_a_terminal_shows_the_identity_and_the_command(https_server):
    registry, credential, enrolled = https_server
    with pytest.raises(ResolutionError) as error:
        asyncio.run(connections.enroll_url(registry, "work", "https://ctx.example.com/mcp", str(credential)))
    message = str(error.value)
    assert "https://ctx.example.com reports server " + INSTANCE in message and "account jessy" in message
    assert f"--expect-instance {INSTANCE} --expect-principal {PRINCIPAL}" in message
    assert not enrolled and stored(registry) == []


def test_url_confirmed_interactively_is_pinned_and_keeps_a_private_copy(https_server):
    registry, credential, enrolled = https_server
    shown = []
    result = asyncio.run(connections.enroll_url(registry, "work", "https://ctx.example.com/mcp", str(credential),
                                                confirm=lambda identity: shown.append(identity) or True))
    assert shown[0]["account_name"] == "jessy" and shown[0]["address"] == "https://ctx.example.com"
    assert enrolled["pins"] == (INSTANCE, PRINCIPAL)
    copy = stored(registry)
    assert len(copy) == 1 and copy[0].stat().st_mode & 0o777 == 0o600
    assert json.loads(copy[0].read_text()) == {"token": "ctx_work_test_only"}
    assert enrolled["transport"]["credential_file"] == str(copy[0]) == result["credential_file"]


def test_url_declined_leaves_nothing_behind(https_server):
    registry, credential, enrolled = https_server
    with pytest.raises(ResolutionError, match="not added"):
        asyncio.run(connections.enroll_url(registry, "work", "https://ctx.example.com/mcp", str(credential),
                                           confirm=lambda identity: False))
    assert not enrolled and stored(registry) == []


def test_url_with_expected_identity_needs_no_question(https_server):
    registry, credential, enrolled = https_server
    asyncio.run(connections.enroll_url(registry, "work-admin", "https://ctx.example.com/mcp", str(credential),
                                       expect_instance=INSTANCE, expect_principal=PRINCIPAL, management=True))
    assert enrolled["management"] is True and enrolled["pins"] == (INSTANCE, PRINCIPAL)


def test_profile_without_ids_is_confirmed_like_a_url(https_server, tmp_path, monkeypatch):
    registry, credential, enrolled = https_server
    profile = tmp_path / "agent-connection.json"
    profile.write_text(json.dumps({"url": "http://127.0.0.1:18811/mcp", "credential_file": str(credential)}))
    monkeypatch.setattr(connections, "confirm_identity", lambda identity: None)  # no terminal
    parsed = cli.build_parser().parse_args(["--connections-file", str(registry), "connection", "add", "trial",
                                            "--profile", str(profile)])
    with pytest.raises(ResolutionError) as error:
        connections.manage(parsed)
    assert (f"add it with:\n  contitext connection add trial --profile {profile} "
            f"--expect-instance {INSTANCE} --expect-principal {PRINCIPAL}") in str(error.value)
    assert not enrolled and stored(registry) == []
    monkeypatch.setattr(connections, "confirm_identity", lambda identity: True)  # a terminal, answered yes
    connections.manage(parsed)
    assert enrolled["pins"] == (INSTANCE, PRINCIPAL) and enrolled["transport"]["url"] == "http://127.0.0.1:18811/mcp"


def args(*argv):
    return cli.build_parser().parse_args(["connection", *argv])


def test_list_shows_address_and_account_names_not_ids():
    value = {"connections": [
        {"name": "contitext-cloud", "default": True, "address": "Contitext Cloud (official)",
         "account_name": "jessy", "account": PRINCIPAL, "purpose": "context"},
        {"name": "home-admin", "default": False, "address": "ssh myserver", "account_name": None,
         "account": PRINCIPAL, "purpose": "human_management"},
    ]}
    lines = render(args("list"), value)
    assert lines[0].split() == ["NAME", "DEFAULT", "ADDRESS", "ACCOUNT"]
    assert "Contitext Cloud (official)" in lines[1] and lines[1].rstrip().endswith("jessy")
    assert lines[2].rstrip().endswith(PRINCIPAL[:8] + "… (management)")
    assert lines[-1] == "Account names appear after: contitext connection check"
    assert INSTANCE not in "\n".join(lines)
    assert "connection add" in "\n".join(render(args("list"), {"connections": []}))


def test_check_reports_each_connection_and_fails_when_one_fails(monkeypatch, capsys, tmp_path):
    report = {"ok": False, "connections": [
        {"name": "contitext-cloud", "status": "ok", "address": "Contitext Cloud (official)", "milliseconds": 120,
         "instance_id": INSTANCE, "principal_id": PRINCIPAL, "account_name": "jessy"},
        {"name": "home", "status": "failed", "address": "ssh myserver", "error": "SSH to myserver failed: timeout"},
    ]}

    async def check(path, name=None, timeout=10):
        return dict(report)
    monkeypatch.setattr(connections, "check_connections", check)
    monkeypatch.setattr("contitext.undeliverable.all_reports", lambda path: [])
    with pytest.raises(SystemExit) as stopped:
        cli.main(["--connections-file", str(tmp_path / "connections.json"), "connection", "check"])
    assert stopped.value.code == 1
    output = capsys.readouterr().err
    assert "OK      contitext-cloud" in output and "account jessy" in output and INSTANCE in output
    assert "FAILED  home" in output and "SSH to myserver failed: timeout" in output


def test_add_requires_the_pieces_each_source_needs(tmp_path, capsys):
    registry = str(tmp_path / "connections.json")
    for argv, message in [
        (["connection", "add", "x", "--url", "https://h.example/mcp"], "--url needs --credential-file"),
        (["connection", "add", "x", "--ssh", "h"], "--ssh needs --server-dir"),
        (["connection", "add", "x", "--url", "https://h.example/mcp", "--credential-file", "f", "--expect-instance", INSTANCE],
         "give both --expect-instance and --expect-principal"),
    ]:
        with pytest.raises(SystemExit):
            cli.main(["--connections-file", registry, *argv])
        assert message in capsys.readouterr().err
