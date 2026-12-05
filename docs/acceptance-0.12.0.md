# Core 0.12.0 acceptance

Development record, 2026-12-05. Not a release approval. No 0.12 merge, publication,
production migration or hosting deployment is authorized by this development run.

## Isolated automated checks

Development uses a dedicated PostgreSQL 18 container and a Python 3.13 environment.
Tests exercise real migrations and transactions; production databases are not used.
Final suite counts and CI links will be recorded after the candidate is committed.

Coverage includes archive/read/write/bind/list behavior; project and workspace
trash/restore/purge; owner and credential-purpose boundaries; immediate account
revocation, cancellation and delayed erasure; source-preserving undeliverable
writes; removal with shared/offline credentials; exact HTTP identity pins and
retry receipts; Python/JavaScript punctuation fixtures; stable contract snapshots;
and rejection of untrusted or mismatched release artifacts.

## Native acceptance before release

Pending in Codex and Claude Code: archive/unarchive and archive display, deletion
message in an already bound conversation, and connection removal with a bound
conversation. Reference-parser and protocol-delivery tests do not substitute for
model-interpreted chat acceptance. Record exact client versions, candidate commit,
commands, tool behavior and observed route/credential state when running these.

Issue #30 remains a native instruction-following follow-up. Its historical
negative examples must not be represented as fixed solely by parser fixtures.

## Release gates

- Review the implementation clarifications in [the plan](v0.12-plan.md).
- Pass the complete supported Python/PostgreSQL matrix, packaging and platform
  rehearsals for the exact commit.
- Complete the native scenarios above and an operator-scheduled maintenance run.
- Approve merge and publication separately. This development task does not grant
  that approval.
