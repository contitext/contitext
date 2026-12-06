# Upgrading to Core 0.12

Core 0.12.0 is the current stable release. This is a schema-changing upgrade.

Back up the database and private operator configuration, verify a restore, and
stop serving processes or fence writers before upgrading. Keep the stable erasure
key outside the database backup and available to request and maintenance workers.

Install the released 0.12 distribution using your existing package/image method,
then run `contitext migrate` and reapply `grant_runtime_access` for the runtime
role. Migration 0013 adds lifecycle state and revision columns, trash deadlines,
explicit credential purpose, account deletion requests, audit operation IDs and
retry receipts and operator-only fair maintenance cursors. Existing projects/workspaces start active; existing credentials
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

## Terminal output and installed helpers

CLI commands print human-readable output by default; use `--json` for
machine-readable output. Scripts that parse CLI stdout must add `--json`.
There is no terminal, pipe or pseudo-terminal detection. Both
`contitext --json project list` and `contitext project list --json` return the
same machine document. Nested commands also accept the flag.

Without the flag, failures are written to stderr. With it, error documents are
written to stdout. Maintenance now exits 1 on errors or blocked accounts;
other command exit codes are unchanged. Import progress goes to
stderr in human mode and is suppressed in JSON mode. Destructive confirmation
previews and prompts stay on stderr so stdout contains only the final document.
`--json` does not bypass confirmations or change authorization.

Add the flag when generating configuration files, for example:

```sh
contitext --json connection client-config > named-client.json
contitext --json upgrade-check --snapshot /private/before.json
```

Refresh installed adapters as part of this upgrade. Adapter reinstallation writes
`--json` into each trusted route helper. `contitext upgrade` also refreshes an
existing managed route helper with a recognized interpreter and registry path;
version and upgrade helpers already include the flag. It preserves connections,
conversation routes, credentials and user instructions. An unrecognized helper
is reported for adapter reinstallation rather than guessed. The default output
change is intentional: old scripts and unrefreshed route helpers must not parse
human output. Reload the host's instructions/MCP session after refreshing them.
See [agent installation](agent-installation.md).

MCP (`mcp`, `connect`) and native hook/plugin subprocess modules are protocol
entry points and remain machine-readable. The CLI presentation layer never
formats their wire messages. Long-running REST/MCP HTTP services continue to use
service logging. `--help` remains command help, not a data document.

`doctor --undeliverable` expands the private directory and reason counts for
writes that cannot reach their original target. It never retries or redirects
those writes. Default `doctor` summarizes the counts.

## Final review hardening

Management tokens no longer enroll through MCP. Re-enroll terminal management
profiles with `--management`; never replace an agent context credential with one.
Issue short-lived replacements (at most 24 hours). Expose authenticated
`GET /v1/management/identity` through the same protected management route as other
lifecycle calls. Existing context credential grants remain unchanged.

Blocked deletion requests now have operator inspection, retry and late cancellation
paths. Maintenance returns exit 1 for errors or blocked accounts, including its old
alias; update scheduled monitoring to alert and inspect the private result.
Migration 0013 includes the operator progress table. Rebuild disposable databases
created from pre-release 0.12 builds before testing the released schema.
Do not manually alter a live database to match a candidate.

Imported search results now include stored historical origins. No reimport or
history rewrite is needed for this fix. Verify an existing imported project's
search, context and export after deployment. Keep real migration acceptance
separate from a complete production writer cutover.
