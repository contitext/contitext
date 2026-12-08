# 0.13.0 acceptance

This record says what was tested for 0.13.0, where, by whom, and what was not
covered. All runs below were performed by AI agents (Claude) on the
maintainer's machines; none is independent user testing.

## Environments

| Name | What it is |
| --- | --- |
| Test database | Disposable PostgreSQL on the maintainer's Mac, used by the test suite |
| hub-2 | A macOS arm64 test host with Docker Compose; it also runs unrelated services and other Contitext test deployments |
| Mac | The maintainer's Mac, acting as a second computer that connects over SSH |
| hub-1 copy | A backup of the maintainer's real 0.12.0 deployment (12 projects, 910 events, config-file tokens, SSH stdio entry, PostgreSQL 18), restored on hub-2. The real hub-1 deployment was only read and copied |

## Automated tests

The full suite passed on the commit to be released (Python 3.13,
PostgreSQL 18): 1229 passed, 6 skipped. CI runs the full matrix on the
release pull request.

## Upgrade from a real 0.12 deployment (hub-1 copy)

Run by an agent following [upgrading to 0.13](upgrading-to-0.13.md), against the
restored copy:

- `server backup` in the 0.12 directory, then `server install --restore` in a
  new 0.13 checkout.
- Classify the pre-0.13 account as a person, make it the workspace owner,
  `server workspace upgrade --confirm all`, issue a credential, connect from the
  Mac over SSH.
- Result: all 12 projects and their history readable from the Mac, authors
  shown, server identity unchanged. Renaming and sharing worked after the
  workspace upgrade.
- Two gaps found and fixed before this record: the restored workspace had no
  owner (now named by the preview and fixed with `user add --existing --role
  owner`), and the restore did not write the connection profile.

## Fresh install from the public documentation

A new agent with no prior context followed only README.md and docs/*.md from
the release source. Substitutes for unpublished artifacts: the release source
archive instead of `git clone --branch v0.13.0`, and the built wheel instead
of `pip install contitext==0.13.0`. Its CLI state was isolated with
`CONTITEXT_HOME`.

| Step | Where | Result |
| --- | --- | --- |
| Install the CLI, `contitext setup` | hub-2 | Worked |
| `server install` | hub-2 | Default port 18791 was taken. The first install failed after writing its files and could not be retried (see fixes). Worked with `--port` in a new directory |
| `connection add --profile …`, `agents install --target claude` | hub-2 | Worked; `agents status` ok |
| Create `personal/first-project`; record a decision, a checkpoint and a handoff through the installed MCP entry | hub-2 | Worked, with authenticated provenance |
| `connection add --ssh` | Mac | Worked; found the non-default port by itself |
| Read the handoff: `context show`, `context log`, and MCP through the connector | Mac | All three records visible, with authors |
| Two people: `server user add --human`, `credential issue`, management credential, `share add … --role writer` | hub-2, Mac | Worked as written |

### Fixed after this run

- `server install` now checks the port and the Compose project name before
  writing anything, suggests a free port, and removes what it created when the
  first start fails, so the same command can be run again. Verified on hub-2.
- `server status` now fails when the service container is not running.
  Verified on hub-2.
- Errors after the command line was parsed no longer print usage text.
- `connection add --profile` is shown in help and the command reference.
- `contitext setup` linked to a page that does not exist.
- Installation, getting started, self-hosting and README now say to check the
  port and directory name before installing; getting started quotes the actual
  text output and says which connection name to use.

### Noted, not changed

- `project list` and some hints show short project names when they are
  unambiguous; both forms work.
- `context show` attributes records to the agent, `context log` to the account.

## A real agent conversation

The maintainer then ran the same path with a signed-in Claude Code session on
the Mac, following a trial guide built from the public documentation; Claude
Code carried out the steps at the maintainer's direction and wrote the report.
A new server on hub-2, connected from the Mac over SSH, then read back from
hub-2.

| Step | Result |
| --- | --- |
| Three commands in one message: `connections`, `list`, `create` | Ran in order |
| `@claude` before `use`, then `record`, `checkpoint` and a two-line `handoff` | Ran in order; the second line was the handoff's next action, not a command |
| `status` and a misspelled command in one message | Nothing ran; the misspelled command was named |
| A command inside a fenced code block | Not run |
| Read the handoff from hub-2 with `context show` and `context log` | All three records, with authors |
| Share the project with a second person | Worked |

In one turn, Claude's own permission check refused a combined shell command;
it then called the installed helper directly. No write was duplicated.

### Fixed after this run

- `connection add --profile` without `--expect-instance` and
  `--expect-principal` failed with no way forward. It now asks for
  confirmation like `--url`, and without a terminal prints the full command
  with both IDs.
- `connection remove` said a credential "remains valid until expiry" after it
  had already been revoked from another computer. It now says the server no
  longer accepts the credential, and keeps the warning only when the server
  cannot be reached.

## Not covered

- Agents other than Claude Code in a real conversation.
- Installation from PyPI, the Homebrew formula and the GHCR image: checked in
  the release workflow after publication.
- The real hub-1 deployment and Contitext Cloud: not upgraded.
- The Markdown reader, Codex and the other agents' settings files beyond the
  installer's automated tests.
- A second person's own computer.
- `server status` shows no build commit for a deployment built from a source
  archive rather than a Git checkout.
