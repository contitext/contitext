# Server installation and upgrades

The 0.12.1 candidate adds a local Docker Compose operator tool. Run it **on the
Docker server**, using an installed Python/Homebrew Contitext CLI. It does not
execute through a named client connection or change other machines.

## New server

Docker Engine/Desktop with Compose v2 must already be running. Choose a new
private directory and an explicit initial project:

```sh
contitext server install --directory /absolute/contitext-server --project personal/launch
contitext server install --directory /absolute/contitext-server --project personal/launch --apply
```

The first previews. The second creates PostgreSQL, private credentials, a stable
erasure key, initial project and Core. The REST port binds to loopback only.
No project is selected in any conversation. This is the local owner-operated
stack; public remote MCP requires the separate-role [remote hosting deployment](remote-self-hosting.md).

Keep `.env` private. Back up `erasure.key` separately from the database. Never
replace that key during upgrades. Schedule the following from the deployment
directory (for example hourly), and alert on a nonzero exit:

```sh
docker compose exec -T app contitext maintenance --local-operator
```

Scripts parsing stdout must append `--json`. New stacks use 30-day trash and
7-day account cancellation defaults. See [lifecycle](project-lifecycle.md) for policy,
maintenance and identity-provider integration responsibilities.

For an agent on the same machine, generate its private stdio configuration with
[client-config](agent-installation.md), then use `contitext agents install
--config /absolute/client.json --target codex`. For another machine, start with
[remote self-hosting](remote-self-hosting.md) and [connections](connections.md).
Do not expose the owner-operated database or its raw credentials publicly.

## Existing server: preview, pause, apply

```sh
contitext server upgrade 0.12.0 --directory /absolute/contitext-server
```

Review the version and Compose project. Pause any external watchdog, maintenance
schedule and other writer. The tool stops its own Core and optional reader:

```sh
contitext server upgrade 0.12.0 --directory /absolute/contitext-server --apply --writers-stopped
```

Resume external schedules only after the receipt reports success. Reload clients'
MCP connections. No client installation, binding or pending write is redirected.

No target selects a current-series patch; `latest` explicitly requests the latest
stable version. Targets must be published, non-yanked stable releases. Preview
reads configuration, running version and public PyPI release metadata; it does
not pull images, stop services or write deployment files.

The tool supports upgrades from Core 0.10.0 or later to Core 0.12.0 or later,
and one local Compose project with `app`, `postgres`, and optional
`reader`, an internal PostgreSQL service, and Core using that database's owner.
It preserves project name, PostgreSQL image/volume, instance UUID, credentials,
connections and data. It writes a managed `compose.override.yaml` with the pinned
Core image. Existing custom overrides, external databases, multiple replicas,
additional services and separate runtime/operator roles are refused **before
stopping services**. Use the [advanced upgrade guide](upgrading-to-0.12.md) for
these deployments; it includes refreshing runtime grants after migration.
PostgreSQL major upgrades are a separate operator task.

The execution sequence is:

1. Lock the operation and verify the pulled image/version.
2. Stop Core/reader, set the existing writer fence if configured, and reject
   remaining database sessions.
3. Save a mode-0600 PostgreSQL dump and normalized integrity inventory.
4. Restore into a disposable database on an internal Docker network with no
   published ports. Verify integrity, migrate that copy, then compare again.
5. Recheck the original data, migrate it, and verify the same inventory.
6. Start the pinned Core image; check readiness, running version and doctor.

The receipt and backup are under `.contitext-upgrades/`. Database dumps do not
include configuration, bind-mounted data, or erasure keys. The tool saves a private
resolved Compose configuration; retain your original deployment directory and
back up external files separately. Rehearsal credentials and database data remain
private. This tool does not enforce backup retention or copy backups off-machine.

An interrupted or failed upgrade leaves `in-progress.json` and `RECOVERY.txt`.
No automatic downgrade occurs. After migration begins, never start the previous
image against the modified database. Repair forward, or restore the backup into
a **new** volume with the previous configuration, keeping the failed volume for
inspection. If failure occurred before migration, the receipt explains how to
restart the original deployment. Clear the stop marker only after verified
recovery. A restart failure stops Core again and retains the fence when available.

The tool's lock cannot stop an external orchestrator. `--writers-stopped` is an
operator attestation, not a universal writer fence. Keep other writers and
supervisors paused until completion or recovery. The tool never silently deletes
production volumes or restores over them.

## Test the candidate without upgrading clients

From a checked-out candidate with its Python dependencies installed:

```sh
python scripts/contitext-server.py upgrade 0.12.0 --directory /absolute/server
```

This previews only. Review the candidate before using `--apply`. Testing it does
not require publishing 0.12.1 or replacing an existing client executable.

When the tool is published, an operator can run it in its own temporary Python
installation without upgrading the server's Python environment first:

```sh
uvx --from contitext contitext server upgrade 0.12.0 --directory /absolute/server
```

That example requires the future 0.12.1 publication; it is not available from
PyPI today. For candidate review, use the checked-out script above. Client and
server versions need not be identical for this operator operation.
