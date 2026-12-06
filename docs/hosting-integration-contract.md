# Hosting integration contract

Contract version: `0.9.0`, for Core 0.9.0 and its `OperatorV1` interface.
This document defines provider-neutral semantic responsibilities and typed
interfaces. See the [Core plan](v0.9-plan.md) and [release acceptance](acceptance-0.9.md).

## Boundary

Core provides project continuity, authorization enforcement, remote MCP,
provider-neutral operator operations and versioned artifacts. A hosting operator
provides an authorization service, account experience, admission policy,
infrastructure, quotas, monitoring, backups and customer-data lifecycle handling.
Core must also run independently for self-hosters.

Production consumers install a published package or OCI image and pin the
version/digest. Isolated integration tests may pin an exact candidate commit or
wheel digest before release; this does not make it a production artifact.
They must not copy Core internals, mutate Core tables directly, or implement a
second project ACL engine. Core migrations and table ownership remain in Core.
Consumer business/account records belong outside the Core schema.

## Interfaces and deliverables

| Contract | Core delivery | Consumer responsibility |
| --- | --- | --- |
| Authenticated MCP | C2: shared-service tools over tested Streamable HTTP revisions | HTTPS routing and verified host configuration |
| Identity and grants | C1/C2: verified external subject mapping, principal and scope enforcement | Configure trusted issuer/resource values and an interoperable authorization server |
| Provisioning | C1: versioned trusted Python operations for principal/workspace/owner setup | Authorize the actor, admit users, reconcile idempotent operation outcomes |
| Credential lifecycle | C1/C2: scoped issue/expiry/rotation/revocation and external-grant enforcement | Secure issuance experience, storage, connection consent and provider revocation integration |
| User data | Existing tools/REST plus C3 remote profiles and C4 authorized export | Call as the actual authorized user, not as an operator impersonating arbitrary UUIDs |
| Limits and audit | C4: generic enforcement, usage and lifecycle signals | Select policy values and supply durable enforcement configuration |
| Suspension/purge | C4: explicit actor checks, fencing and referential cleanup | Confirm the destructive intent and handle external caches, backups and retention disclosures |
| Distribution | C5/R1: tested versioned package/image, migrations and compatibility information | Pin artifacts, isolate environments, back up, promote and restore safely |

The C1 operator symbols and transaction behavior are documented in the
[operator interface v1](operator-interface.md); the [design record](hosting-design.md)
defines the protocol and identity baseline. The [lifecycle contract](hosting-lifecycle.md),
[remote MCP](remote-mcp.md), [connector](connector.md), and
[remote self-hosting example](remote-self-hosting.md) specify implemented
interfaces and their validation boundaries.

## Identity and authorization invariants

The authentication adapter derives the principal from a verified credential or
`(issuer, subject)` mapping. Neither tool `agent_id` nor a request header choosing
a principal grants authority. A third-party login token is not automatically a
Core access token; issuer and audience/resource validation are required.

Effective project access combines credential/grant restrictions, workspace
membership and project ACLs. Workspace ownership does not grant implicit read
access to all projects. Operator lifecycle permissions are separate from ordinary
data-reading permissions and require explicit documented authorization.

Use qualified `workspace/project` references in shared deployments. Existing
principal/scope bindings remain authoritative across connection changes. No
implicit project selection occurs during listing, creation or account setup.
Credential rotation must not change principal identity or redirect queued work.

Protected-resource metadata identifies the trusted authorization service.
Revocation/suspension behavior and propagation bounds must be demonstrated with
the selected integration. Do not treat signature-valid JWTs as irrevocable grants
until expiry or silently fall back to weaker authentication when verification fails.

## Operator calls and failures

The initial provisioning integration is a versioned Python interface used by a
trusted process with protected database access. It is not a public admin endpoint
and is not exposed as MCP tools. Operator inputs are validated data, never shell
fragments. Define typed inputs/results, actor authorization and transaction
boundaries before declaring these entry points stable.

Provisioning and retryable lifecycle calls use operation IDs. Identical retries
reconcile to the same result; conflicting reuse fails. Return enough bounded
status for a consumer to distinguish pending, completed, retryable failure and
permanent denial without exposing hidden tenants or secrets.

Existing MCP names, parameters and binding semantics remain compatible. HTTP
authentication failures use the protocol-appropriate 401/403 challenges; unknown
and unauthorized project access remains non-enumerating. Oversize/rate-limited
requests need documented machine-readable outcomes and retry guidance. Freeze
exact new error shapes in C2/C4 tests rather than letting consumers guess them.

## Data and artifact lifecycle

Normal exports are limited to the caller's authorized data. Portable exports
preserve the documented events/provenance required for recovery and exclude
credentials; display-only Markdown is a separate view. Operator backup is an
explicit privileged operation, not a way to bypass user export authorization.

Suspension is not deletion. Workspace purge fences new writes and defines binding,
event, reference and shared-principal handling. The consumer separately handles
issued downloads, caches, identity-provider grants and retained backups. An
account with membership elsewhere must not cause unrelated workspaces to be
deleted. These behaviors require integration tests before production use.

Record exact Core version/digest for each deployment and operator worker. An image
rollback alone is not a schema rollback. Candidate artifacts may be tested in
isolated environments; production consumers use published supported artifacts.

## Contract change process

Core owns this contract and its executable tests. Consumers report a missing
capability or ambiguous behavior as a minimal, sanitized interface proposal,
not a patch to Core internals or a dependency on undocumented SQL.

Finalize the affected contract with the corresponding Core PR, record its commit
and eventual release version, then update consumer pins and integration tests.
Keep examples synthetic and provider-neutral. No implementation or deployment
is authorized merely by adding or reviewing this document.

## Project import — preview for 0.11.x

The create-only import interface is provider-neutral and separate from the eight
MCP tools. It requires a Core 0.11 destination and the caller's own authenticated
credential; an operator credential is never substituted. Workspace owners may
import. Delegated agent/service-account actors may not. In collaboration mode,
the credential must explicitly include `project_import`, cover the workspace
and not be pinned to existing projects. Legacy workspaces also require ownership.

All endpoints assert optional `X-Contitext-Instance` and `X-Contitext-Principal`
pins, return those actual pins on successful responses, and use the same
implementation in REST and remote MCP deployments. Import visibility is limited
to the creator. Authenticated write rate and concurrency policies apply.

| Method and path | Request and result |
| --- | --- |
| `POST /v1/imports` | JSON `import_id` (client-generated UUID), `destination` (`workspace/project`), `manifest`, optional `display_name` and `dry_run`. Identical ID/request retries return the existing receipt; conflicting requests are rejected. Dry run writes only its audit receipt. |
| `PUT /v1/imports/{id}/batches/{sequence}` | Consecutive sequences starting at zero; body at most 1 MiB; `X-Content-SHA256` is the lowercase SHA-256 of the exact request body. Complete lines use `application/x-ndjson`. A fragmented event uses `application/vnd.contitext.event-fragment+json` with `event_id`, character `offset`, `text`, `complete`; the final text includes the JSONL newline. |
| `POST /v1/imports/{id}/finalize` | No body. Verify every staged event, raw and normalized digest, bounds, references and destination policy; return the verification receipt. |
| `POST /v1/imports/{id}/activate` | No body. Return HTTP 202 and durable `activating` state promptly, or HTTP 200 for an already completed import. Poll status; a lost response is reconciled by the same ID. |
| `GET /v1/imports/{id}` | State, next consecutive sequence, received sequence interval, raw/wire/storage counters, partial-fragment position, expiry, safe error code and report. No event payloads. |
| `DELETE /v1/imports/{id}` | Discard an incomplete import. Completed projects cannot be aborted through this endpoint. |

States are `staging`, `verified`, `activating`, `completed`, `aborted`, `expired`.
Only one active import per workspace is allowed. No partially imported project
row is visible. Activation rechecks ownership, current grant validity, suspension,
slug availability, global event-ID collisions, quotas and normalized content in
one transaction. A worker error leaves the verified import available for an
explicit retry; the destination project remains absent.

A worker can revalidate an enrolled database credential after a process restart.
External/config credentials require a fresh authenticated activation request after
a restart or a short queue lease expires. Bearer tokens are never persisted with
jobs. Consumers must handle `reauthentication_required`, authorization errors,
unknown outcomes and `activating` without claiming completion or generating a new
import ID. Finalize has a separate bounded 600-second request budget; activation
is not performed within an HTTP request. Ordinary MCP size/time limits remain
unchanged.

Imported event output adds provenance `imported` and an `origin` containing only
source UUIDs and fixed authentication fields. Earliest origin is retained on
subsequent moves. It is historical attribution, not authenticated local action.
No event content is stored in import audit receipts. Workspace purge removes
staging/import/origin rows through the documented lifecycle, and erasure discards
pending imports. Schedule the explicit maintenance command for seven-day staging
expiry as described in [project import](project-import.md).

The format, limits, collision mapping, semantic digest and recovery procedure are
specified in [the approved 0.11 plan](v0.11-plan.md). These additions do not change
existing tool input schemas, connection protocol v1, project binding behavior or
the hosting operator contract's existing scope.

## 0.12 lifecycle consumer requirements (preview)

Expose authenticated `GET /v1/management/identity` for terminal management
identity pins. Never use MCP enrollment for `human_management` credentials;
Core rejects that purpose on MCP and context REST. Keep browser-operation grants
shorter than the Core 24-hour ceiling and out of agent configurations.

An account deletion revokes Core authority immediately. The consumer must also
invalidate its own browser sessions and identity-provider sessions, prevent
automatic account reprovisioning, reconcile cancellation, and erase external
identity/account data after the confirmed deadline. Revoked credentials stay
revoked after cancellation. Coordinate these effects through supported operator
interfaces; do not edit Core tables or replace frozen identity confirmations.

Install a stable private erasure key and schedule/monitor `contitext maintenance
--local-operator`. Nonzero exits and blocked accounts require operator attention,
including the inspection/retry/cancellation flow in the [lifecycle guide](project-lifecycle.md).
Backups and restore must preserve the key and reconcile external deletion/revocation
records before reopening authentication. Test with disposable users before offering
these actions in the control panel. Pin the same released Core version in runtime
and worker, run migrations and role grants, and verify existing imported history
and live credential boundaries before admitting new users.
