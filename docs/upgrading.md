# Versions and manual upgrades

Contitext 0.13.0 is the current stable release. Version 0.10.1 introduced version
visibility and update checks. Since 0.10.2, anonymous HTTP discovery contains only
compatibility information and service/connector background checks require opt-in.
Upgrades are manual; existing services and connectors keep running their loaded
version until upgraded and reloaded.

Version 0.10.2 also bounds OpenTelemetry API below 1.46: that release changed a
logger interface still called positionally by FastAPI 0.165.1, breaking HTTP
requests and health checks in fresh installations. Install through the package
resolver so the compatible dependency range is applied; do not upgrade this
dependency independently beyond the declared range.

## Upgrading to 0.13

0.13 has one server shape: the Docker Compose deployment with PostgreSQL 18,
reached over HTTP like Contitext Cloud. A 0.12 server moves with `server backup`
and `server install --restore` into a new checkout; follow
[upgrading to 0.13](upgrading-to-0.13.md). Then upgrade the CLI on each computer
and run `contitext agents install` to refresh the agents.

## Upgrading Core to 0.12

0.12 adds migration **0013**, lifecycle controls, management credential separation
and readable CLI output. Back up and verify recovery, pause writers, install the
release, run `contitext migrate`, reapply `grant_runtime_access`, then restart.
Follow [the complete upgrade guide](upgrading-to-0.12.md), including the stable
erasure key, maintenance schedule, exit-code alerts and adapter refresh.

Scripts parsing CLI output must add `--json`. Refresh installed agent adapters so
their route helpers also request JSON. The eight MCP context tools are unchanged.
Management credentials require their own authenticated enrollment path and expire
within 24 hours; they cannot be installed as agent context credentials.

A default `contitext upgrade` stays within the installed minor series.
Connector-only users can explicitly run `contitext upgrade latest` or
`contitext upgrade 0.12.0`. Core installations must follow the migration procedure;
the upgrade helper does not migrate databases. The [stable integration contract](integration-contract.md)
separates stable context/package interfaces from preview management and operator APIs.
For the earlier migration 0012 and package/import behavior, see the
[0.11 upgrade guide](upgrading-to-0.11.md).

## Local upgrade command (0.10.4)

Since 0.10.4, a user-requested local upgrade is available:

```sh
contitext upgrade             # newest patch in the current major.minor series
contitext upgrade latest      # explicitly opt into the latest stable series
contitext upgrade 0.12.0      # an exact published stable version
contitext upgrade --dry-run   # resolve and preview; do not install
contitext upgrade --json      # structured result, private package-manager logs
```

In an agent conversation, use `contitext: upgrade` or
`contitext: upgrade latest` or `contitext: upgrade 0.12.0`. With an explicit
selector, chat also accepts `--connector-only`; it must be supplied by the user,
never inferred by the agent. Since 0.12, a final `--dry-run` requests a preview.
Other flags and multiline payloads are refused. It runs the installer-provided local `upgrade_helper` under
the host's normal execution permissions. It needs no project or MCP connection
and never binds or records context. A host unable to execute that helper reports
local upgrading unavailable. There is no upgrade MCP tool.

**Initial setup:** 0.10.3 and older do not contain this command. Install the current release once using the manual package-manager commands below and
refresh the [agent adapters](agent-installation.md). Existing 0.10.1+ managed blocks
with a trusted version helper can instead be refreshed by running
`contitext upgrade 0.12.0` after the package is installed. Reload the host's
instructions to make the chat command available. Future local upgrades use the
single command. This command is not available in already-published 0.10.3.

| Requested version | Behavior |
| --- | --- |
| Omitted | Select the highest published, non-yanked patch in the installed major.minor series |
| `latest` | Explicitly select the newest stable release, subject to cross-series safety checks |
| Newer stable `MAJOR.MINOR.PATCH` | Require publication and Python compatibility, then install exactly that version |
| Already installed | Skip network resolution and reinstallation; refresh instructions and report reload requirements |
| Older | Refuse the downgrade before installing anything |
| Unpublished, yanked, prerelease, prefixed or malformed | Refuse; never silently select a different release |

Crossing series compares the first two version components, including major
changes such as 0.10 to 1.0. A default check can announce a newer series with
`contitext upgrade latest` and its version-specific guide; it never selects that
series implicitly. Patch selection does not perform a Core inventory.

Before any cross-series install (including dry runs), the helper performs a
read-only inventory of the current database environment, supported per-user MCP
configurations, recognized local wrappers/connector profiles, launchd/systemd
service definitions and running commands. No discovered command is executed,
no dotenv file is sourced, no database is opened and no remote server is probed.
Raw environment values, credentials and command lines are never reported.
A local connector whose upstream invokes local Core counts as Core, not as a
remote-only connector.

- Detected Core use always refuses automatic cross-series upgrade. Follow the
  **target version's** linked upgrade guide: verify a backup, stop writers and
  Core processes, install the target, run `contitext migrate` with the operator
  configuration, run `contitext doctor` and integrity checks, then restart Core
  and reload MCP connections. The helper never performs these steps for you.
- Recognized connector-only use can cross series and reports both series plus
  release notes. This does not assert compatibility with an uncontacted remote
  Core; follow that release's compatibility declarations.
- No evidence, unreadable/unsupported configurations, opaque wrappers or
  unavailable process/service inventories mean unknown and refuse by default.
  JSONC comments/extensions and YAML without a local YAML reader also remain
  unknown. If you have independently verified connector-only use, explicitly run
  `contitext upgrade latest --connector-only` (or use an exact version).
  This attestation is recorded and cannot bypass a positive Core finding.

The inventory covers standard per-user config locations and visible services;
it cannot certify arbitrary custom scripts, other users, project-local configs
or future configuration changes. Review such uses before asserting connector-only
operation, and do not start/reconfigure Core during an upgrade. The helper does
not treat absence of detected Core by itself as connector-only evidence.

As a second safeguard, stdio `contitext mcp` checks the schema before resolving
database credentials, reading instance identity or accepting MCP requests. A
missing/older schema exits immediately on stderr with backup/migration guidance;
an unknown/newer schema requires a compatible Core release. It never migrates on
startup, and never prints a database URL or raw SQL error.

Only this installation is upgraded, using its detected package manager. Ordinary
isolated pip/uv environments, standard pipx and uv tool installations, Homebrew,
and owned managed `contitext/client-VERSION` environments with a matching
`client-current` link are supported. A package manager on PATH must own the
current pipx/uv tool/Homebrew environment. Homebrew refreshes formula metadata
and refuses if the formula does not offer the exact target; a dry run uses
already-cached formula metadata. Customized/pinned tool installations,
source checkouts, system/user-site Python, uvx caches and OCI deployments receive
manual guidance. The command never uses sudo or changes package managers.
Package installation uses the package manager's trusted local configuration;
only release discovery reads the fixed public PyPI API.

Managed environments are staged beside the old environment. Existing dependency
versions and additional packages are retained; a dependency conflict fails before
switching `client-current`. The installation owner can then review the new
requirements and provision a compatible environment. A failed stage is removed
so a retry can proceed. A successful stage is verified before the stable link
switches; the old environment remains for already-loaded processes. Homebrew installation commands have a two-hour timeout to allow source builds;
metadata commands retain their ten-minute limit. Other installers use ten minutes.
Timeout/cancellation stops the installer process group and reports unverified
state; inspect its private log before retrying. Native
package managers have their own transaction behavior: an install/verification
failure is reported as potentially partial, never as a successful rollback.

The installed package refreshes existing owned Contitext instruction blocks for
this installation. It adds the trusted version/upgrade helpers, preserves user
text outside the block and named-route data, and leaves native host configs,
launchers, credentials, pending writes and saved bindings untouched. Instructions
belonging to another installation are skipped. Unsafe or legacy blocks without a
valid local version helper require adapter reinstallation. Only the nine standard
per-user instruction paths installed by the adapter installer are scanned;
repository copies or custom locations require their normal adapter update.

**Installed is not loaded.** The result names the verified installed version and
separately reports `reload_required`. Reload MCP and managed instructions using
the host's supported operation; keep the conversation where reload is supported.
For a launcher pinned to an old environment path, update that launch configuration
with the adapter installer before reloading. Inspect the connector metadata in
that same host and try `contitext: help` and `contitext: list`. A new diagnostic
connection cannot prove an existing session loaded the new code. The upgrader
never kills host sessions or restarts remote Core/hosting services. It never
migrates databases, even when installing a later minor version.

A per-user nonblocking lock serializes upgrades. Private operation directories
under `~/.local/state/contitext/upgrade/` contain a JSON receipt, package-manager
log and instruction backups. Logs may include package-manager diagnostics; do
not publish them without review. Failures name their phase. If a package installs
but instruction refresh fails, the result reports the installed version and
`partial`; repair the listed files and rerun the same version. Keep receipts and
old managed environments until the actual hosts are verified. No cleanup of old
environments is automatic.

`CONTITEXT_UPDATE_CHECK=0` and CI still disable automatic checks, notices and
`update-check`. An explicit `upgrade` (including `--dry-run`) is a separate user
request to resolve/install a package; it may access PyPI and package repositories
regardless of those settings and does not use the 24-hour notice cache. No check
or notice ever invokes it automatically. Same-version refresh is local.

## Connector startup fix in 0.10.3

Version 0.10.3 fixes immediate tool calls from clients that start a new local
connector for each invocation. The first call waits within the existing
five-second connection budget for the initial handshake. An unfinished attempt
reports `connection_starting`; a known outage still fails promptly. Cancellation
and startup timeout never queue or replay a write.

Upgrade the local connector using the installation method below, then reload its
MCP connection once. The fix does not require a Core server upgrade or database
migration. Updating only a remote Core does not replace the local connector.
Refresh the client's managed agent instructions separately when they are stale,
including clients that import another application's MCP configuration.

Verify `contitext: help` and a read such as `contitext: list` through the actual
client, then inspect its version metadata. A local initialization or tool catalog
alone does not prove upstream connectivity. See [connector diagnostics](connector.md#diagnosing-a-client-connection)
for the workaround when a client must remain on an older connector.

## Identify the running components

```sh
contitext --version
contitext version
contitext version --json
contitext version --connection work --json
contitext version --profile /absolute/private/connection.json --json
contitext doctor
```

`--version` remains a bare software version for existing scripts. `version` shows
the local process's version, commit SHA, UTC build time, protocol support and
manual upgrade instructions. It needs no database or credential. The JSON form
contains only JSON on stdout. A build from modified source reports `dirty: true`;
unidentified source reports a null commit rather than guessing. Release archives
contain a verified commit and build time, retained through source-package rebuilds.

`doctor` includes `version`, `build_commit`, `built_at`, `install_method` and the
last cached `update` result, even if database configuration or connectivity fails.
It does not make an update request. Update-check failures do not change database
health or authorization results.

After reinstalling the agent instructions, `contitext: version` returns the same
data as local `contitext version --json`, through the trusted installed
`version_helper`. It accepts no arguments and needs no project selection, route,
credential or database. The installer uses its own interpreter for legacy entries
or the named connector's interpreter; `--version-python /absolute/python` can
explicitly select a local interpreter with Contitext installed. This helper must
run locally, even if Core is reached through SSH. Hosts unable to run it report
local version reporting as unavailable, without guessing from remote metadata.

An explicit connection/profile probe opens a **new** authenticated MCP connection
and reads its catalog without selecting a route, binding a project or writing
context. Named profiles retain their instance/principal identity checks. It cannot
inspect a process already held open by another host session. Run it with the exact
executable used by that host; the executable found on your shell PATH can differ.
Older servers may report `version_not_reported`; their MCP `serverInfo.version`
may describe the MCP SDK rather than Core, so it is not used as a guessed Core
version. Probe failures do not expose command arguments, tokens or transport logs.

Both REST and remote MCP HTTP servers expose unauthenticated `GET /version`.
Since 0.10.2, its response contains exactly `version`, `protocols` and
`compatibility`. It does not read the update cache or expose commit SHA, build
time, update status or latest available version. Detailed build/update data remain
in local `version`/`doctor` output and authenticated remote MCP metadata (or trusted
local stdio). In 0.10.1, this anonymous endpoint also included build/update
data; operators can restrict the route at their proxy and disable update checks
until upgrading. `CONTITEXT_UPDATE_CHECK=0` alone does not remove build identity.
The software version remains public for compatibility; an available update alone
does not establish that a server is vulnerable. Remote Host/Origin protections
still apply. Discovery performs no network request and is separate from readiness.

MCP initialization advertises the Core software version. The eight existing tool
names and schemas are unchanged. Catalog/result `_meta` adds `io.contitext/runtime`;
the local connector adds `io.contitext/connector`, `io.contitext/connection_state`
and `io.contitext/core_version_status`. The latter distinguishes `connected`,
`last_connected` and `unavailable`. During an outage a remembered Core version
does not prove which build is currently deployed. These identities describe the
loaded processes; replacing a file or environment does not relabel them.

## Update checks: defaults and opt-out

```sh
contitext update-check
contitext update-check --json
```

An explicit check is bounded and reuses the same 24-hour cache as background
checks. `version` in an interactive terminal schedules a detached check without
waiting. In 0.10.1, long-running Core/connector processes also checked in the
background by default. Since 0.10.2, `serve`, `mcp-http`, stdio MCP and
`connect` do not start background checks unless explicitly enabled with
`CONTITEXT_UPDATE_CHECK=1` (`true`, `on` and `yes` also opt in). Manual CLI checks
remain available by default. Automatic
notices are a single stderr line, only on a terminal and at most once per day per
cache. Machine-readable commands do not schedule interactive notices. MCP stdout
always contains protocol messages only. An explicit JSON check can inspect cached
information even after the day's human notice has been shown.

Checks read only the fixed public [PyPI JSON API](https://pypi.org/pypi/contitext/json).
They select the highest stable SemVer release with at least one non-yanked wheel
or source distribution. Prereleases (including Python-normalized RC versions),
empty releases, fully yanked releases and malformed versions are ignored. A
GitHub announcement is not publication evidence; cached results from the former
GitHub source are not advertised, while their 24-hour attempt budget is retained.
The check confirms Python-package availability; Homebrew and OCI publication are
verified separately in the [release checklist](releasing.md#maintainer-release-acceptance).
Checks send a versioned `contitext/VERSION` user agent and
ordinary HTTP headers, with no credentials, account identifiers, project data or
installation paths. Environment proxies and redirects are not followed.
Oversized responses are rejected. Requests
have short timeouts; an outage never prevents normal service or CLI use.

Set **`CONTITEXT_UPDATE_CHECK=0`** in each process's environment to disable checks
and notices, including explicit checks. CI markers disable them unconditionally.
For example, operators deploying through CI can use this setting for runtime
services. This does not disable version reporting.

The default cache is `~/.cache/contitext/updates.json`. A private directory can be
selected with the absolute `CONTITEXT_UPDATE_CACHE_DIR` setting. It must belong to
the process user and have mode 0700; files use 0600. Existing caller-owned real
directories/lock/cache files are repaired to these modes, including a pre-existing
0755 directory. Symlinks and entries owned by another user are not chmodded.
If privacy cannot be established, local `version` and `update-check` report
`update check unavailable: cache directory not private (<path>)`; JSON includes
the same diagnostic in `update.error` or `error`, respectively. Local paths are
never included in public `/version` or MCP version metadata.
Separate processes sharing
the cache use a nonblocking lock and persist the attempt **before** network I/O.
Restarts, simultaneous starts, failed requests and a backwards clock do not cause
extra checks within 24 hours. A corrupt, unsafe or unwritable cache disables the
attempt rather than bypassing rate limits; status reports `unavailable`. A failed
refresh retains the last known release and sets `check_error: true`.

For containers, mount the cache persistently with the runtime UID's ownership if
checks are desired across replacements. A read-only container without writable
cache storage cannot check. Independent users/hosts have independent caches.
Deleting the cache intentionally removes its history and notice budget.

## Upgrade the installation you actually use

The update checker never installs packages, migrates a database or restarts a
service. `version` and update notices select a command from local
installation evidence, never a command supplied by release metadata.

| Installation | Manual action |
| --- | --- |
| Homebrew | `brew upgrade contitext` |
| pipx | `pipx upgrade contitext` |
| uv tool | `uv tool upgrade contitext` |
| uvx | Use the printed `uvx --refresh --from contitext==VERSION contitext --version`, then update the host's explicit pinned launch configuration |
| pip environment | Use the printed absolute Python path with `-m pip install --upgrade contitext==VERSION` |
| uv-created environment | Use the printed `uv pip install --python /absolute/python --upgrade contitext==VERSION`; pip need not be installed in that environment |
| Published OCI image | Back up, update the image pin/digest, follow the migration sequence below, then `docker compose pull && docker compose up -d` |
| Source checkout or custom operator-managed environment | Follow the installation owner's deployment procedure |
| Standard managed `client-current` environment (0.10.4+) | `contitext upgrade`; stage, verify, switch and retain the old environment |

The retired npm launcher pins an older Python release and is no longer
maintained; use a supported Python, Homebrew or OCI installation. Install-method detection covers standard layouts; unknown or custom
layouts receive documentation instead of a speculative command.

Before upgrading a self-hosted server, take and verify a database backup. Upgrading
from an earlier minor release requires its [0.10 upgrade procedure](upgrading-to-0.10.md):
fence writers, preserve an upgrade inventory, run migrations explicitly with the
operator database role, compare integrity, then reopen writers. OCI image pulls
and starts **do not run migrations automatically**. There is no new schema
migration between 0.10.0 and this patch. Do not roll a binary back across a schema
upgrade without the documented restore procedure.
The separate source Compose quick-start command explicitly invokes migrations on
startup; preserve that existing distinction when planning an operator upgrade.

After a local CLI/connector upgrade, use the host's normal MCP reload/reconnect
operation once. Keep the conversation scope, saved routes, profiles and pending
write keys unchanged. Remote recovery reconnects the existing connector; it does
not replace its Python process. For direct SSH stdio connections, reconnecting
starts the new remote executable. HTTP clients use the running operator-managed
Core. Check the resulting MCP metadata for each component, not only the shell's
installed version. Network outages after this reload still recover automatically.

## Compatibility policy

Software releases use SemVer, with prerelease tags such as `v0.11.0-rc.1` (Python
distribution metadata uses its corresponding normalized PEP 440 spelling).
MCP protocol dates, connection protocol v1 and management API v1 are separate
from the software version. Each version document declares supported ranges.

This patch keeps the 0.9 and 0.10 client families supported; the recommended client
is the running release and the minimum is 0.9.0. Legacy servers without additive
version metadata remain usable. Software minima apply to declared Contitext
clients, never to unrelated Codex/Claude or other MCP host version numbers.
Unversioned legacy hosts continue using MCP's own protocol negotiation.

A managed client below the server minimum, or outside its connection protocol
range, is refused before any tool operation is forwarded. The error names the
minimum and includes the locally detected upgrade command or the operator guide
where the installation method is unknown. A server cannot infer a remote client's
installation path. Core also checks declared clients before catalog/tool access.
On stateless HTTP, initialization declarations are checked after authentication;
Contitext clients also send `Contitext-Client-Version` and
`Contitext-Connection-Protocol` on every request. These are compatibility hints,
never authentication or authorization. Legacy hosts without those headers remain
supported. CI/update opt-outs do not remove the version declaration.

Before raising a supported software minimum, publish `deprecated_below`,
`deprecation_announced_in` and `removal_release` in the compatibility policy and release notes. Client compatibility
metadata reports `deprecated`; leave at least one full intervening minor release
of warning before enforcement. No supported client family is deprecated by this
patch. Deploying a newer Core does not automatically update local connectors.

## Accepted 0.10.1 scope

- There is no `self-update` command in 0.10.1. Only manual upgrade commands are
  provided in that release. Since 0.10.4, `contitext upgrade` provides explicit
  local upgrades; see [the upgrade command](#local-upgrade-command-0104).
- There is no `contitext_version` MCP tool. Version discovery uses `serverInfo`,
  `capabilities.experimental` and `list_tools` `_meta`, keeping the eight MCP tool
  schemas unchanged. The chat version command uses the local CLI helper.
- Cloud/hosting compatibility is exposed through `GET /version` and MCP metadata,
  not response headers. Client declaration request headers for stateless HTTP
  validation are separate from these server discovery surfaces.

Every published release must have a [changelog entry](../CHANGELOG.md) and GitHub
Release linking to these instructions. The [release guide](releasing.md) describes
the artifact checks and publication sequence.
