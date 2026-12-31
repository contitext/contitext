# Self-hosting

A Contitext server is the `contitext` package or the
`ghcr.io/contitext/contitext` image, with PostgreSQL 16 or newer. It serves MCP
at `/mcp` and the HTTP API at `/v1`, both with bearer tokens. Put it behind
HTTPS for anything other than localhost.

## With Docker Compose

`compose.yaml` in this repository runs PostgreSQL and the server on
`127.0.0.1:8000`. Set a database password first:

```sh
export POSTGRES_PASSWORD=$(openssl rand -hex 16)
docker compose up -d
```

Create the first user and their tokens:

```sh
docker compose exec server contitext server init --user alice --name "Alice" --token-dir /tmp/tokens
docker compose cp server:/tmp/tokens ./tokens && docker compose exec server rm -r /tmp/tokens
```

This writes three tokens:

| Token | Used for |
| --- | --- |
| `context.token` | agents |
| `manage.token` | yourself, in the terminal |
| `admin.token` | user administration |

## Connect agents and terminals

A self-hosted server has no browser sign-in (Contitext Cloud's panel provides
that), so agents and terminals use these tokens. Replace
`https://contitext.example.com` with your server's address. On each computer:

```sh
contitext login https://contitext.example.com --token-file manage.token
claude mcp add --transport http --scope user contitext https://contitext.example.com/mcp \
  --header "Authorization: Bearer $(cat context.token)"
codex mcp add contitext --url https://contitext.example.com/mcp --bearer-token-env-var CONTITEXT_TOKEN
hermes mcp add contitext --url https://contitext.example.com/mcp --auth header
```

For Codex, set `CONTITEXT_TOKEN` to the context token in the environment it
starts in. Hermes asks for the context token.

To add browser sign-in, run the server behind an OAuth 2.1 authorization server
that issues Contitext tokens, and set `CONTITEXT_PUBLIC_URL` (this server's
address) and `CONTITEXT_AUTHORIZATION_SERVER` (the sign-in service). The server
then tells agents where to sign in ([RFC 9728](https://www.rfc-editor.org/rfc/rfc9728)).

## Limits and suspending an account

If people you do not know well can sign up, limit what one account can hold. Set
these in the server's environment; unset or 0 means no limit:

| Variable | Limits |
| --- | --- |
| `CONTITEXT_MAX_PROJECTS` | projects an account owns, including archived ones and the trash |
| `CONTITEXT_MAX_STORAGE_MB` | what the entries in those projects take up together |

To stop an account without deleting anything, and to let it continue:

```sh
contitext server user suspend HANDLE
contitext server user resume HANDLE
```

## Without Docker

```sh
pipx install contitext
export DATABASE_URL=postgresql+psycopg://contitext:PASSWORD@localhost/contitext
contitext server init --user alice --name "Alice" --token-dir ./tokens
contitext server run --host 127.0.0.1 --port 8000
```

`server run` brings the database schema up to date before it starts.

## Administration

All of these need `DATABASE_URL`:

```sh
contitext server user add "Bob" --user bob [--email bob@example.com] [--admin]
contitext server user list
contitext server user delete bob --yes
contitext server token issue bob --name laptop --scope context --output bob.token
contitext server token list
contitext server token revoke TOKEN_ID
contitext server purge     # erase projects whose 30 days in the trash are over (the server also does this hourly)
```

Users can then create more tokens for themselves with `contitext token create`.

## Backups

Back up the PostgreSQL database (for example with `pg_dump`). Each project can
also be exported to a JSON Lines file and imported elsewhere:

```sh
contitext export my-project -o my-project.jsonl
contitext import my-project.jsonl --connection other-server
```

An import keeps every entry's id, author and time.

## Go back to an older version

The server upgrades its database when it starts, and an older server does not
start on a newer database. To go back from 0.22 to 0.21, stop the server,
undo that upgrade with the 0.22 image, then start the 0.21 image:

```bash
docker compose stop server
docker compose run --rm --no-deps --entrypoint python server -c '
import os
from alembic import command
from contitext.db import _alembic
command.downgrade(_alembic(os.environ["DATABASE_URL"]), "0003_invitations")'
```

This removes only what search needs, which the next upgrade makes again. To go
on to 0.20.2, use `"0002_suspended_users"` instead; that also removes invitations
not used yet.
