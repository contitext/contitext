# Install, upgrade, connect

Start with `contitext setup`. The `setup`, `server` and `agents` commands below
are in the **0.12.1 candidate**, not the published 0.12.0 CLI.

A **client** runs the CLI and MCP connector on the machine with your agent.
A **server** runs Core and PostgreSQL. Upgrading one never upgrades the other.
A named **connection** identifies an account on an instance; an agent **host**
is Codex, Claude Code or another application.

| I want to… | Start here |
| --- | --- |
| Install a client | `brew install jessysw/tap/contitext` or `uv tool install contitext` |
| Upgrade my client | `contitext upgrade` (current-series patches) |
| Choose the newest stable client | `contitext upgrade latest` |
| Choose a specific client version | `contitext upgrade 0.12.0` |
| Install a server | `contitext server install --directory /absolute/server --project personal/launch` |
| Upgrade a server | `contitext server upgrade 0.12.0 --directory /absolute/server` |
| Add an account/instance | `contitext connection add --help` |
| Install or refresh agent connections | `contitext agents install --target codex --target claude` |

Server commands preview by default. Their execution and recovery contract is in
[server operations](server-operations.md). Native Core and advanced remote
hosting remain supported through their existing [installation](installation.md)
and [remote hosting](remote-self-hosting.md) procedures.

## Client: three steps

1. Install with Homebrew or Python tooling above. The npm launcher is retired.
2. Enroll a connection using `contitext connection add --help`. For official
   hosting, use `--preset contitext-cloud` and the private credential file supplied
   through the control panel. See [connections](connections.md).
3. Run `contitext agents install --target codex --target claude`, choosing only
   the applications you use. Reload MCP using that application's supported action.

The same `agents install` command refreshes existing installations. It preserves
unrelated settings and backs up changed files. It does not select projects,
change saved conversation routes, revoke credentials or discard pending writes.
A custom launcher requires explicit migration with `--replace-server NAME`;
the tool does not silently overwrite it.

## Client upgrades and existing conversations

Use `contitext upgrade`, `contitext upgrade latest`, or
`contitext upgrade 0.12.0` — **no `contitext@` prefix**. The first stays within the
current major/minor series. The other two request a series change explicitly.
The upgrade refreshes managed instructions. If it asks for adapter reinstallation,
run `contitext agents install` with your selected targets, then reload MCP.
Installation success and a running connector's version are separate checks.
Resume the existing conversation after reload; do not rebind it just to upgrade.

If the upgrade detects Core, use the server upgrade path. If it cannot determine
usage, it lists the unresolved sources. Only if you have verified that this
installation **never runs Core**, you may explicitly use
`contitext upgrade latest --connector-only`. This cannot override detected Core.

If a command reports Docker on a laptop, it may be an SSH wrapper invoking the
server. `type -a contitext` shows which executable your shell selects.
`contitext version` reports that executable's installation. Invoke your actual
client's absolute executable path; do not remove custom wrappers blindly.

## ACP

Contitext speaks **MCP**. ACP connects an editor to an agent, for example Zed to
an ACP agent. Configure Contitext in the agent that actually executes MCP tools.
Installing the Zed adapter configures Zed's own MCP surface; it does not prove a
separate ACP agent inherited that configuration. Zed/ACP native acceptance is
still outside the supported Codex/Claude Code acceptance claim.
