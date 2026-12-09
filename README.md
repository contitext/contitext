# Contitext

Shared project context for AI agents. Decisions, open questions, checkpoints and
handoffs live in one place, so the next conversation, or another agent, picks up
where the last one stopped.

- Works with Claude Code, Codex, Cursor, Gemini CLI, Hermes and OpenClaw.
- One project can be used from many agents and computers, and shared with other people.
- Use [Contitext Cloud](https://app.contitext.com) or run your own server.

## Start with Contitext Cloud

1. Sign in at [app.contitext.com](https://app.contitext.com) and create a
   **context** token on the Tokens page. Save it to a file.
2. Install and connect this computer:

   ```sh
   pipx install contitext
   contitext connection add cloud --cloud --token-file ~/cloud.token
   rm ~/cloud.token
   contitext agents install
   ```

3. Restart your agents and, in a conversation:

   ```text
   contitext: create my-project
   contitext: use my-project
   ```

From then on the agent reads the project's latest handoff when a session starts.
It records decisions and checkpoints as it works, and writes a handoff before it
stops.

Agents that support remote MCP servers can also connect directly to
`https://api.contitext.com/mcp`, with the header `Authorization: Bearer TOKEN`.

## Chat commands

Agents recognize these at the start of a line:

| Command | Does |
| --- | --- |
| `contitext: list` | Your projects |
| `contitext: create NAME` | Create a project |
| `contitext: use NAME` | Work on a project in this conversation |
| `contitext: status` | The current project and its latest handoff |
| `contitext: search WORDS` | Search the project's context |
| `contitext: record note\|decision\|question\|checkpoint TEXT` | Record an entry |
| `contitext: checkpoint TEXT` | Record a checkpoint |
| `contitext: handoff SUMMARY` | Write a handoff now |

## Terminal

```sh
contitext project list | create | archive | unarchive | delete | restore | rename | export | import
contitext context show | log | search | record | handoff PROJECT ...
contitext share list | add | remove | leave PROJECT ...
contitext token list | create | revoke
contitext connection add | list | default | check | remove
contitext agents install | status | remove
```

Run any command with `--help` for details and add `--json` for machine-readable
output.

Agents use a **context** token: it can read and write context and create
projects. Sharing, deleting, tokens and imports need a **manage** token. Add one
for yourself with `contitext connection add NAME --manage-token-file FILE`, and
never give it to an agent.

Deleted projects go to the trash for 30 days and can be restored until then.

## Run your own server

A server is one container plus PostgreSQL. See [docs/self-hosting.md](docs/self-hosting.md).

```sh
docker compose up -d      # compose.yaml in this repository
```

## More

- [Self-hosting](docs/self-hosting.md)
- [HTTP API and MCP tools](docs/api.md)
- [Agent instructions](src/contitext/agent_protocol.md), as installed into agents
- [Releasing](docs/releasing.md)

Licensed under Apache-2.0.
