# 0.10.0 release acceptance

Status: Core functional acceptance completed. The maintainer authorized release
independently of consumer deployment acceptance, followed by adoption of the
released artifacts. The [delivery tracker](https://github.com/contitext/contitext/issues/49)
and versioned release record track final source and publication checks. Codex and
Claude Code are the launch clients; other hosts need their own evidence before
claiming verified support.

## Candidate and implemented scope

The tested installed wheel was built from `52c5289c47ee6c895193fad0706ad0610973d0c1`
(the complete stage 5 candidate). It retains development-baseline 0.9.1 version
metadata; it is neither the published 0.9.1 wheel nor a published 0.10.0 artifact.
The integration branch joins the reviewed contracts with that implementation and
adds reproducible acceptance checks and documentation. Runtime source is unchanged.

| Area | Implemented interface and evidence |
| --- | --- |
| Identity lifecycle | Exact-confirmation erasure, live tombstones, dependency/refusal, retained shared history and independent restore-ledger tests; [contract](hosting-lifecycle.md) |
| Connections | Verified named profiles, immutable identities, separate persistent MCP entries, conversation routes and fenced pending-work migration; [usage](connections.md) |
| Actors | Classified human/agent/service principals, bounded credentials, current human sponsor intersection, reviewed policy activation; [interface](collaboration-actors.md) |
| Audit | Server-derived event proof, atomic mutation/permission audit, finite security retention, authorized views; [interface](authenticated-audit.md) |
| Sharing | Revisioned membership/project management, last-owner protection, dormant grant generations, exact receipts and remote CLI; [API](sharing-management.md), [CLI](sharing-cli.md) |
| Invitations | Executable consumer-owned approval/acceptance contract covering recipient, expiry, cancellation, replay and partial completion; no invitation service added to Core |

The installed wheel passed 502 regression cases on Python 3.12 / PostgreSQL 18.4,
including real HTTP transport, independent actors, permission races, runtime SQL
roles, audit failure atomicity, erasure/restore and invitation partial failures.
One existing MCP SDK warning remained. Wheel/sdist checks and Twine passed.
The [complete integration CI](https://github.com/contitext/contitext/actions/runs/47230678724)
passed all six Python/PostgreSQL jobs, both published-baseline upgrades,
installed-wheel/Compose, both OCI architectures and both Homebrew platforms.
Release preparation changes version metadata, documentation and acceptance
harnesses; it does not change authorization, migrations or connector behavior.
The exact release source still runs full CI and tag-bound artifact verification.

## Published-baseline upgrades

Separate installations of the published 0.9.0 and 0.9.1 packages each created a
fresh database, five event kinds, original binding, identities, memberships,
credentials and external grant. Their own upgrade inventory was compared after
candidate migration. Both passed, including a repeated migration and comparison.

Original UUIDs/bindings and exact events survived. Old credentials and reader
export retained legacy authority, and old event authentication stayed null. The
unchanged single-profile connector loaded the original binding and history.
`scripts/check_09_upgrade.py` is the repeatable check; CI runs both published
baselines independently. See [cutover and rollback limits](upgrading-to-0.10.md).

## Actual native host evidence

Codex CLI/app-server **0.166.0**, on macOS 27.2.1 with Python 3.12 running as
x86_64, exercised its own native MCP
client with the installed candidate connector and disposable Core instances.
Tests use persistent native thread IDs, isolated client profiles and synthetic
credentials. Calls use app-server MCP RPC; no language-model turn is involved.
Route selection is performed explicitly by the same local route helper used by
installed integrations. This verifies transport/routing behavior, not a model's
interpretation of a natural-language chat command.

The reproducible opt-in entry point is
`CONTITEXT_NATIVE_CODEX=1 python -m pytest -s tests/test_native_codex_acceptance.py`
with `CONTITEXT_TEST_DATABASE_URL` set to a dedicated disposable database and the
candidate wheel installed. Optional `CONTITEXT_NATIVE_REPORT` writes only check
names, client version and timing. Default CI skips this actual-host test and
does not claim it from SDK-only tests.

| Scenario | Native result |
| --- | --- |
| Offline startup | Local tools remain available; calls return `not_sent`; recovery uses the original native thread |
| Equal project names on two instances | CLI-default and alias changes cannot redirect the active route; wrong-entry reads and direct bind are refused |
| TCP interruption | Original binding recovers in the same thread; offline writes are not queued |
| Commit followed by response loss | Result is `unknown`; exact retry with original key resolves to one event |
| Silent TCP blackhole | Read fails at the 15-second deadline; the same thread becomes usable after restore |
| Two independent people | A writer reads shared history without discovering the unrelated project |
| Independent read-only actor | Forged caller labels cannot permit a write; revocation denies the next call |
| Independent delegated writer | Caller labels cannot replace the actual service principal or human sponsor in authenticated event proof; losing sponsor membership denies the next call |
| Leave and identity erasure | The departing member loses access; another native thread retains shared events with their pseudonymous authenticated attribution |

These are loopback fault-injection results. Physical sleep, Wi-Fi transitions and
Tailscale's UI were not exercised. This does not establish an availability SLA or
prove a native host can restore an already-dead direct-SSH MCP process. Existing
sessions must first activate the persistent connector through the host's normal
configuration/reload mechanism.

## Claude Code native and chat-command acceptance

Claude Code **2.1.123** passed the same ten actual-client checks with its native
headless client and model-mediated MCP calls. The harness verifies the actual
tool name, exact arguments and native tool result rather than trusting the
model's final summary. Each synthetic identity has an independent native session;
configuration, MCP entries and allowed tools are isolated from user settings.

Offline startup recovered in 1.722 seconds and a TCP outage in 5.497 seconds in
the measured run. A blackholed tool call failed in 15.010 seconds (16.477 seconds
including model-turn overhead). Exact lost-acknowledgement reconciliation,
concurrent instance routes, independent reader/delegated writer, live authority
revocation and leave/erasure with retained shared history all passed.

A separate model-mediated command check loaded the canonical installed protocol
and trusted named-connection configuration. It verified:

- `contitext: us team/website` returns canonical unknown-command help without
  tool calls, binding or route changes.
- Unbound `contitext: status` reads local route state and does not guess a project.
- `contitext: use --connection private team/website` persists the real route
  through the installed helper, without directly binding the verified connector.
- Bound `contitext: status` checks the selected account and reads context with the
  correct route scope, without probing the other instance.

The local helper uses the host's normal execution permissions. One initial chat
harness run was refused by its narrow Bash allowlist; no permissions were bypassed.
A subsequent run completed all four commands with the configured allowlist and
verified the resulting route and actual tool calls. Model command interpretation
is observed behavior, not a universal native chat interceptor or a guarantee for
every future model. No human GUI interaction is claimed by these headless tests.

Run `CONTITEXT_NATIVE_CLAUDE=1 python -m pytest -s
 tests/test_native_claude_acceptance.py tests/test_native_claude_commands.py`
with an existing Claude login, installed candidate wheel and a dedicated test
PostgreSQL database. Ordinary CI skips these actual-host checks explicitly.

## Coverage and publication boundaries

| Area | Boundary |
| --- | --- |
| Codex | CLI/app-server 0.166.0 native MCP transport/routing evidence above; no model turn in that harness |
| Claude Code | 2.1.123 native model-mediated MCP scenarios and installed chat commands passed |
| Zed / Codex ACP | Zed 1.31.0, adapter 2.13.0 and bundled Codex 0.172.0 observed; actual Zed-hosted 0.10 scenarios remain unverified and do not gate this release |
| Consumer integration | Consumers validate management/invitation, actor enrollment, credentials, erasure and recovery against the released artifacts before offering those capabilities |
| Publication | The exact release commit must pass CI; verify tag-bound PyPI, Registry, tap and OCI artifacts in the versioned release record |

Core publication does not claim a consumer's operational/privacy readiness or
change its collaboration policy. Consumer acceptance is a deployment obligation,
not a prerequisite for publishing the independently validated Core. Patch fixes
retain the documented versioned authorization and management contracts.
