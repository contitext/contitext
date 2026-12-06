# Roadmap

## Agreed release sequence

Planning direction reviewed on 2026-12-03. Future rows describe intended work,
not shipped capabilities or authorization to change running deployments.

| Version | Goal | State |
| --- | --- | --- |
| 0.9.0 | Validate Core remote operation and hosting integration | Released; an operated service has separate acceptance gates |
| 0.9.1 | Repository, registry and image namespace update; no behavior/schema change | Released; baseline for 0.10 |
| [0.10](v0.10-plan.md) | Multi-user, multi-agent, multi-instance project continuity: connections, identity, workspace access, sharing, audit and complete identity erasure | Delivered in 0.10.0; [acceptance and coverage](acceptance-0.10.md) |
| [0.10.1](upgrading.md) | Version and build visibility, optional daily update notices and manual upgrade guidance | Delivered in 0.10.1 |
| [0.10.2](upgrading.md) | Minimal anonymous version discovery, opt-in service update checks and finalized release-documentation checks | Delivered in 0.10.2 |
| [0.10.3](upgrading.md#connector-startup-fix-in-0103) | Bounded first-call handshake for fresh connectors and accurate startup status | Delivered in 0.10.3 |
| [0.10.4](upgrading.md#local-upgrade-command-0104) | Explicit local CLI/chat upgrades, patch-series defaults, Core guards and stdio schema validation | Delivered in 0.10.4 |
| [0.11](v0.11-plan.md) | Project packages, create-only import and explicit multi-connection usability | Delivered in 0.11.0; [acceptance](acceptance-0.11.0.md) |
| [0.12](v0.12-plan.md) | Lifecycle, stable integration surface, punctuation tolerance and lighter releases | Delivered in 0.12.0; [acceptance](acceptance-0.12.0.md) |

## Stabilization after 0.12

[0.12 delivered](v0.12-plan.md) lifecycle controls, a stable integration contract,
chat punctuation tolerance, human-readable CLI output and a lighter CI/release
pipeline. The project now prioritizes stable operation and user feedback.

Use 0.12.x patches for bugs, security fixes and dependency maintenance. Record
feature requests without immediately starting feature development. Integration
work moves to Synauta, using Contitext as its planned default memory provider
against the published contract. Actual use and recorded user needs will determine
whether and what to plan for 0.13; no new feature scope or date is committed.

0.9.x patch releases contain only fixes to 0.9.0. New capabilities and schema
changes use minor versions, so a dependency pinned to `~=0.9.0` never receives a
collaboration migration.

The [0.10 contract decisions](collaboration-contract-0.10.md) define the first
implementation gate. Consumers must separately validate their operational and
privacy requirements against the released interfaces. Core publication does not
announce a hosted service. This update sets no 1.0 scope or schedule.

## v0.5: standalone foundation

PostgreSQL event storage, REST, six stdio MCP tools, explicit scope selection,
project ACLs, idempotency, lexical search, and optional Markdown projection.
Quick start, synthetic two-agent demo, portable package, and isolated tests.

## v0.6: self-hosting and migration readiness

Released project/principal/access administration,
private configuration initialization, read-only diagnostics, portable MCP client
configuration, and atomic event-to-binding consistency. See the
[self-hosting guide](self-hosting.md) for a complete operator workflow.

## v0.7: project discovery and creation

List accessible projects and create a project owned by the authenticated caller
through MCP, REST, and agent chat instructions. Simplified CLI creation resolves
the configured identity automatically. Neither operation selects a chat project.

## v0.7.1: human reading and onboarding

Read-only Markdown exports, optional periodic refresh, Obsidian setup, and an
end-to-end first-use tutorial. The database remains authoritative.

## v0.8: self-hosted release

Managed independent credentials, workspace membership and UUID namespaces,
explicit compatibility mapping, upgrade integrity checks, two-agent setup and
reader guidance are included in 0.8.0. Maintainer-run validation is recorded in
[release evidence](acceptance-0.8.md). External user feedback is welcome and is not
a prerequisite for a release.

## Ongoing work from v0.8

The [v0.8.0 plan](v0.8-plan.md) records the completed self-hosting work.
The [subsequent 0.8.x plan](automation-0.8.md) covers deterministic project
resolution, nonblocking session start, bounded task-aware context assembly and
checkpoint/end automation, in that order. Versions follow validated scope rather
than a fixed feature-to-patch schedule. Explicit selection remains authoritative.

- Rehearse migration and rollback with private deployments using private tooling;
  no private project data belongs in this repository.
- Add a tested SuperLocalMemory companion example: Contitext owns project state
  and handoffs while the companion supplies broader memory retrieval. This is
  planned, not an integration shipped in v0.5.
- Improve onboarding for different MCP clients based on actual user feedback.

## Project lifecycle and repository associations

Private local mappings are available from 0.8.1; see
[project resolution](project-resolution.md). Shared repository metadata remains
a separate possible feature, independent of conversation bindings.
A project can cover several repositories, and a repository can support multiple
context projects. Associations should help discovery without inferring a default
project from a working directory. Repository moves, multiple remotes, and private
URLs require explicit update and access rules; automatic cloning or credentials
in URLs are outside the intended metadata feature.

Core 0.12 enforces archive, trash, restore and purge through separate lifecycle
state; the existing descriptive `status` field is unchanged. See
[project lifecycle](project-lifecycle.md) for access, bindings and retention.

## v0.9: remote MCP and hosting support

The [v0.9 Core development plan](v0.9-plan.md) defines authenticated remote MCP,
request-scoped authorization, remote client/automation support and published OCI
images. The [hosting integration contract](hosting-integration-contract.md)
describes the generic interfaces and requirements for operators consuming Core.
Core 0.9.0 delivers these capabilities. See [release acceptance](acceptance-0.9.md)
for the tested client modes and limits.

Core 0.10 delivered [identity erasure](identity-erasure.md), verified connections,
independent identities, sharing and authenticated audit attribution. Workspace
purge alone does not erase all identity metadata; operators use the separate
identity-erasure contract.

Core 0.11 delivered [verified project packages and create-only import](v0.11-plan.md)
 in both directions between independent Core installations. It excludes
merge, overwrite, writer fencing, cutover, synchronization and onboarding changes.
See [project import](project-import.md) and the
[release acceptance record](acceptance-0.11.0.md) for evidence and operational
boundaries. Moving an operator's live projects is a separate, explicitly authorized
operation; a Core release never moves them automatically.

Self-hosters retain the complete Core product. Account sites, hosting operations
and provider-specific policy are outside this repository's development plan.
A Core release does not announce the availability of an operated service.

## Later, if users need it

Broader memory/knowledge integrations remain separate from the remote-access
milestone. No hosted availability or service-level guarantee is promised by this
Core roadmap.


## Maintenance mode

Batch ordinary fixes into 0.12.x patches, normally every one to two weeks; urgent
security fixes need not wait. Keep new feature requests in the backlog until
Synauta and other users provide concrete evidence for a new plan. Platform
integration uses the [stable integration contract](integration-contract.md).
This establishes no 1.0 commitment or 0.13 feature schedule.
