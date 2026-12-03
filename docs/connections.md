# Named connections (unreleased 0.10 foundation)

A named connection is a private local profile for one authenticated Core instance
and one principal. Each generated MCP entry runs its own persistent connector.
This foundation does not yet implement conversation route switching, chat
`--connection` syntax, or migration of existing hook/outbox state. Those are
separate C10-1 acceptance requirements. Keep existing installations on their
original profiles until that migration is available.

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

Only remote project list/create are included in this foundation. Unsupported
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
