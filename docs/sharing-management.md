# Authorized sharing (Core 0.10)

`contitext.management_v1.ManagementV1` is a versioned human management API. It is
separate from trusted `OperatorV1`, direct database administration and the eight
context MCP tools. It accepts a verified `PrincipalIdentity` from the service's
authenticator; request bodies cannot choose the caller or an operator role.
Existing 0.9.x workspaces require explicit collaboration-policy activation first.

## Independent approvals

A human with a current strict `workspace_manage` credential and workspace owner
membership can admit/change/remove a member. Membership alone grants no project
visibility. A human with a current strict `project_manage` credential and project
owner role can change a project grant for an active workspace member. The grant
must name that member's exact current generation. Project ownership does not
allow workspace admission; workspace ownership does not expose project access
lists or context. One person holding both roles still passes both checks.

The API grants ownership only to explicitly enrolled humans. Agents and service
accounts may be members and readers/writers, but cannot invoke management. Legacy
configuration/database credentials never gain these rights from a binary upgrade.
Human credentials must explicitly include the required management operation;
project-bound keys can manage only their authorized project. Workspace operations
require a workspace-wide key. These rights do not issue credentials or delegate
operator access.

## HTTP and typed interface

Both the REST service and remote MCP HTTP service expose these routes. They are
HTTP management routes, not tools added to the MCP catalog. Authenticate with the
current Core bearer identity; the resource remains the configured MCP resource for
remote credentials.

| HTTP route | Method / Python method | Request / authority |
| --- | --- | --- |
| `/v1/management/workspaces/{workspace}/members` | GET / `members` | Workspace owner with `workspace_manage` |
| Same route | PUT / `change_member` | `MembershipChange` |
| `/v1/management/projects/{workspace}/{project}/access` | GET / `access` | Project owner with `project_manage` |
| Same route | PUT / `change_access` | `ProjectAccessChange` |
| `/v1/management/workspaces/{workspace}/self` | GET / `workspace_self` | Current human member with `workspace_leave`; only their own role/generation |
| `/v1/management/workspaces/{workspace}/leave` | POST / `leave_workspace` | `Request`; same caller leaves |
| `/v1/management/projects/{workspace}/{project}/self` | GET / `project_self` | Current human project member with `project_leave`; only their own role/generation |
| `/v1/management/projects/{workspace}/{project}/leave` | POST / `leave_project` | `ProjectLeave`; same caller leaves |

GET lists return `AccessState`: workspace/project UUIDs, membership/access revision
UUIDs, members' principal UUID/category/role/generation, and `next_cursor`. Use
`limit` (1–100) and `cursor`. Cursors bind the viewer, resource and revisions;
permission changes require a fresh page sequence. No identity labels or unrelated
project lists are returned. A project owner may supply one exact `recipient_id`
UUID to inspect that recipient's current workspace membership generation before
granting access; it is not a workspace member directory.

All mutations require a caller-generated UUID `operation_id` and
`expected_membership_revision`. `MembershipChange` additionally names a
`principal_id` and `role` (`member`, `owner`, or null for removal).
`ProjectAccessChange` additionally requires `expected_access_revision`,
`expected_membership_generation`, `principal_id`, and role (`reader`, `writer`,
`owner`, or null). `ProjectLeave` requires `expected_access_revision`. Extra fields
are rejected. HTTP bodies are bounded to 16 KiB. Python reference strings must be
explicit workspace/project names; no compatibility workspace is inferred.

Optional `x-contitext-instance` and `x-contitext-principal` headers assert the
expected instance/account UUIDs. A mismatch fails before management execution.
Responses return the verified values. Remote callers should send both pins on
every request and check the response, in addition to verifying TLS and the named
connection. A pin is an equality assertion, not a way to select a caller.

Stale revisions, changed operation reuse, recipient-generation changes and owner
dependencies return 409. Unauthorized/unknown resources share 404. Missing human
operation scope returns 403; invalid bodies/arguments return 422. An audit/storage
failure or maintenance writer fence returns 503. Error responses are fixed codes
without body/header echoes. There is no local database fallback or automatic
revision refresh/retry in this interface.

## Transactions, ownership and replay

Core locks the workspace before rechecking current authority and applying a
change. Workspace and project last-human-owner checks serialize with concurrent
management mutations. A member cannot leave or be removed while they are the
only active human owner of a project; the dependency response gives no project
names. Transfer/grant ownership through the independently authorized project
owner first. Workspace ownership transfer remains a separate approval.

Migration 0011 adds membership/project revision UUIDs and database triggers. Every
membership/ACL write, including trusted native administration, invalidates the
reviewed revision. Member readmission creates a new generation. Old ACL rows stay
dormant and require a fresh explicit project grant; a replay cannot reactivate
an old membership generation. Project status remains descriptive; no project
archive/delete or tenant workspace-purge operation is added.

A mutation, minimal `management_operations` receipt and permission audit commit
atomically. A receipt records the applied revisions, role and generation, not a
promise of continuing access. Exact repeated operation IDs return the original
receipt only after current caller authority is checked. Different targets, roles,
revisions or actions under the same caller/ID conflict. Revoked owners cannot read
old results through the retry path. Successful leave/revocation may therefore
remove the caller's own ability to retrieve a lost response; do not claim a
failed retry proves that the original operation failed.

Receipts use UUID operation IDs, pseudonymous principal/resource references and a
SHA-256 request fingerprint for exact retry verification. They contain no names,
email, invitation URL, token, source labels or context. Fingerprints are protected
pseudonymous data, not anonymization. Identity erasure retains those minimal
receipts with tombstones. Strict dormant ownership is not active authority and
may be explicitly confirmed for erasure. Legacy dormant-owner behavior remains
unchanged until policy activation. Trusted workspace purge removes its receipts
and permission history; ordinary owners cannot call it.

`upgrade-check` adds management revision/receipt fingerprints. Old snapshots can
cross the additive migration before management receipts exist; take a new reviewed
baseline afterwards. Downgrade refuses to discard management receipts. Reapply
runtime database grants after migration: this interface needs membership/ACL
writes and receipt INSERT/SELECT, not credential administration, schema ownership
or audit-history deletion. Direct database operators remain trusted.

## Invitation integration obligations

Consumers own pending invitations, delivery, cancellation, expiry and acceptance
UX. Core does not accept an invitation URL, email match or unverified actor label
as authority. Bind an invitation to the exact verified recipient principal (and
its verified issuer/subject mapping where used), workspace/project/role, distinct
workspace and project approvals, finite expiry and unique operation UUIDs.

On acceptance, authenticate the intended recipient, reject mismatch/expiry or
cancellation, and recheck both current approver authorities through Core. Call
these APIs using the explicitly authorized approver's current scoped credential;
never pass a JSON actor override or use trusted operator access to skip the checks.
Retain only explicitly authorized approval credentials under the consumer's
credential policy. An expired/revoked approval needs fresh authorization.

Workspace admission and project grant are separate transactions. Persist each
Core receipt and disclose partial completion. The admission receipt supplies the
new membership generation/revision; the project change must still match the
reviewed project revision, recipient and role. Never silently refresh a stale
approval. Lost acknowledgements retry the same exact operation, not a newly
invented operation ID. Cancellation after admission does not undo that committed
membership; cleanup requires separately authorized removal. Consumers must test
recipient mismatch, expiry/cancellation, partial failure, changed-role replay,
revoked approvers and removal/readmission before integration acceptance.

See [remote sharing CLI](sharing-cli.md) for explicit named-connection commands.
The executable consumer contract fixture in `tests/invitation_consumer_fixture.py`
and its PostgreSQL tests exercise mismatch, expiry, cancellation, partial/lost
responses, replay, approver revocation and membership readmission through the
actual Core authority engine. They are a test harness, not an invitation service
or substitute for the embedding service's own verified identity/session handling.
See [Core acceptance](acceptance-0.10.md) for native-client evidence. Consumers
verify their own integration separately; installation does not activate a live policy.
