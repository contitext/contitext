# Named connections

A named connection is a private local profile for one authenticated Core instance
and one principal. Each generated MCP entry runs its own persistent connector.
Conversation routing uses a private local helper and explicit selections. Native
host acceptance remains separate from installed-package and SDK tests; see the
supported-host requirements below. Keep existing pending state on its original
profile until explicitly verifying and migrating it.

## Enroll an authenticated endpoint

Start with an existing absolute connection JSON path: either `command`/`args`
(for stdio/SSH) or `url`/`credential_file` (for authenticated HTTP). Configure TLS
or SSH host trust first. Credential files stay private; no token is copied into
the connection registry or generated client JSON.

```sh
contitext connection inspect --profile /absolute/private/endpoint.json
contitext connection add private --profile /absolute/private/endpoint.json \
  --expect-instance INSTANCE_UUID --expect-principal PRINCIPAL_UUID
contitext connection list
contitext connection client-config
```

Use the exact UUIDs returned by the authenticated inspection and verify the
intended account and deployment. Enrollment reconnects and compares both before
writing anything. An endpoint name or a UUID received through an untrusted
transport is not proof of identity. An older server without instance metadata is
reported as `verified: false` and cannot be enrolled as a verified profile.

The default registry is `~/.config/contitext/connections.json`. Override it with
`--connections-file /absolute/private/connections.json` before the subcommand.
The registry and UUID-named profile files are caller-owned mode 0600 regular
files. Symlinks at those paths are rejected. Names are case-sensitive ASCII,
1–64 letters/digits/underscores/hyphens, starting with a letter. A local immutable
connection UUID survives `connection rename private work`; the profile path,
instance UUID and principal UUID remain unchanged. Listing reports enrollment,
not a live health check, and does not bind a project.

Generated entries are named `contitext-NAME`; each invokes `contitext connect`
with the stable profile path. Install/reload them through the client's normal
MCP configuration. Native host routing acceptance is still required before
claiming multi-instance conversation support. An authenticated account/instance
mismatch blocks calls across reconnects and restarts. Enrollment of a different
target requires a separate explicit profile; restarting does not accept it.

## Interactive CLI selection

```sh
contitext connection use hosted
contitext project list --connection private
contitext project create team/launch --name "Launch"
```

`connection use` changes only the interactive CLI default. The explicit
`--connection` on a project operation overrides it for that command. Project
listing follows every returned page. Creation uses only the authenticated caller
as owner, and neither operation binds a conversation. Output identifies the local
connection, instance and principal UUIDs. A failed creation can have an unknown
outcome; inspect the original project before retrying.

Only remote project list/create are included in this interface. Unsupported
remote actions fail; they never retry against a local database. Once a CLI
remote default is selected, trusted database administration requires explicit
`--local-operator` before the command, for example:

```sh
contitext --local-operator --env-file /absolute/operator.env project list
```

With no named default or explicit remote selection, existing local CLI commands
retain their behavior. Server startup and existing explicit hook/connector
profiles do not consult this CLI default.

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

A CLI default never selects a conversation. Installed named adapters include the
exact helper executable/registry and immutable identities. The agent reads its
private route, then verifies the selected server's `project_current`. Only
`list`, `create`, and `use` accept a leading chat `--connection NAME`:

```text
contitext: list --connection private
contitext: create --connection private team/launch --name "Launch"
contitext: use --connection private team/launch
```

List/create do not bind or switch. Without a flag, use the active route or the
sole configured entry; multiple entries with no route require explicit choice.
All other project commands use the selected route. Text resembling flags inside
search/record/checkpoint/handoff payloads remains literal.

The equivalent helper operations are:

```sh
contitext connection route current --scope-id codex:stable-conversation
contitext connection route select --connection private \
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
missing route from a directory, CLI default or matching scope on another server.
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
contitext connection migrate-state private \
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
