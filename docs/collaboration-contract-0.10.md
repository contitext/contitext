# Collaboration contract for 0.10

Status: implemented in Core 0.10.0. Consumer operational acceptance is separate. See [current evidence](acceptance-0.10.md).
Baseline: released Core 0.9.1 (`72f0e80`), whose runtime/schema match 0.9.0.
This document supplements the [0.10 plan](v0.10-plan.md) and the released
[hosting contract](hosting-integration-contract.md); it does not change the
meaning of the released `OperatorV1` interface. Implementation PRs must publish
typed request/result schemas and executable tests before consumers use a new
interface. Any semantic change to these decisions requires an explicit contract
amendment in the affected PR.

## Boundary decisions

| Decision | 0.10 contract | Reason |
| --- | --- | --- |
| History | A project grant includes its entire retained history | Sharing is project-wide, not entry-specific |
| Quota | Events and stored project data consume the owning workspace's quota | A caller's other memberships cannot bypass that limit |
| Export | Under `collaboration-v1`, human writers/owners may export; readers, agents and service accounts may not | Export is a distinct operation, also constrained by credentials |
| Administration | Project owners manage project grants; workspace owners manage membership | Neither authority implies the other |
| Discovery | Membership exposes only the minimal workspace identity and the caller's role; project names require authorized project access | Joining must not enumerate unrelated projects |
| Erased attribution | Retained events use a stable pseudonymous actor reference | Shared history survives removal of identity metadata |
| Agents | Independently authenticated principals with bounded credentials and a current human sponsor | Caller labels cannot establish authority or attribution |

Export restrictions govern the export operation. A reader can still copy data
already returned by authorized reads; this is not a data-loss prevention claim.
Self-hosters and hosting consumers use the same Core authorization rules. Database
operators remain explicitly trusted and are not ordinary project owners.

## Connection routing

### Named profiles and instance identity

Use one persistent connector per named profile and independently named MCP server
entries, such as `contitext-private` and `contitext-hosted`. There is no multiplexing
router in 0.10. Real client acceptance must demonstrate that the host exposes and
routes both entries correctly; an unsupported host gets a documented limitation,
not a guessed tool destination.

A profile has an immutable local connection ID, a mutable display name, transport
configuration and a private credential reference. Enrollment records the server's
stable instance UUID and authenticated principal UUID. Server metadata is obtained
through the authenticated TLS/SSH transport; a UUID alone is not cryptographic
proof of identity. Metadata must be available to both the connector and authorized
remote CLI without adding a ninth context MCP tool. Publish the exact metadata
schema with C10-1 before implementing consumers.

The instance UUID survives normal upgrades, HA failover and restoration of the
same logical deployment. An independent clone must receive a new instance UUID
before accepting clients. Cross-instance import must not copy the source instance
identity. Endpoint/profile names and project slugs never substitute for the UUID.
A changed instance or principal stops calls and pending delivery until explicit
re-enrollment; restarting alone must not silently accept the change.

Keep the existing single-profile configuration usable. An older server without
instance metadata may run in a clearly identified legacy single-connection mode;
it cannot claim verified concurrent-instance routing. Enrollment/migration checks
identity before creating a verified profile, with no invented UUID for an old
server and no automatic fallback from a verified profile to legacy mode.

### CLI and canonical chat selection

These interfaces are available in 0.10, not in 0.9.x:

```sh
contitext connection list
contitext connection default work
contitext project list --connection personal
```

`connection use` changes only the CLI default for user-facing remote operations.
An explicit `--connection` overrides that default for the one command. Existing
trusted local database commands remain explicitly documented operator paths;
selecting a remote connection never falls back to local database access or
exposes those operator privileges remotely. Unsupported remote actions fail with
an actionable error. Connection listing/status show identity and capability
state, never credentials.

Extend only `list`, `create` and `use` in canonical chat syntax with an optional
`--connection <name>` immediately after the command:

```text
contitext: list --connection personal
contitext: create --connection personal acme/launch --name "Launch"
contitext: use --connection personal acme/launch
```

The flag occurs at most once; missing values, duplicates, trailing flags and
unknown flags fail validation. Existing argument spelling and literal payload
preservation remain unchanged. Other chat commands use the conversation's active
connection and accept no connection flag; text in `record`, `search`, `checkpoint`
and `handoff` payloads is never scanned for routing flags. Preserve case-sensitive
connection names and project references. The installer, canonical instructions,
reference parsers and shared fixtures must change together before advertising
this syntax. These examples do not change current agent command mappings.

`list` and `create` may address an explicitly named connection without binding or
changing the conversation route. Without an explicit connection, use the existing
conversation route, or the sole configured connection if there is exactly one.
If multiple connections exist and no route is selected, ask for an explicit
connection. Do not consult a mutable CLI default to resolve that ambiguity.
A project is still selected only through explicit `use` or an existing authorized
runtime binding; a single connection does not imply a default project.

### Binding, switching and pending work

Persist the active route with the stable client/conversation scope in private
client state. Its identity is `(connection ID, instance UUID, principal UUID)`;
server `project_current(scope_id)` remains authoritative for the workspace/project
binding and its revision. Do not discover the active route by probing every server
for a coincidentally matching scope. Losing or corrupting local routing state in a
multi-connection setup requires explicit selection, not reconstruction by guess.
Show the full instance/principal/workspace/project target on selection and status.

`use --connection ...` checks the old binding and saves any material unsaved work
there before switching, then checks/binds/reads on the selected server. Publish
the new active route only after the target operation succeeds; failures leave the
old route authoritative and make any already-created destination binding visible
for safe retry. If an old handoff cannot be made durable, stop the switch and
report the unsaved work. Never silently discard it or write it to the new target.
A conflicting bound write fails until an explicit switch completes.

Mappings, caches, reader output, hook candidates and outbox entries carry the
immutable connection/instance/principal destination, plus binding/project revision
where applicable. Alias changes or same-principal credential rotation cannot lose
or retarget pending work. Migration from the old configuration-hash keys verifies
the old endpoint/account and preserves the original payload and idempotency key;
unverifiable entries remain blocked and inspectable, never relabeled.

The connector continues to retry connection establishment, not application writes.
Unknown write outcomes are reconciled at the original target with the identical
request and idempotency key. An existing opt-in lifecycle outbox retains its own
explicit retry semantics. No fallback to another server/account and no automatic
cross-instance copy is introduced. Check network loss, sleep/wake and transport
recovery in the same real client conversation; distinguish one-time activation of
an upgraded connector from recovery after a later outage.

## Actors and effective authority

Extend existing principals with explicit `human`, `agent` and `service_account`
categories. Existing unclassified principals remain `legacy`, not guessed from a
name, email, source kind or caller `agent_id`. Categories describe enrolled
credentials and delegation; they cannot detect who physically holds a credential.
Giving an agent a human credential grants that credential's human authority.

An agent or service account has its own principal, membership, project ACL and
independently revocable credentials. Each has exactly one active human sponsor.
Shared service accounts may have workspace-authorized human managers, but managers
do not contribute a union of permissions. The sponsor is the current authorization
ceiling. Sponsor transfer requires management authority and the new sponsor's
acceptance; revoke existing delegated credentials and require issuance under the
new sponsor. Transitive delegation and unbounded operator-backed service accounts
are outside this contract.

For every request, intersect:

1. The actor's active workspace membership and project role.
2. The authenticated credential's workspace, project, operation, resource and
   expiry bounds.
3. For a delegated actor, the sponsor's current membership/project authority and
   the recorded delegation limits.
4. Actor-category restrictions and workspace lifecycle/quota policy.

Both independent principal grants and credential project bounds are required for
delegated actors; neither alone is presented as the full isolation boundary.
An agent/service account may read or write only as allowed by that intersection;
it cannot invite, export, administer grants, create projects or issue credentials.
Only authorized humans can manage those operations under the new policy. A wider
sponsor role does not enlarge an actor's grant. Revoking the actor, its credential,
its delegation or the sponsor's necessary access denies subsequent calls,
including calls in open sessions. A response already authorized/in flight may
finish; acceptance must define the authorization linearization point and test
revocation races without promising to recall delivered data.

### Versioned compatibility and migration

Introduce explicit workspace policies `legacy-v1` and `collaboration-v1`.
Upgrades preserve existing workspaces under `legacy-v1`, including existing
reader-export behavior. Existing creation/provisioning interfaces also retain
`legacy-v1` unless explicitly migrated, so an unchanged `OperatorV1` consumer
does not create an unusable workspace with unclassified credentials. New
0.10-aware management/enrollment interfaces default to `collaboration-v1` and
require validated actor classification before creation succeeds. Their version
and policy choice must be visible; a failed strict creation cannot fall back to
legacy policy. There is no implicit permission expansion or silent
reclassification of old credentials.

Before activating `collaboration-v1`, an authorized migration preview inventories
principal classification, export grants, membership/ACLs, credentials and delegated
relationships. Human/agent classification requires authenticated enrollment or a
trusted operator's explicit reviewed mapping. Prepare replacement credentials and
project bounds, obtain required approvals, then atomically activate the policy.
Requests using unclassified/legacy credentials in that workspace fail with a
migration-required error; there is no grandfathered bypass of the new restrictions.
Old credentials retain only their existing authority in other legacy workspaces.

Credential replacement must keep the principal stable where appropriate, avoid
orphaning bindings and pending work, and disclose lost reader-export/management
rights before activation. Identity conversion that needs a new principal is an
explicit account change: rebind/re-enroll after preserving pending work, rather
than copying the old principal's authority. Every permission change is audited.
Preview/retry is idempotent; concurrent permission changes invalidate the preview
instead of widening access. A normal binary/schema upgrade does not activate this
policy. The four 0.10 scenarios must run under `collaboration-v1`; legacy mode does
not count as evidence of the new actor isolation.

## Authenticated audit

New operations record a server-derived actor principal/category, sponsor when
applicable, opaque credential/delegation reference, instance and authorized target,
operation, outcome, timestamp and correlation ID. Never accept caller-supplied
`agent_id`, source labels or headers as authenticated attribution. Existing event
provenance remains intact and is labeled legacy/caller-supplied where no historical
authentication evidence exists; do not backfill it as newly verified fact.

Successful mutations and their audit attribution commit atomically. Denied
requests get bounded security records without context payloads, bearer material,
credential labels or unvalidated target names. An audit-write failure must not
produce a successful unaudited mutation. Avoid turning denied-request logging
into an unbounded storage or information-disclosure channel.

Authorized project readers see the safe attribution of events they can read.
Project owners see their project's access-management audit; workspace owners see
workspace membership/policy audit, not unrelated project content. Only separately
authorized security/operator readers may inspect authentication/denial records.
Define and test those queries independently of context export. Consumers must
configure/document finite security-audit retention; retained event attribution
follows the retained project's history. Identity erasure removes identifying
labels from audit views while retaining only the pseudonymous references and
minimum operation receipts below.

## Sharing and management

Expose authorized management through versioned Core APIs and remote CLI, separate
from the existing eight context MCP tools and from trusted `OperatorV1`. Never
accept a request field selecting a more privileged caller. Management mutations
require operation IDs, request fingerprints, explicit targets and revision checks;
identical retries return the prior result, changed reuse conflicts, stale changes
fail without partial grants. Re-check current authority even when retrieving a
prior result, so revocation does not leave an information channel.

A project owner can grant/change/remove a project role only for an active workspace
member. Admitting a new member requires a workspace owner's separate approval.
Where one person holds both roles they may authorize both, but Core checks both
independently. Workspace membership grants no implicit project visibility.
Last-owner protection applies separately to workspace owners and project owners;
transfers/removals serialize with concurrent changes and cannot leave either
resource ownerless. Workspace owners cannot inspect a project merely to perform
membership administration. Dependency errors expose only information the caller
is authorized to see.

Consumers own pending invitations, delivery, expiry and acceptance UX. An invitation
binds the intended verified recipient, exact workspace/project/role, approvals,
expiry and a unique operation ID. Acceptance authenticates that recipient, checks
expiry/cancellation and current inviter authorities, then calls Core as an
explicitly authorized actor; possession of an invitation URL or matching email
alone grants nothing. Workspace admission and project grant may be separate
operations: partial completion must be visible and retryable, with no fabricated
all-or-nothing result or hidden additional grants. A replay cannot admit a different
recipient or increase the accepted role. Core supplies the permission/version
checks; consumers cannot replace them with a second ACL engine.

Existing membership removal leaves dormant ACL rows. Under `collaboration-v1`,
removal invalidates grants tied to that membership generation; readmission starts
with no active project grants and requires fresh project-owner approval. Preserve
dormant history for audit rather than silently reactivating it. Legacy workspaces
keep documented 0.9.x behavior until explicit migration, whose preview identifies
these dormant grants. Invitation replay cannot reuse a removed generation.

Leaving/removal revokes access on the next authorization check without deleting
shared events. Sole owners must transfer ownership before leaving; ordinary owners
cannot invoke workspace purge. Project status remains descriptive in 0.10. New
archive or permanent project-deletion commands require a separate lifecycle
contract covering authority, confirmation, fencing and references; neither is
implemented by changing the status field or reusing identity erasure.

## Identity erasure

Extend the trusted operator interface with a typed, explicitly allowlisted
principal-erasure operation, tracked by [issue #44](https://github.com/contitext/contitext/issues/44).
This is not a tenant-accessible operator endpoint and not workspace purge.
The operator confirms the principal UUID and exact linked external identity set
(including issuer/subject), or explicitly confirms a local-only identity. A preview
returns a revision/fingerprint and dependencies; execution refuses a changed set.
Removing one provider link is distinct from erasing the entire principal.

Refuse while active memberships, project grants, ownership or sponsored actors
would be affected without separately authorized removal/transfer. Include dormant
grants in the preview and invalidate them explicitly. Shared historical events
are not a blocking dependency: retain the principal UUID as a non-authenticating
pseudonymous tombstone so their references remain valid. Do not delete another
member's workspace, project or events as an account-erasure side effect. Adding
agent/delegation tables later must extend this same dependency check and tests.

On success, remove external identity mappings and identifying principal/credential
labels; revoke/invalidate all managed credentials, external grants, bindings and
delegations for that identity; remove authorization links and erase unnecessary
identity metadata. All authentication paths, including legacy/static credentials and cached
identities, must reject the tombstone. It cannot be provisioned back into use or
restore a former membership. Future independently authorized provisioning for
the same provider subject creates a new principal with no recovered authority.

Erasure uses an operator-scoped operation ID and deterministic request fingerprint.
Identical retries return the same minimal receipt even after identity mappings have
been removed; changed reuse conflicts. Erasure, revocation and the receipt commit
atomically under locks that also exclude concurrent provisioning/grant/issuance.
Fault-injection tests must cover lost responses and races, not just repeated calls.

Retain only pseudonymous principal/operation references, action, time, outcome and
the fingerprint material needed for retry verification. Do not retain raw issuer
subjects, display names, emails, bearer values or context in receipts. Fingerprints
of identity inputs remain sensitive pseudonymous data, not anonymous proof;
protect access and document the chosen digest/key scheme and retention in the
implementation PR. Review pre-existing operator/credential audit rows too, so
labels are not left behind in a second table or cache.

This operation erases identity metadata; it does not promise to remove arbitrary
personal text in user-authored event payloads or caller-supplied provenance.
Disclose that distinction
and any separately retained legal/security records. Readers, exports and cached
audit displays must use the tombstone attribution on refresh; copies already
exported cannot be recalled by Core.

Consumers separately handle provider accounts, sessions, caches/downloads and
backup expiry. Maintain an independent deletion/revocation ledger outside the
restored Core backup. Restore into quarantine, replay confirmed deletion and
revocation intents against restored data, verify dependency handling and denied
access, then reopen service. A receipt stored only in the restored database is not
proof that later deletions were replayed. If a restored dependency blocks replay,
keep the affected identity and access fenced until reconciliation completes.

## Implementation and acceptance gates

The [six-stage delivery table](v0.10-plan.md#delivery-and-acceptance) and
[release tracker #49](https://github.com/contitext/contitext/issues/49) own the PR
sequence. Each stage must link executable evidence to its decisions here:

- C10-4: shared-history erasure, explicit dependencies, changed retries, concurrent
  issuance/provisioning and backup/deletion-ledger replay.
- C10-1: equal project names on two servers, independent conversations, alias/default
  changes, instance/account mismatch, credential rotation, legacy migration,
  pending/outcome-unknown writes and recovery in the same real host session.
- C10-2: read-only/single-project agents, sponsor revocation/transfer, legacy policy
  preview/activation, forged metadata and allowed/denied audit visibility.
- C10-3: separate membership/project authority, no unrelated project discovery,
  invitation mismatch/expiry/cancel/replay, concurrent last-owner changes and
  removal/readmission without dormant-grant resurrection.
- Release: upgrades from 0.9.0 and 0.9.1 preserve identifiers, events, bindings and
  existing single-profile behavior; all four reference journeys pass with real
  supported launch clients, Codex and Claude Code, with exact host versions.
  Record Zed/Codex ACP as unverified until its own host/adapter acceptance passes;
  it is not a 0.10 launch gate. Distinguish activation from reconnect behavior.

Use synthetic data and disposable installations. Core owns generic contracts,
migrations, installed-artifact tests and release evidence. Consumers own their
integration and operational acceptance. No package publication, production upgrade,
account mutation or operated-service availability follows from this design PR.
