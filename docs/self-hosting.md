# Self-hosting

A self-hosted Contitext server is one Docker Compose deployment built from a
release checkout: PostgreSQL 18, a one-off `operator` step that applies
migrations and database grants, and the service, which runs with a restricted
database role. It is reached over HTTP, the same way as Contitext Cloud. Run the
`contitext server …` commands below on the server host, in the deployment
directory or with `--directory DIR`.

## Install

Follow [installation](installation.md#run-your-own-server):

```sh
git clone --branch v0.13.0 --depth 1 https://github.com/contitext/contitext.git
cd contitext
contitext server install --user "Your Name"
contitext server status
```

Use `--port` when 18791 is taken on the host, and a checkout directory name that
no other deployment on the host uses: Compose names the deployment after it. The
install checks both before writing anything, and removes what it created if the
first start fails.

The deployment directory holds the private `.env`, your `agent-credential.json`
and `agent-connection.json`. Keep them out of Git and out of shared folders.
Data lives in the Compose volume `postgres18-data`; `docker compose down` keeps
it, `docker compose down -v` deletes it.

## Reaching the server

The service listens on `127.0.0.1:18791` (change it with `--port`). PostgreSQL
has no published port.

- **Over SSH**, for computers that can already `ssh` to the server:

  ```sh
  contitext connection add personal --ssh SERVER_HOST --server-dir /absolute/path/to/contitext
  ```

  The connection copies the credential over SSH and opens an SSH tunnel to the
  loopback service for each use. Nothing else is exposed on the network.

- **Over HTTPS**, behind your own front end (reverse proxy with TLS). Install or
  reinstall with `--url https://your.host/mcp`, issue each person a credential
  file, and connect with:

  ```sh
  contitext connection add work --url https://your.host/mcp --credential-file /absolute/path/credential.json
  ```

Do not publish port 18791 or PostgreSQL directly.

## People, agents and credentials

Every account and credential is stored in the database.

```sh
contitext server user add "Alice" --human --workspace personal
contitext server credential issue "Alice" --output /absolute/path/alice-credential.json
contitext server user list
contitext server credential list
contitext server credential revoke CREDENTIAL_ID
```

- `--human` marks a person. In 0.13 workspaces, credentials are issued to
  people; an agent uses the credential of the person it works for. Issue one
  credential per agent (`--label codex`) to revoke them separately.
- When the name is taken, `user add` shows that account and asks whether it is
  the same person (`--existing`) or someone new, who needs a distinguishing name.
- A credential file is written once, privately; the command never prints the
  token. Give it to its owner over a private channel.
- A person's agent credential is valid for one year. Revoke or rotate it at any
  time; the history it wrote is kept.

Sharing projects and renaming, archiving or deleting them is done from a
terminal with a **management credential**, which lasts at most 24 hours and is
never given to agents:

```sh
contitext server credential issue "Your Name" --management --output /absolute/path/admin.json
```

Then, on your computer, add it as a second connection and share:

```sh
contitext connection add personal-admin --ssh SERVER_HOST --server-dir DIR --credential-file DIR/admin.json --management
contitext share add personal/research Alice --role writer
```

See the [command reference](commands.md#share).

## Backups

```sh
contitext server backup
```

This writes a private `pg_dump` file under `backups/` in the deployment
directory and prints its path. Copy backups off the host. A backup contains
projects, history, accounts and credential hashes; the deployment's `.env` is not
in it.

To check a backup, or to move to another host, create a **new** deployment from
it in a separate checkout whose directory has a different name (Compose names a
deployment after its directory; the install refuses a name already in use). The
original is not touched:

```sh
contitext server install --restore /absolute/path/backups/FILE.dump --port 18792
```

The restored deployment keeps the server identity, so existing connections can
be pointed at it. `server upgrade` also takes a backup before it migrates.

## Upgrades

Within 0.13, check out the new release in the deployment directory and upgrade:

```sh
git fetch --tags
git checkout v0.13.1
contitext server upgrade --check
contitext server upgrade
```

`server upgrade` backs up the database, rebuilds from the checkout and applies
migrations. Then upgrade the CLI on each computer with `contitext upgrade` and
refresh agents with `contitext agents install`.

From 0.12, follow [upgrading to 0.13](upgrading-to-0.13.md).

## Maintenance

Trash expiry, account deletion and import expiry run as due tasks:

```sh
contitext server maintenance
```

Run it from your normal scheduler, for example daily.

## Reading copies

The optional `reader` service exports projects as Markdown for Obsidian or any
Markdown reader:

```sh
mkdir -p reader-vault
docker compose --profile reader up --build -d --wait
```

See [the reader guide](obsidian.md). Reading copies are rebuilt from the
database and are not a backup.

## Trust boundaries

Docker access on the server host, the `.env` file and the database are operator
capabilities: anyone with them can read or change all data. Give people and
agents credentials, never shell or database access. See [SECURITY.md](../SECURITY.md).
