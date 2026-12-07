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

## Docker Compose quick-start deployments

For a deployment created with `scripts/bootstrap.py` and `compose.yaml`, run the
same steps inside the application container:

```sh
docker compose stop app
docker compose run --rm app contitext credential import-config
# edit .env: remove CONTITEXT_AUTH_TOKENS (and CONTITEXT_AUTH_MODE if present)
docker compose up -d --wait
docker compose exec -T app contitext doctor
```

New deployments created by the 0.13 bootstrap provision their first credential
in the database directly; only its hash is stored in the seed.

## Rolling back

Restore the backup taken in step 1 and reinstall the previous release together
with the previous configuration file. Do not restore an old token map onto a
0.13 database: credentials revoked since the backup would become valid again.
