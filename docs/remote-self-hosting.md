# Running Core as a hosted service

> **Not a self-hosting path.** This page documents how Core runs as a separately
> operated service with its own PostgreSQL, as Contitext Cloud does. Self-hosted
> servers use the Docker Compose deployment in [self-hosting](self-hosting.md),
> which is the only supported self-hosting shape from 0.13.

This is a Core deployment example for an operator-controlled environment. Pin the
published Core package or OCI image digest. Rehearse upgrades in an isolated
environment before changing a working deployment. Installing a package or pulling an image starts no
listener and performs no database migration.

## Prepare database roles and configuration

Use PostgreSQL 18 on a private network. Create a dedicated database owned by
a migration/operator login without superuser, database-creation or role-creation
privileges. Create a second runtime login without those privileges, without
membership in the owner role, and without schema CREATE. Set credentials through
the database administrator's protected mechanism; do not put secrets in shell
history. Never expose PostgreSQL to MCP clients.

Run `contitext migrate` once using the owner connection. Core serializes migration
processes with a database advisory lock; the second concurrent migrator fails.
Migration is a controlled operator step, never a replica startup command.
Then call `contitext.database_roles.grant_runtime_access(connection, "core_runtime")`
inside an owner transaction. The helper grants the documented runtime table and
row-lock privileges to an existing role; it does not create a login or password.
The HTTP entry point rejects owner/administrative runtime database roles.

Use `OperatorV1` from [operator interface v1](operator-interface.md) to provision
an explicit external subject/workspace, select a policy, and issue a finite,
resource-bound credential or external grant. This does not create a project or
bind a conversation. Use authenticated user MCP tools to create/select projects.
Do not copy SQL provisioning logic into an application.

Create a private runtime environment file, readable by container UID 10001 and
inaccessible to other users. For a Linux bind-mounted Compose secret, set its
owner to UID/GID 10001 and mode 0400; Compose does not remap bind-file ownership.
The following values are placeholders, not usable credentials:

```dotenv
DATABASE_URL=postgresql+psycopg://core_runtime:REPLACE@database.internal:5432/contitext
CONTITEXT_RESOURCE_URL=https://context.example/mcp
```

Database-issued `ctx_` credentials need no authorization server. Only for
externally issued tokens set `CONTITEXT_ISSUER_URL=https://authorization.example` and also configure `CONTITEXT_INTROSPECTION_URL`,
`CONTITEXT_INTROSPECTION_CLIENT_ID` and `CONTITEXT_INTROSPECTION_CLIENT_SECRET`.
The trusted introspection endpoint must implement the claims and revocation
contract in [remote MCP](remote-mcp.md). No token-supplied URL is fetched.
A scoped Core credential works without introspection. Hooks and the optional
local connector use their own private credential reference; native client OAuth
caches are not shared implicitly.

## Start the explicitly selected image

[compose.remote.yaml](../compose.remote.yaml) requires both `CONTITEXT_IMAGE` and
`CONTITEXT_REMOTE_ENV_FILE`; neither has a production default. Supply an exact
local candidate reference for testing or a released `ghcr.io/contitext/contitext@sha256:…`
digest. The image runs as UID 10001, with a read-only root filesystem,
no Linux capabilities and no privilege escalation.

```sh
docker compose -f compose.remote.yaml up -d
```

Only loopback port 8000 is bound. A TLS reverse proxy on the same host forwards
`/mcp`, `/.well-known/oauth-protected-resource/mcp`, and `/v1/export/...`, preserving
the public Host header. The application ignores forwarded identity/proxy headers.
Keep readiness private. Do not enable wildcard Host/Origin policies. If alternate
hosts or browser origins are necessary, configure explicit comma-separated
`CONTITEXT_ALLOWED_HOSTS` / `CONTITEXT_ALLOWED_ORIGINS` and test them.
TLS, trusted issuer availability and public routing remain operator requirements.

Configure a supported native HTTP client using the public `/mcp` URL, or generate
a [resilient local connector](connector.md) entry. Discover the existing eight
tools, create a qualified `workspace/project`, then explicitly bind the conversation.
Check two independent identities, expired/revoked credentials, export, and the
operator's external authorization integration before allowing real user data.
The tested SDK baseline is MCP 2025-11-25; do not advertise newer protocol support
without interoperability evidence.

## Candidate image evidence

The candidate CI builds linux/amd64 and linux/arm64 from one checked wheel,
verifies every OCI blob digest, non-root configuration, wheel hash, SBOM and
provenance, then scans and functionally tests the exact platform manifests.
The test uses isolated PostgreSQL, a separate runtime role, all eight tools,
idempotent writes, authorized export and a fenced backup/restore comparison.
Only successful candidates are uploaded as `oci-candidate` artifacts (14-day
retention); retain approved evidence separately if acceptance takes longer.

The scan blocks fixed HIGH/CRITICAL vulnerabilities and detected secrets. Unfixed
vulnerabilities are not a clean security bill; review the complete dependency
inventory and current advisories before release. No public registry push occurs
from pull-request CI. The separately invoked stable-tag release workflow promotes
the already tested OCI archive with preserved digests, then checks the remote
index digest. It does not rebuild at publication. See
[OCI exporter documentation](https://docs.docker.com/build/exporters/oci-docker/) and
[build attestations](https://docs.docker.com/build/ci/github-actions/attestations/).
