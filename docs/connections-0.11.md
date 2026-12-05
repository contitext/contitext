# Connection usability in 0.11

Approved addition to [the 0.11 scope](v0.11-plan.md). This is local client behavior;
it introduces no database schema or Core context tool changes.

- A connection is a local user-chosen name for one account on one instance. An
  instance has a persistent UUID; an account is an authenticated principal; a
  host is an agent application. Multiple accounts may use one instance.
- `connection default NAME` and `connection default --clear` control one shared
  fallback. Selection for list/create/use is explicit > active route (chat only)
  > default > sole connection > a request to choose. `connection use NAME` remains
  a deprecated alias during 0.11.x. Existing routes and pending writes never move.
- Results show connection and project together. Using the default produces an
  explicit notice. Connection listings include instance, account, default and
  official status.
- `project list --all` and `contitext: list --all` explicitly query every
  connection, group successes and failures, follow pagination and never select a
  route. They cannot be combined with an explicit connection.
- The `contitext-cloud` preset uses the packaged public HTTPS endpoint and
  authenticated production instance UUID. Enrollment rejects a mismatched UUID;
  the official label requires both UUID and hostname. Enrollment never sets a
  default. Core authority, quotas and import behavior remain provider-neutral.
- `status`, `current`, `get`, `search`, `record`, `checkpoint` and `handoff` follow
  only the active route. No project lookup fans out across instances implicitly.
- The optional `NAME:workspace/project` shorthand is deferred to a later patch;
  `--connection NAME` is the documented form.

The implementation, protocol, installed instructions, parsers and user docs must
change together. Acceptance covers the selection matrix, immutable route/default
separation, equal project names, per-connection failures, preset mismatch and
labels, the deprecated alias, and Codex/Claude Code behavior. See
[the acceptance record](acceptance-0.11.0.md).

Changes to a service's own control-panel instructions belong to that service's
repository and do not add provider-specific Core behavior.
