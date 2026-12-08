# Remote MCP

> **Not a self-hosting path.** This page documents how Core runs as a separately
> operated service with its own PostgreSQL, as Contitext Cloud does. Self-hosted
> servers use the Docker Compose deployment in [self-hosting](self-hosting.md),
> which is the only supported self-hosting shape from 0.13.

Core can run as an authenticated MCP resource server independently of an operator
application. Install the pinned release, rehearse against an isolated database, apply migrations with
a trusted migration role, and configure a limited runtime database role.

```sh
contitext --env-file /absolute/private/remote.env mcp-http --host 127.0.0.1 --port 8000
```

Starting remote MCP is explicit. Installation does not start a listener. MCP over
HTTP is the only server transport from 0.13; the REST API was removed.

## Configuration

| Variable | Meaning |
| --- | --- |
| `DATABASE_URL` | Runtime PostgreSQL connection, separate from migration/operator access |
| `CONTITEXT_RESOURCE_URL` | Canonical HTTPS resource URL ending in `/mcp` |
| `CONTITEXT_ISSUER_URL` | Optional: trusted authorization server issuer, required only with token introspection for externally issued tokens |
| `CONTITEXT_INTROSPECTION_URL` | Explicit RFC 7662 endpoint; omit for Core credentials only |
| `CONTITEXT_INTROSPECTION_CLIENT_ID` | Resource server's introspection client ID |
| `CONTITEXT_INTROSPECTION_CLIENT_SECRET` | Private introspection credential |
| `CONTITEXT_ALLOWED_HOSTS` | Optional comma-separated exact Host values; defaults to resource authority |
| `CONTITEXT_ALLOWED_ORIGINS` | Optional comma-separated exact Origins; defaults to resource origin |

Only loopback URLs may use HTTP. URLs cannot contain credentials, query strings or
fragments. Issuer and resource identifiers are preserved exactly, including a
trailing slash; configure the same issuer string in provisioning and the verifier.
The resource endpoint is exactly `/mcp`. The issuer must provide an authorization experience compatible with the
selected client, resource indicators and PKCE. Core provides protected-resource
metadata at `/.well-known/oauth-protected-resource/mcp` and a metadata-bearing 401
challenge; it does not implement an authorization server.

Terminate TLS at a trusted proxy, preserve the configured Host, and restrict direct
access to the upstream listener. Forwarded headers are not trusted by the CLI.
Provide explicit host/origin allowlists for the deployment, never wildcard hosts.
The readiness route is `/health/ready`; it reveals only a boolean.

## Authentication and isolation

Core credentials start with `ctx_` and must have an expiry, workspace restrictions,
operation restrictions and a resource URL matching this endpoint. Issue them via
the [operator interface](operator-interface.md). Legacy unrestricted credentials
remain usable on trusted local stdio/REST but are rejected by remote MCP.

Other tokens are checked against the configured introspection endpoint on every
request. Core requires `active: true`, exact `iss`, nonempty `sub`, matching `aud`,
future integer `exp`, the `contitext` scope, and a `contitext_grant_id` referring to
an active Core grant for that issuer/subject. An optional `token_type` must be
Bearer. The authorization server must set these fields from verified authority,
not unvalidated client input. Core rechecks membership and project ACLs for data
operations. Revoked credentials/grants fail on the next authenticated request;
already authorized operations can finish.

The issuer must authorize Core's confidential introspection client to inspect
these tokens. Some issuers require that client's ID in `aud` in addition to the
exact Core resource URL; preserve both requirements. Configure the native client's
refresh scopes and corresponding user/client permissions, including `offline_access`
when requested. Preserve the standard subject claim when customizing token mappers.
Pre-registered clients need an exact supported callback and PKCE S256. DCR or CIMD
requires an explicitly supported issuer/client policy; discovery alone does not
establish support. Keep client secrets and authorization caches private.

Introspection has a five-second deadline, a 64 KiB response limit, disabled redirects
and disabled ambient proxies. Failure fails closed. No positive token cache delays
revocation. Core stores neither introspection responses nor bearer tokens in logs.

The HTTP endpoint uses official SDK 1.30.0, protocol `2025-11-25`, stateless HTTP and
JSON responses. It performs legacy initialization without using protocol session
IDs as application conversation identities. Revision `2026-07-28` is not advertised.
All eight tool names and successful result shapes remain compatible. The
`tools/list` result adds authenticated `_meta["io.contitext/principal_id"]` so a
connector can reject account changes on reconnect; it is never taken from tool
arguments. Shared HTTP
use requires qualified `workspace/project` references.

Requests have a 256 KiB body limit and a 20-second deadline. The runtime database
pool is bounded to ten connections, with a five-second pool/connect/lock wait and
a ten-second statement timeout. A write timeout can have an unknown outcome:
reconcile with the original request and idempotency key; never silently retry it
with a new key. Authentication errors use 401/403, malformed requests use protocol
errors, oversized bodies use 413, and request deadlines use 504.

See [resource policies, portable export and lifecycle](hosting-lifecycle.md) for
workspace limits and the separate runtime database role.

## Validation status

Automated tests exercise actual loopback HTTP with the official client, all eight
tools, simultaneous identities using identical scope/key values, revocation,
resource mismatch, metadata, Host/Origin checks and introspection failures. These
are transport and reference-verifier tests. Separate native Codex/Keycloak
pre-registered-client PKCE, refresh and revocation acceptance has passed; actual
Codex/Claude scoped-credential handoff also passed. See the exact versions, modes
and device boundaries in [release acceptance](acceptance-0.9.md).
