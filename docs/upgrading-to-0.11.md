# Upgrading Core to 0.11

This guide describes the development candidate; it does not announce a release.
0.11 adds project packages and create-only import with schema migration **0012**.
See [project import](project-import.md) for the user workflow.

1. Record the running Core version and `contitext upgrade-check` inventory. Stop
   every Core writer before taking a consistent, restorable database backup.
   Verify restoration in a separate instance; keep its identity isolated.
2. Install the reviewed 0.11 artifact with the deployment's existing package
   manager or pinned container image. During development, use the reviewed wheel
   only in an isolated test deployment. Do not point a candidate at production
   data without a separate migration decision.
3. Run `contitext migrate` with the database migration owner, then reapply the
   documented runtime database-role grants so the import paths receive their
   new table permissions. Serving processes must not own the schema.
4. Run `contitext upgrade-check --compare BEFORE.json` and `contitext doctor`.
   Restart Core processes and reload their MCP connections. Verify existing
   permissions and project context before attempting import.
5. Schedule `contitext project import-maintenance --local-operator` as described
   in [expiry and maintenance](project-import.md#expiry-and-maintenance).

Migration 0012 adds `project_imports`, `project_import_batches` and
`context_event_origins`, import audit fields and a monotonic completion marker.
It does not backfill authentication or change existing events, ACLs, membership,
credentials or policy. Import is a new operation: explicitly bounded credentials
need a newly issued grant containing `project_import`.

Default `contitext upgrade` stays within the installed minor series. An explicit
`contitext upgrade latest` or `contitext upgrade 0.11.0` invokes the 0.10.4 Core-host
guard: an installation running Core must follow the backup/migration/restart
procedure rather than changing its executable under an old schema. Connector-only
upgrades are separate from destination Core upgrades.

## Downgrade boundary

Abort active imports before downgrading migration 0012. Once any import completes,
a schema downgrade is refused, even if its project or workspace is later purged.
The runtime role cannot reset that marker. Restore a verified pre-import backup
and the matching previous software if rollback is necessary. Do not delete new
tables or origin rows to force a downgrade.

## Deployment boundaries

The public import contract is preview for 0.11.x. A code review, package or plan
is not authorization for a live data move, hosting deployment, client cutover or
source-service retirement. Record real migration and native-client acceptance
in [the 0.11 acceptance record](acceptance-0.11.0.md) before release.
