# 0.9.0 release acceptance

Status: release preparation. Publication is not yet verified. The maintainer has
conditionally authorized release after the Core gates pass. Outstanding device
and native authorization evidence below must be resolved before publication.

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
[0.9.1 follow-up](https://github.com/jessysw/contitext/issues/44);
see [lifecycle limits](hosting-lifecycle.md). Core release does not establish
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
These results establish the tested credential mode, not native-client OAuth flows.

## Final candidate checks

The release branch integrates CLI help discovery and fixes the stable Homebrew
rehearsal to take an integrity snapshot before upgrade, explicitly migrate the
disposable database, and compare logical data after migration. The formula never
migrates a user's database. Reapplying the rehearsal update is idempotent.

Local Python 3.13 / PostgreSQL 18 regression passed all 368 tests. Dependency
consistency, wheel/source builds, Twine validation and archive checks passed.
The final distributions still require the release CI matrix, installed artifact
checks and tag-bound publishing verification below.

## Remaining release gates

| Gate | Current evidence | Required before publication |
| --- | --- | --- |
| Final release regression and packaging | 368 local tests passed; release work integrates help/version/docs and the Homebrew rehearsal fix | Run full release CI and record the resulting checks |
| Actual macOS same-conversation network recovery | Automated offline/subprocess/recovery tests pass | Record Tailscale off/on, network changes and sleep/wake against the final connector |
| Native client authorization interoperability | Scoped Core credentials pass; reference introspection tests pass | Resolve the native OAuth/PKCE/registration acceptance boundary and record the supported tested modes |
| Distribution | Publishing workflow exists; PyPI publisher and tap token configured | Verify OCI publishing environment, tag, exact artifacts, PyPI/Registry/tap/OCI results |

Do not describe automated transport fixtures as physical device tests or social
provider login as native MCP OAuth acceptance. Keep unverified gates explicit.
