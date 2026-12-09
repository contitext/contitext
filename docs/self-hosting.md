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

Then, on each computer:

```sh
contitext connection add home --url https://contitext.example.com \
  --token-file context.token --manage-token-file manage.token --default
contitext agents install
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
contitext project export my-project -o my-project.jsonl
contitext project import my-project.jsonl --connection other-server
```

An import keeps every entry's id, author and time.
