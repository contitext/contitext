"""Self-hosted deployment shape: owner role prepares, runtime role serves."""
from __future__ import annotations

import argparse
import hashlib
import json
from urllib.parse import urlsplit, urlunsplit

import pytest
from sqlalchemy import create_engine, select, text

from contitext.credentials import DatabaseTokenStore
from contitext.database_roles import require_runtime_role
from contitext.db import create_session_factory
from contitext.models import Principal
from contitext.remote import RemoteSettings, RemoteVerifier
from contitext.server_setup import AGENT_OPERATIONS, SetupError, configuration, install, prepare


def runtime_url(owner_url: str, password: str) -> str:
    parts = urlsplit(owner_url)
    netloc = f"contitext_runtime:{password}@{parts.hostname}:{parts.port}"
    return urlunsplit((parts.scheme, netloc, parts.path, "", ""))


def test_configuration_is_loopback_database_only_and_classifies_the_owner():
    values, summary, token = configuration(user="Jessy", project="notes")
    assert "CONTITEXT_AUTH_TOKENS" not in values and "CONTITEXT_AUTH_MODE" not in values
    assert values["CONTITEXT_RESOURCE_URL"] == "http://127.0.0.1:18791/mcp"
    assert values["CONTITEXT_ALLOWED_HOSTS"] == "127.0.0.1:18791"
    assert values["CONTITEXT_OWNER_DATABASE_URL"] != values["CONTITEXT_RUNTIME_DATABASE_URL"]
    seed = json.loads(values["CONTITEXT_SEED_JSON"])
    assert seed["principals"][0]["actor_kind"] == "human"
    credential = seed["credentials"][0]
    assert credential["token_sha256"] == hashlib.sha256(token.encode()).hexdigest()
    assert credential["resource"] == values["CONTITEXT_RESOURCE_URL"] and credential["workspaces"] == ["personal"]
    assert token.startswith("ctx_") and token not in "".join(values.values())
    assert summary["project_reference"] == "personal/notes"
    https, _, _ = configuration(url="https://hub.example.ts.net/mcp")
    assert https["CONTITEXT_ALLOWED_HOSTS"] == "127.0.0.1:18791,hub.example.ts.net"
    for url in ("http://hub.example.ts.net/mcp", "https://hub.example.ts.net/other"):
        with pytest.raises(SetupError):
            configuration(url=url)


def test_prepare_provisions_runtime_role_and_seeds_once(test_database_url, postgres_available):
    engine = create_engine(test_database_url)
    with engine.begin() as connection:
        connection.execute(text("DROP SCHEMA public CASCADE"))
        connection.execute(text("CREATE SCHEMA public"))
    engine.dispose()
    values, summary, token = configuration(user="Jessy")
    environ = {"DATABASE_URL": test_database_url,
               "CONTITEXT_RUNTIME_DATABASE_URL": runtime_url(test_database_url, "runtime-test-only"),
               "CONTITEXT_SEED_JSON": values["CONTITEXT_SEED_JSON"]}
    first = prepare(environ)
    assert first["runtime_role"] == "contitext_runtime" and first["seeded"]["principals"] == 1
    # Repeating on every start changes nothing and keeps the role usable.
    assert prepare(environ)["seeded"] == {"projects": 0, "principals": 0, "acls": 0}
    runtime = create_engine(environ["CONTITEXT_RUNTIME_DATABASE_URL"])
    try:
        require_runtime_role(runtime)
        factory = create_session_factory(runtime)
        identity = DatabaseTokenStore(factory, resource=summary["url"]).resolve(token)
        assert str(identity.principal_id) == summary["principal_id"]
        # The initial credential is accepted by the HTTP service it is bound to.
        verifier = RemoteVerifier(factory, RemoteSettings(resource_url=summary["url"]), None)
        access = verifier.database_token(token)
        assert access is not None and access.subject == summary["principal_id"]
        assert sorted(access.identity.operations) == AGENT_OPERATIONS
        assert RemoteVerifier(factory, RemoteSettings(resource_url="https://other.example/mcp"), None).database_token(token) is None
        with factory() as session:
            assert session.scalar(select(Principal.actor_kind).where(Principal.id == identity.principal_id)) == "human"
    finally:
        runtime.dispose()


def test_install_writes_private_configuration_and_agent_profile(tmp_path):
    for name in ("compose.yaml", "Dockerfile"):
        (tmp_path / name).write_text("")
    args = argparse.Namespace(directory=tmp_path, workspace="personal", project="welcome", name=None,
                              user="Jessy", port=18900, url=None, no_start=True, verbose=False)
    summary = install(args)
    profile = json.loads((tmp_path / "agent-connection.json").read_text())
    credential = json.loads((tmp_path / "agent-credential.json").read_text())
    assert profile == {"url": "http://127.0.0.1:18900/mcp", "credential_file": str(tmp_path / "agent-credential.json")}
    assert credential["token"] not in (tmp_path / ".env").read_text()
    for name in (".env", "agent-connection.json", "agent-credential.json"):
        assert (tmp_path / name).stat().st_mode & 0o777 == 0o600
    assert summary["agent_profile"] == str(tmp_path / "agent-connection.json") and summary["started"] is False
    with pytest.raises(SetupError, match="already exists"):
        install(args)
