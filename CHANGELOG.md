# Changelog

## 0.13.0 — 2026-12-08

- Chat: one message can hold several commands, one per line, which run in
  order; for example `contitext: use team/launch` followed by
  `contitext: status`. A command line may start with mentions such as
  `@claude`. Lines in code blocks or quotes never run. If any command in the
  message is invalid, none runs. New reference parsers `parse_chat_message`
  and `parseChatMessage`, with shared fixtures. Run `contitext agents install`
  to give agents the new instructions.
- One server shape: a self-hosted server is the Docker Compose deployment with
  PostgreSQL 18, reached over HTTP like Contitext Cloud. The documentation no
  longer describes running a native stdio server on your own PostgreSQL; the
  `contitext` CLI from PyPI or Homebrew is the client. Installation,
  self-hosting, getting started, Homebrew, agent installation and two-agent
  guides are rewritten for 0.13.
- Contitext is no longer published to the MCP Registry: `server.json` and the
  Registry publishing job are removed.
- `contitext server install` refuses a checkout whose directory name another
  Compose deployment on the host already uses, because Compose names a
  deployment after its directory and the second one would take over the first
  one's containers and database.
- `contitext agents install` without `--target` refreshes every agent that
  already has Contitext, as the upgrade guidance and command output say.
- `contitext server install` checks that its port is free before writing
  anything and suggests a free one; when the first start fails, it removes what
  it created so the same command can be run again.
- `contitext server status` fails when the service container is not running.
- Errors after the command line was parsed no longer print usage text.
- `contitext connection add --profile` is listed in help and the command
  reference; `contitext setup` no longer links to a missing page.
- `contitext connection add --profile` without `--expect-instance` and
  `--expect-principal` shows the server and account and asks you to confirm,
  as `--url` does, instead of failing. Without a terminal, the error prints
  the full command with both IDs.
- `contitext connection remove` no longer says a credential "remains valid
  until expiry" when the server has already revoked it: it says the server no
  longer accepts the credential. When the server cannot be reached, it says
  the credential may still be valid.
- CI checks the Compose deployment over `/mcp` and that management routes
  refuse unauthenticated calls, instead of the removed REST and OpenAPI routes.

- Fix every terminal management command against a server. Listing a
  management connection's projects asked for archived and trashed projects in
  one request, which the server refuses, so `project rename`, `archive`,
  `unarchive`, `delete`, `restore`, `purge` and `share` all failed. The CLI
  also reported every definite server refusal during management as "response
  was not confirmed"; it now shows the server's reason. A real-server test
  runs these commands the way a person types them.
- Sharing and renaming work on self-hosted servers. `server install` used to
  create the workspace with pre-0.13 permissions, under which the server
  refuses sharing and renaming; the CLI then wrongly said to use a management
  credential. New workspaces now start with collaboration permissions, agent
  credentials for people are issued for them, and the refusal names the fix:
  the new `server workspace upgrade` switches an existing workspace after a
  preview, keeping people's bounded credentials (same tokens) working.
- `project rename` failed on every self-hosted server with "management is
  temporarily unavailable": the server's database role was not allowed to
  change a project's name. The real-server management test now runs as that
  role, and covers sharing.
- Recording to a project you can only read says so before sending anything,
  instead of "the server did not confirm the record". A server's definite
  refusal is no longer reported as an uncertain write.
- Upgrading a 0.12 server: `server backup` backs up the old deployment,
  `server install --restore BACKUP` starts the 0.13 deployment from it
  (projects, accounts and server identity kept), `server user classify` marks
  pre-0.13 accounts as people or agents, and `server user add --existing`
  makes an existing account a workspace owner. The upgrade guide is rewritten
  around these steps and was rehearsed on a copy of a real 0.12 deployment.
- The Compose deployment uses PostgreSQL 18, like the 0.11 and 0.12 installer,
  so their backups restore into it.
- `context log` shows who wrote each entry (their account name) instead of
  the agent label, which was `contitext-cli` for everyone.
- People are found by name, and names can repeat. `share add` for an account
  that is not in the workspace now shows whose account it is and asks for
  `--account ID` to confirm. `server user add` with a taken name shows that
  account and both ways forward: `--existing` adds the returning person's
  account to a workspace; a different person needs a distinguishing name.
- `connection remove` says that it revokes the connection's credential on the
  server, before and after, and no longer prints the preview again when
  `--confirm` is given. Its documentation said only local data was removed.
- Readable output for `server user add` and `server credential issue`,
  `rotate` and `revoke`.
- `account delete` uses the management connection paired with the chosen
  connection, like the project commands, and says how to add one.
- `project import` and `copy` stop before exporting or uploading anything when
  no management connection is paired with the destination.
- Readable output for `connection add` and `rename`, `project create`, the
  lifecycle commands and their `--dry-run` previews, `project export` and
  `verify` (which now count notes), an empty trash, `server status`,
  `server user list` and `server credential list`. Lifecycle commands no
  longer print the saved request path unless the response is uncertain.
- Clearer refusals: a taken connection name (checked before contacting the
  server), a taken project name, an existing export file, writing to an
  archived project, and `purge`, `restore` or `unarchive` on a project in the
  wrong state. Server refusals no longer name internal tools.
- Connections added before 0.13 show their SSH host instead of "local
  command", and a short account ID until `connection check` learns and keeps
  the account name.
- In a `contitext-next` candidate, `setup` suggests only the agents a
  candidate can install.

- Fix `contitext project import` and `copy` against a server: importing needs
  the `project_import` operation, which agent credentials do not carry, so the
  server refused them and the CLI reported an unconfirmed response instead of
  the refusal. Import requests now use the management connection paired with
  the destination (same server and account); reads stay on the agent
  credential. Without one, the command says how to add it. Server refusals
  during an import are no longer reported as unconfirmed responses.
- Rewrite `docs/commands.md` as the 0.13 command reference: every visible
  terminal command with its options, management credentials, chat commands,
  and renamed and removed commands. A test parses every example in it and
  fails when a visible command is not documented.
- Add the preview management endpoint
  `PUT /v1/management/projects/{workspace}/{project}/name` used by
  `contitext project rename`. It needs a management credential with project
  management rights, refuses archived projects and records an audit event only
  when the name changes. The REST contract snapshot gains this route.
- Add the preview read endpoint `GET /v1/projects/{project}/events`, a
  project's events newest first with `limit`, `cursor` and repeatable `kind`
  filters. It needs read access, returns the instance and account identity
  headers like the management API, and backs `contitext context log`. Both
  the REST app and the deployed HTTP server (`contitext server run`) serve it.
- Add terminal `contitext context show|log|search|record`. `record` writes a
  note, decision or question through a dedicated `terminal:<project>` scope, so
  chat bindings are untouched; an unconfirmed write prints a retry command that
  reuses its idempotency key.
- Add the preview `GET /v1/management/workspaces/{workspace}/people?name=`
  lookup: active human or agent accounts with exactly that name (at most 10),
  with their role in the workspace. Only workspace owners with a management
  credential may ask. Management member lists now include each member's name.
- Add `contitext share list|add|remove|leave`, which names people by account
  name (or account ID) and reads fresh revisions before every change. Adding
  someone outside the project's workspace requires `--add-member`, because
  workspace members can create projects there. `--workspace W` manages a
  workspace's members with the same commands. The 0.12 `contitext sharing`
  command is hidden and prints its replacement; it is removed in 0.14.
- Email addresses are not looked up: Core stores no email. Contitext Cloud will
  map them when its accounts exist.
- Add `contitext agents install|status|remove`. The adapter installer now ships
  in the package (scripts remain as compatibility entry points). `status`
  compares each agent's MCP entries and instructions with this computer's
  connections and reports when a refresh is needed. `remove` takes out only the
  entries, launchers and instruction blocks Contitext wrote, keeps a backup, and
  refuses if any other setting would change. Lifecycle hooks keep their
  separate advanced commands.
- Add `contitext setup` (also shown by plain `contitext`): an offline view of
  what is set up on this computer and the next command to run.
- With `CONTITEXT_HOME` set (a `contitext-next` candidate), `agents
  install|status|remove` work in `$CONTITEXT_HOME/agents` and accept only
  Claude Code and Codex, whose configuration directories `CLAUDE_CONFIG_DIR`
  and `CODEX_HOME` can move. Install prints the command to start a sandboxed
  session; the real agent settings are never read or changed.
- A `contitext-next` candidate names itself in usage lines and command hints
  (`contitext-next project list`), so following a hint never runs the
  installed release. `scripts/install-next.sh` sets `CONTITEXT_PROGRAM` for
  this; chat syntax, paths and JSON field names are unchanged.
- Chat: add `contitext: connections`. `contitext: status` now covers `current`
  and `get`, which still work after a notice until 0.14. Both reference parsers
  return `command: "status"` with `deprecated_alias` and `notice` for them, and
  their help no longer lists them; the chat grammar snapshot records this.

## 0.12.0 — 2026-12-06

- Permit operator cancellation of blocked account deletions after the normal
  deadline, and add exact-request inspection/retry without changing the original
  identity confirmation or restoring revoked credentials.
- Isolate maintenance item transactions and persist fair batch progress. Errors
  or blocked accounts now print `FAILED` and exit 1 in both maintenance commands;
  JSON documents retain their fields. Infrastructure failures stop the run.
- Refuse human management credentials at server MCP and context REST boundaries.
  Cap new/rotated database and external management grants at 24 hours. Add the
  preview authenticated `/v1/management/identity` endpoint and explicit
  `connection inspect/add --management`; terminal management enrollment no
  longer uses MCP and is excluded from agent configuration and shared defaults.
- Reject new connection aliases beginning with `-`, while keeping existing
  aliases readable for explicit rename. Isolate malformed peer results in
  `project list --all` without hiding healthy connections.

- CLI commands print human-readable output by default; use `--json` for
  machine-readable output. Scripts that parse CLI stdout must add `--json`.
  The flag works globally and at every subcommand; errors use stderr in human
  mode and JSON on stdout in machine mode. Maintenance failure exits are
  corrected as described above; other command exit codes are unchanged.
- Refresh installed route helpers with explicit `--json` during adapter install
  and local upgrade. Version/upgrade helpers, MCP and native hook protocols keep
  their machine contracts. Add terminal import progress and
  `doctor --undeliverable` for private retry diagnostics.
- Accept a final `--dry-run` on chat `upgrade` in both reference parsers and
  installed instructions. Forward it unchanged to the JSON helper so preview
  never becomes an installation. Other strict argument rules remain intact.

- Add project archive/unarchive, 30-day project and workspace trash, owner-only
  restore and explicitly confirmed permanent purge. Workspace trash overlays
  each project's original state. Archived projects stay readable and exportable.
- Introduce explicit `human_management` credentials for destructive management
  operations. Context credentials, old wildcards and delegated actors do not gain
  these rights. No destructive MCP or chat command is added.
- Add self-service account deletion requests, immediate credential revocation,
  operator-only cancellation within seven days, and delayed erasure through the
  existing identity-erasure implementation. Existing shared contributions remain
  pseudonymously attributed; cancellation never revives old credentials.
- Add migration 0013, durable lifecycle audit/receipts and an irreversible purge
  fence. Run `contitext migrate` after a verified backup. Downgrade is refused
  after purge or erasure, and while lifecycle state or receipts would be lost.
- Add `connection remove`, retired conversation routes, private undeliverable
  pending writes and doctor diagnostics. Shared or externally managed credential
  files require explicit ownership confirmation before removal. Missing or damaged
  credential files do not prevent local removal; uncertain shared credentials are
  retained and the remaining server-revocation obligation is reported.
- Add reversible chat archive/unarchive and `list --archived` through the installed
  helper. Accept exactly one trailing `?`, `.`, `。` or `？` on command names;
  arguments and first-line/user-authorship boundaries remain unchanged (#29).
- Establish the stable integration contract, deprecation policy and reviewed MCP,
  REST OpenAPI and chat-grammar snapshots. Management and operator APIs remain
  preview. Snapshot changes require release notes in the same change.
- Reduce normal PR CI to Python 3.13/PostgreSQL 18 with full tests, syntax lint and
  contracts; condition packaging rehearsals on relevant paths. Main/nightly run
  the full matrix. Release verifies and promotes retained artifacts from a
  successful trusted full-matrix run of the exact tagged commit.
- Enter the stabilization period: 0.12.x releases address bugs, security and
  dependency maintenance. Record feature requests for later planning based on
  real use of the stable integration contract; no 0.13 scope is committed.
- Preserve imported event origins in context search results, including paginated
  results and histories exported and imported again. Search now reports the same
  historical attribution as context reads and portable exports, instead of
  incorrectly labelling imported records as legacy caller-supplied data. No data
  migration or client protocol change is required.

## 0.11.0 — 2026-12-05

- Add `project package`, offline `project package-verify`, and resumable
  create-only `project import` between compatible Core instances. Explicit batch
  mappings and verified named HTTP connections never change conversation routes.
- Add migration 0012, bounded import staging, owner-only `project_import`,
  asynchronous HTTP activation with live authorization checks, expiry maintenance,
  and atomic publication of complete projects. No ACLs or credentials are copied.
- Preserve equal-timestamp event order when IDs collide, rewrite internal
  lifecycle references, retain earliest historical origins, and verify normalized
  destination content before committing. Portable exports report imported
  provenance without asserting local authentication.
- Refuse schema downgrade after any completed import, including after workspace
  purge. Add the import guide, upgrade procedure and separately authorized
  live-migration checks. No live data move is performed by the release.
- Include imported origin rows in operator storage usage, matching the bytes
  enforced by workspace import and write quotas.

- Add maintainer and engineering-workflow documentation, a design reading guide,
  and a documentation index preserving historical release validation.

- Use one connection default for the terminal and new conversations. Explicit
  selections and existing conversation routes take precedence; setting or clearing
  the default never moves an active route. `connection use` is deprecated in 0.11.x.
- Show the connection before project references, add explicit `list --all` in
  terminal/chat, and retain successful results when another connection is offline.
- Add the optional Contitext Cloud preset with a packaged authenticated instance
  pin and hostname/UUID-based official label. It never sets a default or changes
  Core authority, quotas, tools or import behavior.
- Core upgrades require a backup, migration 0012 and refreshed runtime grants.
  Completed imports prevent schema downgrade; use a verified pre-import backup
  for rollback. Import and hosting integration contracts remain preview for 0.11.x.

## 0.10.4 — 2026-12-05

- Add explicit `contitext upgrade [latest|VERSION]` and the matching chat command
  for the current host's CLI/connector. Default to patches in the current series;
  explicit `latest` or a version can cross series after a conservative Core-use
  check. Unknown use needs a user-supplied `--connector-only` attestation, which
  cannot bypass known Core use. Resolve stable, non-yanked PyPI releases,
  reject downgrades and invalid targets, and verify the installed version and
  connection protocol with a fresh interpreter. Same-version requests refresh
  managed instructions without reinstalling. `--dry-run` previews the plan.
- Support standard isolated pip/uv environments, pipx, uv tool, Homebrew and
  managed `client-current` environments. Managed upgrades stage beside the old
  environment, retain dependencies, verify before activation and retain the old
  runtime. Homebrew must offer the requested version; custom installations get
  manual guidance. No remote service or database is upgraded.
- Refresh only existing owned managed instruction blocks for this installation,
  including the trusted local upgrade helper. Preserve surrounding user text,
  routing data, credentials and native MCP configuration. Ship the canonical
  protocol in wheels so refresh does not need a source checkout.
- Check the database schema at stdio MCP startup before database-dependent
  authentication or identity reads. Reject mismatches with safe backup/migration
  guidance instead of later SQL errors. No automatic migration is introduced.
- Allow two hours for Homebrew source builds and clarify same-version dry runs.
- Record private upgrade logs, backups and receipts. Report partial failure and
  reload requirements separately: installing code never proves an existing host
  loaded it. No automatic upgrade, new MCP tool, or database migration is added.

## 0.10.3 — 2026-12-05

- Let an immediate first connector tool call wait for the initial handshake,
  within the existing five-second connection budget. Ephemeral MCP clients no
  longer report a false outage on every healthy cold start. Local initialization
  and tool discovery remain available offline; known outages still fail promptly.
- Report an unfinished initial attempt as `connection_starting`. Cancellation
  and startup timeout never queue or replay a write. Version probes wait for
  startup to settle before reporting the remote build.
- Document verification through the actual client, separate instruction updates,
  and a direct-upstream workaround for one-shot clients using older connectors.
- No database migration, authorization or MCP tool-schema change. Upgrade and
  reload the local connector to receive the fix; a Core-only upgrade does not
  replace an already running client process.

## 0.10.2 — 2026-12-04

- Limit anonymous REST and remote MCP `/version` to `version`, `protocols` and
  `compatibility`. Build commit/time and cached update status remain available
  locally and through authenticated remote MCP metadata. No tool schemas change.
- Make background update checks in long-running Core and connector processes
  opt-in with `CONTITEXT_UPDATE_CHECK=1`. Interactive version notices and explicit
  CLI checks remain enabled by default; `CONTITEXT_UPDATE_CHECK=0` and CI disable
  all checks. No automatic upgrades or database migrations are introduced.
- Require a matching, dated CHANGELOG heading and reject current-version
  unreleased/candidate wording in README and documentation before publication. The 0.10.1
  heading is corrected in maintained source; its published tag and archives are
  unchanged.
- Constrain OpenTelemetry API below 1.46 until FastAPI supports its changed
  logger API. Fresh installs otherwise fail on HTTP requests and health checks;
  the release matrix exercises the compatible dependency resolution.
- Resolve Homebrew candidate dependencies from the candidate source archive's
  metadata instead of reusing the older upgrade baseline's resources.

## 0.10.1 — 2026-12-04

- Embed the software version, commit SHA and UTC build time in distributions;
  preserve source-archive identity and flag modified development builds.
- Add `contitext version [--json]`, explicit named/profile version probes, and
  public `GET /version` on REST and remote MCP HTTP. Correct MCP initialization
  to report Core's version instead of the SDK's version; report connector and
  Core identities separately without changing the eight tool schemas.
- Add optional, cached public-release checks and `contitext update-check`.
  Use the PyPI JSON API and ignore prereleases, empty and fully yanked releases;
  a GitHub announcement alone no longer triggers a package update notice.
  Limit attempts and terminal notices to once per 24 hours across processes and
  restarts; disable them in CI and with `CONTITEXT_UPDATE_CHECK=0`. Keep normal
  operations nonblocking and MCP/machine stdout clean. Never install automatically.
- Repair caller-owned cache directory/lock/file permissions to 0700/0600. If that
  is impossible, show an actionable local path diagnostic in `version` and
  `update-check` without exposing local paths through public version metadata.
- Include version, build commit, installation method and cached update status in
  `doctor`, including configuration failures. Add `contitext: version` via the
  installed local CLI helper, with no project binding or additional MCP tool.
- Show manual upgrade commands for detected installations. Declare protocol
  ranges and client compatibility metadata; reject unsupported managed clients
  before forwarding operations, with actionable upgrade instructions. Keep 0.9
  and 0.10 clients supported and retain the existing bare `--version` output.
- Document [manual upgrades and reloading existing connections](docs/upgrading.md).
  This patch has no database migration or authorization-policy change.
- Accepted scope: no `self-update` in 0.10.1; manual upgrade commands only, with
  self-update planned for a later patch. No `contitext_version` MCP tool: use
  `serverInfo`, `capabilities.experimental` and `list_tools` `_meta` while keeping
  all eight tool schemas unchanged. Cloud/hosting compatibility is exposed through
  `GET /version` and MCP metadata, not response headers.

## 0.10.0 — 2026-12-04

- Add named private connections pinned to authenticated instance/principal UUIDs,
  independent persistent MCP entries and conversation-local route selection.
  CLI defaults and alias changes cannot redirect an existing route or pending write.
- Preserve exact destinations, provenance and idempotency keys when migrating
  legacy outboxes/mappings; fence interrupted copies and stale binding revisions.
- Add human, agent and service-account identities, project-bounded credentials,
  current human sponsorship and explicit collaboration-policy preview/activation.
  Binary/schema upgrades retain existing legacy authority and reader export.
- Store server-derived event authentication separately from caller labels; add
  atomic permission audit, bounded security retention and authorized audit views.
- Add revisioned workspace/project sharing APIs and a named-connection remote CLI,
  with recipient generations, idempotent receipts, last-owner protection and
  removal/readmission fences. Consumers own invitation orchestration.
- Add exact-confirmation trusted identity erasure with dependency previews,
  tombstones and retry receipts, preserving other members' shared project history.
- Add migrations 0007–0011 and published 0.9.0/0.9.1 upgrade rehearsals. Keep all
  eight context MCP tool names and legacy single-profile configurations compatible.
- Record native-client routing/recovery and independent-identity acceptance, plus
  explicit coverage limits in the [0.10 acceptance report](docs/acceptance-0.10.md).

## 0.9.1 — 2026-12-03

- Repository moved to contitext/contitext; MCP Registry name is now
  io.github.contitext/contitext; container images publish to
  ghcr.io/contitext/contitext.
- No product behavior, schema, package name or license changes. The separately
  versioned npm alpha continues to pin Python 0.8.4; Homebrew stays in its existing tap.

## 0.9.0 — 2026-12-03

- Add authenticated Streamable HTTP MCP with request-scoped identity, resource-bound
  credentials, authoritative token introspection and bounded remote requests.
- Add external-subject identity mapping and a trusted versioned operator interface
  for provisioning, scoped credentials, policy, suspension and workspace purge.
- Add a persistent local SSH/HTTP connector with offline startup, bounded recovery,
  account pinning and explicit unknown-write reconciliation without a write queue.
- Enforce workspace quotas across processes and credentials; provide complete
  authorized portable export and restricted runtime database roles.
- Add verified linux/amd64 and linux/arm64 OCI images built from the release wheel,
  with provenance, SBOM, scans, remote MCP and backup/restore checks.
- Add additive schema migrations 0005/0006 and upgrade/recovery guidance. Existing
  stdio/REST tools, project identities, bindings and opt-in hooks remain compatible.
- Workspace purge preserves shared identity and audit records. Complete principal
  identity erasure is not included; it is tracked as a separate 0.9.1 follow-up.
- Rehearse Homebrew upgrades with an explicit disposable-database migration and
  logical integrity comparison, including repeated stable releases.
- Show common project commands and nested help examples in top-level CLI help,
  with clearer project action descriptions and documentation.
- Add an alpha npm launcher for the published Python 0.8.4 CLI/MCP server,
  with pinned uvx execution, argument/stdio/signal forwarding and package tests.

## 0.8.4 — 2026-11-24

- Add the project Homebrew tap, checksummed source/dependency generation and
  stable-release update PR automation with macOS/Linux package acceptance.
- Keep generated Homebrew hook/plugin Python paths on the verified `opt` link
  so upgrades can remove old Cellar directories without breaking those profiles.
- Document native package installation, explicit database/agent setup, upgrade
  preservation, uninstall and release-token rotation. No schema or MCP API change.

## 0.8.3 — 2026-11-23

- **Breaking chat syntax:** replace `!! contitext` and all old chat aliases with
  `contitext:`. Accept input-method full-width colons, case-insensitive prefix and
  command names, and horizontal spacing; preserve argument text without Unicode
  normalization. Empty commands display help; unknown commands display an error.
- Unify installed instructions across the eight supported agents and retain Zed's
  manual MCP integration. Add shared Python/JavaScript/shell syntax fixtures and
  document instruction, parser, automation bridge and actual runtime boundaries.
- Keep terminal CLI entry points, eight MCP tools, schema, ACLs, project bindings,
  checkpoints and session automation unchanged. Reinstall client instructions and
  reload sessions when upgrading; updating only the server does not change them.

- Clarify the README's existing opt-in project resolution and lifecycle automation,
  and link directly to the current stable release. No runtime behavior changes.

## 0.8.2 — 2026-11-22

- Add read-only hook diagnostics, content-free local outcomes, safe generated-hook
  removal and explicit timeout budgets. Exercise all eight automation bridges
  from installed wheel and Docker artifacts; distinguish runtime activation from
  configuration and contract test coverage.

- Export optional native adapters for Hermes memory-provider lifecycle, OpenClaw
  prompt/finalization hooks, and OpenCode 2 context/events. Preserve explicit
  scope bindings, keep compression lineage private, and require runtime-owned
  activation and permission review.

- Add native lifecycle adapters for Copilot CLI, Cursor desktop and Gemini CLI,
  including bounded startup, exact conversation identity, candidate capture where
  final response text is available, and safe retries without transcript ingestion.

- Add opt-in user-level MCP/instruction installers for Copilot, Cursor, OpenCode
  and Gemini CLI. Preserve restrictions and unrelated configuration; require an
  explicit OpenCode major-version layout and document runtime/profile differences.

## 0.8.1 — 2026-11-22

- Add opt-in candidate progress capture after responses, explicit intermediate
  checkpoints, and bounded compaction/end/interruption retries. Persist private
  pending work before network delivery; pin replay to the exact authorized
  binding and reject stale timestamps atomically.

- Add explicit task/candidate/lifecycle metadata and bounded context assembly.
  Select relevant handoffs, effective decisions and unresolved questions while
  preserving immutable history and the existing eight MCP tool names.
- Add an additive metadata migration, 0.8.0 integrity rehearsal, safe downgrade
  refusal and metadata visibility in Markdown readers.

- Add opt-in Codex and Claude Code session-start hydration, with bounded worker
  cleanup, explicit identity, binding recheck and failure-open behavior. Preserve
  unrelated client settings and require normal hook trust review.

- Add opt-in, connection-scoped local project mappings and authorization-checked
  MCP resolution. Preserve manual selections with atomic bind-if-unbound; reject
  ambiguous remotes and never infer a project from a basename.
- Deliver the four automation capabilities together after focused PRs, full CI
  and installed-artifact acceptance; retain explicit selection and progress writes.

## 0.8.0 — 2026-11-22

- Release workspace isolation, managed credentials, upgrade integrity checks and
  the complete native/Docker two-agent workflow as the normal 0.8 release.
- Align package, Registry, installation examples and security documentation with
  the stable version; preserve the runtime behavior validated for 0.8.0rc1.
- Use maintainer review, full CI and documented operational rehearsals for release
  acceptance. External testers and prerelease numbering are optional.

## 0.8.0rc1 — 2026-11-22 (prerelease)

- Define the self-hosted release plan, workspace/identity boundaries and acceptance gates.
- Add opt-in database-backed credentials with hash-only storage, private one-time
  file delivery, expiry, rotation, revocation, import and lifecycle audit metadata.
- Reauthenticate database credentials for each HTTP request, MCP tool call and
  Markdown reader refresh; preserve the default configuration authentication mode.
- Add an additive credential migration and refuse destructive downgrade once
  credential history exists.
- Add workspace membership, immutable project UUIDs, workspace-local slugs and
  explicit qualified references across REST, MCP, bindings, search and exports.
- Preserve historical data and permissions through a transactional migration;
  add owned workspace bootstrap and read-only upgrade integrity checks.
- Add per-client launchers and protected credential overlays so configuring a
  second agent cannot silently change the first agent's connection.
- Add workspace-aware diagnostics, a two-identity first-use tutorial, and
  namespace-aware reader, installer and Registry configuration guidance.

- Rehearse installed-wheel and Docker onboarding, restart and verified restoration;
  record candidate evidence separately from pending independent first-use tests.

## 0.7.1 — 2026-11-18

- Add authenticated, read-only Markdown exports for Obsidian and other readers.
- Show project state and complete event history with readable payloads and source metadata.
- Support selected projects or automatic discovery, periodic refresh, refresh status,
  safe output ownership, and removal of revoked projects on successful full refreshes.
- Add an opt-in Compose reader with automatic restart and freshness health checks.
- Add a complete getting-started tutorial and native, Docker, and remote reader guides.
- Align current release examples, security guidance, and all eight MCP tool listings.
- Preserve the database schema, existing curated Markdown, and all MCP contracts.

## 0.7.0 — 2026-11-17

- Add `!! contitext list` and `!! contitext create ID --name "Name"`, backed by
  `project_list` and `project_create` MCP tools and matching REST endpoints.
- List only projects granted to the authenticated caller, with bounded pagination.
- Create a project and its caller-owned ACL atomically without selecting a chat
  project, exposing an owner override, or overwriting existing project IDs.
- Default CLI project creation to the configured MCP identity; preserve explicit
  owner UUIDs as a trusted operator override.
- Respect writer fencing and preserve generic conflict errors for hidden IDs.
- Preserve existing bindings, schema, and the original six MCP tool contracts.
- Expand complete legacy tool allowlists while preserving custom restrictions.
- Document repository independence and distinguish status metadata from archival.
- Add PostgreSQL 18 CI coverage alongside the supported PostgreSQL 16 baseline.


- Add a repeatable adapter installer for Codex, Claude Code, Zed, Hermes, and
  OpenClaw, with configuration backups, dry runs, and explicit legacy migration.
- Document shared-server client setup without installing another database.

## 0.6.0 — 2026-11-17

### Self-hosting

- Support two documented installation paths: a native PyPI package with your own
  PostgreSQL database, or the public Docker Compose stack.
- Initialize private configuration with a chosen project and fresh credentials.
- Manage projects, principals, and access grants from the `contitext` CLI.
- Diagnose configuration/database/identity/access without writing data.
- Generate native, Docker, or SSH stdio MCP client configuration without embedding
  credentials. Native MCP can run without REST.
- Document client setup, credential changes, backup/recovery, and deployment migration.

### Integrity and recovery

- Require event and handoff writes to match the authenticated caller's persisted
  conversation binding. Validation and insertion share a transaction with rebinds.
- Seed Compose only on an empty deployment so restart does not restore revoked
  access or overwrite later project metadata.
- Accept explicitly configured legacy Markdown marker prefixes during recovery
  without rewriting curated content or duplicating projected events.
- Preserve literal project names across native and Compose configuration parsing.
- Normalize plain PostgreSQL URLs to the installed psycopg driver.

### Upgrade notes

No database migration is added; the six MCP tool schemas remain unchanged.
Unbound or mismatched writes now return HTTP 409 or an MCP tool error. Bind the
conversation explicitly before writing, and before retrying an event after
switching away from its project. A resumed session can keep its existing binding.

Administration requires trusted database access. Token additions/removals still
use protected configuration and require process restarts; ACL changes do not.
Existing data, identity IDs, scope IDs, tokens, and optional Markdown must be
preserved during a deployment migration. There is no automatic live cutover.

Validation includes 86 tests across Python 3.11–3.14, a Python 3.14 dependency-floor
job, installed-wheel acceptance, actual Compose/MCP restart behavior, and an
isolated database/Markdown restore and projection replay rehearsal.
