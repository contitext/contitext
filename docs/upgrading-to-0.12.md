# Upgrading to Core 0.12

Development candidate; 0.11.0 remains the published stable version.

Back up the database and private operator configuration, verify a restore, and
stop serving processes or fence writers before upgrading. Keep the stable erasure
key outside the database backup and available to request and maintenance workers.

Install the reviewed 0.12 distribution using your existing package/image method,
then run `contitext migrate` and reapply `grant_runtime_access` for the runtime
role. Migration 0013 adds lifecycle state and revision columns, trash deadlines,
explicit credential purpose, account deletion requests, audit operation IDs and
retry receipts. Existing projects/workspaces start active; existing credentials
remain context-purpose; no account is deleted and no existing event is rewritten.

`contitext upgrade` stays within the current minor series. An explicit cross-series
upgrade on a Core installation remains guarded; follow this backup/migrate/restart
procedure. Restart Core and reload connectors after migration, then check readiness,
`doctor`, authentication, existing grants and a disposable lifecycle round trip.

Account deletion needs an explicitly configured `CONTITEXT_ERASURE_KEY_FILE` and
scheduled `contitext maintenance --local-operator`. It cannot promise timed
execution without a working schedule and alerting. Existing
`project import-maintenance` invocations now run the shared maintenance job.
Review retention defaults and the [lifecycle guide](project-lifecycle.md).

Archive/list behavior changes are intentional: the default list hides archived
projects, archived writes fail with guidance, and trash is inaccessible. Use
`list --archived` for read-only projects and owner-only terminal trash commands
for recovery. Workspace restoration preserves prior child states.

Schema downgrade is refused after purge or identity erasure and while lifecycle
state or receipts would be discarded. Restore a verified backup for recovery;
coordinate external sessions and credentials before serving a restored instance.
The existing 0.11 prohibition on downgrade after completed import still applies.
