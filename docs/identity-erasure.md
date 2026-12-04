# Trusted identity erasure

Available in Core 0.10, C10-4 / [issue #44](https://github.com/contitext/contitext/issues/44).
Requires the 0.10 schema through `0011_authorized_sharing`. Dependency checks
include current delegation, membership generation and collaboration policy.
This interface is unavailable in 0.9.x and does not implement a consumer's account UI.

## Authority and activation

`OperatorV1` exposes two typed Python methods. There is no new MCP tool, tenant
administration endpoint or direct-SQL consumer workflow. Authenticate the operator
outside Core and configure its exact actor in `allowed_actors`. In addition, supply
`erasure_key`: at least 32 independently generated private random bytes. Omitting
the key leaves these methods disabled; existing operator methods are unchanged.

Keep the key in private operator configuration, stable across workers, retries and
restore reconciliation. It must not live in the Core backup or source repository.
Retain it for the lifetime of the receipts/intents that must remain retryable;
rotating it makes their old keyed confirmations unverifiable.
The key authenticates preview and request fingerprints, not user access tokens.
Unknown actors are denied before an identity inventory is returned.

Types are defined in `contitext.erasure` and accepted by
`contitext.operator_v1.OperatorV1`:

| Method | Request | Result |
| --- | --- | --- |
| `preview_erasure` | `ErasureTarget(actor, principal_id)` | `ErasurePreview`: principal UUID, erased state, keyed revision, identity count, blocking dependencies and dormant project UUIDs |
| `erase_identity` | `ErasureRequest`, below | `ErasureResult`: principal UUID, `erased: true`, original UTC erasure timestamp |

## Preview and confirmation

Read a preview, resolve its dependencies through separately authorized operations,
and read a fresh preview. Blocking dependencies include workspace membership, active project grants and
active delegated relationships. Under legacy policy, a project-owner grant blocks
erasure even without active membership. Under collaboration policy, a grant with
no current membership generation is dormant, including an old owner grant.
Transfer ownership before removal; erasure does not transfer ownership or delete
another member's workspace/project. Shared historical events do not block erasure.
Dormant ACLs require explicit confirmation and are removed on success.

Supply these fields to `ErasureRequest`:

- `actor`, an opaque unique `operation_id`, and exact `principal_id`.
- `expected_revision`, copied from the reviewed preview. It covers identity,
  credential, membership, ACL and binding state. Changes require a new preview.
- `expected_identities`, the complete tuple of `ExternalIdentityConfirmation`
  objects with exact `issuer` and `subject` values from the operator's authenticated
  account records. Subjects use `SecretStr` to keep their default representation
  redacted. No name/email matching, subset or wildcard confirmation is allowed.
- `local_only=True` instead of external confirmations for a principal with no
  external identities. The two forms are mutually exclusive.
- `expected_dormant_project_ids`, exactly the reviewed set from the preview;
  otherwise an empty set. A dormant legacy-policy owner grant still blocks the operation.

The preview contains counts/opaque resource IDs rather than names or raw subjects.
Protect it as operator data. A failed confirmation raises `ErasureConflictError`;
blocking dependencies raise `ErasureDependencyError`. Neither commits a mutation
or operation receipt. Do not automatically confirm a newly changed preview.

Retries use the identical request, key, actor and operation ID. A committed retry
returns the original timestamp even after external mappings are gone. Changed
reuse raises `IdempotencyConflictError`. A new operation ID against an already
erased principal raises a conflict; use the original receipt to reconcile it.
Lost acknowledgements do not imply rollback. Persist the intent privately before
calling Core, including the original confirmation and revision.

## Result and retained data

One transaction:

1. Replaces the principal's display name with `Erased principal`, records
   `erased_at`, and preserves its UUID as a non-authenticating tombstone.
2. Removes external subject mappings and grants, scope bindings and confirmed
   dormant project ACLs. It never deletes shared context events or other members.
3. Revokes managed credentials, removes their labels/resource/scope data and
   replaces token hashes with unusable random values. Minimal credential IDs,
   lifecycle timestamps and ID-only credential audit remain for reconciliation.
4. Redacts previous operator receipt results referring to the principal, including
   saved credential names/workspace labels, then saves the minimal erasure receipt.

The new receipt stores UUID, erased outcome and timestamp. Preview/request data is
fingerprinted with HMAC-SHA256 using the private key; the existing operator ledger
stores a SHA-256 digest of that keyed fingerprint. Raw subjects and confirmation
payloads are not persisted by this operation. Prior operator request digests remain
pseudonymous data, not anonymous evidence. Existing operator actor/operation IDs
must be opaque identifiers; never place names, emails or context in them.

Core retains tombstones and minimal operation/credential receipts for the retained
database lifetime; it does not automatically expire them and risk resurrecting
identities or repeating operations. Restrict operator ledger access and disclose
this retention. Event attribution follows the shared project's retention.
Arbitrary personal text in user-authored event payloads or caller-supplied
provenance is not rewritten by identity erasure. Already exported copies cannot be
recalled. Consumers own provider account/session removal, caches, downloads and
backup expiry separately.

Subsequent data operations reject the tombstone even with static legacy tokens,
an already-resolved identity or an open MCP/HTTP session. Supported credential
issuance/import/rotation, workspace membership and seed operations cannot revive
it. A new independently authorized provisioning request for the same external
subject creates a different principal with no former grants. A retry of the old
provisioning request cannot return a usable identity or restore its labels.

## Concurrency and upgrades

Identity provisioning and erasure serialize on the existing provisioning lock.
Erasure then takes an exclusive principal lock; ordinary authorized transactions
and credential/grant/membership changes take a shared principal lock before their
dependent locks. An already-authorized transaction may complete before erasure;
subsequent calls fail. A credential issued after the preview invalidates its
revision instead of escaping deletion. The erasure mutation and receipt commit or
roll back together.

Upgrade every Core server, operator worker and direct-database administration
process before enabling erasure. Mixed older writers do not enforce tombstones;
an additive schema change alone cannot make those binaries safe. Remote clients
that only call the upgraded server do not need database-side erasure logic.

The migration adds a nullable timestamp; untouched identities retain their UUIDs,
credentials, bindings and behavior. Upgrade inventory normalizes the absent/null
column across 0.9.0/0.9.1 comparisons. Downgrade to the previous schema is refused
once any tombstone exists. Running an older binary against the newer schema is
not a supported rollback; restore and reconcile a compatible deployment instead.

## Restore reconciliation and evidence

Restore backups into quarantine, without client traffic or background writers.
Keep deletion/revocation intents independently of the Core backup, together with
the stable private erasure key. Replay the confirmed original requests against the
restored data and verify denial before reopening. If a restored identity set or
dependency differs, keep the affected identity/access fenced and resolve it through
explicit operator review. Do not refresh confirmations automatically or treat a
receipt present only in the restored database as an independent deletion ledger.

`tests/test_identity_erasure.py` exercises shared-history preservation, exact/local
confirmation, dependencies, stale previews, secret-free results, lost responses,
transaction rollback, concurrent issuance/provisioning/retry, old-backup replay,
seed/import refusal and all eight tools in an already-open real stdio session
under both legacy and database authentication. It also checks REST/remote MCP
denial and
additive upgrade/downgrade behavior. This evidence does not establish a consumer's
external account deletion, cache handling or production backup readiness.
