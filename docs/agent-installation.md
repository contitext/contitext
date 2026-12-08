# Install agent settings

Each agent application needs an MCP entry for Contitext and the Contitext
instructions that explain the chat commands. `contitext agents install` writes
both, for every connection on this computer. The agent then starts the local
connector, which carries its calls to the server over HTTP. The agent never
needs database access or a copy of your project data.

See [client coverage](agent-coverage.md) for configuration paths, version
differences and the distinction between MCP and native hooks.

## Connect an agent

Add at least one connection first ([installation](installation.md#connect-to-a-server)).
Then preview and install for the agents you use:

```sh
contitext agents install --target claude --target codex --dry-run
contitext agents install --target claude --target codex
contitext agents status
```

| Agent | `--target` |
| --- | --- |
| Claude Code | `claude` |
| Codex | `codex` |
| Cursor | `cursor` |
| Gemini CLI | `gemini` |
| GitHub Copilot CLI | `copilot` |
| OpenCode | `opencode` |
| Zed | `zed` |
| Hermes | `hermes` (needs `--yaml-python` with PyYAML when the default Python lacks it) |
| OpenClaw | `openclaw` |

Reload MCP or start a new agent session. The agent lists one server per
connection, named `contitext-NAME`, with eight tools. Agent applications show
these entries as local (stdio) servers: that is the connector on your computer,
not the server itself.

- Previous files are backed up before they change. Settings and instructions
  that Contitext did not write are never changed.
- Run `contitext agents install` again after adding, renaming or removing a
  connection, and after upgrading the CLI.
- `contitext agents status` shows each agent as `ok` or `refresh`, with the
  command that fixes it.
- `contitext agents remove --target NAME` takes out only what Contitext wrote.

## Named connections

With several connections (for example `personal` and `contitext-cloud`), each
agent gets one entry per connection. A conversation uses the connection chosen
by `contitext: use`, then the conversation's existing route, then your default
(`contitext connection default NAME`). Installing never selects a project or
changes the default. See [connections](connections.md).

## Separate identities

An agent uses the account of the connection it runs through: the person it
works for. To revoke one agent without the others, issue it its own credential
on the server and add that credential as its own connection; see
[two agents, two people](two-agents.md).

## Optional hooks

Session-start context loading and candidate checkpoints are installed
separately: see [session start](session-hooks.md) and
[candidate checkpoints](checkpoints.md). MCP installation alone does not enable
capture.
