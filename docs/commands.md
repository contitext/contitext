# Command reference

Contitext has two interfaces:

- the **terminal CLI**, `contitext GROUP ACTION`, for setting up this computer,
  managing projects and running a server;
- **chat commands**, `contitext: COMMAND`, which an agent follows in a
  conversation (see [chat commands](#chat-commands) below and the
  [syntax contract](chat-commands.md)).

Neither interface picks a project from the working directory, a repository or
the topic of a conversation. A chat works on a project only after
`contitext: use PROJECT`.

This page describes 0.13. Commands from earlier releases that were renamed or
removed are listed in [Renamed and removed commands](#renamed-and-removed-commands).

## Conventions

- `contitext` with no arguments is `contitext setup`: what is set up on this
  computer and the next command to run.
- `contitext COMMAND --help` and `contitext COMMAND ACTION --help` describe every
  option. Help never needs a connection or a database.
- Output is written for people: tables, summaries and next steps. Add `--json`
  (before the command or after any action) for the machine-readable document.
  Errors go to stderr, or to stdout as JSON with `--json`; exit codes are the same.
- **PROJECT** is a project's short name (`notes`). When you belong to several
  workspaces that each have a `notes`, use the full name (`team/notes`).
- **USER** is an account name as shown by `contitext share list` or
  `contitext server user list`, or an account ID. Account names are unique on a
  server created with `contitext server user add`; when a name matches several
  accounts, use the ID.
- **`--connection NAME`** chooses the connection. Without it a command uses the
  default connection, or the only one. With several connections and no default,
  the command stops and lists them.
- Changes that are hard to undo ask a question first. Answer it by typing the
  project's name, or pass `--confirm PROJECT` to confirm without the question.
  `--dry-run` shows what would happen and changes nothing.
- A candidate installed beside a release with `scripts/install-next.sh` runs as
  `contitext-next`. Its hints name `contitext-next`, and it keeps its own
  connections and agent settings.

## Everyday project workflow

```sh
contitext                                   # what to do next
contitext connection add contitext-cloud --preset contitext-cloud --credential-file ~/Downloads/contitext.json
contitext agents install --target claude
contitext project list
```

Then, in a chat:

```text
contitext: list
contitext: use notes
contitext: status
```

From the terminal, the same project:

```sh
contitext context show notes
contitext context log notes
contitext context record notes decision "Publish on Fridays"
```

## Summary

| Command | What it does | Needs |
| --- | --- | --- |
| `contitext setup` | Show what is set up and the next step | — |
| `contitext connection list` | List connections and the default | — |
| `contitext connection add NAME …` | Add Contitext Cloud or a self-hosted server | credential |
| `contitext connection default NAME` or `--clear` | Set or clear the default connection | — |
| `contitext connection check [NAME]` | Check each connection answers as enrolled | network |
| `contitext connection rename OLD NEW` | Rename a connection | — |
| `contitext connection remove NAME` | Remove a connection from this computer | — |
| `contitext project list` | List your projects | connection |
| `contitext project show PROJECT` | Name, status and your role | connection |
| `contitext project create PROJECT --name NAME` | Create a project | connection |
| `contitext project rename PROJECT NAME` | Change the display name | management |
| `contitext project archive PROJECT` | Make read-only and hide; reversible | management |
| `contitext project unarchive PROJECT` | Make writable again | management |
| `contitext project delete PROJECT` | Move to the trash | management |
| `contitext project restore PROJECT` | Bring back from the trash | management |
| `contitext project purge PROJECT` | Delete permanently from the trash | management |
| `contitext project trash` | List the trash | management |
| `contitext project copy PROJECT --to CONNECTION` | Copy with full history | management at the destination |
| `contitext project export PROJECT --output FILE` | Write a `.ctxpkg` file | connection |
| `contitext project import FILE` | Create a new project from a `.ctxpkg` | management |
| `contitext project verify FILE` | Check a `.ctxpkg` offline | — |
| `contitext context show PROJECT` | Latest handoff, decisions, questions | connection |
| `contitext context log PROJECT` | Timeline, newest first | connection, 0.13 server |
| `contitext context search PROJECT TEXT` | Search the project | connection |
| `contitext context record PROJECT KIND TEXT` | Add a note, decision or question | connection |
| `contitext share list PROJECT` | Who can use a project | management |
| `contitext share add PROJECT USER --role ROLE` | Give access or change a role | management |
| `contitext share remove PROJECT USER` | Take access away | management |
| `contitext share leave PROJECT` | Leave a project shared with you | management |
| `contitext agents install --target AGENT` | Connect an agent application | connection |
| `contitext agents status` | Which agents are connected or stale | — |
| `contitext agents remove --target AGENT` | Disconnect an agent application | — |
| `contitext version` | Build, protocols and update status | — |
| `contitext upgrade` | Upgrade this CLI | network |
| `contitext account delete` | Request deletion of your own account | management |
| `contitext server …` | Install and operate a self-hosted server | on the server |

**Connection** means an agent connection (`connection add` without
`--management`). **Management** means a human management credential: see
[Management credentials](#management-credentials).

## setup

```sh
contitext setup
contitext                 # the same
```

Shows three steps — add a connection, connect your agents, choose a project in
a chat — with a check mark for each one that is done, the next command to run,
and other common tasks. It is read-only and works offline.

## connection

A connection is where projects live: Contitext Cloud or a self-hosted server,
with the account it signs in as. Connections are stored on this computer;
removing one never deletes anything on the server.

### connection list

```sh
contitext connection list
```

Shows each connection's name, whether it is the default, its address and the
account name.

### connection add

```sh
contitext connection add NAME --preset contitext-cloud --credential-file FILE
contitext connection add NAME --ssh HOST --server-dir DIR [--credential-file FILE]
contitext connection add NAME --url https://HOST/mcp --credential-file FILE
contitext connection add NAME --profile FILE [--expect-instance ID --expect-principal ID]
```

| Option | Meaning |
| --- | --- |
| `NAME` | A short name of your choice, such as `work` or `contitext-cloud` |
| `--preset contitext-cloud` | Contitext Cloud |
| `--ssh HOST` | A self-hosted server reached over SSH (a host name or `~/.ssh/config` alias) |
| `--server-dir DIR` | With `--ssh`: the deployment directory on the server |
| `--url URL` | A self-hosted server at an `https://…/mcp` address |
| `--profile FILE` | A connection profile file, such as `agent-connection.json` that `server install` writes; used on the server host itself |
| `--credential-file FILE` | The credential from `contitext server credential issue` or the Cloud panel. With `--ssh` it is a path on the server; without it, the deployment's agent credential is used |
| `--management` | The credential is a human management credential (terminal only, never given to agents) |
| `--expect-instance ID`, `--expect-principal ID` | Skip the confirmation question by stating the server and account IDs you expect |

The command contacts the server and shows the server and account it answered
as. With `--url`, or `--profile` for an HTTP profile, a terminal asks you to
confirm them before saving; in a script, pass `--expect-instance` and
`--expect-principal` instead, and without a terminal the error prints the full
command with both IDs. With `--ssh`
there is no question: the SSH host key already identifies the server. The
credential is copied into a private file on this computer. A management
connection cannot be the default.

### connection default

```sh
contitext connection default NAME
contitext connection default --clear
```

`contitext connection list` shows which connection is the default.

The default is used when a command has no `--connection` and there is more than
one connection. It never changes a chat that already chose a project.

### connection check

```sh
contitext connection check
contitext connection check NAME
```

Contacts each connection (or only `NAME`) and checks that it answers as the
same server and account it was added with. A different answer is reported as
an identity change, not used. For a connection added before 0.13, it also
remembers the account name the server reports, so `connection list` can show it.

### connection rename

```sh
contitext connection rename OLD NEW
```

Chats that chose a project through the connection keep working, and agents are
refreshed on the next `contitext agents install`.

### connection remove

```sh
contitext connection remove NAME [--dry-run] [--confirm NAME] [--remove-credential-file]
```

Removes the connection from this computer and revokes its credential on the
server, so the credential stops working on every machine that uses it. When
another connection on this computer uses the same credential, it is not
revoked. Projects and data on the server are not touched. Chats that used the
connection must choose again with `contitext: use`. Writes that could not be
delivered are kept and reported. `--remove-credential-file` also deletes the
private credential file, when nothing else uses it.

## project

### project list

```sh
contitext project list [--connection NAME] [--archived]
contitext project list --all [--archived]
```

Lists the projects you can use, with name, display name, status and your role.
Archived projects are hidden unless `--archived` is given; the list says how
many are hidden. `--all` lists every connection, one group per connection, and
reports a connection that does not answer in its own group.

### project show

```sh
contitext project show PROJECT [--connection NAME]
```

### project create

```sh
contitext project create PROJECT --name "Display name" [--connection NAME]
```

You become the owner. When you belong to more than one workspace, name the
workspace: `contitext project create team/notes --name "Team notes"`. Creating a
project never selects it in a chat.

### project rename

```sh
contitext project rename PROJECT "New display name"
```

Changes the display name only. The project's short name, history and chats are
unchanged.

### project archive, unarchive

```sh
contitext project archive PROJECT [--confirm PROJECT] [--dry-run]
contitext project unarchive PROJECT [--confirm PROJECT] [--dry-run]
```

An archived project is read-only and hidden from `project list`. Members keep
read access, chats can still read it, and it can be exported or copied.

### project delete, restore, purge, trash

```sh
contitext project delete PROJECT [--confirm PROJECT] [--dry-run]
contitext project trash
contitext project restore PROJECT [--confirm PROJECT] [--dry-run]
contitext project purge PROJECT [--confirm PROJECT --purge-confirm PROJECT] [--dry-run]
```

`delete` moves the project to the trash. Nobody can use it there, but it can be
restored until the server's retention period ends; `trash` shows the deadline.
`purge` deletes a project in the trash permanently and cannot be undone, so it
asks twice. Deleting is never a chat command.

### project copy

```sh
contitext project copy PROJECT --to CONNECTION [--as NEW_PROJECT] [--connection SOURCE]
```

Copies the project with its full history to another connection, for example
from your own server to Contitext Cloud. The original stays as it is. To copy
on the same connection, give a new name with `--as`. A copy never merges into
an existing project. Reading the source needs only an agent connection; creating
the copy needs a management credential at the destination.

### project export, import, verify

```sh
contitext project export PROJECT --output notes.ctxpkg
contitext project export --all --output DIRECTORY
contitext project verify notes.ctxpkg
contitext project import notes.ctxpkg [--to CONNECTION] [--as NEW_PROJECT] [--name NAME] [--dry-run]
```

A `.ctxpkg` file holds a project's full history and checks its own integrity.
`verify` checks a file offline. `import` always creates a new project; it never
merges into an existing one. `--dry-run` checks the file and the destination
without importing. Exporting needs only an agent connection; importing, including
`--dry-run`, needs a management credential for the destination.

## context

Read and add to a project's context from the terminal. These commands do not
choose a project for any chat.

### context show

```sh
contitext context show PROJECT
```

The latest handoff (summary, next step, blockers), recent decisions and open
questions, and the command for the full timeline.

### context log

```sh
contitext context log PROJECT [--limit N] [--kind KIND]...
```

The timeline, newest first: when, kind, who and text. `--limit` is 1–100
(default 20). `--kind` is `note`, `decision`, `question`, `checkpoint` or
`handoff`; repeat it for several. When there are more entries, the last line is
the command for the next page. Needs a 0.13 server; on older servers use
`context show`.

### context search

```sh
contitext context search PROJECT "search text" [--limit N]
```

### context record

```sh
contitext context record PROJECT note "Text"
contitext context record PROJECT decision "Text"
contitext context record PROJECT question "Text"
```

Adds one entry, attributed to `contitext-cli`. Checkpoints and handoffs are
written by agents (`contitext: checkpoint`, `contitext: handoff`).

## share

Who can use a project or a workspace. All `share` commands need a management
credential.

```sh
contitext share list PROJECT
contitext share add PROJECT USER --role reader|writer|owner [--account ID]
contitext share remove PROJECT USER
contitext share leave PROJECT [--confirm PROJECT]

contitext share list --workspace WORKSPACE
contitext share add --workspace WORKSPACE USER --role member|owner [--account ID]
contitext share remove --workspace WORKSPACE USER
contitext share leave --workspace WORKSPACE [--confirm WORKSPACE]
```

- People are found by account name, and two people can have the same name.
  When the named account is not in the workspace yet, the command stops and
  shows whose account it is (ID, kind, creation date). If it is the person you
  mean, repeat the command with `--account ID` (8 characters are enough): this
  adds them to the workspace and, for a project, shares it in the same step. If
  it is someone new with the same name, the server needs an account for them
  under a distinguishing name first. (`--add-member` still works and skips the
  account check.)
- Accounts already in the workspace are shared with directly.
- `share add` on someone who already has access changes their role.
- `share remove` takes away the project role. Workspace membership stays until
  `share remove --workspace`.
- `share leave` removes your own access. A project or workspace must keep at
  least one owner.

## agents

Connects agent applications to your connections: it writes their MCP settings,
the Contitext instructions and a small launcher. Settings that Contitext did not
write are never changed.

```sh
contitext agents install [--target claude --target codex …] [--dry-run]
contitext agents status
contitext agents remove --target claude [--dry-run]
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

- `install` adds one MCP server per connection and keeps chat routes. Without
  `--target` it refreshes every agent that already has Contitext. Run it again
  after adding, renaming or removing a connection, or after an upgrade.
  The previous files are backed up first.
- `status` shows each installed agent as `ok` or `refresh`, with the reason and
  the command to fix it.
- `remove` takes out only what Contitext wrote; other MCP servers, settings and
  your own instructions stay. Entries named `contitext-…` that Contitext did not
  write are reported and kept.
- In a `contitext-next` candidate, `agents` works only in the candidate's own
  sandbox (`$CONTITEXT_HOME/agents`) and only for `claude` and `codex`. Install
  prints the command that starts a sandboxed session, for example
  `CLAUDE_CONFIG_DIR=~/.contitext-next/agents/.claude claude`.

## version, upgrade

```sh
contitext version [--connection NAME]
contitext upgrade --check
contitext upgrade [latest|VERSION] [--dry-run] [--connector-only]
```

`version` shows the installed build, protocols and cached update status; with
`--connection` it also asks that server for its version. `upgrade` upgrades this
computer's CLI and connector only — never a server or a database. Without a
version it stays within the current minor series (for example 0.13.x); `latest`
or an exact version may cross series, and the command explains what that needs.
Run `contitext agents install` afterwards to refresh agents.

## account

```sh
contitext account delete --connection MANAGEMENT_CONNECTION [--dry-run] [--confirm …]
```

Requests deletion of your own account on that server, with a management
credential. The server explains the waiting period and what happens to projects
you own.

## Management credentials

Renaming, archiving, deleting, restoring and purging projects, importing and
copying projects, and every `share` command, need a human management credential. It lasts at most 24 hours
and is used only by the terminal, never by agents.

On a self-hosted server, issue one on the server and add it as a second
connection:

```sh
ssh HOST 'cd DIR && contitext server credential issue "Your name" --management --output DIR/admin.json'
contitext connection add work-admin --ssh HOST --server-dir DIR --credential-file DIR/admin.json --management
```

On Contitext Cloud, these actions are in the Cloud panel; the terminal commands
say so when the connection is Contitext Cloud.

A command that needs management uses the management connection that belongs to
the same server and account as the chosen connection, so `--connection work`
finds `work-admin`. When none exists, the error shows the commands above.

## server

Run these on the server host, in the deployment directory or with
`--directory DIR`. Commands that need the database run inside the deployment's
operator container.

| Command | What it does |
| --- | --- |
| `contitext server install [--user NAME] [--workspace W] [--project P --name N] [--port PORT] [--url URL]` | Configure and start a new deployment from a source checkout |
| `contitext server install --restore BACKUP [--port PORT] [--url URL]` | Start a new 0.13 deployment from a backup of an earlier one, instead of a new database; see [upgrading to 0.13](upgrading-to-0.13.md) |
| `contitext server status` | Check the service, database, schema and credentials without writing |
| `contitext server backup` | Back up the deployment's database to a private file under `backups/`; also works in an earlier deployment's directory |
| `contitext server upgrade [--check [--snapshot FILE \| --compare FILE]] [--no-backup]` | Back up the database, rebuild from this checkout and migrate; `--check` only compares |
| `contitext server user add NAME [--human] [--workspace W] [--role member\|owner] [--existing]` | Create a person (`--human`) or an agent identity. When the name is taken it shows that account and asks: `--existing` adds that same account to the workspace (a returning person); a different person needs a distinguishing name |
| `contitext server user list` | List users and their workspaces |
| `contitext server user classify NAME --human\|--agent` | Mark an account created before 0.13 as a person or an agent |
| `contitext server credential issue USER --output FILE [--management] [--days N] [--label L]` | Issue a credential to a new private file |
| `contitext server credential list [--user USER]` | List credentials (never tokens) |
| `contitext server credential rotate ID --output FILE` | Replace a credential; the old one stops working |
| `contitext server credential revoke ID` | Revoke a credential; history is kept |
| `contitext server workspace upgrade [WORKSPACE] [--confirm WORKSPACE\|all]` | Let a workspace created before 0.13 share and rename projects; previews unless `--confirm` |
| `contitext server maintenance [--limit N]` | Run due trash, account-deletion and import-expiry tasks |
| `contitext server instance fork --expect-instance ID` | Give an offline clone a new identity |

Workspaces created by 0.13 start with collaboration permissions. A workspace
created earlier cannot share or rename projects until an operator switches it;
`share` and `project rename` say so. The preview lists each credential: a
person's credential that is already limited to this server and workspace keeps
working with the same token, and any other stops working and needs a new one.

```bash
contitext server workspace upgrade personal
contitext server workspace upgrade personal --confirm personal
```

See [self-hosting](self-hosting.md) for a complete deployment.

## Chat commands

In a chat with an agent that has Contitext installed:

| Command | What it does |
| --- | --- |
| `contitext: help` | List the commands |
| `contitext: connections` | List this computer's connections |
| `contitext: list [--connection NAME] [--all] [--archived]` | List your projects |
| `contitext: create PROJECT --name "Name"` | Create a project; does not select it |
| `contitext: use PROJECT` | Choose the project for this conversation |
| `contitext: status` | The chosen project, its connection and latest handoff |
| `contitext: search TEXT` | Search the chosen project |
| `contitext: record note\|decision\|question\|checkpoint TEXT` | Add one entry |
| `contitext: checkpoint SUMMARY` | Record progress |
| `contitext: handoff SUMMARY NEXT [BLOCKERS]` | Record where the work stands for the next session |
| `contitext: archive PROJECT` / `unarchive PROJECT` | Archive or restore a project |
| `contitext: version` | This computer's Contitext version |
| `contitext: upgrade [latest\|VERSION] [--dry-run]` | Upgrade this computer's CLI |

`contitext: current` and `contitext: get` still work as `contitext: status`, with
a notice, until 0.14. Deleting, sharing and copying are terminal commands only.
The complete grammar is in [chat commands](chat-commands.md).

## Renamed and removed commands

Renamed commands still work in 0.13 and print the new form.

| Before | Now |
| --- | --- |
| `contitext doctor` | `contitext server status` |
| `contitext migrate` | `contitext server upgrade` |
| `contitext upgrade-check` | `contitext server upgrade --check` |
| `contitext update-check` | `contitext upgrade --check` |
| `contitext maintenance` | `contitext server maintenance` |
| `contitext instance …` | `contitext server instance …` |
| `contitext mcp-http` | `contitext server run` |
| `contitext credential list\|revoke` | `contitext server credential list\|revoke` |
| `contitext project package` | `contitext project export` |
| `contitext project package-verify` | `contitext project verify` |
| `contitext project trash list` | `contitext project trash` |
| `contitext sharing …` | `contitext share …` (takes account names) |
| `contitext: current`, `contitext: get` | `contitext: status` |

Removed commands stop with the replacement:

| Removed | Use instead |
| --- | --- |
| `contitext init` | `contitext server install` |
| `contitext serve` | `contitext server run` |
| `contitext principal` | `contitext server user add\|list` |
| `contitext access` | `contitext share` |
| `contitext workspace` | `contitext server user add NAME --workspace W`, or `contitext share --workspace` |
| `contitext admin` | `contitext server install` or `contitext server user add` |
| `contitext credential issue` | `contitext server credential issue USER --output FILE` |

Commands used by agents and installers — `contitext connect`, `contitext mcp`,
`contitext connection route …`, `contitext hooks …`, `contitext plugins export`
and `contitext mapping …` — are not listed here; they are described in
[connector](connector.md), [session hooks](session-hooks.md),
[plugin clients](plugin-clients.md) and [project resolution](project-resolution.md).
