# HTTP API and MCP tools

Every request needs `Authorization: Bearer TOKEN`. Errors are JSON:
`{"error": CODE, "message": TEXT}`, with status 401 (no or bad token), 403 (not
allowed), 404, 409 (conflict) or 422 (invalid).

## Tokens and permissions

| Scope | Can |
| --- | --- |
| `context` | List, create and archive projects; read and write context; select the project a folder works on. For agents. |
| `manage` | Everything `context` can, plus rename, share, delete, restore, import, tokens and deleting the account. For people. |
| `admin` | `/admin` only: create, find and delete users and issue their tokens. Only for admin users. |

A token can be limited to some projects and can expire.

Project roles:

| Role | Can |
| --- | --- |
| reader | read |
| writer | read and write |
| owner | everything, including sharing, archiving and deleting |

## Project references

Your own projects are `NAME`; projects others shared with you are `OWNER/NAME`.
A short name means your own project. If you own none by that name, it means the
one shared project with that name. If several shared projects have that name,
the request fails with 409 and lists the choices. API paths always use the full
`/v1/projects/OWNER/NAME`; `GET /v1/resolve?project=REF` turns a short name into
the full one.

## MCP

Streamable HTTP at `/mcp` (stateless, JSON responses). Tools:

| Tool | Arguments |
| --- | --- |
| `project_list` | `include_archived` |
| `project_create` | `name`, `display_name` |
| `project_use` | `project`, `workspace`, `session_id` |
| `project_archive` | `project`, `archived` (default true; false unarchives) |
| `project_status` | `workspace` or `project` |
| `context_search` | `query` (words, or an entry's id), `workspace` or `project`, optional `kinds`, `since`, `replaced`, `limit` (default 10) |
| `context_record` | `kind` (note, decision, question, checkpoint), `text`, `workspace` or `project`, optional `replaces` (ids), `details`, `idempotency_key` |
| `context_replace` | `entry`, `replaces` (ids), `workspace` or `project` |
| `context_handoff` | `summary`, `next_action`, `workspace` or `project`, optional `completed`, `current`, `blockers` (lists), `idempotency_key` |

A project is selected per folder. The agent passes the absolute path of the folder
it works in as `workspace`; `project_use` remembers the project for that folder on
the server, so every agent, conversation and terminal in the folder shares it.

An agent with no folder, such as a web or phone app, leaves `workspace` out. Its
conversations may work on different projects, and the server cannot tell them
apart, so `context_search`, `context_record` and `context_handoff` then need
`project`; without it they are refused. `project_use` and `project_status` answer
with a `note` that says which project to pass from then on. `project_status`
without `project` returns the one selected last with this connection (its token),
which is where a new conversation starts.

An entry written over MCP without `agent` gets the name of its connection.
`context_record` and `context_handoff` answer with the full name of the `project`
they wrote to.

The server's MCP instructions teach agents the chat commands, so nothing is
installed into the agent.

### What agents read

Over MCP, `project_use` and `project_status` answer with at most about 10,000
characters: the latest handoff, then the start of what happened since, of the latest
decisions and of the open questions. An entry marked `shortened` is only its start;
`context_search` with its id as `query` gives all of it. The HTTP API always returns
whole entries.

### Search

An entry is found when it has any of the words; the more of them it has, and the
shorter it is, the higher it ranks. English words match in all their forms, and
Chinese, Japanese and Korean work without spaces. Search finds words, not meanings,
and does not translate, so the tool tells agents to search in all the project's
languages at once, and again with other words. It needs no AI model or key.

### Replaced entries

When a decision changes, the new entry names the one it `replaces`. The old one stays
in the timeline, marked `replaced_by`, but no longer comes up in the project's context
or in searches (unless `replaced` is true). An answer replaces its question the same
way. When a decision is recorded, the answer lists `similar_decisions`; the agent then
says with `context_replace` whether the new one replaces any of them. The server never
decides this by itself.

### Signing in

When the server is configured with `CONTITEXT_PUBLIC_URL` and
`CONTITEXT_AUTHORIZATION_SERVER`, a request without a valid token gets
`401` with `WWW-Authenticate: Bearer resource_metadata="…/.well-known/oauth-protected-resource/mcp"`,
and that document names the sign-in service (MCP authorization, RFC 9728).
Contitext Cloud's panel is that service: agents register themselves (RFC 7591),
the person signs in and clicks Allow, and the agent receives a `context` token
(OAuth 2.1 with PKCE). `contitext login` does the same and asks for `manage`.
Tokens issued this way are ordinary tokens: listed and revocable like any other.

## HTTP

| Method and path | Scope | Does |
| --- | --- | --- |
| `GET /version`, `GET /health` | none | Version and schema; liveness |
| `GET /v1/me` | context | Who the token belongs to |
| `DELETE /v1/account` `{"confirm": USER}` | manage | Erase the account, its projects and tokens |
| `GET/POST /v1/tokens`, `PATCH/DELETE /v1/tokens/{id}` | manage | List, create (`name`, `scope`, `projects`, `expires_days`), rename (`name`), revoke |
| `GET /v1/resolve?project=REF` | context | Full reference of a project |
| `GET /v1/projects?archived=&trash=` | context | Projects you can use |
| `POST /v1/projects` `{"name", "display_name"}` | context | Create |
| `POST /v1/import?name=` (JSON Lines body) | manage | Import an export as a new project |
| `GET/PATCH/DELETE /v1/projects/{o}/{n}` | context / manage / manage | Status; rename (`display_name`); move to trash |
| `POST …/archive`, `…/unarchive` | context, owner | Archive is read-only and reversible |
| `POST …/restore` | manage, owner | Bring back from the trash |
| `GET …/events?limit=&before=&kind=` | context | Entries, newest first |
| `POST …/events` `{"kind", "text", "details", "replaces"}` | context, writer | Record an entry; a decision's answer lists `similar_decisions` |
| `PUT …/events/{id}/replaces` `{"replaces"}` | context, writer | The older entries this one replaces; `[]` undoes it |
| `POST …/handoffs` `{"summary", "next_action", "completed", "current", "blockers"}` | context, writer | Write a handoff |
| `GET …/search?q=&limit=&kind=&since=&replaced=` | context | Entries that have any of the words, the most relevant first |
| `GET …/members`, `PUT/DELETE …/members/{user}` `{"role"}` | manage, owner | Sharing; deleting yourself leaves the project |
| `GET/POST …/invitations` `{"role"}`, `DELETE …/invitations/{id}` | manage, owner | Invitations not used yet; create one (its `code` is only shown then); cancel |
| `POST /v1/invitations/preview`, `…/accept` `{"code"}` | manage | What an invitation leads to; join the project. A code works for one person, for 7 days |
| `GET …/export` | context | JSON Lines: a header line, then one entry per line |
| `GET /v1/workspace?workspace=PATH`, `PUT /v1/workspace` `{"workspace", "project", "session_id"}` | context | The folder's project and context; select one |

`/admin/users` (GET with `subject=` or `user=`, POST), `/admin/users/{id}/tokens`
(POST) and `DELETE /admin/users/{id}` need an admin token. An admin token can also
act for a user with the header `X-Contitext-Act-As: USER_ID`: the request runs as
that user with manage scope. The Cloud panel works this way.
