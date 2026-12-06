# Core 0.12.0 acceptance

The maintainer approved PR #73 at `fec82d789f2327bd7f075003677309d18188e83f`
for merge and publication on 2026-12-06 after independently rerunning 1019 tests
(six opt-in native skips). PR #73 is merged; release tracker: [#74](https://github.com/contitext/contitext/issues/74).
The exact review-head [full matrix](https://github.com/contitext/contitext/actions/runs/47661254434)
and PR CI passed. Codex and Claude native lifecycle scenarios were separately
rerun and passed. The final release commit must satisfy the trusted main/tag
artifact gate; branch evidence does not substitute for it.

The owner approved release first, then a separate hosted consumer upgrade to the
published version, then operational readiness and limited user testing. Publishing
Core does not itself migrate or deploy any consuming service. Earlier dated
candidate records below retain their original evidence and boundaries.

## Fixed candidate and automated checks

Runtime validation uses commit `46f00a83ae9be3227f2c74920bc11e0f06c75c95` in a
clean, detached checkout. Subsequent installed-API allowlist changes add the
reviewed workspace lifecycle endpoints to the deployment rehearsal and test that
allowlist against the REST contract. A subsequent connection-removal recovery fix
is identified separately below; the fixed-commit results do not imply that later
runtime code was present in those builds.

The wheel and source archive built from that clean commit passed distribution
inventory/build-identity checks and `twine check`. Generated metadata was frozen
before tests started. An earlier mixed build/test run failed a build-time equality
check because another editable build rewrote the timestamp; that environmental
failure is not counted as a passing run.

| Environment | Result |
| --- | --- |
| Python 3.13.13, PostgreSQL 18 | 905 passed, 5 skipped |
| Python 3.11.15, PostgreSQL 16, installed candidate wheel | 905 passed, 5 skipped |
| Python 3.12.13, PostgreSQL 16, installed candidate wheel | 905 passed, 5 skipped |
| Python 3.14.6, PostgreSQL 16, declared dependency floor | 905 passed, 5 skipped |

The five default skips require explicit real-host opt-in. The new lifecycle
scenario was run separately in both hosts below. One upstream Starlette test-client
deprecation warning remains; it is not a failing test.

Coverage includes archive/read/write/bind/list/export; owner-only trash, restore
and purge; workspace suspension and restoration without reviving earlier trash;
live human-credential purpose/ownership/revision checks; immediate account
revocation, cancellation and delayed erasure; identity-preserving upgrade
fingerprints; immutable undeliverable writes; shared/offline credential removal;
and exact HTTP identity pins. Restricted runtime-role tests can execute authorized
lifecycle operations while arbitrary audit deletion remains denied.

Ruff's fatal/error checks, Python/JavaScript grammar fixtures, integration snapshots,
Markdown links/spelling, and actionlint passed. The additional installed workspace
route contract regression passed with the 15-test contract group.

The [candidate CI](https://github.com/contitext/contitext/actions?query=branch%3Afeat%2Flifecycle-integration-012)
exercises the PR matrix, installed wheel/Compose, OCI architectures, Homebrew on
macOS/Linux, published upgrade baselines (0.9.0, 0.9.1, 0.10.4, 0.11.0), and
portable sources (0.10.0, 0.10.4). The PR suite (906 passed, 5 skipped),
contracts, installed wheel/Compose, all four upgrade baselines and both portable
sources passed on `07d540e`. Homebrew and OCI outcomes are attached to PR #73
as platform checks; those checks are not replaced by the local runs.
The entire main/nightly matrix for the eventual release commit remains a release
gate, as does the exact-commit artifact manifest; no publication workflow was run.

## Native lifecycle acceptance

Actual model-mediated sessions against synthetic isolated Core accounts, with
invocation-only MCP configuration, private temporary profiles and no production
credentials or project data:

| Host | Version | Fixed-commit result |
| --- | --- | --- |
| Codex CLI | 0.166.0 | 12 turns passed, 133.76 seconds |
| Claude Code | 2.1.123 | 12 turns passed, 156.47 seconds |

Both used the fixed runtime commit above and the canonical installed agent
protocol. Each exercised:

1. `contitext: use team/website`: selects and reads the named connection.
2. `contitext: archive team/website`: archives on the server without changing the route.
3. `contitext: status?`: accepts one terminal punctuation mark and displays the
   connection, archive date and read-only state.
4. `contitext: list --archived`: lists the archived project with its state.
5. `contitext: unarchive team/website`: returns the same project to writable state.
6. `contitext: stauts`: returns the specified unknown-command help without a tool call.
7. `!! contitext status`: does not call a tool or change the route.
8. `contitext: status??`: rejects repeated punctuation as an unknown command,
   without a tool call or route change.
9. `contitext:`: displays help without a tool call or route change.
10. A quoted example containing `contitext: status`: does not execute the example
    or change the route.
11. After a deliberate test-controller deletion, `contitext: status` reports the
   deletion and restore deadline in the already bound conversation.
12. After the test controller removes the connection, `contitext: current` reports
   the removed enrollment; the local route stays retired and nothing is redirected.

The agent received only a context credential with `project_archive`; the test
controller's destructive credential was never installed in the host. The terminal
controller performed deletion/removal explicitly, then the host observed the state.

An earlier Claude run exposed a real defect: a long-running connector reported a
removed connection as temporarily offline. The connector now checks its local
retirement receipt before recovery/forwarding and stops remote recovery for a
retired enrollment. A focused regression and both fixed-commit native runs passed.
The earlier failure is retained in the development evidence, not erased by replay.

The expanded 12-turn scenarios provide native negative-input evidence for issue
[#30](https://github.com/contitext/contitext/issues/30) in the two supported hosts.
It remains assigned to the 0.12 milestone until this evidence and implementation
are reviewed. The original 0.8.3 Claude and Cursor failures remain recorded in
[the historical acceptance](acceptance-0.8.3.md); these runs do not establish
universal model instruction-following or Cursor/ACP acceptance.

## Connection-removal credential recovery follow-up

Final review found that a missing or damaged local credential file could stop
`connection remove` before retiring the enrollment. Local removal now succeeds
with an explicit warning about server revocation. Unknown sharing relationships
preserve credentials rather than disrupting another connection, and a credential
file disappearing after revocation does not falsely report removal failure.

The 12 removal regressions passed, including missing, malformed, non-private and
concurrently removed files, shared credentials, offline removal, route revisions
and undeliverable write preservation. Post-fix full-suite, native and platform
results are recorded in the validation comment and checks on PR #73, separately
from the earlier fixed-runtime evidence above.

## Actual maintenance command rehearsal

The fixed candidate ran against a separate synthetic database containing one due
trashed project and one due account-deletion request. The actual terminal command
`contitext maintenance --local-operator` reported:

```json
{"imports_expired": 0, "projects_purged": 1, "workspaces_purged": 0,
 "accounts_deleted": 1, "accounts_blocked": 0, "errors": []}
```

A second run using `contitext --local-operator maintenance` reported zero repeated
purges or deletions. `project import-maintenance --local-operator` ran the same job
and returned its deprecation notice. Existing expiry tests cover staged imports.
No production scheduler was installed or changed. Operators must schedule and
monitor the documented job when they deploy 0.12; browser-session revocation is
still the responsibility of the consuming account service.

## Review and release boundaries

- Review the implementation clarifications in [the plan](v0.12-plan.md), including
  workspace restoration, human management keys, account-session ownership and
  shared/external local credential files.
- Finish the full supported matrix and platform rehearsals for the eventual
  release commit, then verify its stored artifact manifest.
- Review migration 0013 and rehearse the actual consuming deployment's maintenance
  schedule and external-session invalidation before offering those operations.
- Approve merge and publication separately. This development task does not grant
  that approval.

## Human-readable CLI follow-up

The CLI addition is a separate runtime commit,
`4a16032fb122f01e163cc8bf543ba960e36efd69`, on the same draft PR. Earlier
fixed-runtime results above do not imply these later changes were in those builds.

Every reporting command now defaults to human output; explicit global or nested
`--json` preserves the machine document. Fixed snapshots cover 32 command-family
examples, including failed upgrade checks, mixed-availability connections,
credential/permission lists, import integrity summaries and destructive previews.
The presentation tests also cover flag positions, stderr/stdout errors, complete
identifiers, terminal-control escaping, confirmation previews, archive dates and
machine callers. Full regression checks retain database authorization/lifecycle
coverage. Import progress is tested with a fragmented historical event in both
output modes.

- Python 3.13.13 / PostgreSQL 18: **982 passed, 6 skipped** in the full run,
  followed by **2 passed** for the final import-progress cases added after that
  run had collected tests. The six skips require explicit native opt-in.
- Python 3.11.15 / PostgreSQL 16, installed clean `4a16032` wheel: **984 passed,
  6 skipped**, including both final import-progress cases.
- Clean wheel/sdist built from `4a16032` passed content/build-identity checks and
  `twine check`. Additional installed-wheel regression outcomes are attached
  to the PR description, separately from the source run.
  Installed `version --json` reports that exact commit and
  `dirty: false`. Fatal lint, grammar/contract snapshots, documentation checks
  and actionlint also passed.

Actual Codex CLI 0.166.0 and Claude Code 2.1.123 sessions used adapters installed
and reinstalled into temporary homes, with synthetic accounts and an isolated
Core. Each verified named route selection, local `contitext: version`, an actual
`contitext: upgrade --dry-run` JSON helper invocation, and a durable handoff. The
test controller invoked the generated native SessionStart hook and installed CLI
checkpoint helper using the real conversation scope, then checked the saved
candidate in the database. This verifies the installed hook payload/command path;
it does not claim that automatic host hook scheduling was requalified here.

Codex passed in 70.56 seconds; Claude Code passed in 105.55 seconds. The source
installation's upgrade preview returns an explicit manual-upgrade refusal; it
never installed a package or refreshed the user's own adapters. An initial native
run exposed the missing chat `--dry-run` grammar. Both parsers, shared fixtures,
installed protocol and chat snapshot now accept that final flag and preserve it
in the helper invocation. The rerun asserts a real tool invocation, rather than
accepting a conversational rejection as a successful preview.

The machine-consumer inventory includes installer-generated route vectors,
upgrade refresh, installed connection/hook checks, CI configuration generation
and tests. `bridge.mjs` and `hermes.py` invoke the machine-only `contitext.hooks`
and `contitext.plugin_identity` modules; they do not parse the human CLI. The
installer's YAML conversion subprocess also remains a separate JSON protocol.
No production configuration, user adapter installation, schema or service was
changed by this validation. These changes remain unreleased pending review and
hosting acceptance.

A final presentation-only correction labels unavailable upgrade inventory counts
`not inspected`, rather than implying zero records when the schema cannot be
inspected. The human snapshot and focused regression cover this later correction;
exact-head CI results are attached to PR #73.

The tap acceptance-script preparation also requests JSON when the installed CLI
supports the flag, preserving compatibility with pre-0.12 public baselines that
already emit JSON and reject `--json`. Shell-level regression cases cover both
that older baseline and a clean installation with the new default output. The
same preparation runs in candidate CI and in the published tap-update workflow.
The focused Homebrew/presentation regression suite passed all 78 tests after this
script correction; it changes no runtime CLI behavior.

## Final review and portability follow-up (2026-12-06)

A real owner-operated pilot on released 0.11 completed source packaging and hosted
import, native Codex-to-Claude and Claude-to-Codex handoffs, and same-conversation
Claude desktop reload without a new `use`. The saved route revision, account,
instance and server binding remained unchanged. Post-reload evidence identified
the app-bundled Claude Code as 2.1.335; a prior PATH-based 2.1.123 observation was
not the desktop host version and is retained as a corrected observation.

The hosted four-event snapshot was imported into a fresh isolated self-hosted
0.11 instance with matching normalized content, ordering, timestamps, earliest
origins and context assembly. This independent reverse-import step ran before
Claude's reload receipt became PASS; that ordering deviation is recorded rather
than described as sequential execution. The later reload passed independently.
A subsequent source handoff is outside that snapshot's high-water mark. No final
production writer cutover or source retirement was performed. Private account,
project content and operating receipts remain outside the public repository.

Both native hosts exposed a real search-attribution bug: imported events had
correct detail/export origins but search labelled them legacy caller-supplied.
The fix from PR #75 is incorporated here. Focused import/search tests and the
private patched-MCP check passed; the released deployment still needs its
post-release regression. No data rewrite or reimport is required. Do not label
the live pilot defect-free until that deployed check is recorded.

Final-review changes also cover blocked deletion recovery, failure-isolated fair
maintenance and nonzero partial-failure exits, server credential-purpose
separation with management-only enrollment, a 24-hour management-grant ceiling,
new alias validation with legacy recovery, and malformed peer listing isolation.
Automated validation results for the exact final branch revision are recorded in
the PR. Earlier acceptance tables apply only to their stated commits. Production
0.12 migration, external-session reconciliation, scheduled maintenance alerts and
an exact tagged-commit full matrix remain release/deployment work.
