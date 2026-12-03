# 0.10 candidate acceptance

Status: implementation and independent integration verification in progress;
unmerged and unpublished. The [delivery tracker](https://github.com/contitext/contitext/issues/49)
records individual PRs and final CI. Actual consumer and remaining native-host
acceptance are release gates. No production upgrade or policy activation is
claimed by this report.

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
Final integration CI must additionally pass all six Python/PostgreSQL jobs,
installed-wheel/Compose, both OCI architectures and both Homebrew platforms.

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

## Remaining release gates

| Gate | Current boundary |
| --- | --- |
| Claude Code | Version 2.1.123 observed; complete 0.10 native scenario acceptance remains pending |
| Zed / Codex ACP | Zed 1.31.0, adapter 2.13.0 and bundled Codex 0.172.0 observed; actual Zed-hosted ACP scenario acceptance remains pending. Standalone Codex evidence does not count as this host |
| Consumer integration | Execute the final typed management/invitation, actor enrollment/policy, credential, erasure and restore obligations in the actual consumer environment |
| Final source | Review the stacked PRs and final integration CI before merging |
| Distribution | Align package/module/Registry versions and stable documentation only when release gates close; verify tag-bound PyPI, Registry, tap and OCI artifacts separately |

Do not infer release readiness from a built wheel, a fixture consumer or native
client version detection. Core publication, integration readiness and deployment
promotion remain separate decisions.
