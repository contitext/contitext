# Project packages and create-only import

Development contract for Core 0.11. A package moves one project's complete
history into a **new project** on another instance. The source is unchanged.
Conversation bindings, credentials, access grants and workspace membership are
never copied. There is no chat command for import.

Portability applies to self-hosted, organizational and hosted Core instances,
including third-party services. Sources require Core 0.10.0 or later;
destinations and the packaging CLI require 0.11.0 or later. The contract is
`contitext-package-v1` plus the import endpoints, not a particular provider.
Operators can restrict import through workspace policy. Modified schemas or
package formats are outside this guarantee. Converters from other products are
not included; the open format permits independent converters.

## Move one project

Enroll the intended instance and account as named connections first. Remote
packaging and import use the authenticated HTTP interface associated with a
verified `/mcp` connection. A stdio-only connection cannot expose that interface;
run the explicit local operator path on that Core host instead, after upgrading
that local Core/database to 0.11. The source minimum of 0.10.0 applies to the
portable HTTP export contract, not direct SQL access by a newer Core. Before packaging
an older source, verify its Core version and enrolled identity.

```sh
contitext project package team/launch --connection private --output launch.ctxpkg
contitext project package-verify launch.ctxpkg
contitext project import launch.ctxpkg --connection hosted --to jessy/launch --dry-run
contitext project import launch.ctxpkg --connection hosted --to jessy/launch
```

`--name "New display name"` overrides only the new project's display name.
`--to` is always an explicit `workspace/project`; the workspace must already
exist and the project must not exist. There is no overwrite or merge mode.

The package writer uses the first export page's high-water mark. Events appended
after that point are excluded. Stop or coordinate source writers yourself if you
need a final cutover: 0.11 does not fence writers, switch clients or synchronize
later changes. Packaging reassembles large events and publishes a private mode
0600 package only after verification. Interrupted exports leave no partial
package at the requested output path. Existing output files are not overwritten.

Activation runs as a durable background job on an HTTP server. The CLI polls
for up to `--wait 600` seconds by default. A timeout leaves the import resumable;
it is not evidence of failure. On completion, inspect the verification report,
share access explicitly, then select the imported project separately:

```text
contitext: use --connection hosted jessy/launch
```

## Resume or abandon

The CLI saves a mode 0600 receipt under
`~/.local/state/contitext/imports/IMPORT_ID.json` **before** sending create. The
receipt contains the original target, package manifest and enrolled connection
identity, never a bearer token. Preserve it and the original package.

```sh
contitext project import --status IMPORT_ID --connection hosted
contitext project import --resume IMPORT_ID --connection hosted launch.ctxpkg
contitext project import --abort IMPORT_ID --connection hosted
```

A repeated create with the same ID and request reconciles a lost first response.
Different content under that ID is rejected. Upload sequences are consecutive;
repeating the same sequence/hash is a no-op. Resume verifies the entire local
package again and requires the original destination instance and account. A
renamed connection alias is fine; a different enrolled identity is not.

Database credentials are revalidated by the background worker after a server
restart. External login tokens and configuration credentials are never stored
for background reuse: after a restart or their short queue lease expires, status
reports `reauthentication_required`. Resume through the current authenticated
connection to submit the same activation again. Revocation, erasure, loss of
ownership or suspension prevents further activation.

A completed import cannot be aborted. Manage its project using normal project
lifecycle tools. An aborted or expired import needs a new import ID.

## Batch operation

```sh
contitext project package --all --connection private --output packages
contitext project import packages/*.ctxpkg --connection hosted --mapping targets.json
```

`targets.json` is an explicit JSON object, with exactly one entry for every input
package and no duplicate destination:

```json
{
  "team/launch": "jessy/launch",
  "team/research": "jessy/research"
}
```

No destination workspace or slug is inferred. Each project is an independent
import and has its own durable receipt. Review completed results before retrying
a batch after an interruption; resume the pending import by its ID. `--all`
respects each project's export permission; it does not grant additional access.

## Trusted local operators

Use an explicit local database configuration and an explicit principal UUID:

```sh
contitext --env-file /private/core.env project package team/launch \
  --local-operator --principal PRINCIPAL_UUID --output launch.ctxpkg
contitext --env-file /private/core.env project import launch.ctxpkg \
  --local-operator --principal PRINCIPAL_UUID --to team/restored
```

These commands call the same export/import implementation. The operator bypasses
remote credential enrollment, while membership, ownership, actor restrictions,
suspension, quota, erasure and project visibility checks still apply. Local
activation runs synchronously in the operator process; interruption rolls the
activation transaction back. No client configuration or conversation is changed.

## Integrity and attribution

A `.ctxpkg` is a ZIP containing exactly `manifest.json` and `events.jsonl`, in
that order. JSONL contains one complete UTF-8 event per line, ordered by
`(created_at, event_id)`. No blank lines or CRLF endings are accepted. The manifest
contains source identity, snapshot high-water mark, event counts/kinds, byte
lengths, timestamps, raw SHA-256 and a normalized content digest. See the
[complete format and validation rules](v0.11-plan.md#package-format-contitext-package-v1).

Readers reject unknown versions, extra or unsafe ZIP entries, symlinks,
encryption, duplicate IDs/idempotency keys, inconsistent lifecycle references,
invalid ordering, mismatched statistics/checksums, a manifest over 64 KiB,
uncompressed data over 2 GiB, and compression ratios above 100. Writers use ZIP
storage without compression so repetitive legitimate history remains readable.
Verification is offline and does not authenticate a package's author. Treat
packages as sensitive data and keep them private.

If any source event ID already exists in the destination instance, every event
is remapped. A stored random 64-bit import prefix and the one-based package
ordinal form the new UUID. This preserves ordering even when timestamps tie.
Internal `supersedes` and `resolves` references follow the mapping. Outside
references are retained and reported as historical values, not resolved to an
unrelated destination project.

Imported rows belong to the importing principal, with local authentication
unset. Their `imported` provenance and separate origin record describe history;
they do not assert that a local principal performed the source action. Origins
contain only UUIDs and fixed authentication fields. Re-import keeps the earliest
origin without nesting it.

Raw SHA-256 proves package/staged byte equality. `contitext-content-v1` proves
content equivalence after activation: compact sorted-key JSON plus LF per event,
in package order; omit project/principal/event IDs, authentication, provenance
and origin; normalize timestamps to UTC and reference UUID spelling; reverse
internal references to the immediate package's IDs. All other metadata and
payload content remain included. A mismatch rolls back the entire activation.

## Limits and reports

One active import is allowed per workspace. Only its creator can inspect or
operate it, and import requires current workspace ownership. Agent and service
account actors cannot import. Collaboration credentials must explicitly include
`project_import`; old bounded credentials do not gain this operation on upgrade.

Preview checks declared counts and limits. Finalize validates staged content and
measures destination event/origin rows; activation rechecks actual storage and
limits inside its transaction. Oversized events are refused, with a bounded list
of IDs; nothing is truncated. Ask the operator to adjust policy before retrying.
The event-size policy retains its 128 KiB default; operators may raise it up to
the 2 GiB package ceiling for historical imports. This does not raise ordinary
HTTP/MCP request limits or interactive hydration budgets; use portable export
to read history that exceeds an interactive budget.
A verified plan does not reserve quota against subsequent normal writes.

Each upload request is at most 1 MiB. Fragment text is stored without an extra
JSON escaping layer. Staging is charged for raw bytes, fragment descriptors and
256 bytes per batch; its ceiling is declared JSONL bytes plus 16 MiB, capped by
the workspace storage limit. The fixed allowance bounds tiny-fragment overhead.
Malformed and duplicate authenticated batches consume the rate budget.

The report distinguishes package/staged raw statistics from activated normalized
content, records the mapping mode and outside-reference count/sample, and compares
the destination's selected checkpoint/handoff IDs with their package IDs. It
lists the excluded security and routing state and the next explicit selection.

## Expiry and maintenance

Staging and verified imports expire after seven days without accepted progress.
Duplicate retries do not extend the deadline. New creates opportunistically
clean expired imports in their workspace. Run maintenance regularly, including
on deployments where no new imports occur:

```sh
contitext --env-file /private/core.env project import-maintenance --local-operator --limit 100
```

For example, run this command hourly with an operator-owned systemd timer,
launchd job or cron entry. Repeat if the result reaches the limit. The command
removes staging data and releases reservations; completed projects and origins
remain. Active activation transactions are not expired. Workspace purge removes
imports and staging through database cascades. Identity erasure discards pending
imports and applies the existing event attribution/tombstone rules.
