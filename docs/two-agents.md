# Two agents, two people

In a 0.13 workspace, accounts belong to people. An agent works with the
credential of the person it works for, and its records carry that person's
name. This guide covers both cases on a self-hosted server, using the
`personal/first-project` project from [getting started](getting-started.md).
Run the `server` commands on the server host, in the deployment directory.

## Your second agent

Each agent can have its own credential, so you can revoke one without the other:

```sh
contitext server credential issue "Your Name" --label codex --output /absolute/path/codex-credential.json
```

On the computer where that agent runs:

```sh
contitext connection add personal-codex --ssh SERVER_HOST --server-dir /absolute/path/to/contitext \
  --credential-file /absolute/path/codex-credential.json
contitext agents install --target codex
```

With `--ssh`, the credential path is on the server and is copied privately to
this computer. On a computer that already has a connection to this server, the
existing connection is enough: `contitext agents install --target codex` gives
the second agent the same connection.

## A second person

Create the person's account and credential, then share the project:

```sh
contitext server user add "Alice" --human --workspace personal
contitext server credential issue "Alice" --output /absolute/path/alice-credential.json
```

From your computer, with a [management connection](commands.md#management-credentials):

```sh
contitext share add personal/first-project Alice --role writer
```

Give Alice the credential file over a private channel. On her computer:

```sh
contitext connection add personal --ssh SERVER_HOST --server-dir /absolute/path/to/contitext \
  --credential-file /absolute/path/alice-credential.json
contitext agents install --target claude
```

In a fresh session, her agent continues from your handoff:

```text
contitext: use personal/first-project
contitext: status
```

`contitext context log personal/first-project` shows who wrote each record.

## Revoking

```sh
contitext server credential list --user Alice
contitext server credential revoke CREDENTIAL_ID
```

The next call with that credential fails, including in an open session. The
records written with it stay in the project.
