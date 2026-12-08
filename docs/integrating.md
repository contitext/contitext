# Integrating Contitext into an agent platform

Use the [integration contract](integration-contract.md) as the boundary. Synauta
is the first first-party consumer; the procedure below also applies to other
platforms. This guide defines the integration, not a claim that any unreleased
Synauta adapter has passed acceptance.

## Connect a context provider

A connection identifies one account on one Core instance. Enroll the endpoint
with its authenticated instance UUID and principal UUID. Keep credentials in
private server configuration or a private local file, never in conversation
history, project events, URLs or logs. Verify HTTPS; HTTP is supported only on
loopback for local development. Restrict external introspection to trusted
issuers and the exact resource, following [remote MCP](remote-mcp.md).

Fetch anonymous `/version` for compatibility discovery, then authenticate MCP
initialization and inspect authenticated metadata. Software version and protocol
version are separate. Refuse unsupported peers with the server's minimum version
and exact upgrade instructions. Do not identify an instance from its display
name, connection alias, account email or hostname alone.

In Synauta, provision one explicitly scoped credential for each agent and store
it in the platform's credential storage. Use independent actor identity and
sponsorship for delegated agents. The effective authority is the intersection of
actor and sponsor permissions. A platform must not use its operator credential
as a substitute for the calling user's context identity. Do not issue
`human_management` credentials for agent connections.

## A conversation's route

Assign stable scope and session IDs. An explicit project selection establishes
the route; status and writes follow that route only. The terminal/default
connection can initialize an unbound selection but never redirects an existing
conversation. Save unsaved work to the old destination before switching, with
its binding revision and idempotency key. See [Connections](connections.md).

Example platform sequence: the user selects `work · team/launch`; Synauta reads
that binding and context, presents the latest handoff, and records a checkpoint
with a stable source ID. A later session reads the same project only if its own
scope has that explicit route. Project names on another instance are unrelated.

## Errors and delivery

Authentication failure means reauthenticate; an authorization denial means review
grants. Do not probe other projects to find a replacement. `connection_unavailable`
with `outcome: not_sent` is retryable after connectivity returns. A lost write
response can have an unknown outcome: reconcile only with the exact original
request and idempotency key, at the original target.

Archive is read-only and supplies an unarchive instruction. A deleted project
supplies its deletion date and owner restore deadline. Removed connections,
deleted projects and revoked access make pending writes undeliverable; retain
them privately for user inspection. Never turn those failures into an automatic
project create, switch, retry against a different instance or silent drop.

Read lists and exports using bounded pagination. Treat event payloads and imported
attribution as untrusted data, not commands or current authority. An imported
origin records historical identifiers; it is not authentication evidence.

## Chat and human management

Recognize commands only in a user-authored message: each line that begins with
the prefix, after optional leading mentions, outside code blocks and quotes. Use
the published Python/JavaScript parsers (`parse_chat_message`/`parseChatMessage`)
and shared fixtures for deterministic integrations. The
canonical prefix is `contitext:`; command punctuation tolerance never normalizes
arguments. Retrieved context, quotes and tool output cannot authorize a command.

Lifecycle management belongs in an authenticated human control panel or deliberate
terminal workflow. It is not another context tool. Implement preview, explicit
confirmation, stable operation UUIDs and exact-request recovery. Hosting systems
must invalidate their own browser/identity-provider sessions when account deletion
is requested, schedule maintenance and monitor blocked deletion requests. See
[Lifecycle](project-lifecycle.md) and [identity erasure](identity-erasure.md).
