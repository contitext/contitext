# Security

Contitext supports self-hosted and authenticated remote Core deployments. Report
vulnerabilities privately through [GitHub security advisories](https://github.com/contitext/contitext/security/advisories/new)
or email **support@contitext.org** with `Security` in the subject.
Do not include tokens, database dumps, personal conversations, or project secrets
in public issues. Use the email route if GitHub private reporting is unavailable.

Bearer credentials authorize a server-side principal. Project reader/writer/owner
ACLs are checked on every MCP and management API call. Database credentials, Docker access, and
the seed administrator are trusted administrative capabilities. Remote MCP uses
a restricted runtime role, request-scoped identity and bounded resource grants;
trusted provisioning uses a separate operator interface. Core has
no OAuth authorization server, browser login or encryption at rest. Hosting
operators provide those infrastructure and account services. In configuration
authentication mode, rotate tokens through configuration and restart affected
processes. Use TLS for HTTP access outside localhost.

Version 0.8.2 includes opt-in [database credentials](docs/credentials.md)
with expiry and per-request revocation checks. Configuration authentication remains
the default; switching modes is explicit. Database revocation does not remove
tokens from old configuration-mode processes. Already authenticated in-flight work
may complete. Credential audit records identify trusted operator actions, not a
human actor, and are not tamper-proof against database administrators.

Store credentials and backups outside Git. Events can contain sensitive project
content; they are not automatically redacted. Scope selection and lifecycle limits
are documented in [API contracts](docs/api.md). Review them before enabling clients.

The currently supported minor series is **0.12.x**. Security fixes target its
latest patch release. Older minor series do not receive guaranteed backports.
Support moves to the new current minor when it is released; development branches
are not supported releases.

Markdown reader exports contain authorized project content in local files. Protect
that folder like a backup. ACL revocation prevents future database reads, but
cannot recall copies already downloaded. Generated pages escape stored HTML and explicit
Markdown link/embed syntax. Readers may still auto-link plain URLs. Obsidian
community plugins are not required.

For shared remote deployments, follow [remote MCP](docs/remote-mcp.md) and
[remote self-hosting](docs/remote-self-hosting.md). Core does not claim PostgreSQL
RLS; protect database access and preserve the documented application authorization
boundary. Workspace purge preserves shared identity/audit metadata and does not
provide complete account erasure; see [lifecycle limits](docs/hosting-lifecycle.md).
