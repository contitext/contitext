# Core 0.11.0 acceptance

Status: development validation in progress. No release, live migration,
deployment or source retirement has been performed by this work.

Scope and invariants: [approved plan](v0.11-plan.md).
Tracking: [release work item #69](https://github.com/contitext/contitext/issues/69).

## Automated evidence

The new suites cover offline package validation, old-source portable paging,
create-request loss and resume, same-time ordering during full ID remapping,
reference rewriting, imported origin round trips, database grants rechecked by
restarted workers, external/config reauthentication, HTTP/REST parity, quota
rollback, expiry and purge/downgrade boundaries. Test data is synthetic and all
database tests run against disposable databases.

Local development evidence (Python 3.13.13, 2026-12-05):

- PostgreSQL 18 complete regression: 802 passed, 3 native-client tests skipped.
- PostgreSQL 16 complete regression is being rerun after the final hardening;
  targeted contract, migration, permission and CLI regressions passed.
- Published PyPI 0.10.4 upgrade rehearsal on PostgreSQL 18 passed: five events,
  existing bindings, credentials, reader export, legacy policy and original
  authentication all preserved; the single-profile connector still works.
- Published PyPI 0.10.0 source packaged through its actual verified HTTP
  connection, including a large fragmented historical event. All five events
  and their authentication evidence were preserved in the verified package.
- Wheel and sdist build and metadata validation passed. Development artifacts
  retain the existing package version until a separate release-preparation PR.

Final supported-Python CI results will be linked after the review branch runs.
These synthetic results do not substitute for the real-use gates below.

## Real-use release gates — pending

- Verify the maintainer's source is running Core 0.10.x or later and its named
  HTTP connection pins the expected instance/account.
- Separately authorize a migration rehearsal; package every intended project,
  import into new projects at the destination, compare verification reports and
  context, and continue work with both Codex and Claude Code.
- Package one imported project back from that destination and import it into a
  fresh independent self-hosted Core. Compare content, ordering, metadata,
  attribution and context again.
- Record sanitized artifacts, exact tested commits/artifact digests and outcomes.

The implementation does not claim these gates passed. Hosting beta work remains
separate, and no real data or credentials belong in this public record.
