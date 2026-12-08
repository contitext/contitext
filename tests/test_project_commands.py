"""`contitext project …` with short names, management pairing and copy; servers are stand-ins."""
from __future__ import annotations

import re
import asyncio

import pytest

from contitext import cli, connections, project_cli
from contitext.resolution import ResolutionError

INSTANCE = "11111111-1111-4111-8111-111111111111"
OTHER_INSTANCE = "33333333-3333-4333-8333-333333333333"
PRINCIPAL = "22222222-2222-4222-8222-222222222222"


def enroll(registry, name, transport, *, instance=INSTANCE, management=False, server_dir=None, monkeypatch):
    async def inspect(profile, timeout=5, *, management=False):
        return {"verified": True, "instance_id": instance, "principal_id": PRINCIPAL,
                "name": "jessy", **({"purpose": "human_management"} if management else {})}
    monkeypatch.setattr(connections, "inspect_profile", inspect)
    asyncio.run(connections.enroll_transport(registry, name, transport, instance, PRINCIPAL,
                                             management=management, server_dir=server_dir))


@pytest.fixture
def registry(tmp_path, monkeypatch):
    path = tmp_path / "config" / "connections.json"
    path.parent.mkdir(mode=0o700)
    credential = str(tmp_path / "token.json")
    (tmp_path / "token.json").write_text('{"token": "ctx_test_only"}')
    (tmp_path / "token.json").chmod(0o600)
    ssh = {"url": "http://127.0.0.1:18791/mcp", "ssh": "hub-2", "credential_file": credential}
    enroll(path, "hub", ssh, server_dir="/srv/contitext", monkeypatch=monkeypatch)
    enroll(path, "cloud", {"url": "https://api.example.com/mcp", "credential_file": credential},
           instance=OTHER_INSTANCE, monkeypatch=monkeypatch)
    connections.select_default(path, "hub")
    return path


PROJECTS = [
    {"project_id": "personal/notes", "display_name": "Notes", "status": "active", "role": "owner"},
    {"project_id": "personal/plans", "display_name": "Plans", "status": "active", "role": "owner"},
    {"project_id": "team/plans", "display_name": "Team plans", "status": "active", "role": "writer"},
]


@pytest.fixture
def server(monkeypatch):
    calls = []

    async def projects(profile, *, archived=False):
        return PROJECTS

    async def details(profile, timeout, *, management=False):
        return {"name": "jessy", "workspaces": [{"workspace": "personal", "role": "owner"}]}

    async def project_call(profile, request):
        calls.append(request)
        return {"project_id": request.project_id, "display_name": request.name}

    monkeypatch.setattr(project_cli, "_projects", projects)
    monkeypatch.setattr(project_cli, "_project_call", project_call)
    monkeypatch.setattr(connections, "account_details", details)
    return calls


def run(registry, *argv):
    args = cli.build_parser().parse_args(["--connections-file", str(registry), "project", *argv])
    return project_cli.run(args)


def test_show_accepts_a_unique_short_name_and_explains_ambiguity(registry, server):
    shown = run(registry, "show", "notes")
    assert shown["project_id"] == "personal/notes" and shown["project"] == "notes" and shown["connection"] == "hub"
    with pytest.raises(ResolutionError) as error:
        run(registry, "show", "plans")
    assert "hub has 2 projects named plans" in str(error.value)
    assert "personal/plans" in str(error.value) and "team/plans" in str(error.value)
    with pytest.raises(ResolutionError, match="hub has no project named nope"):
        run(registry, "show", "nope")
    assert run(registry, "show", "team/plans")["project_id"] == "team/plans"


def test_create_places_a_short_name_in_your_only_workspace(registry, server):
    assert run(registry, "create", "ideas", "--name", "Ideas")["project_id"] == "personal/ideas"
    assert server[-1].project_id == "personal/ideas"


def test_create_with_several_workspaces_lists_copyable_choices(registry, server, monkeypatch):
    async def details(profile, timeout, *, management=False):
        return {"workspaces": [{"workspace": "personal", "role": "owner"}, {"workspace": "team", "role": "member"}]}
    monkeypatch.setattr(connections, "account_details", details)
    monkeypatch.setattr("sys.argv", ["contitext", "project", "create", "ideas", "--name", "Ideas"])
    with pytest.raises(ResolutionError) as error:
        run(registry, "create", "ideas", "--name", "Ideas")
    assert "you belong to 2 workspaces on hub" in str(error.value)
    assert "contitext project create team/ideas --name Ideas" in str(error.value)
    assert not server


def test_delete_without_a_management_connection_says_how_to_add_one(registry, server):
    with pytest.raises(ResolutionError) as error:
        run(registry, "delete", "notes", "--confirm", "notes")
    message = str(error.value)
    assert message.startswith("Deleting needs management rights; hub is an agent connection without them.")
    assert ("ssh hub-2 'cd /srv/contitext && contitext server credential issue jessy --management "
            "--output /srv/contitext/hub-admin.json'") in message
    assert ("contitext connection add hub-admin --ssh hub-2 --server-dir /srv/contitext "
            "--credential-file /srv/contitext/hub-admin.json --management") in message


def test_delete_uses_the_paired_management_connection_and_short_name(registry, server, monkeypatch, tmp_path):
    ssh = {"url": "http://127.0.0.1:18791/mcp", "ssh": "hub-2", "credential_file": str(tmp_path / "token.json")}
    enroll(registry, "hub-admin", ssh, management=True, monkeypatch=monkeypatch)
    seen = {}

    def lifecycle(request):
        seen.update(vars(request))
        return {"operation_id": "op", "connection": request.connection}
    monkeypatch.setattr("contitext.lifecycle_cli.run", lifecycle)
    result = run(registry, "delete", "notes", "--confirm", "notes")
    assert seen["connection"] == "hub-admin" and seen["reference"] == "personal/notes" and seen["typed"] == "notes"
    assert result["notice"] == "Using hub-admin, the management connection for hub"
    lines = seen["describe"]({"members": [{"principal_id": PRINCIPAL}, {"principal_id": "other"}]})
    assert lines[0] == "This moves hub · notes (Notes) to the trash."
    assert "1 other member lose access too." in lines[1] and "contitext project restore notes" in lines[2]


def test_confirmation_accepts_the_name_people_typed():
    from contitext.lifecycle_cli import LifecycleCLIError, confirm_exact
    assert confirm_exact("personal/notes", "notes", typed="notes") == "personal/notes"
    assert confirm_exact("personal/notes", "personal/notes", typed="notes") == "personal/notes"
    with pytest.raises(LifecycleCLIError, match="must repeat the project name notes"):
        confirm_exact("personal/notes", "plans", typed="notes")


def pair_management(registry, tmp_path, monkeypatch):
    credential = str(tmp_path / "token.json")
    enroll(registry, "hub-admin", {"url": "http://127.0.0.1:18791/mcp", "ssh": "hub-2", "credential_file": credential},
           management=True, monkeypatch=monkeypatch)
    enroll(registry, "cloud-admin", {"url": "https://api.example.com/mcp", "credential_file": credential},
           instance=OTHER_INSTANCE, management=True, monkeypatch=monkeypatch)


def test_import_and_copy_without_management_stop_before_anything_starts(registry, server, monkeypatch, tmp_path):
    package = tmp_path / "notes.ctxpkg"
    package.write_bytes(b"")
    monkeypatch.setattr("contitext.package_cli.verify_package",
                        lambda path: {"manifest": {"source": {"reference": "old/notes"}}})
    started = []
    monkeypatch.setattr("contitext.package_cli.run", lambda request: started.append(request.action) or {})
    with pytest.raises(ResolutionError, match="^Importing needs management rights; hub is an agent connection"):
        run(registry, "import", str(package), "--as", "restored", "--dry-run")
    with pytest.raises(ResolutionError, match="^Copying needs management rights; cloud is an agent connection"):
        run(registry, "copy", "notes", "--to", "cloud")
    assert started == []  # Nothing was exported or imported, so no import state was saved.


def test_import_reads_the_0_12_to_spelling_as_the_new_name(registry, server, monkeypatch, capsys, tmp_path):
    pair_management(registry, tmp_path, monkeypatch)
    package = tmp_path / "notes.ctxpkg"
    package.write_bytes(b"")
    monkeypatch.setattr("contitext.package_cli.verify_package",
                        lambda path: {"manifest": {"source": {"reference": "old/notes"}}})
    seen = {}
    monkeypatch.setattr("contitext.package_cli.run", lambda request: seen.update(vars(request)) or {"imports": []})
    run(registry, "import", str(package), "--to", "personal/restored")
    assert seen["destination"] == "personal/restored" and seen["connection"] == "hub"
    assert "`--to personal/restored` is now `--as personal/restored`" in capsys.readouterr().err
    run(registry, "import", str(package), "--to", "cloud")
    assert seen["destination"] == "personal/notes" and seen["connection"] == "cloud"


def test_copy_exports_then_imports_under_the_same_short_name(registry, server, monkeypatch, tmp_path):
    pair_management(registry, tmp_path, monkeypatch)
    steps = []

    def portability(request):
        steps.append((request.action, request.connection, getattr(request, "project_id", None) or request.destination))
        if request.action == "package":
            request.output.write_bytes(b"package")
            return {"packages": [{"path": str(request.output), "manifest": {"events": {"count": 12}}}]}
        assert request.packages[0].read_bytes() == b"package"
        return {"imports": [{"state": "completed", "project_id": request.destination}]}
    monkeypatch.setattr("contitext.package_cli.run", portability)
    result = run(registry, "copy", "notes", "--to", "cloud")
    assert steps == [("package", "hub", "personal/notes"), ("import", "cloud", "personal/notes")]
    assert result["copied"] is True and result["from"] == "hub · personal/notes" and result["to"] == "cloud · personal/notes"
    assert result["events"] == 12
    with pytest.raises(ResolutionError, match="different connection"):
        run(registry, "copy", "notes", "--to", "hub")


def test_old_spellings_say_what_to_type(capsys):
    assert cli.rewrite(["project", "package", "notes", "--output", "x"]) == ["project", "export", "notes", "--output", "x"]
    assert cli.rewrite(["project", "trash", "list"]) == ["project", "trash"]
    assert "is now `contitext project trash`" in capsys.readouterr().err
    with pytest.raises(SystemExit, match="project rename PROJECT"):
        cli.rewrite(["project", "update", "notes", "--name", "N"])


def test_project_help_lists_the_spec_actions(capsys):
    with pytest.raises(SystemExit):
        cli.main(["project", "--help"])
    listed = capsys.readouterr().out
    for action in ("list", "show", "create", "archive", "unarchive", "delete", "restore", "purge", "trash",
                   "copy", "export", "import", "verify"):
        # Python 3.11 puts a long action name on its own line before its help.
        assert re.search(rf"^    {action}(?: |$)", listed, re.M), action
    assert "package" not in listed and "update" not in listed


def test_rename_sends_the_new_name_through_the_management_connection(registry, server, monkeypatch, tmp_path):
    ssh = {"url": "http://127.0.0.1:18791/mcp", "ssh": "hub-2", "credential_file": str(tmp_path / "token.json")}
    enroll(registry, "hub-admin", ssh, management=True, monkeypatch=monkeypatch)
    sent = []

    def request(self, method, path, *, params=None, body=None):
        sent.append((method, path, body))
        return {"project_id": "personal/notes", "display_name": body["display_name"],
                "previous_display_name": "Notes", "changed": True}
    monkeypatch.setattr("contitext.lifecycle_cli.Remote.request", request)
    result = run(registry, "rename", "notes", "Field notes")
    assert sent == [("PUT", "/v1/management/projects/personal/notes/name", {"display_name": "Field notes"})]
    assert result["connection"] == "hub" and result["notice"] == "Using hub-admin, the management connection for hub"
    with pytest.raises(ResolutionError, match="one non-blank line"):
        run(registry, "rename", "notes", "  ")
    from contitext.cli_output import render
    lines = render(cli.build_parser().parse_args(["project", "rename", "notes", "x"]), result)
    assert lines[0] == "Renamed hub · notes: Notes → Field notes"
