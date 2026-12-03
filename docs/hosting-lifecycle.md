# Resource policies, export and lifecycle

New workspaces provisioned through `OperatorV1` receive an explicit default policy.
Existing workspaces keep their behavior until an operator sets a policy. All
policy mutations require an allowed operator actor and a verified workspace owner;
workspace ownership still does not confer project reading permission.

## Limits and usage

`PolicyRequest` adds `workspace_id`, `owner_principal_id` and a `Limits` object to
the standard actor/operation ID. `OperatorV1.set_policy` changes future admission
and growth without deleting existing data. Defaults are 1,000 projects, 100,000
events, 100 MiB of logical stored event JSON, 128 KiB per event, 600 successful
requests per minute and eight concurrent workspace transactions. Operators select
policy values for their deployment; these defaults are not service guarantees.

Storage counts the complete stored event, including provenance, rather than only
its payload. It is a logical data budget, not a PostgreSQL disk/index/WAL quota.
Growth checks and inserts share a transaction and workspace lock. An identical
idempotent retry does not consume another event or storage allocation. Request
accounting is keyed by workspace, not credential; another key or worker cannot
reset the limit. Counts commit with successful data transactions; failed/denied
transactions roll back. Operator calls and trusted read-only database snapshots
are outside this user-request counter. Use the remote export interface for hosted
user exports. Infrastructure must separately bound unauthenticated traffic.

PostgreSQL advisory slots enforce concurrency across workers and disappear on
transaction completion or process failure. `OperatorV1.usage(WorkspaceRequest)`
returns counts and the request window, without context content or credentials.
Operator operation receipts retain actor/action/outcome metadata. Authentication
and application errors never imply a successful save.

Tool limits return MCP tool errors containing a stable `code`. REST/export limits
use 429 with `Retry-After` when retryable, or 413 for size/storage limits. Remote
tool results (text and structured content combined) are capped at 1 MiB. A project containing an event larger
than 256 KiB is directed to portable export rather than loading that event into an
interactive response. Bounded context requests remain the normal interactive path.

## Portable export

`GET /v1/export/{workspace}/{project}?limit=100&cursor=...` on the remote server
requires the actual caller's `export` grant, membership and project ACL. It returns
`contitext-portable-v1`, project metadata, complete events/provenance and a continuation
cursor. The initial high-water mark excludes later appends. Cursors are tied to the
principal and project and access is rechecked on every page. Follow `next_cursor`
until null; a partial download is not a completed export.

Ordinary events appear in `events`. Large historical events appear in ordered
`event_fragments`, each containing `event_id`, a character `offset`, JSON `text`
and `complete`. Concatenate text in offset order for the same event and parse it
only after `complete: true`. A page may contain complete ordinary events before
its one fragment. Continuations finish that event before advancing. No event text
is silently truncated, and each page remains below 1 MiB. The equivalent Python
function is `contitext.portable.export_project` with a verified `PrincipalIdentity`.

Exports include event IDs, source/session/scope provenance, idempotency keys,
payloads and lifecycle metadata. They exclude credentials, external grants and
operator records. Portable data export is separate from a privileged database
backup that preserves all access configuration. An export cannot bypass suspension,
revocation or a concurrent purge; retain completed backups according to operator
policy.

## Suspension and purge

`OperatorV1.suspend(SuspensionRequest)` accepts a strict `suspended` boolean.
Suspension hides the workspace from user discovery and denies data access while
preserving events and bindings. Resuming restores access subject to current grants
and ACLs. Operations already authorized may complete before suspension commits.

`OperatorV1.purge(PurgeRequest)` additionally requires the exact
`expected_workspace_slug`. It locks the workspace exclusively, waits for authorized
transactions, and deletes its projects, events, bindings, projections and memberships.
Credentials/grants lose only that workspace; those left with no workspace are
revoked. Shared principals, external identities and other workspaces remain intact.
The original operation ID reconciles a lost purge response after deletion.
Receipts retain identifiers and outcomes for audit; backup retention and external
cache cleanup remain operator responsibilities.

Workspace purge is not complete account or principal erasure. Personal principal
names, external issuer/subject associations, credential labels and operation/audit
metadata can remain after the last workspace is removed. Core 0.9.0 has no supported
identity-erasure operation. Do not mutate Core tables to work around this boundary
or describe workspace purge as complete account deletion. A supported, idempotent
identity-erasure interface is targeted as a separate 0.9.1 follow-up; operators
requiring it must wait for a released and validated implementation.

## Database roles and migration

Create distinct login roles using the operator's secret-management procedure:

- Migration/operator role: owns Core schema and performs controlled provisioning
  and lifecycle administration; it is never used for the public listener.
- Runtime role: no superuser, database creation, role creation, schema ownership or
  schema creation rights. `contitext.database_roles.grant_runtime_access(connection,
  role)` grants the required existing-table permissions without creating a login
  or password. Invoke it using the trusted migration connection after migration.

PostgreSQL requires UPDATE privilege on a column for `SELECT FOR SHARE/KEY SHARE`;
the runtime grants include those locking columns. Core does not expose arbitrary
SQL and does not claim RLS. Protect runtime database credentials as sensitive
infrastructure access. Runtime access cannot issue/revoke credentials, change
policies, purge data or run schema migrations. The `mcp-http` environment factory
rejects an administrative database role.

Migrations use a database-wide advisory lock and reject a simultaneous migrator.
Run one controlled migration before starting replicas. Downgrade refuses to remove
active policies or hosting identity data; restore a verified backup when a schema
rollback is needed. Tests use synthetic data and disposable databases only.
