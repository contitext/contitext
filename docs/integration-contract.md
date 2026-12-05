# Integration contract

This contract takes effect with Core 0.12.0. On this development branch it is a
review candidate, not a declaration that 0.12 has been released.

## Stable in 0.x

- The eight MCP context tool names, input/output schemas and documented error
  behavior: `project_list`, `project_create`, `project_bind`, `project_current`,
  `context_get`, `context_search`, `context_record`, `context_handoff`.
- Equivalent REST context endpoints, the remote `/mcp` endpoint, `ctx_` bearer
  credentials and verified external introspection.
- Anonymous `/version` compatibility discovery. It exposes only `version`,
  `protocols` and `compatibility`, never build or update diagnostics.
- The `contitext-package-v1` format and its content-equivalence guarantees.
- Canonical `contitext:` chat grammar, command names and documented routing flags.

Stable does not mean permission can never change. Live revocation, suspension,
archive and deletion checks are part of the completed 0.12 contract. Archive
blocks writes; deletion blocks reads and writes. A missing or inaccessible target
must never cause a platform to guess another project. Connection failures do not
authorize rebinding or replay to another destination.

## Preview

The operator interface, collaboration management API, lifecycle management API,
import HTTP contract and hosting integration contract may change in a minor
release with release notes. Preview never permits silent privilege escalation or
weakens the published stable package-format guarantees.

## Deprecation

A stable element may be removed or changed incompatibly only after a replacement
is available and the old element has been marked deprecated in both CHANGELOG and
documentation for at least one minor release. For example a deprecation first
announced in 0.12 may be removed no earlier than 0.13, with upgrade guidance.
Patch releases do not introduce incompatible changes to stable interfaces.

## Enforcement and scope

`tests/contracts/` stores reviewed MCP input/output schemas, the REST OpenAPI
surface and chat grammar fixtures. `python scripts/contract_snapshots.py` fails
on drift. `--write` prepares an explicit reviewable update; CI additionally
requires CHANGELOG changes in the same PR. The full OpenAPI document is recorded
for visibility; its preview endpoints remain preview rather than becoming stable
merely by being snapshotted. Error behavior also has authorization and lifecycle
integration tests. Snapshot updates are evidence to review, not approval to skip
the deprecation policy.

Deterministic reference parsers do not prove that an agent model always follows
installed instructions. Native acceptance records distinguish parser fixtures,
transport calls and actual model-interpreted chat behavior.
