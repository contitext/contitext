# Core 0.11.0 acceptance

Status: implementation complete for review. No release, live migration,
deployment or source retirement has been performed by this work.

Scope and invariants: [approved plan](v0.11-plan.md).
Tracking: [release work item #69](https://github.com/contitext/contitext/issues/69).
Implementation: [PR #70](https://github.com/contitext/contitext/pull/70),
branch `feat/project-portability`.

## Automated evidence

The new suites cover offline package validation, old-source portable paging,
create-request loss and resume, same-time ordering during full ID remapping,
reference rewriting, imported origin round trips, database grants rechecked by
restarted workers, external/config reauthentication, HTTP/REST parity, quota
rollback, expiry and purge/downgrade boundaries. Test data is synthetic and all
database tests run against disposable databases.

Local development evidence (Python 3.13.13, 2026-12-05):

- PostgreSQL 18 complete regression: 802 passed, 3 native-client tests skipped.
- PostgreSQL 16 complete regression: 810 passed, 3 native-client tests skipped.
- Final import tests on PostgreSQL 18: 25 passed, including a three-leg round
  trip through freshly initialized Core instances, revoked background authority,
  worker lease isolation, reserved slugs and abort cleanup. Each fresh instance
  has a distinct instance/account identity; all event IDs, order, content,
  metadata, earliest origins and context selections survived the round trip.
- Published PyPI 0.10.4 upgrade rehearsal on PostgreSQL 18 passed: five events,
  existing bindings, credentials, reader export, legacy policy and original
  authentication all preserved; the single-profile connector still works.
- Published PyPI 0.10.0 source packaged through its actual verified HTTP
  connection, including a large fragmented historical event. All five events
  and their authentication evidence were preserved in the verified package.
- Wheel and sdist build and metadata validation passed. Development artifacts
  retain the existing package version until a separate release-preparation PR.

The exact review head's results are available in
[PR checks](https://github.com/contitext/contitext/pull/70/checks). Required CI
covers Python 3.11–3.14, the dependency floor, PostgreSQL 16 and 18, installed
wheel/Compose, published-source packaging and upgrade rehearsals, both OCI
architectures and Homebrew candidates on macOS and Linux. Check the head SHA
and require these jobs to pass before merging; local results above are not a
claim that any later revision passed CI.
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
