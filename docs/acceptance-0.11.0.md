# Core 0.11.0 acceptance

Status: release preparation and native acceptance completed on 2026-12-05.
Publication requires the final combined pull request's complete CI to pass.
This record does not claim a live project migration or source retirement.

Scope and invariants: [approved plan](v0.11-plan.md).
Tracking: [release work item #69](https://github.com/contitext/contitext/issues/69).
Implementation: [PR #70](https://github.com/contitext/contitext/pull/70) supplies
portability; [PR #71](https://github.com/contitext/contitext/pull/71), branch
`feat/connection-usability`, integrates it with connection usability and release
metadata. Merging the combined branch includes both implementations.

## Automated evidence

The new suites cover offline package validation, old-source portable paging,
create-request loss and resume, same-time ordering during full ID remapping,
reference rewriting, imported origin round trips, database grants rechecked by
restarted workers, external/config reauthentication, HTTP/REST parity, quota
rollback, expiry and purge/downgrade boundaries. Test data is synthetic and all
database tests run against disposable databases.

Local development evidence (Python 3.13.13, 2026-12-05):

- Combined portability/connection regression on PostgreSQL 18: 847 passed,
  4 opt-in native tests skipped; the relevant native scenarios ran separately below.
- Final consumer review aligned operator storage usage with import/write quotas:
  imported origin rows are included in the reported total, with an activation-to-
  usage regression assertion. The final CI covers this correction as well.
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
- Wheel and sdist build and metadata validation passed. Release metadata and
  installation examples are aligned to 0.11.0 in the combined pull request.

The exact review head's results are available in
[PR checks](https://github.com/contitext/contitext/pull/71/checks). Required CI
covers Python 3.11–3.14, the dependency floor, PostgreSQL 16 and 18, installed
wheel/Compose, published-source packaging and upgrade rehearsals, both OCI
architectures and Homebrew candidates on macOS and Linux. Check the head SHA
and require these jobs to pass before merging; local results above are not a
claim that any later revision passed CI.
## Native connection acceptance

Actual Codex CLI 0.166.0 and Claude Code 2.1.123 model-mediated conversations
passed seven scenarios each using isolated Core instances and synthetic accounts:

1. `list` uses the shared default, reports its name and default notice, and does
   not bind the conversation.
2. `list --all` reports both connections without selecting a route.
3. `use` without a connection follows the shared default.
4. Changing the terminal default does not redirect an existing route or `status`.
5. A handoff is durable on the original instance before switching.
6. Explicit `use --connection` resolves the same project name only in the chosen
   instance, without copying the original handoff.
7. `status` identifies the switched connection.

The model receives the installed protocol and trusted helper configuration, not
instructions to call predetermined tool vectors. The harness checks saved route
identity and real Core state after each step. Codex approvals are limited to
individual calls to synthetic fixture servers; Claude's allowlist contains only
those entries and the installed helper. User configuration is unchanged.
The original Claude command acceptance also passed: typo/help, unbound status,
explicit selection and bound status. Package corruption, failed connections,
permission boundaries and preset mismatch are covered by deterministic tests.

The first Claude run selected the correct default but omitted the default notice.
The installed protocol now explicitly requires preserving that notice through
subsequent MCP calls; the rerun passed. Native acceptance is opt-in through
`CONTITEXT_NATIVE_CONNECTIONS=codex` or `claude` with
`tests/test_native_connection_commands.py`. Private reports contain synthetic
results only and are not committed.

## Deployment and live migration boundary

On 2026-12-05 the maintainer confirmed two separate deliveries: publish public
0.11.0 and upgrade the existing hosted Core to the published version. The later
migration of the maintainer's private projects is a separate operator activity,
not an implicit release action. The original all-project migration rehearsal is
therefore deferred; no real-user migration or source cutover is claimed here.
The three-instance synthetic round trip and native host checks above are the
release evidence. Deployment verification belongs to the consuming service and
must identify its actual running package and image, independently of publication.

Before any later live move, explicitly authorize its project mapping, verify the
source named connection and Core 0.10.x-or-later identity, compare every import
report, test continued work in the native hosts, and perform the reverse move into
a fresh independent instance. Hosting admission and source retirement remain
separate decisions. No private content or credentials belong in this public record.
