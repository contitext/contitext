# Resilient local connector

The connector keeps the local MCP process alive when its remote SSH or HTTP
connection fails. It supports offline startup and recovery in the same client
session. It needs the Contitext package locally, not a local database or service.
The remote Core must advertise authenticated account metadata (0.9 or later).
Since 0.10.1, the connector reports connector and Core build identities
separately; see [versions, updates and existing connections](upgrading.md).

## Connection profiles

`contitext connection add` writes the connection profile; you do not write it
by hand. With `--ssh`, the connector opens an SSH tunnel to the server's loopback
HTTP service for each use. Resolve host trust and noninteractive SSH
authentication first. Connections to 0.12 servers through an SSH stdio command
keep working until those servers are upgraded.

For HTTP, create a connection profile containing references only:

```json
{
  "url": "https://context.example/mcp",
  "credential_file": "/absolute/private/contitext-token.json"
}
```

The credential file is caller-owned, mode 0600, and contains one `token` field.
Obtain a resource-bound Core credential or an externally authorized token through
the operator's supported credential delivery mechanism. The connector does not
read another client's OAuth cache. Rotate the token atomically in the same private
file; the connection fingerprint does not contain the rotating token. Never commit
the credential file. URLs with secrets, query strings or fragments are rejected.

`contitext agents install` writes one agent entry per connection. The entry runs
`contitext connect --connection FILE` through the installation's stable Python
path, which is why agent applications list it as a local (stdio) server. After
installing, reload MCP in the agent once; subsequent network recovery does not require another reload. Hooks
and plugin adapters can consume the original connection profile directly and
retain their bounded worker deadlines. Their existing candidate outbox remains
separate from interactive tool calls.

## Recovery and outcomes

Local initialization and tool discovery do not wait for the remote service.
Since 0.10.3, an immediate first tool call waits up to five seconds for the initial
connection attempt to finish. This supports clients
that launch a fresh stdio process for each call. Waiting is cancellable and does
not replay or retain a request after cancellation or timeout. An unfinished
initial attempt reports `connection_starting`, rather than claiming an outage.
Connection attempts have a five-second budget. Background retries use 1, 2, 4, 8,
then at most 15 seconds with jitter. A heartbeat detects an idle broken connection.
Known offline calls fail immediately; an interrupted in-flight call has a
15-second budget. Restored, healthy endpoints are expected to become available
within 20 seconds, including reconnect and tool-catalog validation.

Tool errors contain machine-readable JSON in text content and `isError: true`:

- `outcome: not_sent`: no tool request was forwarded; nothing was queued.
- `outcome: unknown`: a write was forwarded but its result was not received.
- `outcome: failed`: a read failed and can be requested again after recovery.

An unknown record/handoff includes its original idempotency key and recovery
instruction. Retry the complete identical request, including provenance, after
checking the current binding. Reusing the key with changed content is a conflict.
For unknown creation or binding, read the actual state before issuing another
mutation. The connector never automatically replays writes, persists a new write
queue, switches projects or calls `project_bind` as part of reconnecting.

Authentication/configuration failures stop automatic attempts; the next explicit
tool call can recheck corrected credentials. Account changes stop recovery until
the user reviews the configuration and explicitly restarts the connector. A
credential rotation that preserves principal identity can recover normally.
Incompatible server capabilities fail before forwarding an unsupported request.

Only bounded connection state diagnostics go to stderr. stdout contains MCP
messages only. Remote stderr is drained into a bounded in-memory buffer and never
relayed as tool output. Closing the client cleans up connector-owned processes.

### Diagnosing a client connection

A successful local initialization or eight-tool listing proves only that the
connector is running. Confirm a read such as `project_list` through the actual
client invocation path. `not_sent` says the request was not forwarded; it does
not identify a server, network or credential failure. A local stdio connection
can still depend on a remote SSH or HTTP upstream.

In released 0.10.2 and earlier connector versions, repeatedly launching a new
connector for a single call can return `connection_unavailable` before each
initial handshake completes. For an ephemeral CLI such as mcporter, configure
its named server with the already authorized upstream directly, or retain the
connector in a persistent client. Do not retry a write with an unknown outcome
as a new operation. Keep native long-lived clients on the resilient connector.

Instruction files are a separate installed component. Refresh the selected
client's managed instructions when upgrading, including clients that import
another application's MCP configuration. `contitext: help` must use the current
canonical protocol without a network request; obsolete exclamation-mark syntax
indicates stale instructions or a stale session snapshot, not a Core version check.

## Acceptance

Automated checks cover offline stdio initialization, actual remote subprocess loss
and restart while the outer session survives, HTTP credential updates, hook
transport, cancellation, deadlines and lost write acknowledgements. Native Codex
on macOS additionally passed same-thread TCP interruption, silent network stalls,
lost acknowledgements, process suspension and credential/account changes; see
[release acceptance](acceptance-0.9.md). Physical OS sleep, Wi-Fi switching and
Tailscale control toggling were not exercised. The report distinguishes these
device combinations from the measured native transport and process tests.
