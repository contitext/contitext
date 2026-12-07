"""Explicit terminal/machine contracts; presentation never changes a document."""

import argparse
from copy import deepcopy
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from contitext.cli import build_parser, main
from contitext.cli_output import emit, output_arguments, render

FIXTURES = Path(__file__).parent / "fixtures" / "cli-output"
UUID = "00000000-0000-4000-8000-000000000001"
PROJECT = {
    "id": "launch",
    "workspace": "team",
    "display_name": "Launch coordination and deployment checklist",
    "status": "active",
}
CASES = {
    "init": (
        {"command": "init"},
        {
            "configuration": "/private/client.env",
            "workspace": "team",
            "project_id": "team/launch",
            "principal_id": UUID,
            "next_step": "Run contitext migrate.",
        },
    ),
    "project-list": (
        {"command": "project", "action": "list"},
        {"projects": [PROJECT], "archived_hidden": 2},
    ),
    "project-show": (
        {"command": "project", "action": "show"},
        {**PROJECT, "uuid": UUID, "access": [{"principal_id": UUID, "role": "owner"}]},
    ),
    "project-create": (
        {"command": "project", "action": "create"},
        {
            "connection": "work",
            "project_id": "team/launch",
            "display_name": "Launch",
            "created": True,
        },
    ),
    "project-all": (
        {"command": "project", "action": "list"},
        {
            "connections": [
                {"connection": "work", "projects": [PROJECT]},
                {
                    "connection": "personal",
                    "status": "unavailable",
                    "error": "connection_unavailable; check this connection and retry",
                },
            ]
        },
    ),
    "upgrade-check": (
        {"command": "upgrade-check"},
        {
            "ok": True,
            "instance_id": UUID,
            "schema": "0013_lifecycle",
            "target_schema": "0013_lifecycle",
            "compatibility_workspace": "legacy",
            "collaboration_activated": False,
            "tables": {
                "projects": {"count": 12},
                "context_events": {"count": 869},
                "scope_bindings": {"count": 47},
                "principals": {"count": 1},
            },
            "notes": [
                "This check is not a backup. Stop all writers and verify recovery first."
            ],
            "errors": [],
        },
    ),
    "upgrade-failed": (
        {"command": "upgrade-check"},
        {
            "ok": False,
            "errors": ["Schema is behind"],
            "schema": "0012",
            "target_schema": "0013",
        },
    ),
    "doctor": (
        {"command": "doctor"},
        {
            "ok": True,
            "version": "0.12.0",
            "build_commit": "abc123",
            "install_method": "pip",
            "update": {"status": "disabled"},
            "checks": [
                {"check": "database", "ok": True, "detail": "Database reachable"}
            ],
            "undeliverable": [
                {
                    "count": 3,
                    "directory": "/private/outbox/undeliverable",
                    "reasons": {"project_deleted": 3},
                }
            ],
        },
    ),
    "doctor-undeliverable": (
        {"command": "doctor", "undeliverable": True},
        {
            "ok": False,
            "checks": [
                {"check": "schema", "ok": False, "detail": "Expected schema: 0013"}
            ],
            "undeliverable": [
                {
                    "count": 3,
                    "directory": "/private/outbox/undeliverable",
                    "reasons": {"project_deleted": 3},
                }
            ],
        },
    ),
    "client-config": (
        {"command": "client-config"},
        {
            "mcpServers": {
                "contitext-work": {
                    "command": "/private/bin/python",
                    "args": [
                        "-I",
                        "-m",
                        "contitext.cli",
                        "connect",
                        "--connection",
                        "/private/work.json",
                    ],
                }
            }
        },
    ),
    "instance": (
        {"command": "instance", "instance_action": "show"},
        {"instance_id": UUID},
    ),
    "workspace": (
        {"command": "workspace", "action": "list"},
        {"workspaces": [{"id": UUID, "slug": "team", "name": "Team"}]},
    ),
    "principal": (
        {"command": "principal", "action": "list"},
        {"principals": [{"id": UUID, "name": "Jessy"}]},
    ),
    "access": (
        {"command": "access", "action": "grant"},
        {"project_id": "team/launch", "principal_id": UUID, "role": "writer"},
    ),
    "credential": (
        {"command": "credential", "action": "issue"},
        {
            "credential_id": UUID,
            "name": "Agent",
            "expires_at": "2027-03-05T00:00:00Z",
            "credential_file": "/private/agent.env",
        },
    ),
    "connection": (
        {"command": "connection", "connection_action": "list"},
        {
            "connections": [
                {
                    "name": "personal",
                    "instance_id": UUID,
                    "account": "jessy",
                    "address": "ssh hub",
                    "default": True,
                    "official": False,
                }
            ]
        },
    ),
    "default": (
        {"command": "connection", "connection_action": "default"},
        {"default": "work", "connection_id": UUID},
    ),
    "default-clear": (
        {"command": "connection", "connection_action": "default"},
        {"default": None},
    ),
    "sharing": (
        {"command": "sharing", "action": "list"},
        {
            "connection": "work",
            "result": {
                "members": [{"principal_id": UUID, "name": "Jessy", "role": "owner"}]
            },
        },
    ),
    "mapping": (
        {"command": "mapping", "mapping_action": "list"},
        {"mappings": [{"directory": "/work/launch", "project_id": "team/launch"}]},
    ),
    "resolve": (
        {"command": "resolve"},
        {"status": "resolved", "project_id": "team/launch", "bound": False},
    ),
    "hooks": (
        {"command": "hooks", "hook_action": "install"},
        {
            "changed": True,
            "config": "/private/hooks.json",
            "backup": "/private/hooks.backup",
            "next_action": "Review and trust the hook in your client, then start a new session.",
        },
    ),
    "plugins": (
        {"command": "plugins", "plugin_action": "export"},
        {
            "output": "/private/plugin",
            "files": ["bridge.json", "bridge.mjs"],
            "runtime_activation": "not_verified",
        },
    ),
    "export": (
        {"command": "export"},
        {"status": "ok", "events": 12, "projects": 2, "output": "/private/reader"},
    ),
    "archive": (
        {"command": "project", "action": "archive"},
        {
            "connection": "work",
            "reference": "team/launch",
            "lifecycle_state": "archived",
            "lifecycle_changed_at": "2026-12-05T00:00:00Z",
            "other_members": 2,
            "message": "It is now read-only.",
            "next_step": "contitext: unarchive team/launch",
        },
    ),
    "delete-preview": (
        {"command": "workspace", "action": "delete", "dry_run": True},
        {
            "reference": "team",
            "members": [{"principal_id": UUID, "name": "Jessy", "role": "owner"}],
            "projects": 2,
            "purge_after": "2027-01-04T00:00:00Z",
        },
    ),
    "account-delete": (
        {"command": "account", "action": "delete"},
        {
            "state": "pending_deletion",
            "execute_after": "2026-12-12T00:00:00Z",
            "message": "Credentials revoked. An operator can cancel within 7 days.",
        },
    ),
    "remove": (
        {"command": "connection", "connection_action": "remove"},
        {
            "removed": True,
            "message": "Removed the local connection work. Nothing on the server was deleted.",
            "warnings": [
                "Credential could not be revoked; revoke it in the control panel."
            ],
        },
    ),
    "maintenance": (
        {"command": "maintenance"},
        {"imports_expired": 2, "projects_purged": 1, "accounts_deleted": 0},
    ),
    "package": (
        {"command": "project", "action": "package-verify"},
        {
            "verified": True,
            "manifest": {
                "source": {"reference": "team/launch", "instance_id": UUID},
                "events": {"count": 2, "bytes": 5452595, "sha256": "abc"},
                "high_water": {"created_at": "2026-12-05T00:00:00Z", "event_id": UUID},
            },
        },
    ),
    "import": (
        {"command": "project", "action": "import"},
        {
            "state": "completed",
            "import_id": UUID,
            "destination": "team/launch",
            "report": {
                "mapping_mode": "preserved",
                "package": {
                    "count": 2,
                    "bytes": 5452595,
                    "sha256": "abc",
                    "content_sha256": "def",
                },
                "staged": {"count": 2, "sha256": "abc"},
                "activated": {
                    "count": 2,
                    "stored_bytes": 5452600,
                    "content_sha256": "def",
                },
                "not_imported": ["ACLs", "credentials"],
            },
            "next_step": "contitext: use --connection work team/launch",
        },
    ),
    "admin": (
        {"command": "admin", "admin_command": "seed"},
        {"status": "ok", "projects": 1, "principals": 1, "acls": 1},
    ),
}


@pytest.mark.parametrize("name", CASES)
def test_human_snapshot_and_json_document_parity(name, capsys):
    options, document = CASES[name]
    args = SimpleNamespace(**options)
    before = deepcopy(document)
    expected = (FIXTURES / (name + ".txt")).read_text()
    assert "\n".join(render(args, document)) + "\n" == expected
    emit(args, document)
    captured = capsys.readouterr()
    assert captured.out + captured.err == expected
    assert not (captured.out and captured.err)
    args.json = True
    emit(args, document)
    captured = capsys.readouterr()
    assert json.loads(captured.out) == before == document
    assert not captured.err


@pytest.mark.parametrize(
    "argv",
    [
        ["--json", "connection", "list"],
        ["connection", "--json", "list"],
        ["connection", "list", "--json"],
        ["--json", "connection", "route", "current", "--scope-id", "chat"],
        ["connection", "route", "--json", "current", "--scope-id", "chat"],
        ["connection", "route", "current", "--scope-id", "chat", "--json"],
        ["--json", "version"],
        ["version", "--json"],
        ["--json", "upgrade", "--dry-run"],
        ["--json", "project", "trash"],
        ["project", "trash", "--json"],
    ],
)
def test_flag_positions(argv):
    parser = build_parser()
    output_arguments(parser, argv)
    assert parser.parse_args(argv).json is True


def test_every_nested_command_accepts_json():
    parser = build_parser()
    output_arguments(parser, [])

    def check(current):
        assert "--json" in current._option_string_actions
        for item in current._actions:
            if isinstance(item, argparse._SubParsersAction):
                for child in item.choices.values():
                    check(child)

    check(parser)
    assert parser.parse_args(["connection", "list"]).json is False


@pytest.mark.parametrize("json_mode", [False, True])
def test_errors_use_explicit_channel(json_mode, capsys):
    with pytest.raises(SystemExit) as stopped:
        main((["--json"] if json_mode else []) + ["project", "no-such-action"])
    assert stopped.value.code == 2
    result = capsys.readouterr()
    if json_mode:
        assert "invalid choice" in json.loads(result.out)["error"]
        assert not result.err
    else:
        assert not result.out and "error:" in result.err


def test_no_terminal_detection_and_no_truncated_references(capsys):
    reference = "team/" + "long-reference-" * 20
    data = {
        "projects": [
            {
                **PROJECT,
                "id": reference,
                "display_name": "\x1b[31mUntrusted\n" + "表" * 40,
            }
        ]
    }
    emit(SimpleNamespace(command="project", action="list"), data)
    value = capsys.readouterr().out
    # The short name is shown whole; only display names are shortened.
    assert reference.split("/", 1)[1] in value and "…" in value and "\x1b" not in value
    assert "\\u001b" in value and "\\n" in value


def test_failed_upgrade_check_keeps_exit_code_and_document(
    monkeypatch, capsys, tmp_path
):
    from contitext import upgrade, config

    document = {
        "ok": False,
        "errors": ["schema behind"],
        "schema": "0012",
        "target_schema": "0013",
    }
    monkeypatch.setattr(
        config.Settings, "from_env", lambda **kw: SimpleNamespace(database_url="unused")
    )
    monkeypatch.setattr(upgrade, "inspect_upgrade", lambda url: document)
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://unused@127.0.0.1:1/unused")
    for machine in (False, True):
        with pytest.raises(SystemExit) as stopped:
            main(
                [
                    "--connections-file",
                    str(tmp_path / "connections.json"),
                    *(["--json"] if machine else []),
                    "server", "upgrade", "--check",
                ]
            )
        assert stopped.value.code == 1
        result = capsys.readouterr()
        if machine:
            assert json.loads(result.out) == document and not result.err
        else:
            assert not result.out and result.err.startswith(
                "Upgrade check: FAILED, 1 problems"
            )


def test_route_failure_preserves_the_structured_error(capsys):
    from contitext.cli_output import ArgumentParser

    document = {
        "code": "route_selection_failed",
        "phase": "save_handoff",
        "route_unchanged": True,
        "previous_handoff_event_id": None,
        "observed_revision": "revision-1",
    }
    parser = ArgumentParser()
    output_arguments(parser, ["--json"])
    with pytest.raises(SystemExit):
        parser.error(json.dumps(document))
    output = capsys.readouterr()
    assert json.loads(output.out) == document and not output.err


def test_cli_machine_callers_and_native_protocol_boundaries():
    import ast

    root = Path(__file__).parents[1]
    # Public CLI consumers explicitly request JSON; native bridge commands use
    # their own machine-only module entry points, not the terminal presentation.
    checks = (
        root / "scripts/check_connection_installation.py",
        root / "scripts/check_hook_installation.py",
    )
    found = 0
    for path in checks:
        for node in ast.walk(ast.parse(path.read_text())):
            if not isinstance(node, ast.List):
                continue
            values = [
                n.value
                for n in node.elts
                if isinstance(n, ast.Constant) and isinstance(n.value, str)
            ]
            if "contitext.cli" in values or (
                node.elts
                and isinstance(node.elts[0], ast.Name)
                and node.elts[0].id == "cli"
            ):
                assert "--json" in values, (path, node.lineno)
                found += 1
    assert found >= 6
    workflow = (root / ".github/workflows/ci.yml").read_text()
    for line in workflow.splitlines():
        if "client-config" in line and ">" in line:
            assert "--json" in line
    assert "'contitext.hooks'" in (root / "src/contitext/plugin_export.py").read_text()
    assert (
        "'contitext.plugin_identity'"
        in (root / "src/contitext/plugin_export.py").read_text()
    )
    assert "'contitext.hooks'" in (root / "src/contitext/hook_config.py").read_text()
    protocol = (root / "integrations/PROJECT-CONTEXT-PROTOCOL.md").read_text()
    assert "Never run a bare" in protocol and "including\n`--json`" in protocol


def test_version_shortcut_obeys_json_flag(capsys):
    from contitext import __version__

    with pytest.raises(SystemExit) as stopped:
        main(["--json", "--version"])
    assert stopped.value.code == 0
    assert json.loads(capsys.readouterr().out) == {"version": __version__}


def test_json_confirmation_preview_never_pollutes_stdout(capsys):
    document = {
        "reference": "team/launch",
        "members": [{"principal_id": UUID, "role": "reader"}],
    }
    emit(
        SimpleNamespace(command="project", action="delete", json=True),
        document,
        preview=True,
    )
    result = capsys.readouterr()
    assert not result.out and json.loads(result.err) == document


@pytest.mark.parametrize("command", ["server upgrade", "mcp-smoke"])
@pytest.mark.parametrize("machine", [False, True])
def test_operational_completion_obeys_output_flag(
    command, machine, monkeypatch, capsys, tmp_path
):
    from contitext import cli, mcp_smoke

    if command == "server upgrade":
        monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://unused@127.0.0.1:1/unused")
        monkeypatch.setattr(cli, "migrate", lambda: None)
    else:

        async def smoke():
            return None

        monkeypatch.setattr(mcp_smoke, "run_smoke", smoke)
    main(
        [
            "--connections-file",
            str(tmp_path / "connections.json"),
            *(["--json"] if machine else []),
            *command.split(),
        ]
    )
    value = capsys.readouterr()
    assert not value.err
    if machine:
        assert json.loads(value.out)["status"] == "ok"
    else:
        assert value.out.strip() == (
            "Database migrations applied."
            if command == "server upgrade"
            else "contitext mcp smoke: ok"
        )


@pytest.mark.parametrize("machine", [False, True])
def test_migration_failure_is_sanitized_and_preserves_exit_one(
    machine, monkeypatch, capsys, tmp_path
):
    from contitext import cli

    def failed():
        raise RuntimeError("private-database-password")

    monkeypatch.setattr(cli, "migrate", failed)
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://unused@127.0.0.1:1/unused")
    with pytest.raises(SystemExit) as stopped:
        main(
            [
                "--connections-file",
                str(tmp_path / "connections.json"),
                *(["--json"] if machine else []),
                "server", "upgrade",
            ]
        )
    assert stopped.value.code == 1
    result = capsys.readouterr()
    assert "private-database-password" not in result.out + result.err
    if machine:
        assert json.loads(result.out)["status"] == "error" and not result.err
    else:
        assert not result.out and "Migration failed" in result.err


def test_destructive_preview_does_not_claim_completion(capsys):
    emit(
        SimpleNamespace(command="project", action="delete", connection="work"),
        {"reference": "team/launch", "members": []},
        preview=True,
    )
    result = capsys.readouterr()
    assert not result.out and result.err.startswith("work · team/launch: preview")
    assert ": OK" not in result.err


def test_archived_date_uses_remote_and_local_field_names():
    for key in ("changed_at", "lifecycle_changed_at"):
        rendered = "\n".join(
            render(
                SimpleNamespace(command="project", action="list"),
                {
                    "connection": "work",
                    "projects": [
                        {
                            **PROJECT,
                            "lifecycle_state": "archived",
                            key: "2026-12-05T12:00:00Z",
                        }
                    ],
                },
            )
        )
        assert "[archived 2026-12-05]" in rendered and "work" in rendered


def test_uninitialized_schema_does_not_invent_zero_counts():
    result = "\n".join(
        render(
            SimpleNamespace(command="upgrade-check"),
            {
                "ok": False,
                "schema": None,
                "errors": ["uninitialized schema"],
                "tables": {},
            },
        )
    )
    assert "projects not inspected" in result and "events not inspected" in result
    assert "0 projects" not in result and "0 events" not in result
