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
    assert client.get("/version").json()["schema"] == "0003_invitations"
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
    # No folder: the project is remembered for the connection.
    assert mcp(client, token, "project_status")["bound"] is False
    assert mcp(client, token, "project_use", project="demo")["project"] == "demo"
    assert mcp(client, token, "context_record", kind="note", text="from a phone")["id"]
    assert mcp(client, token, "project_status")["full_name"] == "ann/demo"
    assert mcp(client, token, "project_archive", project="demo")["state"] == "archived"
    assert mcp(client, token, "project_list") == []
    assert mcp(client, token, "project_archive", project="demo", archived=False)["state"] == "active"
    # A manage token cannot be used by agents only in the sense of scope; it still works over MCP.
    assert mcp(client, people.tokens["ann"]["manage"], "project_list")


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


def test_tool_hints_let_agents_skip_prompts(client, people):
    """Codex runs annotated tools without asking: reads are read-only, nothing is destructive."""
    people.add("ann")
    response = client.post("/mcp", headers={**auth(people.tokens["ann"]["context"]),
                                            "Accept": "application/json, text/event-stream"},
                           json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    tools = {t["name"]: t["annotations"] for t in response.json()["result"]["tools"]}
    assert len(tools) == 8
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
