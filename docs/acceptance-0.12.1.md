# 0.12.1 candidate: installation and upgrade usability

Status: local candidate validation, 2026-12-06. Not a release or production
upgrade authorization. Package version remains 0.12.0 until release preparation.

## Changes under review

- Offline task directory, including the no-argument CLI entry point.
- Packaged agent installer, preserving the source-script entry point.
- JSONC/YAML upgrade inventory and clearer local/Core upgrade guidance.
- Preview-first local Compose installation and upgrade operator tool.
- Retirement of the npm installation channel.

## Executed locally

Python 3.13, macOS arm64, Docker Desktop. Automated tests use an empty HOME,
a dedicated virtual environment and a disposable PostgreSQL 18 database, not
maintainer connection profiles.

Final full suite: **1039 passed, 6 skipped**. The six skipped tests require
explicit native Codex/Claude sessions and are not claimed as performed here.
Static checks, contract snapshots and changed-document links passed.

- Standard Core 0.12.0 installation into a new Compose project: passed migration,
  initial seed, readiness and doctor. Existing deployments were not changed.
- Independent Core 0.11.0 fixture: exercised all eight MCP tools with synthetic
  data, then upgraded using the candidate operator tool to the published 0.12.0
  image. The fixture had two projects, two context events, one principal, one
  conversation binding and two grants.
- Backup restored into an internal Docker network with no published ports.
  Restored inventory matched the source. Migration rehearsal changed schema
  `0012_project_imports` to `0013_lifecycle` with identical normalized data.
  The real fixture migration matched the same inventory, including instance
  identity, ACLs, history, authorization and bindings.
- Readiness, running version, doctor, all eight MCP tools and maintenance passed
  after the fixture upgrade. Maintenance returned no errors or blocked accounts.
- Repeating the exact-version preview reported already current without migration.
- `scripts/check_server_operations.py` repeats installation and upgrade in fresh
  disposable stacks, including an inactive reader that receives the new image
  without being started. It passed locally and is wired into the installed-wheel
  Compose CI job; relevant operator/adapter changes select that heavy check.
- A locally built wheel installed into another virtual environment, outside the
  checkout: `setup`, `server upgrade --help`, and sandboxed Codex/Claude adapter
  installation passed. No production agent settings were changed.
- Failure tests cover failed restoration, failed migration, restart failure,
  configuration drift, inactive profiles, unfinished operations, private files,
  secret-free errors, cleanup failures and nonzero CLI failure exits.

Initial full-suite attempts exposed inherited user connection configuration and
an installer compatibility shim regression; these were corrected. Building a
wheel while a test process was running also changed its build timestamp; final
suite verification must run without concurrent package builds. Do not treat
those initial runs as successful acceptance.

## npm registry retirement

Completed on 2026-12-06 after publisher login and npm's separate authorization
for the metadata change. Both published versions, `0.0.0-stage` and
`0.8.4-alpha.1`, return the deprecation notice through the public registry. The
notice directs users to supported Homebrew/Python installation instructions.
Existing downloads remain available; no replacement npm package was published.

## Remaining before publication

- Review the candidate and complete remote CI for the reviewed commit.
- Maintainer deployment preview and supervised trial, including its external
  watchdog/maintenance schedules. This document does not claim a production
  deployment, a client reload, or native host acceptance of the new installer.
- Choose the final 0.12.1 release date/version metadata only when release is
  authorized. No tag, package publication or production upgrade was performed.
