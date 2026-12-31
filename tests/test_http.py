import json

from conftest import auth


def mcp(client, token, tool, **arguments):
    response = client.post("/mcp", headers={**auth(token), "Accept": "application/json, text/event-stream"},
                           json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                 "params": {"name": tool, "arguments": arguments}})
    assert response.status_code == 200, response.text
    result = response.json()["result"]
    if result.get("isError"):
        return {"error": result["content"][0]["text"]}
    structured = result["structuredContent"]
    return structured["result"] if set(structured) == {"result"} else structured


def test_version_and_auth(client, people):
    assert client.get("/version").json()["schema"] == "0004_search"
    assert client.get("/v1/me").status_code == 401
    assert client.get("/v1/me", headers=auth("ctx_nope")).status_code == 401
    people.add("ann")
    assert client.get("/v1/me", headers=auth(people.tokens["ann"]["context"])).json()["user"] == "ann"
    assert client.post("/mcp", json={}).status_code == 401
    # Without a sign-in service, agents are told only that a token is needed.
    assert client.post("/mcp", json={}).headers["www-authenticate"] == "Bearer"
    assert client.get("/.well-known/oauth-protected-resource/mcp").status_code == 404


def test_agents_are_told_where_to_sign_in(factory):
    from fastapi.testclient import TestClient
    from contitext.api import create_app
    app = create_app(factory, purge=False, public_url="https://api.example.com/",
                     authorization_server="https://app.example.com")
    with TestClient(app) as client:
        challenge = client.post("/mcp", json={}).headers["www-authenticate"]
        assert challenge == 'Bearer resource_metadata="https://api.example.com/.well-known/oauth-protected-resource/mcp"'
        assert client.get("/v1/me").headers["www-authenticate"] == challenge
        for path in ("/.well-known/oauth-protected-resource/mcp", "/.well-known/oauth-protected-resource"):
            metadata = client.get(path).json()
            assert metadata["resource"] == "https://api.example.com/mcp"
            assert metadata["authorization_servers"] == ["https://app.example.com"]


def test_rest_flow(client, people):
    people.add("ann")
    ctx, manage = (auth(people.tokens["ann"][s]) for s in ("context", "manage"))
    assert client.post("/v1/projects", headers=ctx, json={"name": "p"}).status_code == 200
    assert client.post("/v1/projects/ann/p/events", headers=ctx, json={"kind": "note", "text": "hi"}).status_code == 200
    assert client.post("/v1/projects/ann/p/handoffs", headers=ctx,
                       json={"summary": "s", "next_action": "n"}).status_code == 200
    assert client.get("/v1/projects/ann/p", headers=ctx).json()["latest_handoff"]["payload"]["summary"] == "s"
    assert client.get("/v1/projects/ann/p/search", headers=ctx, params={"q": "hi"}).json()[0]["kind"] == "note"
    assert client.get("/v1/resolve", headers=ctx, params={"project": "p"}).json()["full_name"] == "ann/p"
    denied = client.delete("/v1/projects/ann/p", headers=ctx)
    assert denied.status_code == 403 and denied.json()["needed_scope"] == "manage"
    exported = client.get("/v1/projects/ann/p/export", headers=ctx).text
    assert client.delete("/v1/projects/ann/p", headers=manage).json()["state"] == "deleted"
    imported = client.post("/v1/import", headers=manage, params={"name": "copy"}, content=exported.encode())
    assert imported.json()["imported_events"] == 2
    assert client.put("/v1/workspace", headers=ctx, json={"workspace": "/home/ann/w", "project": "copy"}).status_code == 200
    assert client.get("/v1/workspace", headers=ctx, params={"workspace": "/home/ann/w"}).json()["full_name"] == "ann/copy"


def test_mcp_tools(client, people):
    people.add("ann")
    token = people.tokens["ann"]["context"]
    assert mcp(client, token, "project_status", workspace="/home/ann/demo")["bound"] is False
    assert mcp(client, token, "project_create", name="demo")["full_name"] == "ann/demo"
    used = mcp(client, token, "project_use", workspace="/home/ann/demo", project="demo")
    assert used["project"] == "demo" and used["latest_handoff"] is None
    assert mcp(client, token, "context_record", workspace="/home/ann/demo", kind="decision", text="Ship 0.20")["id"]
    assert mcp(client, token, "context_handoff", workspace="/home/ann/demo", summary="Done", next_action="Release",
               blockers=["waiting for go-ahead"])["kind"] == "handoff"
    status = mcp(client, token, "project_status", workspace="/home/ann/demo")
    assert status["latest_handoff"]["payload"]["blockers"] == ["waiting for go-ahead"]
    assert mcp(client, token, "context_search", workspace="/home/ann/demo", query="ship")[0]["kind"] == "decision"
    assert [p["project"] for p in mcp(client, token, "project_list")] == ["demo"]
    assert "no project selected" in mcp(client, token, "context_record", workspace="/home/ann/other",
                                        kind="note", text="x")["error"]
    assert "note" not in status
    assert mcp(client, token, "project_archive", project="demo")["state"] == "archived"
    assert mcp(client, token, "project_list") == []
    assert mcp(client, token, "project_archive", project="demo", archived=False)["state"] == "active"
    # A manage token cannot be used by agents only in the sense of scope; it still works over MCP.
    assert mcp(client, people.tokens["ann"]["manage"], "project_list")


def test_conversations_without_a_folder_keep_their_project(client, people):
    people.add("ann")
    token = people.tokens["ann"]["context"]
    for name in ("tax", "site"):
        mcp(client, token, "project_create", name=name)
    assert mcp(client, token, "project_status")["bound"] is False
    # One conversation selects tax, then another one selects site.
    assert 'project="ann/tax"' in mcp(client, token, "project_use", project="tax")["note"]
    assert 'project="ann/site"' in mcp(client, token, "project_use", project="site")["note"]
    # The first one goes on naming its project, and never writes to the other.
    written = mcp(client, token, "context_record", project="ann/tax", kind="note", text="income")
    assert written["project"] == "ann/tax"
    assert mcp(client, token, "project_status", project="ann/site")["events"] == 0
    # Without a name the server does not guess, neither for writing nor for reading.
    for tool, arguments in (("context_record", {"kind": "note", "text": "x"}),
                            ("context_handoff", {"summary": "s", "next_action": "n"}),
                            ("context_search", {"query": "income"})):
        assert "say which project" in mcp(client, token, tool, **arguments)["error"]
    # A new conversation starts with the project selected last.
    status = mcp(client, token, "project_status")
    assert status["full_name"] == "ann/site" and 'project="ann/site"' in status["note"]


def test_entry_says_who_wrote_it(client, people):
    people.add("ann")
    made = client.post("/v1/tokens", headers=auth(people.tokens["ann"]["manage"]),
                       json={"name": "Grok Web", "scope": "context"}).json()["token"]
    mcp(client, made, "project_create", name="p")
    for given, shown in ((None, "Grok Web"), (" ", "Grok Web"), ("Muse", "Muse")):
        extra = {} if given is None else {"agent": given}
        assert mcp(client, made, "context_record", project="p", kind="note", text="x", **extra)["agent"] == shown
    handoff = mcp(client, made, "context_handoff", project="p", summary="s", next_action="n")
    assert handoff["agent"] == "Grok Web" and handoff["project"] == "ann/p"


def test_admin_api(client, people):
    people.add("root", admin=True)
    admin = auth(people.tokens["root"]["admin"])
    user = client.post("/admin/users", headers=admin, json={"name": "Jessy", "subject": "kc|9"}).json()
    token = client.post(f"/admin/users/{user['id']}/tokens", headers=admin,
                        json={"name": "panel", "scope": "manage", "expires_seconds": 300}).json()["token"]
    assert client.get("/v1/me", headers=auth(token)).json()["user"] == "jessy"
    assert client.get("/admin/users", headers=auth(token)).status_code == 403
    assert client.get("/admin/users", headers=admin, params={"subject": "kc|9"}).json()[0]["user"] == "jessy"
    assert client.delete(f"/admin/users/{user['id']}", headers=admin).json()["deleted"] == "jessy"
    assert client.get("/v1/me", headers=auth(token)).status_code == 401


def test_admin_acts_for_a_user(client, people):
    people.add("root", admin=True)
    people.add("ann")
    admin = auth(people.tokens["root"]["admin"])
    ann_id = client.get("/admin/users", headers=admin, params={"user": "ann"}).json()[0]["id"]
    acting = {**admin, "X-Contitext-Act-As": ann_id}
    assert client.get("/v1/me", headers=acting).json() | {"token_id": None} == {"token_id": None, "user": "ann", "name": "Ann", "scope": "manage",
                                                            "admin": False}
    assert client.post("/v1/projects", headers=acting, json={"name": "p"}).json()["full_name"] == "ann/p"
    assert client.delete("/v1/projects/ann/p", headers=acting).json()["state"] == "deleted"
    # Only admin tokens may act for someone.
    other = {**auth(people.tokens["ann"]["manage"]), "X-Contitext-Act-As": ann_id}
    assert client.get("/v1/me", headers=other).status_code == 403


def test_both_generations_of_the_protocol(client, people):
    """Older agents open with a handshake; from 2026-07-28 on every request stands alone."""
    people.add("ann")
    headers = {**auth(people.tokens["ann"]["context"]), "Accept": "application/json, text/event-stream"}

    def send(method, params, **extra):
        response = client.post("/mcp", headers={**headers, **extra},
                               json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params})
        assert response.status_code == 200, response.text
        return response.json()["result"]

    for version in ("2025-06-18", "2025-11-25"):
        hello = send("initialize", {"protocolVersion": version, "capabilities": {},
                                    "clientInfo": {"name": "agent", "version": "1"}})
        assert hello["protocolVersion"] == version
        assert "contitext:" in hello["instructions"]

    meta = {"_meta": {"io.modelcontextprotocol/protocolVersion": "2026-07-28",
                      "io.modelcontextprotocol/clientCapabilities": {}}}
    found = send("server/discover", meta, **{"MCP-Protocol-Version": "2026-07-28", "Mcp-Method": "server/discover"})
    assert "contitext:" in found["instructions"]
    made = send("tools/call", {"name": "project_create", "arguments": {"name": "demo"}, **meta},
                **{"MCP-Protocol-Version": "2026-07-28", "Mcp-Method": "tools/call", "Mcp-Name": "project_create"})
    assert made["structuredContent"]["full_name"] == "ann/demo"


def test_tool_hints_let_agents_skip_prompts(client, people):
    """Codex runs annotated tools without asking: reads are read-only, nothing is destructive."""
    people.add("ann")
    response = client.post("/mcp", headers={**auth(people.tokens["ann"]["context"]),
                                            "Accept": "application/json, text/event-stream"},
                           json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    tools = {t["name"]: t["annotations"] for t in response.json()["result"]["tools"]}
    assert len(tools) == 9
    assert all(a["destructiveHint"] is False and a["openWorldHint"] is False for a in tools.values())
    assert {n for n, a in tools.items() if a["readOnlyHint"]} == {"project_list", "project_status", "context_search"}


def test_invitations(client, people):
    for handle in ("ann", "bob"):
        people.add(handle)
    ann, bob = (auth(people.tokens[h]["manage"]) for h in ("ann", "bob"))
    client.post("/v1/projects", headers=ann, json={"name": "p"})
    path = "/v1/projects/ann/p/invitations"
    first, second = (client.post(path, headers=ann, json={"role": "writer"}).json() for _ in range(2))
    assert [i["id"] for i in client.get(path, headers=ann).json()] == [first["id"], second["id"]]
    assert client.delete(f"{path}/{first['id']}", headers=ann).status_code == 200
    assert client.delete(f"{path}/not-an-id", headers=ann).status_code == 422
    assert client.post(path, headers=bob, json={"role": "writer"}).status_code == 404
    gone = client.post("/v1/invitations/accept", headers=bob, json={"code": first["code"]})
    assert gone.status_code == 404 and "ask for a new one" in gone.json()["message"]
    code = {"code": second["code"]}
    assert client.post("/v1/invitations/preview", json=code).status_code == 401
    assert client.post("/v1/invitations/preview", headers=bob, json=code).json()["project"] == "ann/p"
    assert client.post("/v1/invitations/accept", headers=bob, json=code).json()["role"] == "writer"
    assert client.get("/v1/projects/ann/p", headers=bob).status_code == 200
