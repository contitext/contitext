# 0.10.4 local upgrade validation

This validation covers explicit local CLI/connector upgrades. It does not claim
that existing user deployments have been upgraded. Remote Core and databases
are not upgraded by this command.

## Automated evidence

Validation used Python 3.13 on macOS arm64 and a disposable PostgreSQL 16 database.
The PR and CI report the final full-suite result. Focused upgrade, adapter,
reference-parser, version, update-cache and build tests passed locally.

- Version selection rejects downgrades, malformed or prerelease targets, missing
  releases, yanked releases and incompatible Python requirements. Same-version
  requests skip resolution and installation while refreshing instructions.
- Process tests exercise private logs, literal argument vectors and terminating
  timed-out package-manager children. A real offline synthetic wheel exercises
  venv creation, pip installation/checking, fresh-process version verification,
  stable-link activation and retention of the old managed environment.
- Failure/concurrency tests cover the per-user lock, a failed managed stage,
  an externally changed stable link, a stale running upgrader, and partial
  instruction refresh. Package-manager selection tests check the exact local
  environment and reject mismatched Homebrew publication or manager ownership.
- Instruction tests preserve surrounding user text, named-route metadata and
  native MCP config; reject links, unsafe paths and concurrent edits; skip
  another installation's helper; and confirm repeated refresh is idempotent.
- Shared Python/JavaScript fixtures cover the chat prefix and strict optional
  stable version, including multiline, Unicode and shell-text rejection. The
  adapter installer emits the trusted local helper for all nine agent targets.
- Built wheel and sdist carry the exact canonical protocol. An isolated install
  of the built wheel successfully ran `upgrade 0.10.4 --json` outside the
  source checkout with a temporary HOME, refreshed a managed Codex instruction
  block, preserved its native config and reported `reload_required`.

The existing database `upgrade-check` implementation remains separate and its
migration/integrity regression tests remain part of the full suite.

Additional cross-series regressions verify patch-only default selection,
explicit `latest`, major/minor crossing, Core/unknown refusal before a package
manager can run, and the limited scope of `--connector-only`. Fixtures cover
mixed connector/Core configurations, indirect local upstreams, service/process
commands, other virtual environments, opaque/cyclic wrappers and unavailable
inventories. Schema subprocess tests verify missing, older and unknown/future
schemas fail on stderr before MCP initialization or database authentication,
without raw SQL or credentials. Same-version previews and the two-hour Homebrew
installation timeout are covered.

## Limits of this evidence

Package-manager selection tests are not live publication-channel upgrades.
Homebrew/Python matrix checks belong to CI. The offline wheel fixture is not a
PyPI publication test. The source build records modified-source metadata until a
clean reviewed commit is built.

Parser/installer and local helper tests are not native model-mediated chat
acceptance. The opt-in Codex and Claude tests are skipped unless explicitly
configured. Before a deployment is called complete, reload its actual host,
confirm the connector's loaded version and exercise `contitext: help` and
`contitext: list` in that same session. No existing host was killed or silently
restarted during this implementation's validation.
