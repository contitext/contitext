# Hosting-capable Core design

This C0 decision record defines the implementation boundary for 0.9. Core remains
usable by independent self-hosters. See the [release acceptance](acceptance-0.9.md)
for validation evidence and remaining device-specific checks.

## Identity and grants

`(issuer, subject)` maps to a stable principal UUID. An external identity never
merges with another identity by name or email. Explicit operator provisioning
creates a workspace owner atomically and never grants access to existing projects.
The application still requires workspace membership and a project ACL. A grant
can narrow workspaces and operations; it cannot create either permission.

Remote database credentials require a finite expiry and explicit workspace and
operation restrictions. Existing self-hosted credentials retain their behavior.
Rotation preserves restrictions. External tokens are verified by configured
RFC 7662 introspection on every request, then checked against a Core grant;
no positive authentication cache delays revocation. A request already authorized
may complete; the next authenticated request must observe committed revocation.
An unavailable verifier fails closed. Token-controlled URLs are never fetched.

The versioned `contitext.operator_v1.OperatorV1` Python interface owns its database
transactions. The embedding operator authenticates actors and supplies an explicit
allowlist. A project owner credential is not an operator credential. Provisioning,
grants, credential issue/rotation and revocation accept an actor and operation ID.
The same ID and request return the original result; conflicting reuse fails.
Secret delivery is caller-owned: issue requests contain a caller-generated token,
while Core stores its hash only. Retrying issuance requires the identical token.

## Protocol and transport baseline

The tested SDK baseline is `mcp==1.30.0`, protocol revision `2025-11-25`.
Use the official SDK for stdio and stateless Streamable HTTP, retaining its legacy
initialization exchange. Revision `2026-07-28` is not advertised by this SDK and is
not claimed supported by this implementation. A future SDK upgrade must pass a
separate protocol compatibility matrix before enabling that revision.

HTTP identity is request-local, never a mutable process-global principal. Remote
requests require qualified workspace/project references. HTTP sessions and process
lifetimes do not define application scope IDs or change project bindings.
Protected-resource metadata points to the configured authorization server; Core
is a resource server, not an authorization server. The operator's server must
support resource/audience binding, PKCE and a registration mode supported by the
chosen client. The tested pre-registered-client native authorization mode is
recorded in [release acceptance](acceptance-0.9.md).

## Isolation and resource boundaries

Core's application authorization remains the tenant boundary. This release does
not claim PostgreSQL RLS. Every data access must use the shared authorized resolver
with the complete grant-bearing identity; list, export and raw-search paths need
explicit tests. Trusted operator transactions are kept outside the user API.
Runtime database roles must not be superusers or own schema migrations. Operators
retain privileged database access and are outside the untrusted-client boundary.

Tests cover duplicate slugs, scope IDs, event keys and operation IDs across
principals; ACL and membership removal; narrower grants; concurrent provisioning;
revocation; and failure of authentication dependencies. Resource policies must be
enforced in shared database transactions so additional workers or keys cannot
bypass workspace limits. Public HTTP listeners require explicit configuration,
Host/Origin validation, bounded bodies, deadlines and a trusted TLS proxy.

## Client continuity

C3 provides `contitext connect --connection FILE` as a local stdio endpoint with
independent SSH/HTTP recovery. Offline initialization uses shared public tool
definitions. Offline new writes fail; no new persistent write queue is introduced.
A lost write response is reported as unknown, requiring the original request and
idempotency key to reconcile. Recovery never rebinds a scope or changes account.
Existing hook candidate outboxes retain their deadlines and binding fences.

The real-host gate targets the macOS desktop entry point used with Codex and
Claude Code, in addition to automated contracts for all eight adapters. Record
versions and separate real-host results from SDK/fixture tests.

## Standards

- [MCP 2025-11-25 lifecycle](https://modelcontextprotocol.io/specification/2025-11-25/basic/lifecycle)
- [MCP authorization](https://modelcontextprotocol.io/specification/2025-11-25/basic/authorization)
- [RFC 7662 introspection](https://www.rfc-editor.org/rfc/rfc7662)
- [Official Python SDK](https://github.com/modelcontextprotocol/python-sdk)
