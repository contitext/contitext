# 0.9.0 release acceptance

Status: Core runtime acceptance completed on 2026-12-03. The maintainer delegated
the remaining verification and release execution. This report records the tested
boundaries; final publication verification belongs to the versioned release record.

Track completion in [release issue #43](https://github.com/jessysw/contitext/issues/43)
and [release PR #45](https://github.com/jessysw/contitext/pull/45).

## Scope and compatibility

Core 0.9.0 adds authenticated remote MCP, scoped external identities and operator
interfaces, a recovering local SSH/HTTP connector, workspace limits, portable
export, suspension/purge and verified multi-platform OCI distribution. It retains
the eight MCP tools, explicit project selection, stdio/REST clients and opt-in
hook behavior. The release also includes CLI help discovery from PR #42.

Schema migrations 0005 and 0006 are additive. Rehearse against a restored 0.8.4
copy and compare identities, memberships, events and bindings before a separately
approved cutover. Published artifacts do not upgrade any running installation.
The independently versioned npm alpha still pins Python 0.8.4.

Workspace purge does not erase shared principal, external identity, credential
label or audit metadata. Complete identity erasure is a separate
[follow-up tracked in #44](https://github.com/contitext/contitext/issues/44),
now planned for [0.10](v0.10-plan.md#c10-4-lifecycle-and-complete-identity-erasure).
See [lifecycle limits](hosting-lifecycle.md). Core release does not establish
readiness of an operated service or its account-deletion obligations.

## Evidence reused from the unchanged functional candidate

Candidate source: `8c1e39a653af35de90dc9f0c08efce7c98293254`.
The tested CI merge revision `fd20fdadf2238ce13dce8a43efecf39076d9bc3c` has the same
Git tree `d7da48542a45838e5215b9ac82f03ce79d41dd1b`.
[Candidate CI](https://github.com/jessysw/contitext/actions/runs/46472847070)
passed all six Python/PostgreSQL combinations, installed-wheel/Compose checks,
macOS/Linux Homebrew upgrades, and both OCI architectures.

The unpublished candidate index was
`sha256:c354f97e2e74f8d2319ee05f9b246456a9982cfb18000c6e9d2500c5dc1b456d`.
Both platform images passed exact wheel/digest/provenance/SBOM validation, the
configured vulnerability/secret scans, migrations, restricted runtime role,
eight remote tools, idempotency, export and isolated backup/restore comparison.
The candidate retained development-baseline version metadata; it is not a
published 0.9.0 artifact. Release-tag artifacts require their own checks.

Maintainer integration records report actual Codex CLI 0.166.0 and Claude Code
2.1.123 using independent scopes and scoped Core credentials over public HTTPS:
project creation, explicit selection, saved handoff and second-client read passed.
Separate control checks covered two-identity isolation, credential rotation,
revocation and expiry, quotas across credentials, export and workspace purge.
These results establish the scoped-credential mode. Separate native OAuth evidence
is recorded below.

## Final candidate checks

The release branch integrates CLI help discovery and fixes the stable Homebrew
rehearsal to take an integrity snapshot before upgrade, explicitly migrate the
disposable database, and compare logical data after migration. The formula never
migrates a user's database. Reapplying the rehearsal update is idempotent.

Local Python 3.13 / PostgreSQL 18 regression passed all 368 tests. Dependency
consistency, wheel/source builds, Twine validation and archive checks passed.
An independent installation of the built wheel on macOS also passed initialization,
migration, doctor, all eight MCP tools, export and all eight installed hook-adapter
startup/candidate/idempotency checks.

[Release preparation CI](https://github.com/jessysw/contitext/actions/runs/47023211752)
passed the six compatibility jobs, installed wheel/Compose, both Homebrew platforms,
dependency resolution and both OCI architectures. Its source revision was
`d6430f005ec932a335e616e7be704e78edbe4d04`. Subsequent acceptance-documentation and
stack-ancestry updates do not change the exercised runtime. Final PR checks and
the tag-bound distribution checks remain part of the publishing workflow.

## Native connector recovery

The installed 0.9.0 wheel was exercised by Codex CLI/app-server 0.166.0 on
macOS 27.2.1 arm64. Calls went through the actual native MCP client and the local
connector in one persistent native thread. A loopback fault proxy affected only
the disposable test connection and synthetic database.

| Scenario | Observed result |
| --- | --- |
| Offline startup | Local tool discovery remains available; calls return `not_sent` |
| Restore after offline startup | Reconnected in 1.238 seconds |
| TCP interruption, then restore | Same thread/principal/binding recovered in 4.576 seconds; offline write was never queued |
| Committed write, response dropped | Returned `unknown`; identical retry with the original key resolved to exactly one event |
| Native client and connector suspended for 30 seconds during an outage | Same processes and binding remained usable after resume |
| Silent TCP blackhole | In-flight read failed in 15.006 seconds; same thread recovered in 3.452 seconds |
| Same-principal credential rotation | Original binding preserved; recovered in 4.276 seconds |
| Different-principal credential replacement | Recovery stopped with `account_changed`; no implicit rebind |

These are measured fault-injection results, not an SLA. The release acceptance
uses transport interruption and process suspension in the real native host.
The operating system's sleep UI, Wi-Fi switching and the Tailscale on/off control
were not exercised; those device combinations remain additional coverage.
No physical-device result is inferred from process suspension. Existing direct
SSH configurations need the documented one-time connector setup to gain recovery.

## Native OAuth interoperability

Codex CLI/app-server 0.166.0 passed the following against a disposable Keycloak
26.8.0 authorization server and the installed restricted-role Core server:

- Protected-resource and issuer discovery, a pre-registered public client, an
  exact resource indicator, and authorization code exchange with PKCE S256.
- A synthetic local account login, stable subject-to-Core identity resolution,
  project creation, explicit selection and binding.
- Automatic refresh after a 30-second access token expired; successful refresh
  events were verified at the issuer and the same Core binding was retained.
- Revocation of the external Core grant denied the next native-client request.

The authorization server must provide the required subject, grant and audience
claims, permit its introspection client to inspect the token, and authorize the
refresh scopes requested by the native client. Missing permissions/claims failed
closed during setup. No Core validation was relaxed to make the tests pass.
This verifies the pre-registered-client mode. It does not claim DCR, CIMD,
provider consent screens, or every client's OAuth implementation. See the generic
[authorization requirements](remote-mcp.md#authentication-and-isolation).

## Publication checks

| Gate | Current evidence | Required before publication |
| --- | --- | --- |
| Final source | Local, native and complete release preparation CI passed | Final PR checks must pass before merge |
| Distribution | Publishing workflow and protected OCI environment configured | Verify the tag, exact artifacts, PyPI/Registry/tap/OCI results in the release record |

The [versioned GitHub Release](https://github.com/jessysw/contitext/releases/tag/v0.9.0)
and release tracker record publication results. Publishing does not upgrade an
existing service, migrate working data or activate a client's connector.
