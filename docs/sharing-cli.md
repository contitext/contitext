# Remote sharing CLI (Core 0.10)

Use `contitext sharing` with an enrolled, identity-pinned HTTP connection and a
current human collaboration credential. It uses the versioned management API,
not database operator privileges or extra MCP tools. The workspace must already
have explicitly activated `collaboration-v1`.

The selected profile's private credential-file reference supplies authentication.
`--connection NAME` selects a named connection; otherwise the explicit remote CLI
default applies. The CLI pins that instance/account for the complete operation.
Changing a CLI default does not change an existing conversation or pending write.
There is no local database fallback, even when `DATABASE_URL` is configured.
`--local-operator` and stdio-only profiles are rejected by this command. Use an
explicit HTTP profile to manage a service reached over another context transport.

## Inspect before changing

```sh
contitext sharing workspace list team --connection work
contitext sharing project list team/research --connection work
contitext sharing project list team/research --recipient RECIPIENT_UUID --connection work
contitext sharing workspace self team --connection work
contitext sharing project self team/research --connection work
```

Replace symbolic UUIDs in examples with exact returned/enrolled values. `list`
returns at most 100 entries with a `next_cursor`; use `--limit`/`--cursor` for more.
Changing permission revisions invalidates the old page sequence. Workspace list
requires workspace ownership; project list requires project ownership. `self`
returns only the caller's own membership and the revisions needed to leave.
The recipient option checks one explicitly identified active workspace member's
generation; it does not list unrelated members or grant access.

## Apply reviewed changes

Workspace admission and project access are separate approvals. An approver with
both roles can run both commands; a project owner cannot admit a new workspace
member. Keep each operation UUID and the exact original command until its outcome
is reconciled. Generate a new UUID only for a genuinely new action.

```sh
contitext sharing workspace grant team RECIPIENT_UUID --role member \
  --expect-membership-revision WORKSPACE_REVISION --operation-id ADMISSION_UUID \
  --connection work

contitext sharing project grant team/research RECIPIENT_UUID --role reader \
  --expect-membership-revision WORKSPACE_REVISION \
  --expect-access-revision PROJECT_REVISION \
  --expect-member-generation MEMBERSHIP_GENERATION --operation-id GRANT_UUID \
  --connection work
```

Inspect current state after admission to obtain its new revision and generation
for a separately reviewed project grant. Project roles are `reader`, `writer` and
`owner`; workspace roles are `member` and `owner`. Only enrolled humans can become
owners through these routes. Membership gives no implicit project grant.

Use `revoke` instead of `grant` with the same target, revisions and operation ID
requirements, but without `--role`. `workspace leave` needs the caller's current
membership revision and an operation UUID. `project leave` also needs the current
access revision; it never takes another principal UUID. For example:

```sh
contitext sharing project leave team/research \
  --expect-membership-revision WORKSPACE_REVISION \
  --expect-access-revision PROJECT_REVISION --operation-id LEAVE_UUID \
  --connection work
```

Transfer the last human ownership before leaving/removing it. Member removal
invalidates existing project grants. Readmission has a new generation and requires
fresh project-owner approval; old invitation/retry data cannot revive the grant.
The commands do not delete shared context, create credentials or purge workspaces.

## Handle failures without widening authority

The CLI verifies the normal authenticated MCP catalog before sending management
HTTP, asserts instance/principal pins on the HTTP request, and validates the
response pins and typed result. Redirects, ambient HTTP proxies and arbitrary
server-provided URLs cannot redirect credentials. No mutation is automatically
retried, and stale revision/generation fields are never silently refreshed.

A conflict means review current authority, revisions and the exact original
request. An ownership dependency requires a separately authorized transfer.
Authentication failures require a current scoped human credential. None of these
errors enables a local operator fallback.

A network failure, malformed success, missing/mismatched response identity or
server failure after sending a mutation can leave its outcome unknown. The CLI
says so and preserves the original operation semantics. Reconcile using the same
operation UUID and exact request; a new UUID could perform a different action.
Receipts describe what was applied at their recorded revisions, not current access.
Current authority is checked even on retries, so leaving or revocation may remove
your ability to fetch the receipt. Escalate reconciliation through an authorized
owner rather than assuming the original mutation failed.

The public API and consumer-owned invitation obligations are documented in
[sharing management](sharing-management.md). These commands do not activate a live policy. See [Core acceptance](acceptance-0.10.md)
for native-client evidence; consumers verify their own integration separately.
