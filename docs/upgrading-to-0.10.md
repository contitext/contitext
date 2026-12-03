# Candidate 0.10 compatibility and upgrade procedure

This is preparation for an unreleased candidate. It does not authorize a live
upgrade, collaboration-policy activation or publication. Current stable remains
0.9.1. Review [acceptance](acceptance-0.10.md) before selecting an artifact.

## Preserved behavior

Migrations 0007–0011 add identity tombstones, stable instance identity, explicit
actors/delegation, authenticated audit and management revisions/receipts. Existing
project/principal UUIDs, event IDs, payloads, idempotency keys and conversation
bindings are preserved. Historical event authentication remains null and is
labeled `legacy_caller_supplied`; a migration cannot authenticate old caller labels.

Existing workspaces retain `legacy-v1`, principals retain `legacy` classification,
and current credentials keep their old policy and bounds. Reader export continues
under legacy policy. Old `OperatorV1` callers retain the legacy enrollment path;
new collaboration enrollment uses the separately versioned typed interface.
No role, token name or project name implicitly classifies an actor.

The eight context MCP tool names remain unchanged. Existing single-transport
profiles continue to work. Named profiles are an explicit enrollment and client
configuration change: verify instance/principal UUIDs, keep separate MCP entries,
and select a conversation route with the [local helper](connections.md).
Changing the CLI default does not migrate an existing route. Migrate pending
lifecycle work using the documented identity-verified procedure; do not copy
pending files to another profile or regenerate their idempotency keys.

## Rehearsal and cutover

1. Take a database backup and inventory the deployed binary, schema, runtime
   database grants, credential/profile references and opted-in hooks. Preserve an
   independent identity-erasure ledger outside the backup's rollback domain.
2. Restore into an isolated rehearsal database. Use the original instance UUID
   for a same-instance restore. A separately operated clone needs the explicit
   offline independent-clone identity operation before serving clients.
3. With writers fenced, capture `contitext upgrade-check --snapshot before.json`,
   apply candidate migrations explicitly, and run `upgrade-check --compare`.
   Include grants, external identities, event IDs, bindings and old credentials
   in the review. Reinstall/review restricted runtime database grants for the
   new audit and management tables; the runtime role must not gain operator
   or audit-policy privileges.
4. Exercise the installed artifact, original single profile, reader exports,
   named routes and actual native clients. Test outage/recovery and exact
   lost-acknowledgement reconciliation. Verify provider-owned invitation and
   erasure/restore integration separately against the final candidate.
5. After acceptance and an explicit cutover decision, repeat the backup, writer
   fence, migration, grant update and integrity checks on the selected deployment.
   Publication alone never upgrades a running service.

Use `CollaborationOperatorV1.preview_policy` to inventory classifications,
replacement credentials, bounds and export losses. Prepare reviewed actors and
human sponsor acceptance, then activate the exact preview revision explicitly.
That separate action changes authorization: unclassified/legacy credentials can
no longer access the activated workspace. Do not activate it as an installation
side effect. See [actor compatibility](collaboration-actors.md).

## Recovery limits

Additive schema does not make an older binary a safe rollback after new behavior
is used. An old runtime cannot enforce new tombstones, delegation, project bounds
or policy. Downgrade guards reject loss of used feature state; do not bypass them
or manually remove new columns to satisfy an older application.

Restore a compatible backup with writers fenced, replay the independent deletion
ledger before serving traffic, reconcile current credentials/permissions and
check preserved bindings. A rollback must not resurrect erased identities or
revoked authority. Reconcile an uncertain write using its original destination,
provenance and idempotency key; connectors never redirect or automatically queue it.

## Repeatable published-baseline check

`scripts/check_09_upgrade.py` installs no software and requires an empty disposable
database whose name ends in `_test`. Give it a separately installed published
0.9.0 or 0.9.1 interpreter and run it with the installed candidate interpreter:

```sh
DATABASE_URL=postgresql+psycopg://operator@127.0.0.1/contitext_upgrade_test \
  /absolute/candidate/bin/python -I scripts/check_09_upgrade.py \
  --baseline-python /absolute/baseline/bin/python --baseline 0.9.1 \
  --directory /absolute/private-rehearsal
```

The baseline itself migrates/seeds and creates the integrity snapshot. The
candidate migrates, compares it, checks original credentials/reader export,
event authentication provenance and the unchanged single-profile connector,
then repeats migration and comparison. CI runs both exact published baselines.
The private rehearsal directory contains synthetic credentials; only its
content-free `report.json` is suitable as a CI artifact.
