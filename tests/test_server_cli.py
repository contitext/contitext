"""`contitext server …` commands, host delegation and renamed command handling."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
from uuid import uuid4

import pytest

from contitext import cli, server_cli


def parse(*argv):
    return cli.build_parser().parse_args(list(argv))


def test_help_lists_only_user_commands_and_server(capsys):
    with pytest.raises(SystemExit):
        cli.main(["--help"])
    listed = capsys.readouterr().out
    for internal in ("mcp-smoke", "connect ", "hooks", "mapping", "resolve", "client-config", "plugins",
                     "--local-operator", "--env-file", "doctor", "upgrade-check", "update-check"):
        assert internal not in listed
    assert "server" in listed and "connection" in listed and "project" in listed


@pytest.mark.parametrize("old,new", [
    (["update-check"], ["upgrade", "--check"]),
    (["doctor"], ["server", "status"]),
    (["--local-operator", "migrate"], ["server", "upgrade"]),
    (["upgrade-check", "--compare", "x"], ["server", "upgrade", "--check", "--compare", "x"]),
    (["--json", "maintenance", "--local-operator", "--limit", "5"], ["--json", "server", "maintenance", "--limit", "5"]),
    (["mcp-http", "--port", "1"], ["server", "run", "--port", "1"]),
    (["credential", "list"], ["server", "credential", "list"]),
])
def test_renamed_commands_still_run_and_say_what_to_type(old, new, capsys):
    assert cli.rewrite(old) == new
    assert "is now `contitext" in capsys.readouterr().err


@pytest.mark.parametrize("old", ["init", "serve", "principal", "access", "workspace", "admin"])
def test_removed_commands_name_the_replacement(old):
    with pytest.raises(SystemExit, match="was removed in 0.13. Use: contitext"):
        cli.rewrite([old, "list"])
    with pytest.raises(SystemExit, match="server credential issue USER"):
        cli.rewrite(["credential", "issue", str(uuid4())])


def test_unrelated_arguments_are_left_alone():
    assert cli.rewrite(["project", "list", "--connection", "doctor"]) == ["project", "list", "--connection", "doctor"]


def test_container_argv_for_each_delegated_action(tmp_path):
    output = tmp_path / "credential.json"
    cases = {
        ("server", "status"): ["status"],
        ("server", "upgrade", "--check"): ["upgrade", "--check"],
        ("server", "user", "add", "Jo Doe", "--human", "--workspace", "team"):
            ["user", "add", "Jo Doe", "--role", "member", "--human", "--workspace", "team"],
        ("server", "user", "list"): ["user", "list"],
        ("server", "credential", "issue", "Jo", "--management", "--output", str(output)):
            ["credential", "issue", "Jo", "--output", "-", "--deliver-stdout", "--management"],
        ("server", "credential", "issue", "Jo", "--days", "30", "--label", "laptop", "--output", str(output)):
            ["credential", "issue", "Jo", "--output", "-", "--deliver-stdout", "--days", "30", "--label", "laptop"],
        ("server", "credential", "list", "--user", "Jo"): ["credential", "list", "--user", "Jo"],
        ("server", "maintenance", "--limit", "7"): ["maintenance", "--limit", "7"],
        ("server", "workspace", "upgrade"): ["workspace", "upgrade"],
        ("server", "workspace", "upgrade", "team", "--confirm", "team"): ["workspace", "upgrade", "team", "--confirm", "team"],
        ("server", "instance", "fork", "--expect-instance", "abc"): ["instance", "fork", "--expect-instance", "abc"],
    }
    for argv, expected in cases.items():
        assert server_cli.container_argv(parse(*argv)) == ["contitext", "--json", "server", *expected]


def test_host_commands_require_a_deployment_directory(tmp_path):
    args = parse("server", "status", "--directory", str(tmp_path))
    with pytest.raises(server_cli.ServerError, match="not a Contitext deployment"):
        server_cli.delegate(args)


@pytest.fixture
def fake_compose(tmp_path, monkeypatch):
    """A `docker` stand-in that answers `compose run … operator contitext …` from a script."""
    deployment = tmp_path / "deployment"
    deployment.mkdir()
    (deployment / "compose.yaml").write_text("services: {}\n")
    (deployment / ".env").write_text("X=1\n")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log = tmp_path / "docker.log"
    script = bin_dir / "docker"
    script.write_text(f"""#!{sys.executable}
import json, sys
open({str(log)!r}, "a").write(json.dumps(sys.argv[1:]) + "\\n")
args = sys.argv[1:]
if "ps" in args:
    import os
    state = os.environ.get("FAKE_APP_STATE", "healthy")
    print(json.dumps({{"Service": "app", "State": "running" if state == "healthy" else state, "Health": state if state == "healthy" else ""}}))
    sys.exit(0)
command = args[args.index("operator") + 1:]
if command[3:5] == ["credential", "issue"]:
    print(json.dumps({{"credential_id": "c1", "purpose": "context", "token": "ctx_fake_token_for_tests_only_000000"}}))
elif command[3:4] == ["status"]:
    print(json.dumps({{"ok": True, "checks": []}}))
else:
    print(json.dumps({{"error": "no user named 'nobody'; list users with: contitext server user list"}}))
    sys.exit(2)
""")
    script.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.delenv("DATABASE_URL", raising=False)
    return deployment, log


def test_credential_issue_on_the_host_writes_a_private_file(fake_compose, tmp_path):
    deployment, log = fake_compose
    output = tmp_path / "jo.json"
    result = server_cli.run(parse("server", "credential", "issue", "Jo", "--output", str(output), "--directory", str(deployment)))
    assert "token" not in result and result["credential_file"] == str(output.resolve())
    assert json.loads(output.read_text()) == {"token": "ctx_fake_token_for_tests_only_000000"}
    assert output.stat().st_mode & 0o777 == 0o600
    assert any("--ssh THIS_HOST" in line for line in result["next"])
    call = json.loads(log.read_text().splitlines()[-1])
    assert call[:5] == ["compose", "run", "--rm", "-T", "--no-deps"] and "--deliver-stdout" in call
    with pytest.raises(server_cli.ServerError, match="already exists"):
        server_cli.run(parse("server", "credential", "issue", "Jo", "--output", str(output), "--directory", str(deployment)))


def test_container_errors_are_reported_verbatim(fake_compose):
    deployment, _ = fake_compose
    with pytest.raises(server_cli.ServerError, match="no user named 'nobody'"):
        server_cli.run(parse("server", "user", "add", "nobody", "--directory", str(deployment)))


def test_status_combines_service_state_and_checks(fake_compose):
    deployment, _ = fake_compose
    result = server_cli.run(parse("server", "status", "--directory", str(deployment)))
    assert result["services"] == {"app": "healthy"} and result["ok"] is True
    assert result["checks"][0] == {"check": "service", "ok": True, "detail": "running"}


def test_status_fails_when_the_service_is_not_running(fake_compose, monkeypatch):
    deployment, _ = fake_compose
    monkeypatch.setenv("FAKE_APP_STATE", "created")
    result = server_cli.run(parse("server", "status", "--directory", str(deployment)))
    assert result["ok"] is False and result["checks"][0]["ok"] is False
    assert result["checks"][0]["detail"].startswith("created; start it with: docker compose up -d --wait")


def database_args(database_url, monkeypatch, *argv):
    monkeypatch.setenv("DATABASE_URL", database_url)
    monkeypatch.setenv("CONTITEXT_RESOURCE_URL", "http://127.0.0.1:18791/mcp")
    return parse(*argv)


def test_users_and_credentials_in_the_operator_container(migrated_database_url, monkeypatch, tmp_path):
    database_url = migrated_database_url
    from contitext.credentials import DatabaseTokenStore
    from contitext.db import create_database_engine, create_session_factory
    from contitext.remote import RemoteSettings, RemoteVerifier
    suffix = uuid4().hex[:8]
    owner = f"Owner {suffix}"
    seeded = server_cli.run(database_args(database_url, monkeypatch, "server", "user", "add", owner, "--human",
                                          "--workspace", "legacy", "--role", "owner"))
    assert seeded["kind"] == "human" and seeded["workspaces"] == [{"workspace": "legacy", "role": "owner"}]
    with pytest.raises(server_cli.ServerError, match="already exists"):
        server_cli.run(database_args(database_url, monkeypatch, "server", "user", "add", owner))
    bot = f"bot-{suffix}"
    server_cli.run(database_args(database_url, monkeypatch, "server", "user", "add", bot))
    with pytest.raises(server_cli.ServerError, match="belongs to no workspace"):
        server_cli.run(database_args(database_url, monkeypatch, "server", "credential", "issue", bot,
                                     "--output", str(tmp_path / "bot.json")))
    listed = server_cli.run(database_args(database_url, monkeypatch, "server", "user", "list"))
    assert any(u["user"] == owner and u["workspaces"] == ["legacy (owner)"] for u in listed["users"])

    agent = server_cli.run(database_args(database_url, monkeypatch, "server", "credential", "issue", owner,
                                         "--output", str(tmp_path / "agent.json")))
    token = json.loads((tmp_path / "agent.json").read_text())["token"]
    assert token.startswith("ctx_") and agent["purpose"] == "context"
    engine = create_database_engine(database_url)
    try:
        verifier = RemoteVerifier(create_session_factory(engine), RemoteSettings(resource_url="http://127.0.0.1:18791/mcp"), None)
        assert verifier.database_token(token) is not None
        DatabaseTokenStore(create_session_factory(engine), resource="http://127.0.0.1:18791/mcp").resolve(token)
    finally:
        engine.dispose()

    management = server_cli.run(database_args(database_url, monkeypatch, "server", "credential", "issue", owner,
                                              "--management", "--output", str(tmp_path / "admin.json")))
    assert management["purpose"] == "human_management"
    server_cli.run(database_args(database_url, monkeypatch, "server", "user", "add", f"x-{suffix}", "--workspace", "legacy"))
    with pytest.raises(server_cli.ServerError, match="not a person"):
        server_cli.run(database_args(database_url, monkeypatch, "server", "credential", "issue", f"x-{suffix}",
                                     "--management", "--output", str(tmp_path / "x.json")))
    rows = server_cli.run(database_args(database_url, monkeypatch, "server", "credential", "list", "--user", owner))
    assert {row["purpose"] for row in rows["credentials"]} == {"context", "human_management"}
    revoked = server_cli.run(database_args(database_url, monkeypatch, "server", "credential", "revoke", agent["credential_id"]))
    assert revoked["changed"] is True and revoked["revoked_at"]


def test_bootstrap_script_parses_the_install_options(tmp_path):
    root = Path(__file__).resolve().parents[1]
    result = subprocess.run([sys.executable, str(root / "scripts/bootstrap.py"), "--help"], capture_output=True, text=True)
    assert result.returncode == 0 and "--user" in result.stdout


def test_server_install_defaults_to_the_current_directory(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    with pytest.raises(server_cli.SetupError, match="not a Contitext source checkout"):
        server_cli.run(SimpleNamespace(**{**vars(parse("server", "install", "--no-start"))}))


def test_a_taken_name_asks_whether_it_is_the_same_person(migrated_database_url, monkeypatch, tmp_path):
    from contitext.cli_output import render
    database_url = migrated_database_url
    name = f"Alice {uuid4().hex[:6]}"

    def server(*argv):
        return server_cli.run(database_args(database_url, monkeypatch, "server", *argv))

    def shown(value, *argv):
        return render(server_cli_args(*argv), value)

    first = server("user", "add", name, "--human", "--workspace", "legacy")
    assert shown(first, "user", "add", name)[0] == f"Created {name} (person, {first['user_id'][:8]}…) in workspace legacy as member."
    with pytest.raises(server_cli.ServerError) as error:
        server("user", "add", name, "--human", "--workspace", "legacy")
    message = str(error.value)
    assert f"an account named {name!r} already exists ({first['user_id'][:8]}…, created " in message
    assert "workspaces: legacy (member); active credentials: 0). Is it the same person?" in message
    assert f'Yes, they are returning:  contitext server user add "{name}" --existing --workspace legacy' in message
    assert 'No, a different person:   give them a distinguishing name' in message
    with pytest.raises(server_cli.ServerError, match="already member of workspace legacy"):
        server("user", "add", name, "--existing", "--workspace", "legacy")
    returning = f"Bob {uuid4().hex[:6]}"
    assert shown(server("user", "add", returning, "--human"), "user", "add", returning)[0].endswith("It is in no workspace yet.")
    back = server("user", "add", returning, "--existing", "--workspace", "legacy")
    assert shown(back, "user", "add", returning)[0] == \
        f"Added the existing account {returning} (person, {back['user_id'][:8]}…) to workspace legacy as member."
    with pytest.raises(server_cli.ServerError, match="there is no account named 'Nobody here'"):
        server("user", "add", "Nobody here", "--existing", "--workspace", "legacy")

    issued = server("credential", "issue", name, "--output", str(tmp_path / "alice.json"))
    assert shown(issued, "credential", "issue", name, "--output", "x")[0].startswith(
        f"Issued agent credential {issued['credential_id']} for {name} · Agent, valid until ")
    revoked = server("credential", "revoke", issued["credential_id"])
    assert shown(revoked, "credential", "revoke", issued["credential_id"])[0] == \
        f"Revoked agent credential {issued['credential_id']} ({name} · Agent). It stops working now."
    again = server("credential", "revoke", issued["credential_id"])
    assert "was already revoked on" in shown(again, "credential", "revoke", issued["credential_id"])[0]


def server_cli_args(*argv):
    from contitext import cli
    return cli.build_parser().parse_args(["server", *argv])


def test_an_account_from_before_013_is_classified_and_made_owner(migrated_database_url, monkeypatch):
    from sqlalchemy import create_engine, text
    from contitext.cli_output import render
    from contitext.db import create_session_factory
    from contitext.workspace_policy import switch
    database_url = migrated_database_url
    name = f"Old owner {uuid4().hex[:6]}"
    with create_engine(database_url).begin() as connection:
        principal = connection.scalar(text("INSERT INTO principals (id, name) VALUES (gen_random_uuid(), :n) RETURNING id"),
                                      {"n": name})
        connection.execute(text("INSERT INTO workspaces (id, slug, display_name) VALUES (gen_random_uuid(), :s, 'Old') "),
                           {"s": "old-" + name[-6:]})
        connection.execute(text("INSERT INTO workspace_members (workspace_id, principal_id, role) "
                                "SELECT id, :p, 'member' FROM workspaces WHERE slug = :s"), {"p": principal, "s": "old-" + name[-6:]})
    slug = "old-" + name[-6:]

    def server(*argv):
        return server_cli.run(database_args(database_url, monkeypatch, "server", *argv))

    factory = create_session_factory(create_engine(database_url))
    blockers = switch(factory, slug)["workspaces"][0]["blockers"]
    assert f'{name} is an account from before 0.13; say whether it is a person: contitext server user classify "{name}" --human (or --agent)' in blockers
    classified = server("user", "classify", name, "--human")
    assert render(server_cli_args("user", "classify", name, "--human"), classified)[0] == f"{name} is now a person."
    assert server("user", "classify", name, "--human")["changed"] is False
    with pytest.raises(server_cli.ServerError, match="is already a person"):
        server("user", "classify", name, "--agent")
    blockers = switch(factory, slug)["workspaces"][0]["blockers"]
    assert blockers == [f'the workspace needs a person as its owner: contitext server user add "{name}" --existing '
                        f'--workspace {slug} --role owner']
    owner = server("user", "add", name, "--existing", "--workspace", slug, "--role", "owner")
    assert render(server_cli_args("user", "add", name), owner)[0].endswith(f"is now owner of workspace {slug} (was member).")
    with pytest.raises(server_cli.ServerError, match=f"already owner of workspace {slug}"):
        server("user", "add", name, "--existing", "--workspace", slug, "--role", "owner")
    assert switch(factory, slug)["workspaces"][0]["blockers"] == []


def test_install_from_a_backup_restores_instead_of_seeding(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from contitext import server_setup
    from contitext.cli_output import render
    (tmp_path / "compose.yaml").write_text("services: {}\n")
    (tmp_path / "Dockerfile").write_text("FROM scratch\n")
    backup = tmp_path / "old.dump"
    backup.write_bytes(b"PGDMP...")
    calls, restored = [], []

    def compose(directory, *args, check=True, capture=False):
        calls.append(args)
        out = ("account|Old owner|legacy\nworkspace|legacy|legacy-v1\nprojects|12|\nownerless|legacy|\n"
               if "SELECT 'account'" in " ".join(args) else "f93b94d0-3ac9-4671-98d2-f952f7aad30d\n")
        return SimpleNamespace(stdout=out, returncode=0)

    def run(argv, **kwargs):
        restored.append((argv[-1], kwargs["stdin"].read()))
        return SimpleNamespace(returncode=0, stderr=b"")

    monkeypatch.setattr(server_setup, "_compose", compose)
    monkeypatch.setattr(server_setup.subprocess, "run", run)
    monkeypatch.setattr(server_setup, "compose_project_in_use", lambda name: False)
    monkeypatch.setattr(server_setup, "port_in_use", lambda port: False)
    args = SimpleNamespace(directory=tmp_path, workspace="personal", project="welcome", name=None, user="Local owner",
                           port=18791, url=None, no_start=False, verbose=False, restore=backup)
    value = server_setup.install(args)
    env = (tmp_path / ".env").read_text()
    assert "CONTITEXT_SEED_JSON" not in env and "CONTITEXT_RUNTIME_DATABASE_URL" in env
    assert restored == [(restored[0][0], b"PGDMP...")] and restored[0][0].startswith("pg_restore ")
    assert calls[0] == ("up", "-d", "--wait", "postgres") and ("up", "-d", "--build", "--wait") in calls
    assert not (tmp_path / "agent-credential.json").exists()
    assert json.loads((tmp_path / "agent-connection.json").read_text())["credential_file"] == str(tmp_path / "agent-credential.json")
    lines = render(server_cli_args("install"), value)
    assert lines[0] == f"Started a 0.13 deployment from the backup {backup}: 12 projects, accounts: Old owner."
    assert lines[4:] == [
        '  1. Mark each account from before 0.13 as a person (or --agent): contitext server user classify "Old owner" --human',
        '  2. Make a person the owner of workspace legacy: contitext server user add "Old owner" --existing --workspace legacy --role owner',
        "  3. Let the restored workspaces share and rename (preview first): contitext server workspace upgrade",
        f'  4. Give a person a credential: contitext server credential issue "Old owner" --output {tmp_path / "agent-credential.json"}',
        f"  5. Connect from another machine: contitext connection add NAME --ssh THIS_HOST --server-dir {tmp_path}"]


def test_install_refuses_a_directory_name_another_deployment_uses(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from contitext import server_setup
    checkout = tmp_path / "Contitext.Server"
    checkout.mkdir()
    for name in ("compose.yaml", "Dockerfile"):
        (checkout / name).write_text("")
    monkeypatch.delenv("COMPOSE_PROJECT_NAME", raising=False)
    seen = []
    monkeypatch.setattr(server_setup, "compose_project_in_use", lambda name: seen.append(name) or True)
    args = SimpleNamespace(directory=checkout, workspace="personal", project="welcome", name=None, user="Owner",
                           port=18791, url=None, no_start=False, verbose=False, restore=None)
    with pytest.raises(server_setup.SetupError, match="Docker already has a deployment named 'contitextserver'"):
        server_setup.install(args)
    assert seen == ["contitextserver"] and not (checkout / ".env").exists()


def test_install_checks_the_port_first_and_removes_a_failed_start(tmp_path, monkeypatch):
    import subprocess
    from types import SimpleNamespace
    from contitext import server_setup
    for name in ("compose.yaml", "Dockerfile"):
        (tmp_path / name).write_text("")
    monkeypatch.setattr(server_setup, "compose_project_in_use", lambda name: False)
    monkeypatch.setattr(server_setup, "port_in_use", lambda port: port in {18791, 18801})
    args = SimpleNamespace(directory=tmp_path, workspace="personal", project="welcome", name=None, user="Owner",
                           port=18791, url=None, no_start=False, verbose=False, restore=None)
    with pytest.raises(server_setup.SetupError, match="port 18791 on 127.0.0.1 is already in use; nothing was written. Choose a free port, for example: --port 18811"):
        server_setup.install(args)
    assert not (tmp_path / ".env").exists()
    calls = []

    def compose(directory, *argv, check=True, capture=False):
        calls.append(argv)
        if argv[0] == "up":
            raise subprocess.CalledProcessError(1, "up", stderr="app failed to start")
        return SimpleNamespace(stdout="", returncode=0)

    monkeypatch.setattr(server_setup, "_compose", compose)
    args.port = 18821
    with pytest.raises(server_setup.SetupError, match="removed again .* Last output: app failed to start"):
        server_setup.install(args)
    assert calls[-1] == ("down", "-v", "--remove-orphans")
    assert not any((tmp_path / name).exists() for name in (".env", "agent-credential.json", "agent-connection.json"))
