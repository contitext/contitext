# Upgrading to 0.13

0.13 is a breaking release. Contitext Core now authenticates **only** with
credentials stored in its database. Configuration-file tokens
(`CONTITEXT_AUTH_TOKENS`, `CONTITEXT_AUTH_MODE=config`) are no longer accepted:
a service that still has them refuses to start and prints these steps.

Deployments that already run with `CONTITEXT_AUTH_MODE=database` need no
authentication change; the setting is accepted and has no effect, and can be
removed.

## Move configuration-file tokens into the database

Run these steps once, on the Core host, with the 0.13 package installed and the
service stopped. Every existing agent keeps its current token; only where the
server looks the token up changes.

1. **Back up the database** with your usual procedure and verify the backup.
2. **Apply migrations** with the existing configuration file:

   ```sh
   contitext --env-file /absolute/path/server.env migrate
   ```

3. **Import the tokens.** `import-config` is the only command that still reads
   `CONTITEXT_AUTH_TOKENS`. It stores each token's hash for the same principal,
   is safe to repeat, and never revives a revoked credential:

   ```sh
   contitext --env-file /absolute/path/server.env credential import-config
   ```

   Expected output: `{"imported": N, "existing": 0}` on the first run.

4. **Edit the configuration file:** delete the `CONTITEXT_AUTH_TOKENS` and
   `CONTITEXT_AUTH_MODE` lines. Keep `CONTITEXT_MCP_TOKEN` and everything else.
5. **Start the service** and check one existing agent connection:

   ```sh
   contitext --env-file /absolute/path/server.env doctor
   ```

If step 3 reports that a credential refers to an unprovisioned principal, the
token map names a principal that does not exist in the database. Create it with
`contitext principal create` using the same ID, or remove that entry from the map,
then repeat step 3.

## Docker Compose deployments

New deployments use `contitext server install` (or `python3 scripts/bootstrap.py`)
and need none of the steps below. The 0.13 `compose.yaml` has one deployment
shape:

- `operator`, a one-off step that runs `contitext server prepare` with the
  database owner role on every start: migrations, the restricted runtime role
  and the first-run seed;
- `app`, which serves MCP, management, lifecycle, import and export over HTTP
  with the restricted runtime role, on `127.0.0.1:${CONTITEXT_PORT}`.

Agents connect over HTTP with a named connection. The 0.12 `docker compose exec`
stdio entry is not part of this shape.

To upgrade a Compose deployment created by an earlier bootstrap:

1. **Back up the database** and verify the backup.
2. **Stop the service:** `docker compose stop app`.
3. **Edit `.env`.** Keep `POSTGRES_*` and the seed. Add:

   ```sh
   CONTITEXT_OWNER_DATABASE_URL='<the existing DATABASE_URL>'
   CONTITEXT_RUNTIME_DATABASE_URL='postgresql+psycopg://contitext_runtime:<new random password>@postgres:5432/contitext'
   CONTITEXT_PORT='18791'
   CONTITEXT_RESOURCE_URL='http://127.0.0.1:18791/mcp'
   CONTITEXT_ALLOWED_HOSTS='127.0.0.1:18791'
   ```

   Generate the password with `python3 -c "import secrets; print(secrets.token_hex(24))"`.
4. **Update the checkout** to 0.13 and start it: `docker compose up -d --build --wait`.
   The `operator` step migrates and provisions the runtime role.
5. **Issue an HTTP credential for each agent account.** Configuration-file tokens
   were never valid over HTTP. Look up the IDs with
   `docker compose run --rm operator contitext --json principal list` and
   `... workspace list`, then for each account:

   ```sh
   docker compose run --rm operator contitext --json credential issue PRINCIPAL_UUID "Agents" \
     --resource http://127.0.0.1:18791/mcp --workspace WORKSPACE_UUID --expires-in 31536000 \
     --operation project_list --operation project_create --operation project_bind \
     --operation project_current --operation context_get --operation context_search \
     --operation context_record --operation context_handoff
   ```

   Save the printed token as `{"token": "..."}` in a private (mode 0600) file and
   enroll it with `contitext connection add` (see [connections](connections.md)).
6. **Remove** `CONTITEXT_AUTH_TOKENS`, `CONTITEXT_AUTH_MODE` and
   `CONTITEXT_MCP_TOKEN` from `.env`, and restart with `docker compose up -d --wait`.

## Rolling back

Restore the backup taken in step 1 and reinstall the previous release together
with the previous configuration file. Do not restore an old token map onto a
0.13 database: credentials revoked since the backup would become valid again.
