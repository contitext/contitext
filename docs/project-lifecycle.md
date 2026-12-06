# Project, workspace and account lifecycle

Available in Core 0.12.0. Upgrade the schema and schedule maintenance before
offering timed lifecycle operations.
The [integration contract](integration-contract.md) separates stable context
interfaces from the preview management API used here.

## Archive a project

```
contitext: archive team/launch
contitext: list --archived
contitext: unarchive team/launch
```

Archive requires an explicit project reference and project ownership. In a
legacy-policy workspace it requires workspace ownership. The installed helper
uses the selected connection's authenticated management endpoint. Archive never
changes the conversation binding. Without a reference, the agent shows the
current project and the command to use, and does nothing.

Archived projects remain readable, searchable, bindable and exportable. Writes,
including checkpoints and handoffs, are refused with the unarchive command.
They keep their members and grants, count toward quota, and are hidden from the
default list. `list --archived` includes them with their archive date; `status`
shows the connection, project and read-only state. `--archived` can combine with
`list --all`. The eight MCP context tool names and input schemas are unchanged.

Terminal equivalents are `contitext project archive REF --connection NAME` and
`contitext project unarchive REF --connection NAME`. Archive permission is an
explicit `project_archive` grant on a classified human credential. Old wildcard
keys do not gain it automatically. A stdio-only connection needs an enrolled HTTP
management connection to the same instance and account for these helpers.

## Human management credentials

Destructive operations require a live, explicitly issued `human_management`
credential, the corresponding operation grant, and current ownership. Agent and
service-account actors, delegated credentials, context-purpose credentials and
old wildcard keys are denied. The operation names are `project_delete`,
`workspace_delete`, and `account_delete`. Restore and purge use the corresponding
delete grant. Suspending the workspace denies its lifecycle management too.

Operators first classify the human through the existing reviewed
[collaboration interface](collaboration-contract-0.10.md). They can issue a
bounded private credential with trusted local database access:

```sh
contitext --local-operator credential issue PRINCIPAL_UUID \
  --name 'Human lifecycle management' --purpose human_management \
  --workspace WORKSPACE_UUID --operation project_delete \
  --operation workspace_delete --operation account_delete \
  --resource https://core.example/mcp --expires-in 3600 \
  --format json --output /absolute/private/management-token.json
```

Management credentials have a maximum lifetime of 24 hours, including rotations
and external grants. Enroll a separate terminal-only HTTP connection:

```sh
contitext connection inspect --management --profile /absolute/private/management-endpoint.json
contitext connection add management --management --profile /absolute/private/management-endpoint.json \
  --expect-instance INSTANCE_UUID --expect-principal PRINCIPAL_UUID
```

The profile references the private credential file, as in [Connections](connections.md).
Inspection/enrollment uses authenticated `GET /v1/management/identity` and checks
both instance and principal; it never falls back to anonymous `/version` or MCP.
Use `--connection management` for destructive terminal commands. Context/agent
connections stay separate. Management connections cannot be shared defaults or
installed by `connection client-config` or the adapter installer. The server,
not just the connector, denies management credentials on MCP and context REST.
A process possessing a management bearer can still use its management grants;
keep these credentials out of agent-accessible configurations.
`CollaborationOperatorV1` credential and external-grant requests also accept the
explicit purpose. Account-only grants may have an empty workspace set; project
and workspace grants still require bounded current workspace membership.

These protections are grants and actor checks, not an assertion that a shell
knows whether a human is typing. A process with the user's shell and a credential
carrying the destructive grants can invoke the CLI.

## Trash, restore and permanent purge

```sh
contitext project delete team/launch --connection work --dry-run
contitext project delete team/launch --connection work
contitext project trash list --connection work
contitext project restore team/launch --connection work
contitext project purge team/launch --connection work
```

Deletion shows the current members and requires the exact reference typed on an
interactive terminal. Without a TTY it refuses unless `--confirm team/launch` is
provided. Permanent purge requires a second exact confirmation; automation must
provide both `--confirm team/launch --purge-confirm team/launch`.

Deletion immediately denies content access to every member and removes the
project from ordinary lists. A bound conversation receives the deletion date and
restore deadline. The slug remains reserved and storage still counts toward
quota. Restore within the retention period returns the same UUID, events, grants
and prior active/archived state. Purge permanently removes events, imported
origins, grants and bindings. A project imported in 0.11 follows the same rules.

Workspace equivalents use `contitext workspace delete SLUG`, `workspace trash
list`, `workspace restore SLUG` and `workspace purge SLUG`. Deletion refuses
other members unless `--remove-members` is explicitly given after reviewing them.
Workspace trash is an overlay: all child projects become inaccessible together.
Restore preserves each child's previous state, including projects already in
trash; it does not revive revoked credentials, memberships or grants. A child
trash purge waits while the whole workspace is in trash.

The CLI saves the exact operation UUID, identity, target, confirmation and
revision before sending a mutation. A lost response is not success. Use the same
command with `--resume-operation UUID` to submit that saved request unchanged.
The server rechecks current authority, detects conflicting reuse and returns the
original receipt for an exact retry. Never generate a replacement operation for
an uncertain delete or purge.

## Account deletion

```sh
contitext account delete --connection work --dry-run
contitext account delete --connection work
```

The exact confirmation is the authenticated principal UUID displayed by preview.
Only that principal may request its deletion. Transfer ownership, remove members,
or delete a workspace before deleting an account that is its sole owner while
other members remain. Sole ownership of a project in a surviving shared workspace
also requires transfer or deletion. Dependencies are checked again at execution.

The request immediately revokes database credentials, external grants and
delegations, clears Core bindings and blocks authentication. Operators of a
control panel must also invalidate their own browser and identity-provider
sessions; Core cannot revoke cookies managed by another application.

An authenticated operator can call
`OperatorV1.cancel_account_deletion(CancelAccountRequest(...))` within seven days
for pending requests, or after that deadline for a blocked request.
The request identifies the exact deletion UUID and principal, with a separate
operation ID. Cancellation permits sign-in again but never revives revoked
credentials. Old static configuration tokens remain disabled for this principal;
issue new database credentials instead. There is no unauthenticated cancellation
URL or chat cancellation command.

After seven days, maintenance permanently removes solely owned workspaces,
removes remaining memberships and invokes the existing
[identity-erasure operation](identity-erasure.md) in the same transaction.
Contributions in another owner's project remain with pseudonymous attribution.
A changed external identity set or ownership dependency blocks execution for
operator review; it never silently expands the confirmed deletion.

### Operator recovery of a blocked request

Trusted local operators may inspect, cancel or retry the exact deletion request:

```sh
contitext --env-file /absolute/private/operator.env account inspect-deletion --local-operator \
  --principal PRINCIPAL_UUID --deletion-id DELETION_UUID --actor operator --operation-id OPERATION_UUID
contitext --env-file /absolute/private/operator.env account cancel-deletion --local-operator \
  --principal PRINCIPAL_UUID --deletion-id DELETION_UUID --actor operator --operation-id NEW_OPERATION_UUID
contitext --env-file /absolute/private/operator.env account retry-deletion --local-operator \
  --principal PRINCIPAL_UUID --deletion-id DELETION_UUID --actor operator --operation-id ANOTHER_OPERATION_UUID
```

The local operator already holds trusted database access; `--actor` is its audit
label, not a remote authentication bypass. Embedders use the corresponding
`OperatorV1.inspect_account_deletion`, `cancel_account_deletion` and
`retry_account_deletion` methods with their authenticated actor allowlist and a
`CancelAccountRequest`. Reuse an operation ID only for an identical retry; use a
fresh inspection ID to obtain a new snapshot. Retries require a due blocked request
and recheck the original identity fingerprint and current ownership. They never
replace the frozen confirmation. Changed intent requires cancellation, sign-in
and a fresh account-holder request. Completed erasure cannot be cancelled.

## Scheduling and retention

```sh
contitext --env-file /absolute/private/operator.env maintenance --local-operator
```

Schedule this command at least daily (hourly is preferable) with your service
manager or cron. It processes bounded batches of trash purges, account deletions
and import expiry. Inspect the counts and `accounts_blocked`/`errors`, alert on
failure, and keep running batches if a backlog exceeds `--limit` (default 100).
`project import-maintenance` remains an alias and now runs this same maintenance.
It does not schedule itself and does not bypass an operator writer fence.
Both command spellings exit 1 if `errors` is nonempty or `accounts_blocked` is
positive, and human output says `FAILED` on stderr. `--json` preserves the result
on stdout with the same exit status. Each item commits independently; a failed
item rolls back before later items run. Operator-only `maintenance_cursors`
persist progress through bounded batches, including failures, and wrap to retry
unfinished items. Do not overlap scheduled jobs. Database connectivity, audit
availability or writer-fence failure stops the run. Configure an actual scheduler
alert for nonzero exits; the exit status alone does not deliver a notification.

Defaults are 30 days for trash (`CONTITEXT_TRASH_DAYS`) and seven days for account
cancellation (`CONTITEXT_ACCOUNT_CANCELLATION_DAYS`). Operators must publish their
actual retention configuration and arrange execution within their promised
account-deletion deadline (30 days with the defaults). Keep a stable private
32-byte-or-longer erasure key in `CONTITEXT_ERASURE_KEY_FILE`; share the same key
with request-serving processes and maintenance, outside database backups.
Without that key, account-deletion requests are unavailable and due accounts are
reported as blocked. Import and trash maintenance still run.

Every lifecycle change records actor, target, outcome and operation ID without
context content. Lifecycle receipts and a monotonic irreversible-operation fence
survive target purge. A verified backup, not schema downgrade, is the recovery
path after a purge or completed account erasure.

## Remove a local connection

```sh
contitext connection remove personal --dry-run
contitext connection remove personal
```

Removal lists bound conversations, confirms the exact connection name, attempts
to revoke its own credential, clears its default and removes the enrollment.
No project or server content is deleted. Offline revocation produces a warning:
the credential can remain valid until expiry; revoke it in the instance's control
panel or ask its operator. Missing or damaged local credential files also do not
block removal; remaining files are retained and the warning explains how to
revoke the server credential. If another connection cannot be inspected safely,
revocation and credential-file deletion are skipped to protect that connection.

Credentials shared by other registered connections are never revoked or deleted.
An external private credential file can also be used by clients outside the
registry. It is retained unless `--remove-credential-file` explicitly declares
exclusive ownership. Files with unsafe permissions, symlinks or multiple hard
links are retained. Existing agent configuration entries should be removed or
refreshed after connection removal; they cannot silently connect somewhere else.

Removed routes remain tombstones until an explicit `use` selects a new target.
Pending writes retain their original identity, project, binding and idempotency
key. Removal, deletion or revoked access moves them to a mode-0700
`undeliverable/` directory with mode-0600 contents and a reason. They are never
replayed to another project. `contitext doctor` and hook status report counts and
locations without printing content. Offline errors remain pending for retry.
New capture automatically registers its state directory; pass `--state-dir`
when removing a connection with an older, unregistered outbox directory.
