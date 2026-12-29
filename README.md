# Contitext

Shared project context for AI agents. Decisions, open questions, checkpoints and
handoffs live in one place, so the next conversation, or another agent, picks up
where the last one stopped.

- Works with any agent that can add a remote MCP server; tested with Claude Code, Codex, Hermes, Grok Build and Grok Bot, and with the chat apps Muse, Claude, ChatGPT and Grok.
- One project can be used from many agents and computers, and shared with other people.
- Use [Contitext Cloud](https://app.contitext.com) or run your own server.

## Terms

| Term | What it is |
| --- | --- |
| **Server** (Core, in code) | Stores users, projects and context, and checks who may do what. Agents and the CLI talk to it. Self-hosting means running it: `contitext server run`, or the `ghcr.io/contitext/contitext` image. |
| **CLI** | The `contitext` command in a terminal. Agents do not need it: they talk to the server directly over MCP. |
| **Connection** | The link from one agent or CLI on one computer to one server. Its credential is a **token**; revoking the token ends the connection. |
| **Contitext Cloud** | The server we host at contitext.com, with a web panel and GitHub or Google sign-in. |

## Start with Contitext Cloud

Add Contitext to your agent once. The first time the agent uses it, your
browser opens: sign in with GitHub or Google, click **Allow**, and the agent is
connected. There is nothing to install and no token to copy.

`https://api.contitext.com` below is Contitext Cloud, the server we host. If you
[run your own server](#run-your-own-server), use its address instead, for example
`https://contitext.example.com/mcp`, and a token instead of the browser: see
[Self-hosting](docs/self-hosting.md#connect-agents-and-terminals).

| Agent | Add it |
| --- | --- |
| Claude Code | `claude mcp add --transport http --scope user contitext https://api.contitext.com/mcp`, then `claude mcp login contitext` |
| Codex | `codex mcp add contitext --url https://api.contitext.com/mcp` |
| Hermes | `hermes mcp add contitext --url https://api.contitext.com/mcp --auth oauth` |
| Grok Build | `grok mcp add --transport http contitext https://api.contitext.com/mcp`, then `grok mcp login contitext` |
| Grok Bot | In the app: [Connect apps](docs/agent-setup.md#grok-bot) |
| Muse, Claude, ChatGPT, Grok | In the phone app or browser: [the guides](https://contitext.com/guides/) |
| Any other | Ask it: *Add the remote MCP server https://api.contitext.com/mcp, named contitext (HTTP transport, sign in with OAuth).* |

On a remote computer, or if something does not work, see
[Connect your agents](docs/agent-setup.md).

Then, in a conversation:

```text
contitext: create my-project
contitext: use my-project
```

From then on the agent records decisions and checkpoints as it works, and
writes a handoff before it stops. The next conversation in the same folder, in any
agent, picks up from that handoff; in another folder, start with
`contitext: use my-project`. In a chat app, each conversation has its own project,
so start each one with `use`.

## Commands

The same commands work in a conversation, as `contitext: COMMAND`, and in a
terminal, as `contitext COMMAND`:

| Command | Does |
| --- | --- |
| `help` | List the commands (chat) |
| `list` | Your projects |
| `create NAME` | Create a project |
| `use NAME` | Work on a project in this folder: every agent and the terminal in it share the choice |
| `status` | The current project and its latest handoff |
| `search WORDS` | Search the project's context |
| `record note\|decision\|question\|checkpoint TEXT` | Record an entry |
| `checkpoint TEXT` | Record a checkpoint |
| `handoff SUMMARY` | Write a handoff (the terminal also needs `--next ACTION`) |
| `archive NAME`, `unarchive NAME` | Make a project read-only and hidden, or writable again |

Deleting, restoring, exporting, sharing and tokens are for you, not agents: in
the [Cloud panel](https://app.contitext.com), or in a terminal.

## Terminal

```sh
pipx install contitext      # needs Python 3.11 to 3.15
contitext login             # Contitext Cloud: shows a code to enter in any browser
contitext use my-project
contitext status
```

For your own server, sign in with
`contitext login https://contitext.example.com --token-file manage.token`. More on
installing, signing in and upgrading: [The terminal](docs/agent-setup.md#the-terminal-optional).

Besides the commands above: `log`, `delete`, `restore`, `rename`, `export`,
`import`, `share list|add|remove|leave`, `token list|create|rename|revoke`,
`account show|delete`, `connections` and `logout`. Run any of them with
`--help`, and add `--json` for machine-readable output.

Deleted projects go to the trash for 30 days and can be restored until then.

## Run your own server

A server is one container plus PostgreSQL. See [docs/self-hosting.md](docs/self-hosting.md).

```sh
docker compose up -d      # compose.yaml in this repository
```

## More

- [Connect your agents](docs/agent-setup.md)
- [Self-hosting](docs/self-hosting.md)
- [HTTP API and MCP tools](docs/api.md)
- [Releasing](docs/releasing.md)

Licensed under Apache-2.0.
