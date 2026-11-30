# Hosting Core upgrade and recovery rehearsal (Unreleased)

Rehearse against a restored copy before any live cutover. Use the exact candidate
wheel/image digest under review; the stable installation instructions remain
unchanged until release. Image rollback is not schema rollback. Do not run a
candidate migration on a working deployment as an installation side effect.

## Back up and establish a baseline

1. Inventory the running Core version, schema revision, database major version,
   compatibility-workspace configuration, principal/workspace IDs, credentials,
   memberships, project ACLs and conversation bindings. Keep all secret values
   outside reports and build artifacts.
2. Fence every writer: HTTP, stdio, hooks, background operators and readers with
   write-capable credentials. Verify the fence before the final dump. Preserve
   the existing credential/configuration files separately and protect both them
   and the backup under the operator's retention policy.
3. Take a PostgreSQL custom-format dump and preserve role/grant definitions using
   the protected database backup procedure. Restore it to a new private database
   with no production clients. PostgreSQL dumps do not provision login roles;
   create the required roles separately before restoring.
4. With the candidate installed, run `contitext --env-file ./rehearsal.env
   upgrade-check --snapshot ./before.json` against the restored old schema. This
   writes a new private fingerprint report, not a backup or raw context export.
   The command refuses to overwrite a baseline.

## Migrate and compare

Run one `contitext --env-file ./rehearsal.env migrate` process using the schema
owner role. The supported baseline schema is `0004_context_metadata`; additive
migrations introduce scoped credentials/external subjects/operator receipts and
workspace policies/usage. Existing UUIDs, events, ACLs and bindings remain intact.
Legacy credentials stay unscoped; they are not automatically valid HTTP tokens.
Existing workspaces have no policy until an operator explicitly applies one.

Run `upgrade-check --compare ./before.json`, then `doctor`. Retain the compatibility
workspace only where existing bare-ID clients require it. Shared remote HTTP
requires qualified references and does not infer a personal compatibility default.
Grant runtime permissions to a fresh restricted login and test it separately from
the operator role. New columns/tables do not justify granting runtime schema
ownership or provisioning privileges.

Exercise existing stdio and REST clients, the eight remote tools, the connector,
reader exports, two-principal denials, scoped credential rotation/revocation,
workspace suspension and portable export. Reconstruct fragmented legacy export
events completely before comparing them. Do not use portable project export as a
replacement for a full privileged database backup with memberships and bindings.

The repository's Homebrew candidate rehearsal now explicitly migrates only its
disposable database and compares normalized integrity fingerprints. The image
smoke script independently fences its runtime, restores a custom-format dump into
a second database, compares fingerprints, and verifies the same binding/events
through authenticated HTTP. These automated checks supplement the operator's own
restore rehearsal; they do not verify an existing deployment's backups.

## Cutover or recovery

A live cutover requires a separately approved maintenance window after acceptance:
repeat the writer fence, final backup and comparison using unchanged tested
artifacts. Bring up one verified runtime, check authorized reads and writes, then
restore traffic. Monitor sanitized failures and quota/usage behavior.

For recovery, keep writers fenced and restore the verified pre-upgrade backup into
a separate database with its matching old binary/configuration. Compare identities,
ACLs, memberships, bindings and events before redirecting clients. Reconcile any
post-cutover writes explicitly. Never silently discard them or assume reinstalling
an older image reverses migrations. Downgrades that would lose hosting records,
policies or scoped restrictions deliberately refuse to proceed.
