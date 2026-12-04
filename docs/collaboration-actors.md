# Explicit actors and collaboration policy

Available in Core 0.10.0. Installing this release does not activate collaboration
policy in an existing deployment; enrollment and activation remain explicit.

A principal is explicitly classified as `human`, `agent`, or `service_account`.
Existing principals remain `legacy`. Names, event `agent_id`, source labels and
other caller-supplied provenance never classify an actor. Classification describes
an enrolled identity, not who physically possesses its credential.

## Compatibility and enrollment

A normal schema upgrade adds metadata without activating a new permission policy.
Existing workspaces and unchanged `OperatorV1` provisioning retain `legacy-v1`,
including reader export. Static configuration tokens and older database/external
grants retain their original authority only in legacy workspaces.

`contitext.collaboration_v1.CollaborationOperatorV1` is a separate, versioned trusted
operator interface. An embedding service authenticates its operator actor and
configures an explicit allowlist and stable private `revision_key` of at least
32 random bytes. Never expose this object or database operator privileges as MCP
tools. The eight context tools remain unchanged.

Request models reject extra fields; public result `TypedDict` schemas describe
JSON-compatible receipts. Each mutation accepts an operation ID and commits its
operator receipt in the same transaction. Reusing an ID with a different request
fails. Credentials are supplied through `SecretStr`; receipts contain no token or
token hash. Keep operator identity labels stable and non-personal.

| Method | Request | Result | Authority / effect |
| --- | --- | --- | --- |
| `enroll_actor` | `EnrollmentRequest` | `ActorResult` | Trusted reviewed classification of a new explicit principal UUID; no membership or project access |
| `classify` | `ClassificationRequest` | `ActorResult` | Reviewed mapping with exact classification revision; invalidates prior strict credentials |
| `provision_human` | `HumanProvisionRequest` | `HumanProvisionResult` | Explicit reviewed human enrollment; creates `collaboration-v1` workspace, never silently converts an old identity/workspace |
| `issue_collaboration_credential` | `CollaborationCredentialRequest` | `CollaborationCredentialResult` | Scoped replacement or new database credential, validated against current independent grants |
| `grant_collaboration` | `CollaborationGrantRequest` | `CollaborationGrantResult` | Scoped external grant after the operator's verified identity enrollment |
| `accept_delegation` | `DelegationAcceptance` plus authenticated `sponsor` | `DelegationResult` | Trusted management authorization and the new human sponsor's authenticated acceptance |
| `revoke_delegation` | `DelegationRevocation` | `DelegationRevocationResult` | Revokes this delegation and its credentials; does not revoke a later replacement delegation |
| `preview_policy` | `PolicyTarget` | `PolicyPreview` | Read-only inventory and opaque revision |
| `activate_policy` | `PolicyActivation` | `PolicyActivationResult` | Exact reviewed revision, accepted losses and prepared replacements; atomic activation |

`reviewed=True` asserts the trusted operator has reviewed classification evidence;
it is not a way for an ordinary caller to claim they are human. Existing external
subjects are matched by exact issuer/subject, never a display name. Reclassifying
a principal with active sponsorship/delegation dependencies is refused until
those dependencies are explicitly resolved. Erased principal IDs remain reserved.

## Credential and sponsor boundaries

Strict credentials carry workspace UUIDs, optional project UUIDs, operations,
resource, expiry and the principal's classification revision. Agent and service
account credentials additionally require explicit nonempty project UUID bounds
and the current delegation UUID/revision. Issuance never grants membership or a
project ACL. A separate actor principal and its independent grants are required.

Database credentials and external grants use the same intersection. HTTP verifies
the exact resource URL. Local stdio/REST database authentication requires an
explicit matching `CONTITEXT_RESOURCE_URL` for strict credentials; an unset or
mismatched resource fails authentication. This is an identifier, not permission
to contact a different server. Legacy local credentials retain their old behavior.

Every authorized project query checks current database state:

- Actor membership, project ACL and membership generation.
- Live credential scope, expiry, revocation, resource and classification revision.
- For a delegated actor, one active human sponsor, delegation bounds, and that
  sponsor's current membership/project role.
- Workspace suspension/quota rules and the operation's category restrictions.

The effective project role is the lesser of actor and sponsor roles. Project
listing applies these filters before pagination. A strict credential remains
bounded even when used in a legacy workspace. An old credential cannot access a
strict workspace. Explicit calls to an independently authorized project explain
that credential migration is required; hidden targets remain undisclosed.

Agents/service accounts may perform only the seven existing context/list/binding
operations. They cannot create projects, export, issue credentials or administer
permissions. Human strict credentials must explicitly contain the requested
operation. Human writers/owners may export; readers cannot. Authorized reads still
permit copying already-returned data; export restrictions are not a DLP guarantee.

`actor_manage`, `credential_manage`, `policy_manage`, `audit_project` and `audit_workspace` are opt-in strict human
credential rights reserved for the collaboration interfaces. Adding these names
to an old wildcard/configuration credential does not create management authority.
`accept_delegation` requires a currently authenticated human credential with
`actor_manage` covering the workspace set. The `sponsor` argument must come from
the accepting request's verified identity, not a principal ID in user JSON.
The allowlisted operator supplies management authority in this trusted interface.
Remote human management endpoints are a separate integration surface.

Sponsor transfer checks the exact current delegation ID, verifies independent
access for both actor and accepting sponsor, revokes the former delegated keys,
and creates a new delegation. No permission union or transitive delegation is
introduced. Cached acceptance retries recheck the sponsor's current credential
and membership authority before returning their receipt. Issue new credentials
under the returned delegation ID; old keys never follow the transfer automatically.

The project authorization SQL statement is the authorization linearization point.
A request already authorized/in flight may complete after a concurrent revocation.
The next request rechecks committed state, including in an existing MCP session;
no restart or identity cache expiry is needed. Reader snapshots represent their
transaction's read-only snapshot. Delivered data cannot be recalled.

## Reviewed policy activation

1. Inventory the legacy workspace with `preview_policy`. Review explicit principal
   kinds, membership/project roles, export losses and credential replacements.
2. Review classification mappings and enroll independent delegated actors where
   required. Preserve principal UUIDs when replacing credentials for the same
   identity. A different principal is an explicit account/rebinding change.
3. Prepare strict credentials and delegation bounds. Resolve every blocker:
   unclassified active members, missing replacement credentials, missing current
   human sponsors, or absence of active human workspace/project ownership.
4. Obtain a fresh preview and activate its exact revision with `accepted_losses`.
   Concurrent authority changes invalidate the preview. Expired replacements are
   rechecked at activation. Keep the original operation ID to reconcile a lost
   response; do not repeat activation with a new ID after success.

Activation stamps current project grants with their current membership generation.
Dormant grants are not activated. Removing and readmitting a member creates a new
generation; an explicit subsequent project grant is needed to regain access.
Existing bindings and context events are retained. Replacement credentials keep
principal identity stable, so client identity pins and pending work are preserved.

Activation is an infrequent operator operation with a five-second lock timeout.
It serializes authority-table writes while rechecking the inventory and switching
policy. Contending transactions may fail with a lock/deadlock error and must retry
from a fresh preview; no partial activation or unchecked retry is allowed.
Binary upgrades alone never run this operation. Downgrade refuses to discard
classified actors, collaboration policies/credentials or delegation history.

`upgrade-check` adds normalized authorization fingerprints to new baselines and
continues comparing older snapshots across a legacy-only schema upgrade. A
baseline that predates this evidence cannot silently accept collaboration
activation. Existing access-count fields inventory membership/ACL data; they are
not a claim that every credential can exercise every listed grant.

Identity erasure refuses active actor/sponsor dependencies. Once separately
resolved, it scrubs retained delegated scope metadata while preserving minimal
pseudonymous references and shared context history. See [authenticated audit](authenticated-audit.md) for event authentication,
permission views and finite security retention. Native-client evidence is recorded in [release acceptance](acceptance-0.10.md).
Consumer integration and operational acceptance remain separate responsibilities.

The [sharing management interface](sharing-management.md) adds explicit
human `workspace_manage`, `project_manage`, `workspace_leave` and `project_leave`
credential rights. Workspace/project approvals remain independent and every
mutation rechecks current authority and reviewed revisions.
