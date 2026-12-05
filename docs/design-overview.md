# Design overview

This guide links to Contitext's current design, implementation contracts and
documented limits. For the product's origin and the maintainer's role, see
[engineering workflow](engineering-workflow.md).

## Project selection and verified routing

Context operations use an authorized conversation binding. Named connections
pin the service and principal, while conversation routes keep subsequent work
attached to its selected destination. Optional trusted mappings support initial
project selection. Repository-local text does not grant access or choose a
project on its own.

Read [named connections and routes](connections.md) and
[project resolution](project-resolution.md).

## Collaboration authority

Authenticated actor identity, credential bounds, workspace membership and
project permissions each constrain access. Delegated actors also depend on
their current sponsor and delegation. Existing workspaces retain their legacy
policy until an operator explicitly activates collaboration rules.

Read [collaboration actors](collaboration-actors.md),
[sharing management](sharing-management.md) and
[authenticated audit](authenticated-audit.md).

## Identity erasure and shared history

Trusted identity erasure disables the identity, removes identity mappings and
revokes managed credentials after its dependency checks. It preserves shared
project history and minimal reconciliation records. Arbitrary personal text in
event payloads and already exported copies are outside that operation's scope.

Read [identity erasure](identity-erasure.md) for exact confirmation, concurrency,
retention and restore-reconciliation requirements.

## Interfaces and verification

REST and MCP expose the service through documented contracts. The
[API guide](api.md) describes operations and limits, and
[Core 0.10 acceptance](acceptance-0.10.md) records service behavior and remaining
integration responsibilities. The [0.10.4 upgrade validation](acceptance-0.10.4.md)
covers explicit local upgrades and their limits. Use the [documentation index](README.md) to find
setup instructions and earlier validation records.
