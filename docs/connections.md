# Connections

A **connection** is a user-named local entry for one **account** (authenticated
principal) on one **instance** (Core deployment, identified by its UUID).
A **host** is the agent application, such as Codex or Claude Code. Several
connections may use the same instance with different accounts. Self-hosted,
organizational, third-party and official services have the same Core capabilities.
There are no built-in "private" or "hosted" connection types.

Each generated MCP entry runs its own persistent connector. Conversation routing
uses a private local helper. Keep existing pending work on its original profile
until explicitly verifying and migrating it.

## Connect to Contitext Cloud

Contitext Cloud at [contitext.com](https://contitext.com) is the official service.
If you already have access, save the credential supplied for your account in a
private, mode-0600 JSON file with a `token` field. Do not put its value in shell
history or the connection registry. Enroll the convenience preset:

```sh
contitext connection add contitext-cloud --preset contitext-cloud \
  --credential-file /absolute/private/cloud-credential.json
contitext connection list
```

Choose any connection name you prefer. The preset supplies
`https://api.contitext.com/mcp` and verifies the authenticated instance UUID against
`468031e9-5002-41fc-872e-9ceeee573695`, shipped in the release package. A mismatch
refuses enrollment without writing a connection. Listing and status display
`official` only when both the enrolled UUID and hostname match the packaged
identity. A familiar connection name alone does not establish identity.

The preset contacts the network only when explicitly enrolled. It never chooses
a default or grants additional features, limits or migration privileges. If the
service is re-established with a new UUID, a new package release and its release
notes must announce the replacement identity. Normal software upgrades and moving
the same database to another machine preserve the UUID.

## Connect to another instance

Start with an absolute connection JSON path: either `command`/`args` for
stdio/SSH or `url`/`credential_file` for authenticated HTTP. Configure TLS or SSH
trust first. Credential files stay private; tokens are not copied into the registry.

```sh
contitext connection inspect --profile /absolute/private/endpoint.json
contitext connection add personal --profile /absolute/private/endpoint.json \
  --expect-instance INSTANCE_UUID --expect-principal PRINCIPAL_UUID
contitext connection list
contitext connection client-config
```

Use the exact UUIDs returned by authenticated inspection and verify the intended
account and instance. Enrollment reconnects and compares both before writing.
An older server without instance metadata cannot be enrolled as a verified profile.

The default registry is `~/.config/contitext/connections.json`. Override it with
`--connections-file /absolute/private/connections.json` before the subcommand.
Registry and profile files are caller-owned mode 0600 regular files; symlinks are
rejected. Names are case-sensitive, 1–64 ASCII letters, digits, underscores or
hyphens, with no leading hyphen for new names. Existing leading-hyphen aliases
remain readable for recovery: `contitext connection rename -- -old recovered`.
A local connection UUID survives `connection rename personal work`;
the profile path, instance and account UUIDs remain unchanged.

`connection list` shows name, instance UUID, account, default and official status.
It reports enrolled identities, not a live health check, and selects no project.
Generated entries are named `contitext-NAME`. Each invokes `contitext connect`
with its stable profile path. Install/reload them through the host's normal MCP
configuration. An authenticated account/instance mismatch blocks calls across
reconnects and restarts; restarting never accepts a different identity.

## One shared default

```sh
contitext connection default contitext-cloud
contitext project list
contitext project list --connection personal
contitext project list --all
contitext connection default --clear
```

Terminal and chat selection share one registry default. For `list`, `create` and
`use`, resolution is: **explicit connection > active conversation route (chat
only) > default > sole configured connection > ask the user to choose**. An
existing route always takes precedence over the default. Changing or clearing the
default never binds a project, changes an existing route or redirects pending work.
`connection use NAME` remains a deprecated alias in 0.11.x and prints a notice.

When the default is used, output includes `Using default connection NAME`.
Project lists and create/use/status/current results put the connection name
before the reference, for example `contitext-cloud · jessy/launch`, and include the
instance/account identity. Projects are resolved only inside the chosen connection.

`project list --all` and `contitext: list --all` query every configured connection
only on this explicit request. Results are grouped by connection, including a
separate error for an unavailable connection; successes are retained. The command
never changes a route and cannot be combined with `--connection`.

Remote project list follows pagination. Remote create uses the caller as owner;
no owner UUID is inferred. A failed create can have an unknown outcome: inspect
the original project before retrying. Unsupported remote administrative actions
fail instead of falling back to a local database. Use `--local-operator` for
trusted database administration when named connections are configured:

```sh
contitext --local-operator --env-file /absolute/operator.env project list
```

With no named connections, existing local CLI behavior is retained. Server
startup and explicit hook/connector profiles never consult the shared default.

## Identity metadata and profile contract

Authenticated MCP `tools/list` responses include `_meta`:

```json
{
  "io.contitext/connection_protocol": 1,
  "io.contitext/instance_id": "<instance UUID>",
  "io.contitext/principal_id": "<authenticated principal UUID>"
}
```

The protocol value is the integer `1`. UUID values are strings. The eight Core
context tools are unchanged. Standard stdio and HTTP entry points supply the
same database-owned instance UUID. Embedded applications must explicitly supply
it to `create_mcp_server`; omission is legacy metadata, not a verified instance.
The authenticated connector verifies both UUIDs before yielding a usable session.
Missing metadata on a previously verified profile is an error, never a fallback.

A verified profile has exactly `version: 2`, `identity`, and `transport` fields.
`identity` contains `connection_id`, `instance_id`, and `principal_id` UUIDs;
`transport` retains the existing stdio or HTTP profile format. State keys derive
from the immutable identity tuple instead of endpoint/name/token text. Existing
unversioned profiles retain their original configuration-hash keys. Enrollment
creates a new profile; it does not silently move legacy pending work or mappings.

## Operator lifecycle

Migration 0008 creates the database's singleton `core_instance` identity. Normal
upgrades, process restarts, HA access to the same database, and restoring the same
logical deployment preserve it. `upgrade-check` includes it in new snapshots and
rejects a changed identity when comparing a baseline that already contains one.
Runtime database roles can read but cannot update the identity table.

```sh
contitext --local-operator instance show
contitext --local-operator instance fork --expect-instance ORIGINAL_INSTANCE_UUID
```

`instance fork` is a trusted **offline independent-clone** operation. Stop every
serving process for the clone before running it; catalogs cache identity at
startup. It confirms the current UUID and atomically assigns a fresh one. Restart
only after completing the operator's clone isolation and credential policy.
Never run it for routine upgrades or same-deployment recovery. Existing profiles
continue to identify the original deployment and reject the clone; enroll new
profiles explicitly. Cross-instance imports must not copy `core_instance`.

Downgrading below 0008 removes the metadata table. Re-upgrading creates a new
UUID, so previously enrolled clients stay blocked. Restore the original database
identity from a verified same-deployment backup, or explicitly enroll the new
identity. Do not work around this check by replacing a verified profile with an
unversioned one. Tombstone-related downgrade restrictions from migration 0007
still apply; see [identity erasure](identity-erasure.md).

## Conversation selection

A shared default can choose a connection for a new explicit selection, but never
chooses a project or changes an existing route. Installed named adapters include
the exact helper executable/registry and immutable identities. The agent reads its
private route, then verifies the selected server's `project_current`. Only
`list`, `create`, and `use` accept a leading chat `--connection NAME`:

```text
contitext: list --connection personal
contitext: create --connection personal team/launch --name "Launch"
contitext: use --connection personal team/launch
```

List/create do not bind or switch. Without a flag, use the active route, shared
default or sole configured entry, in that order; otherwise require a choice.
All other project commands use the selected route. Text resembling flags inside
search/record/checkpoint/handoff payloads remains literal.

The equivalent helper operations are:

```sh
contitext connection route current --scope-id codex:stable-conversation
contitext connection route resolve --scope-id codex:stable-conversation
contitext connection route select --connection personal \
  --scope-id codex:stable-conversation --session-id stable-session \
  --project team/launch --expect-revision unbound
```

Use the returned revision for later selections. An existing target requires
`--handoff-file /absolute/private/handoff.json` if material work is unsaved, or
`--no-unsaved-work` if there is none. The handoff file is a complete Core
`context_handoff` request for the original binding, including its revision and
original idempotency key. The helper performs that authenticated handoff before
binding/reading the destination. Selecting the identical target needs no empty
handoff. It never generates or repeats an application write automatically.

Routes are caller-owned 0600 files under the registry directory's private
`.contitext-routes` directory, keyed by a hash of the stable conversation scope.
The route stores the immutable identity tuple, exact profile path, authoritative
binding and revision. Selection serializes with local scoped calls and publishes
only after the target has been bound, read and rechecked. A concurrent selection
with an old revision fails. A remote binding change fences writes until explicit
selection refreshes it. The agent still decides whether chat contains unsaved
work; local state cannot infer that from arbitrary conversation text.

Selection errors report the phase, observed local revision, acknowledged old
handoff event and known destination binding. A destination binding may exist even
though its context read failed and the original route remains selected. A write
whose acknowledgement was lost is marked potentially unknown. Reconcile against
the original target/key; do not claim rollback across independent instances.

The eight Core context tool names are unchanged. Verified **local connectors**
require `route_scope_id` on `context_get`/`context_search` and strip it before
forwarding. Scoped writes use their existing `scope_id`; the connector confirms
both identity and binding and supplies `expected_binding_updated_at`. That optional
revision fence now also exists on Core `context_handoff`. Direct local
`project_bind` on a verified connector directs the caller to the helper, which
performs the underlying Core bind before publishing the route. Legacy profiles
retain their original signatures and binding behavior.

Supported hosts must expose independently named MCP entries and permit the
installed local helper through their normal execution permissions. A host with
only MCP tool access cannot persist verified routes with this design; report that
limitation without pretending to save state. Native Codex and Claude Code
version/transport evidence is recorded in [release acceptance](acceptance-0.10.md).
Zed/ACP remains unverified for 0.10 named routing and is not a launch-client gate.
The helper is a one-shot client of Core, not a multiplexing MCP server.

## Lifecycle state and explicit migration

Verified hooks follow only the conversation's saved route, even when their
initial profile points at another configured connection. They never recover a
missing route from a directory, shared default or matching scope on another server.
New candidates use the selected immutable identity and binding; old pending
requests keep their original destination/revision and are not retagged on a
switch. An alias change or same-principal credential rotation keeps the state key.
Existing direct database readers remain local operator interfaces; remote CLI
selection cannot redirect their output or enable unsupported remote export.

Before migration, stop old hook workers and upgrade the local installed package.
Back up the private state and retain the original unversioned transport profile.
Enroll the endpoint, explicitly select the existing conversation/project, and
confirm the returned binding revision without rebinding it unnecessarily:

```sh
contitext connection migrate-state personal \
  --legacy-profile /absolute/private/old-profile.json \
  --state-dir /absolute/private/outbox \
  --scope-id codex:stable-conversation \
  --expect-binding-revision EXACT_RETURNED_TIMESTAMP
```

The original endpoint must now provide authenticated metadata proving the same
instance/principal as the enrolled profile. Both must return the identical
original binding; legacy servers without metadata cannot be verified. The
migration preserves each complete request, payload, source and idempotency key.
Only private routing envelopes/filenames change. Add both `--mappings OLD` and
`--output-mappings NEW` to copy explicit mappings to the verified identity key;
the source is retained and different existing output is refused.

A durable migration receipt blocks the old source before any copy and blocks
incomplete destination delivery. Resume with the identical arguments after an
interruption. Once complete, acknowledged destination files may disappear
normally. Candidates pinned to other revisions remain unchanged, blocked and
counted as unresolved; they require explicit reconciliation. Do not edit the
receipt to unblock old binaries. Older workers do not understand this fence,
which is why stopping/upgrading them first is required. Migration is local only;
it never copies context across instances or sends pending application writes.


## Removing a connection (0.12 candidate)

`contitext connection remove NAME` confirms bound conversation routes, clears a
matching default and removes the local enrollment. It attempts self-revocation
when reachable and warns if a credential remains valid. Shared credentials are
retained. External credential files need the explicit `--remove-credential-file`
ownership declaration before deletion. No server project or content is deleted.
A retired route requires explicit `use`; it never falls back to another account.
See [lifecycle and undeliverable writes](project-lifecycle.md).

## Terminal-only management connections (0.12 preview)

Use `connection inspect --management --profile FILE` and
`connection add management --management --profile FILE --expect-instance UUID
--expect-principal UUID` for a separately issued human management credential.
The authenticated identity endpoint replaces MCP discovery on this path and
requires matching instance/account pins. Management profiles are excluded from
agent configuration, chat routing and shared defaults; use an explicit
`--connection management` with lifecycle commands. Ordinary context connections
and their fallback resolution are unchanged. See [lifecycle](project-lifecycle.md).
