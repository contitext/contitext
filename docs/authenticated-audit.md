# Authenticated audit (candidate 0.10)

This unreleased Core interface adds server-derived attribution to new events and
operations. A schema upgrade preserves historical caller provenance. It neither
classifies old actors nor activates collaboration policy.

## Evidence and atomicity

New event results have `provenance: authenticated` and an `authentication` object:
principal UUID, enrolled actor category, sponsor/delegation UUIDs when applicable,
opaque credential UUID/kind, credential and workspace policy versions, instance
UUID, operation, successful outcome, server time and server correlation UUID.
Configuration tokens have no enrolled credential UUID; their kind is `config`
and credential reference is null. Classification describes the enrolled identity,
not the physical person holding a credential.

The existing `agent_id`, source, scope and session labels remain caller-supplied
provenance. Request bodies cannot supply authentication evidence. Caller headers,
including `x-request-id`, cannot select the server correlation. REST responses
return it as `x-request-id`; MCP tool results use the additive
`_meta["io.contitext/correlation_id"]` field. The existing eight MCP tools remain.

An event and its authentication evidence are inserted together. Successful Core
mutations also append an operation receipt in the same database transaction.
Audit storage failure rolls back the mutation; REST returns 503 and MCP reports
an error. A lost response still requires normal idempotent reconciliation. A
successful retry logs the new operation but returns the original event/proof.

Historical events retain `authentication: null` and are labeled
`provenance: legacy_caller_supplied`. Reads, export and idempotent retries never
backfill authentication. Normal context/search results and portable exports keep
full event evidence; bounded assembly keeps its provenance, actor and sponsor
summary alongside the original principal reference. Markdown readers explicitly
separate caller labels from authentication.

Project authorization retains the documented statement-level linearization
point: an already-authorized in-flight operation can finish after revocation.
Its attribution uses the credential's retained delegation, not a replacement
sponsor discovered after the operation. The next request checks current authority.

## Independent visibility

| Surface | Required authority | Returned evidence |
| --- | --- | --- |
| Existing context/search/read/export | Current authorization for the existing operation | Attribution of events already readable by that caller |
| `GET /v1/audit/projects/{workspace}/{project}` | Current human strict credential with `audit_project`, current membership and project owner role | That project's access-management history |
| `GET /v1/audit/workspaces/{workspace}` | Current human strict credential with `audit_workspace`, current workspace owner role and workspace-wide credential | Workspace membership/policy history, without project event content |
| `AuditOperatorV1.security` | Explicit separately authenticated security-reader allowlist | Bounded operational/authentication/failure records |

The GET routes are available on REST and authenticated remote MCP HTTP services,
not as additional MCP tools. They accept `limit` (1–100) and an opaque `cursor` and
return `AuditPage(records, next_cursor)`. Cursors are scoped to the current viewer
and target; every page reauthorizes. Workspace ownership does not grant a project
audit view. Agents/service accounts cannot request either human audit operation.
There is no tenant HTTP security-log route.

`OperationAudit` has a fixed schema: pseudonymous actor/sponsor/credential/operator
references, authorized UUID targets, operation/outcome/time/correlation, and
permission changes' subject, old/new role and revision when applicable. There is
no arbitrary payload/detail field. Denied/error records discard all target UUIDs
and subject fields. They never store attempted target names, bearer values,
credential/display labels, caller provenance or exception strings. Failed-request
logging is best effort after rollback; failure to log never grants access.

Trusted native administration records its authenticated PostgreSQL `session_user`
as an instance-scoped opaque operator reference. Embedded operator calls use an
already authenticated, allowlisted actor. The embedding service must authenticate
that actor; a caller-supplied label is not evidence. Raw database operations,
read-only operator inventories and reader snapshots are outside Core request
auditing. Database operators remain trusted and can bypass application controls.

## Finite retention and maintenance

`audit_policy` defaults to 30 days and at most 10,000 security records per Core
instance. Supported bounds are 1–3,650 days and 1–1,000,000 records. These apply to
`visibility=security`, including ordinary context-operation receipts and denials.
Project/workspace permission history is retained with its workspace. Event
attribution is retained with the event. This operational log is not an indefinite
security archive.

Construct `contitext.audit_views.AuditOperatorV1(session_factory,
allowed_actors=security_readers, management_actors=maintenance_operators)` using
independently authenticated allowlists. Security readers gain no identity,
credential or maintenance administration. The management allowlist defaults to
empty. These are trusted Python interfaces, not public user routes:

| Method | Request / parameters | Result |
| --- | --- | --- |
| `policy` | `actor` in reader allowlist | `SecurityPolicyResult` with finite bounds, revision timestamp and last prune timestamp |
| `security` | Reader `actor`, optional `limit`/`cursor` | `AuditPage` of unexpired security records |
| `configure` | `SecurityPolicyRequest`: maintenance actor, operation ID, exact `expected_updated_at`, both new finite bounds | `SecurityPolicyResult`; changed revision rejects, repeated exact operation returns its receipt |
| `prune` | `Operation`: maintenance actor and operation ID | `removed_security_records` count |

A database trigger serializes security inserts and removes expired/oldest rows
before insertion, so concurrent failures cannot exceed the configured capacity.
Only narrow security pruning runs with migration-owner rights; functions fix their
search path and revoke public execution. The runtime role can insert audit rows
but cannot delete permission history or change retention policy. After migration,
reapply the documented runtime grants with the trusted operator connection.

Operators must schedule `prune` at a documented interval (for example hourly),
using a fresh operation ID per execution, and monitor `last_pruned_at` and the fixed
`security_audit_unavailable` warning. Core does not start a background maintenance
service. Queries exclude expired rows immediately; at-rest expiry is enforced on
the next insertion or scheduled prune. Document the chosen retention plus prune
interval, access policy and backup expiry. Lowering capacity/retention prunes in
the same reviewed policy transaction. Do not keep raw audit copies indefinitely.

## Erasure, purge and upgrades

Authentication and audit schemas contain UUID references rather than identity
labels. Identity erasure keeps those pseudonymous references and required minimal
receipts, removes identifying enrollment/credential metadata, and uses the
principal tombstone on refreshed displays. It does not erase arbitrary personal
text users wrote in event payloads or caller provenance. Previously exported
copies cannot be recalled. Apply the separate restore/deletion-intent procedure.

An explicitly authorized trusted workspace purge removes that workspace's event
and permission evidence, narrows credential/delegation bounds, and retains only
its minimal operator receipt. Other workspace history is preserved. Ordinary
workspace owners do not gain purge authority through audit endpoints.

Migration 0010 is additive and performs no historical backfill. Downgrade refuses
to discard any authenticated event or audit history. `upgrade-check` fingerprints
retained event proof, permission history and retention configuration. Ephemeral
security rows and prune timestamps are excluded from integrity comparison because
normal operation/maintenance changes them; database backups still include them.
Older snapshots may cross the upgrade with default audit settings and no new
permission history; take a new reviewed baseline once those facts change.

Before deployment, validate these semantics with the embedding service, its
least-privileged database role and the supported native clients. Unit/SDK tests
alone do not complete release acceptance.
