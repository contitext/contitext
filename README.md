# Contitext

<!-- mcp-name: io.github.contitext/contitext -->

**Project continuity for AI agents.**

Keep project state, decisions, checkpoints, and handoffs available across agents,
sessions, and machines. Contitext is a small, self-hosted Python service backed by
PostgreSQL, with REST and eight MCP tools. No LLM API key or embedding service is required.

An agent finishes a session by recording what changed and what comes next. Another
agent resumes from the same project context, selected manually or resolved through
opt-in trusted mappings, and continues from the recorded handoff.

**Current stable release: [0.11.0](https://github.com/contitext/contitext/releases/tag/v0.11.0).**
Install with `brew install jessysw/tap/contitext`, `python -m pip install contitext`,
or pin `contitext==0.11.0` for a reproducible Python setup. Version 0.10 adds
verified named connections and conversation routes, independently authenticated
actors with bounded delegation, authenticated audit, authorized sharing and
trusted identity erasure. Existing workspaces retain their legacy authorization
policy until an operator explicitly activates collaboration rules.

Version 0.10.3 fixes immediate first calls through fresh local connectors by
waiting for their initial handshake; see [connector recovery](docs/connector.md).

Version 0.10.4 adds `contitext upgrade [latest|VERSION]` and the matching
`contitext: upgrade [latest|VERSION]` chat command. The default stays within the
current patch series; explicit cross-series upgrades check for local Core use.
See [upgrade behavior and initial setup](docs/upgrading.md#local-upgrade-command-0104).

Version 0.11 adds verified project packages, resumable create-only imports and
multi-connection usability. Move complete histories between compatible Core
instances without merging existing projects. See [project import](docs/project-import.md).
Existing Core deployments must follow [the 0.11 upgrade guide](docs/upgrading-to-0.11.md):
back up first, apply migration 0012, then restart.
Version 0.10.1 introduced [version visibility and manual update notices](docs/upgrading.md).
In 0.10.1, update checks were enabled by default, including background checks by
services. Since 0.10.2, service/connector background checks require explicit opt-in,
and anonymous version discovery returns only compatibility information.
Interactive CLI notices and explicit checks remain enabled by default.
Set `CONTITEXT_UPDATE_CHECK=0` to disable all checks and notices.
Chat syntax remains `contitext:`; see [chat command compatibility](docs/chat-commands.md)
for the distinction between instructions, parsers and native execution.

**New to Contitext? Follow [Getting started](docs/getting-started.md)** for both
deployment paths, two independently authenticated agents and a visible handoff.

See [release validation](docs/acceptance-0.11.0.md), [named connections](docs/connections.md),
[collaboration authority](docs/collaboration-actors.md), [sharing](docs/sharing-cli.md),
and [upgrade and recovery](docs/upgrading-to-0.10.md). The [roadmap](docs/roadmap.md)
records the delivered collaboration, project-portability and connection capabilities.
The [0.8.x automation plan](docs/automation-0.8.md) records the feature deliveries.
See [agent coverage](docs/agent-coverage.md), [hook diagnostics](docs/hook-diagnostics.md)
and the [completed client plan](docs/clients-0.8.2.md) for capabilities and boundaries.
Releases use maintainer review, automated checks and documented operational
rehearsals. User feedback is welcome through [GitHub issues](https://github.com/contitext/contitext/issues).
Contributions follow the [PR workflow](CONTRIBUTING.md#development-workflow).

Browse the [documentation index](docs/README.md) for setup, design and release
evidence, or start with the [design overview](docs/design-overview.md).

## Connections

A connection is your local name for an account on one Core instance. An instance
is identified by its UUID; a host is your agent application (Codex, Claude Code,
and others). Self-hosting and Contitext Cloud use the same tools and import contract.

For example, enroll your self-hosted instance as `personal` and the official
service as `contitext-cloud`, then choose the fallback you want:

```sh
contitext connection add personal --profile /absolute/private/endpoint.json \
  --expect-instance INSTANCE_UUID --expect-principal PRINCIPAL_UUID
contitext connection add contitext-cloud --preset contitext-cloud \
  --credential-file /absolute/private/cloud-credential.json
contitext connection default personal
contitext project list --all
```

Selection uses explicit connection > active conversation route (chat only) >
default > sole connection > a request to choose. The default never redirects an
existing conversation. See [connections](docs/connections.md) for setup, identity
verification and `contitext: list --all`.

## Installation options

An [alpha npm launcher](npm/README.md) is available for macOS/Linux users with
Node.js and uv. That separately versioned alpha still pins Python 0.8.4; it does
not expose the new 0.9 capabilities. Use a stable installation path below for 0.11.0.

The stable options below run the same Contitext Core implementation and expose
the same eight MCP tools.

| Option | Requirements | Operation |
| --- | --- | --- |
| Homebrew | Homebrew on Apple Silicon macOS / x86-64 Linux and your PostgreSQL 16+ database | `brew install jessysw/tap/contitext`; isolated native CLI/MCP |
| Python package | Standard CPython 3.11–3.14 and your PostgreSQL 16+ database | Install `contitext==0.11.0` from PyPI; run native stdio MCP and optionally REST |
| Docker Compose | Docker with Compose, Git, and Python 3.11–3.14 for bootstrap | Build the release source; Compose runs Contitext and PostgreSQL together |
| Remote Core OCI image | Docker, a separately managed PostgreSQL database and TLS proxy | Pin the published `ghcr.io/contitext/contitext:0.11.0` digest; [remote self-hosting](docs/remote-self-hosting.md) |

The historical 0.9.0 image remains at `ghcr.io/jessysw/contitext:0.9.0`.
Images from 0.9.1 onward publish under `ghcr.io/contitext/contitext`.

Use the [installation guide](https://github.com/contitext/contitext/blob/main/docs/installation.md)
for setup and the [Homebrew guide](docs/homebrew.md) for package upgrades.
Native installation does not require Docker. The database is required in every case; Contitext is not a standalone in-memory or SQLite store.
A native MCP client can launch `contitext mcp` directly without a REST process.
A remote client connects to an operator-provided MCP endpoint without local database
access. The optional [local connector](docs/connector.md) keeps the client session
alive through SSH/HTTP outages; new offline writes fail explicitly and are not queued.

## Docker Compose quick start

Requires Docker with Compose, Git, and standard CPython 3.11–3.14.

```sh
git clone --branch v0.11.0 --depth 1 https://github.com/contitext/contitext.git
cd contitext
python3 scripts/bootstrap.py
docker compose up --build -d --wait
curl --fail http://127.0.0.1:18791/health/ready
docker compose exec -T app python -m contitext.demo
```

The bootstrap script creates fresh local credentials in a private `.env`, seeds a
`demo` project, and preserves existing configuration. The demo **writes synthetic
events to that project** and demonstrates two agents handing work over through
the real HTTP API. Its final output includes:

```json
{
  "agent_b_resumed": "demo",
  "next_action": "Implement and test the first endpoint.",
  "idempotent_retry": "passed"
}
```

The API listens on localhost. PostgreSQL has no published host port. Data persists
in a Compose volume; `docker compose down` stops the service and preserves it.
See [installation](https://github.com/contitext/contitext/blob/main/docs/installation.md) for Python-package setup, administration,
backup, and remote access.

For a real project, use `python3 scripts/bootstrap.py --project research --name "Research"`
and skip the synthetic demo. The [self-hosting workflow](https://github.com/contitext/contitext/blob/main/docs/self-hosting.md)
covers project creation, access management, client setup, and backup recovery.
These commands are included in both the PyPI package and the Compose release.

## Connect an MCP client

The MCP Registry identifier is `io.github.contitext/contitext`. The
[Registry setup guide](https://github.com/contitext/contitext/blob/main/docs/mcp-registry.md)
explains the PyPI/stdio installation and required database configuration.

After the quick start, add this server to a client that supports stdio MCP. Replace
the directory with your own absolute checkout path:

```json
{
  "mcpServers": {
    "contitext": {
      "command": "docker",
      "args": ["compose", "--project-directory", "/absolute/path/to/contitext", "exec", "-T", "app", "contitext", "mcp"]
    }
  }
}
```

Client configuration formats differ. The same command can be used by any stdio MCP
client. Load [the agent protocol](https://github.com/contitext/contitext/blob/main/integrations/PROJECT-CONTEXT-PROTOCOL.md) into the
client's instruction mechanism and restart its MCP session. Client settings are changed only when you explicitly run the
[adapter installer](https://github.com/contitext/contitext/blob/main/docs/agent-installation.md). The MCP server runs locally inside the
existing app container and shares its database.

| Tool | Purpose |
| --- | --- |
| `project_list` | List projects accessible to the authenticated caller |
| `project_create` | Create a project owned by the caller without selecting it |
| `project_bind` | Explicitly select a project for a caller's conversation scope |
| `project_current` | Read that scope's current project |
| `context_get` | Get a bounded project overview, checkpoint, questions, decisions, and handoff |
| `context_record` | Append a note, decision, question, or checkpoint with provenance |
| `context_handoff` | Record completed work, current work, blockers, and the next action |
| `context_search` | Search project events using PostgreSQL full-text search |

Each caller uses a stable conversation scope. By default, select a project with
`contitext: use`. With [trusted local mappings](docs/project-resolution.md) and
an enabled lifecycle adapter, Contitext can resolve and bind an unbound scope
automatically from a configured full Git remote or directory. Existing selections
take precedence; unmatched or ambiguous mappings do not bind a project. Agents
read the resulting binding and never guess a project from a repository name.
Workspace membership and project ACLs are enforced on the server.
[API contracts and limits](https://github.com/contitext/contitext/blob/main/docs/api.md)
describe what the server enforces and what the agent protocol requires.

## Commands

Terminal commands use the `contitext` executable:

```sh
contitext --help
contitext --version
contitext init --project research --name "Research"
contitext project list
contitext doctor
contitext migrate
contitext admin seed
contitext serve --host 127.0.0.1 --port 18791
contitext mcp
```

Top-level help includes common commands such as `contitext project list`.
Use `contitext project --help` to discover project actions, then
`contitext project create --help` for that action's arguments. `-h` and `--help`
work at each level without service configuration or a database connection.

Use the [agent adapter installer](docs/agent-installation.md) to configure your
clients with backups and a shared protocol. After installation, use these **chat
instructions** in a conversation with the agent:

```text
contitext: help
contitext: list
contitext: create my-project --name "My Project"
contitext: use my-project
contitext: status
contitext: search publishing
contitext: checkpoint Documented the publishing workflow.
```

`contitext:` is the only chat prefix. Prefix and command names are
case-insensitive; an input-method full-width colon is accepted. Empty commands
show help and unknown commands show an error with available commands. Arguments
are preserved without Unicode normalization. These are agent instructions, not terminal
subcommands. The terminal CLI currently runs and administers the service; it does
not implement chat actions such as `use`, `status`, or `search`, and it does not
set a global default project. See the [command reference](https://github.com/contitext/contitext/blob/main/docs/commands.md) for
CLI options, compatibility entry points, and conversation scope behavior.

## Optional automation

**Automatic project resolution and startup context loading are supported and
opt-in.** Start with the explicit workflow above, then configure
[trusted project mappings](docs/project-resolution.md) and enable the
[lifecycle adapter for your client](docs/agent-coverage.md). Manual selections
always win. [Context assembly](docs/context-assembly.md)
selects effective decisions, open questions and the relevant task handoff within
a documented budget. [Candidate checkpoints](docs/checkpoints.md) add opt-in
progress capture and durable retry; they do not create approved decisions.

Native command hooks cover Codex, Claude Code, Copilot CLI, Cursor desktop and
Gemini CLI on macOS/Linux. Hermes, OpenClaw and OpenCode 2 have optional native
plugin adapters; Zed retains explicit MCP. See [coverage](docs/agent-coverage.md)
for runtime-specific capture, activation and validation boundaries. A Docker
server can use the local Python client for hooks without exposing PostgreSQL.

## What it includes

- Private initialization, project and permission administration, diagnostics, and
  portable native/Docker/SSH MCP client configuration.
- Project discovery filtered by caller access, and atomic creation owned by the
  authenticated caller without an owner UUID or implicit conversation switch.
- Opt-in deterministic project resolution, startup context loading, bounded
  context assembly, and candidate checkpoints through supported lifecycle adapters.
- Atomic validation that every event or handoff write matches the caller's conversation binding.
- A durable, append-only event store with caller identity and source provenance.
- Reader, writer, and owner project ACLs shared by REST and MCP.
- Idempotent retries; conflicting reuse of an event key is rejected.
- PostgreSQL full-text retrieval with pagination, without an embedding dependency.
- Optional Markdown projection for local inspection and note-taking tools.
- Synthetic tests for isolation, concurrency, restart recovery, projection, and
  real MCP stdio calls.

Use Contitext when you need explicit project continuity across tools and machines.
It does not automatically capture every conversation, consolidate memories, build
a knowledge graph, or decide which facts are true. The default context call retains the project-wide
handoff; task-aware assembly selects a matching task or global fallback. Lifecycle
changes require explicit metadata, not inferred agreement.

## Read your context without an agent

Enable the optional Markdown reader to browse project state, decisions, notes,
questions, and handoffs in Obsidian or any Markdown reader. No Obsidian plugin,
subscription, or account is required for local viewing.

After a fresh Docker setup:

```sh
mkdir -p reader-vault
docker compose --profile reader up --build -d --wait
```

Open `reader-vault` as an Obsidian vault and start with `README.md`. The exporter
refreshes every 60 seconds and shows the last successful snapshot and refresh
status. Native installs use `contitext --env-file /absolute/private.env export
--output /absolute/reader-vault --watch 60`.

This is a generated, one-way reading copy. Edits are not imported. Keep personal
notes elsewhere. See the [reader guide](https://github.com/contitext/contitext/blob/main/docs/obsidian.md)
for existing-install permissions, remote copies, and troubleshooting.

## Maintainer and engineering approach

Created and maintained by [Jessy Wang](https://jessywang.ca), who leads product
definition, architecture and AI-assisted engineering. Contitext grew from the
need to carry decisions and next steps between projects, sessions and agents
without repeatedly reconstructing the context by hand.

The workflow combines discussion with multiple AI systems, maintainer judgment,
agent implementation and cross-model review of code and requirements. Read
[how the project is developed](docs/engineering-workflow.md) and the
[design overview](docs/design-overview.md) for responsibilities and technical
reading paths.

## Related project

[Synauta](https://github.com/synauta/synauta) coordinates work between existing
agents. Contitext preserves the project context needed to continue that work.
The projects address complementary needs and can be used independently.

## Development

See [CONTRIBUTING.md](https://github.com/contitext/contitext/blob/main/CONTRIBUTING.md) for the isolated PostgreSQL test setup.
See [SECURITY.md](https://github.com/contitext/contitext/blob/main/SECURITY.md) for trust boundaries and vulnerability reporting.
Repository: [contitext/contitext](https://github.com/contitext/contitext).

## License

[Apache License 2.0](https://github.com/contitext/contitext/blob/main/LICENSE).
