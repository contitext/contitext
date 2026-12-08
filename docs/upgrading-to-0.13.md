# Upgrading to 0.13

0.13 is a breaking release for servers. A 0.13 server:

- accepts only credentials stored in its database. Configuration-file tokens
  (`CONTITEXT_AUTH_TOKENS`) are refused at startup;
- runs as one Docker Compose shape built from a source checkout, with
  PostgreSQL 18 and a restricted runtime database role;
- is reached over HTTP: through an SSH tunnel that the connection opens for
  you, or at an HTTPS address. The 0.12 SSH stdio entry is gone.

The database schema is the same as 0.12. Your projects, history, accounts and
the server's identity carry over unchanged. Upgrading means moving the data
into a new 0.13 deployment, then reconnecting each computer.

This guide was rehearsed on a copy of a real 0.12 deployment: the one the 0.11
and 0.12 installer creates under `~/.local/share/contitext/service`. That copy
had config-file tokens, an SSH stdio entry, PostgreSQL 18 and 12 projects.

## On the server

Plan about 15 minutes; the first build takes most of it. Agents cannot write
from the moment you stop the old service until you reconnect them.

1. **Install the 0.13 CLI.** The 0.12 `contitext upgrade` refuses to cross to
   0.13 on a server, by design. Install it next to the old one:

   ```sh
   python3 -m venv ~/.local/share/contitext/client-0.13.0
   ~/.local/share/contitext/client-0.13.0/bin/python -m pip install contitext==0.13.0
   ln -sfn client-0.13.0 ~/.local/share/contitext/client-current
   contitext --version
   ```

   The last line should print `0.13.0`. If `contitext` was installed another
   way (`pip`, `pipx`, Homebrew), upgrade it with that tool instead.

2. **Stop the old service and back it up.** Run this in the old deployment
   directory, `~/.local/share/contitext/service` for the 0.11/0.12 installer:

   ```sh
   cd ~/.local/share/contitext/service
   docker compose stop app reader
   contitext server backup
   ```

   The backup is a private file under `backups/`. The command prints its path
   and the next step.

3. **Get the 0.13 source** in a new directory, for example:

   ```sh
   git clone --branch v0.13.0 --depth 1 https://github.com/contitext/contitext ~/contitext-server
   cd ~/contitext-server
   ```

4. **Create the 0.13 deployment from the backup**, with the path that step 2
   printed:

   ```sh
   contitext server install --restore BACKUP_FILE
   ```

   It prints your project count, the accounts it found and the server identity,
   which is the same as before. It then lists the next commands with your names
   and paths filled in. Run them in order. Typically:

   ```sh
   contitext server user classify "Your account" --human
   contitext server user add "Your account" --existing --workspace legacy --role owner
   contitext server workspace upgrade                 # preview
   contitext server workspace upgrade --confirm all
   contitext server credential issue "Your account" --output DIR/agent-credential.json
   ```

   - `classify`: accounts created before 0.13 are not marked as a person or an
     agent. Mark yours as a person.
   - `user add --existing --role owner`: many 0.12 workspaces have no owner.
     Make yourself the owner. The `workspace upgrade` preview says so if it is
     needed.
   - `workspace upgrade`: switches the workspace to collaboration permissions,
     so sharing and renaming work.
   - `credential issue`: gives you a 0.13 credential. Saved as
     `agent-credential.json` in the deployment directory (`DIR`), it is the
     default for SSH connections.

   The service listens on `127.0.0.1:18791`. Use `--port` for another port, or
   `--url https://…/mcp` behind an HTTPS front end.

5. **Check it:** `contitext server status`.

## On each computer that connects

1. **Upgrade the CLI:** `contitext upgrade latest`. On a computer that only
   connects to servers, add `--connector-only` if the command asks for it.
2. **Replace the old connection.** It used SSH stdio, which 0.13 does not have:

   ```sh
   contitext connection remove personal --confirm personal
   contitext connection add personal --ssh SERVER_HOST --server-dir DIR
   contitext project list
   ```

   - Use your connection's name in place of `personal`.
   - `DIR` is the full path of the 0.13 deployment directory on the server, as
     `server install` printed it.
   - The project list should show every project you had.
3. **Refresh agents:** `contitext agents install`, then reload or restart the
   agent apps. In each chat, choose the project again with
   `contitext: use PROJECT`.

## The old deployment

Leave it stopped until you are satisfied, then remove it: `docker compose down`
in its directory. This keeps its database volume. Keep the backup file.

## Rolling back

Start the old deployment again: `docker compose start app reader` in its
directory. Its data is as it was at the backup. Anything written to the 0.13
deployment since then is not in it. Reconnect the computers with a 0.12 CLI.

## Native deployments (your own PostgreSQL)

0.13 runs only in the Docker Compose shape. Back up your database with
`pg_dump -Fc`, then follow the server steps above from step 3, restoring that
backup. The restore accepts `pg_dump` custom-format and plain SQL files.
