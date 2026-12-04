# Operator interface v1

`contitext.operator_v1.OperatorV1` is a trusted Python API over Core transactions.
It is not exposed through MCP or a public administration route. The host must
authenticate the operator actor, protect the database connection and configure
`allowed_actors` explicitly. User workspace/project roles do not confer this access.

Construct the interface with a SQLAlchemy session factory and an immutable actor
allowlist. Methods accept the corresponding Pydantic request objects:

| Method | Request | Result |
| --- | --- | --- |
| `provision` | `ProvisionRequest` | `ProvisionResult`: identity, principal and workspace UUIDs plus workspace slug |
| `grant` | `GrantRequest` | Grant UUID, principal UUID and expiry |
| `issue_credential` | `CredentialRequest` | Credential metadata without token or hash |
| `revoke_credential` | `RevokeRequest` | Revoked credential metadata |
| `revoke_grant` | `RevokeGrantRequest` | Grant UUID and revocation timestamp |
| `set_policy` | `PolicyRequest` | Workspace limits |
| `suspend` | `SuspensionRequest` | Workspace suspension state |
| `purge` | `PurgeRequest` | Reconciliable workspace purge receipt |
| `usage` | `WorkspaceRequest` | Read-only logical data/request counts |

The unreleased 0.10 extension adds `preview_erasure(ErasureTarget) -> ErasurePreview`
and `erase_identity(ErasureRequest) -> ErasureResult`; see
[identity erasure](identity-erasure.md) for types, activation, confirmation,
retention and restore requirements. These methods are not available in 0.9.x.

See [resource policies and lifecycle](hosting-lifecycle.md) for C4 ownership checks,
export and database roles. `usage` is read-only and does not consume an operation ID.
Every request has `actor` and `operation_id`. Identical retries return the original
committed result. Changed input or action under the same actor/ID raises
`IdempotencyConflictError`. Failed transactions leave no partial provisioning or
operation receipt. Receipts contain bounded identifiers and outcomes, never tokens.
Use a new operation ID for a new action. Keep a receipt ID until its outcome is
reconciled; a transport failure does not establish whether a transaction committed.

`ProvisionRequest` identifies a subject by exact `issuer` and `subject` and supplies
`principal_name`, `workspace_slug` and `workspace_name`. New subjects receive new
principal UUIDs. Existing subjects retain their principal, and an existing workspace
can only be reused when that principal already owns it. Names never merge accounts.
No projects, project ACLs, credentials or conversation bindings are created implicitly.

`GrantRequest` supplies `identity_id`, nonempty `workspace_ids`, `operations` and
an aware future `expires_at`. The principal must belong to every workspace. Allowed
operations are the existing eight MCP tool names and `export`. Effective data access
continues to require each project's ACL. External token verification must bind the
verified issuer/subject to this exact grant, rather than accepting caller-selected
principal identifiers.

`CredentialRequest` supplies `principal_id`, `name`, `token`, `workspace_ids`,
`operations`, `expires_at` and the intended remote MCP `resource` URL. Generate a `ctx_`-prefixed cryptographically random token in the
operator, retain it securely until delivery is reconciled, and submit the same token
on retry. Core stores only its SHA-256 hash. The token must contain 32–4096 nonspace
characters; use at least 32 random bytes of entropy. Optional `replaces` atomically
revokes a credential belonging to the same principal when the new one is issued.
A failed issuance leaves the previous credential usable. Normal CLI rotation
preserves restrictions; the trusted operator API can explicitly change them.

Existing configuration-mode and unrestricted database credentials remain supported
for trusted self-hosted stdio/REST use. Remote MCP accepts only the bounded credential
form. Revocation is checked on subsequent authenticated calls; in-flight authorized
transactions may complete. A database/verifier failure never falls back to a broader
identity. Secrets and external identity claims must not be written to normal logs.

Use released artifacts for production. Integration candidates may be installed from
an exact reviewed commit or wheel digest in an isolated test environment; they are
Unreleased and must not be described as a stable version. Apply Core migrations with
a separate trusted migration role. Migration 0005 is additive; downgrade refuses to
discard hosting identities, operation receipts or credential restrictions.

The candidate 0.10 [actor and policy interface](collaboration-actors.md) is separate
from `OperatorV1`. Existing provisioning/grant methods keep `legacy-v1` semantics;
only explicit reviewed enrollment or policy activation enables collaboration rules.

The candidate [authenticated audit interface](authenticated-audit.md) provides
independent project/workspace permission views and a separate `AuditOperatorV1`
security reader with distinct maintenance authorization. Operator mutations and
new context writes commit their server-derived audit evidence atomically.
