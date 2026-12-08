# Installation

Contitext has two parts:

- **The `contitext` CLI** on each computer where you run agents. It holds your
  connections, installs agent settings and runs the local connector that agents
  talk to.
- **A server**, which stores projects. Use [Contitext Cloud](connections.md#connect-to-contitext-cloud)
  or run your own. Every server is reached over HTTP: Contitext Cloud at its
  HTTPS address, your own server through an SSH tunnel or your own HTTPS front end.

A self-hosted server runs in one shape only: Docker Compose, built from a release
checkout, with PostgreSQL 18 included. You do not install or manage PostgreSQL
separately, and no LLM API key is needed.

## Install the CLI

Use one of these. Standard CPython 3.11–3.14 is supported.

| Method | Command |
| --- | --- |
| Python package | `python3 -m pip install contitext` in a virtual environment, or `pipx install contitext` |
| Homebrew (Apple Silicon macOS, x86-64 Linux) | `brew install jessysw/tap/contitext`; see the [Homebrew guide](homebrew.md) |

For a reproducible setup, pin the version, for example `contitext==0.13.0`.
Check the installation:

```sh
contitext --version
contitext setup
```

`contitext setup` shows what this computer has and the next command to run.
Later, upgrade the CLI with `contitext upgrade`; see [upgrading](upgrading.md).

## Connect to a server

- **Contitext Cloud:** follow [connect to Contitext Cloud](connections.md#connect-to-contitext-cloud).
- **A server someone else runs:** they give you a credential file and either an
  SSH host and deployment directory or an HTTPS address. See
  [connection add](commands.md#connection-add).
- **Your own server:** install it first, below.

Then install the agent settings for each agent you use, and reload the agent:

```sh
contitext agents install --target claude
```

See [agent installation](agent-installation.md) for the other agents.

## Run your own server

Requires Docker with Compose, Git and the CLI above on the server host.

```sh
git clone --branch v0.13.0 --depth 1 https://github.com/contitext/contitext.git
cd contitext
contitext server install --user "Your Name"
```

Without the CLI on the server, `python3 scripts/bootstrap.py --user "Your Name"`
does the same with no dependencies.

Before you run it, check two things the install cannot change afterwards:

- **The port.** The service listens on `127.0.0.1:18791`. If something on the
  host already uses that port, add `--port`, for example `--port 18801`.
- **The directory name.** Compose names the deployment after the checkout
  directory (`contitext` above). If another deployment on this host already
  uses that name, clone into a directory with another name.

The install checks both and stops before writing anything. If the first start
fails for another reason, it removes what it created, so you can fix the
problem and run the same command again.

The install writes a private configuration, creates your account, a `personal`
workspace and a `personal/welcome` project, issues you an agent credential and
starts PostgreSQL 18 and the service. The service listens on
`127.0.0.1:18791` only; PostgreSQL has no published port. The summary ends with
the `contitext connection add` command that connects this computer, and the
deployment directory that other computers need to connect over SSH.

To serve other computers without SSH, put an HTTPS front end in front of the
service and install with `--url https://your.host/mcp`.

[Getting started](getting-started.md) continues with a first project and a
handoff between agents. [Self-hosting](self-hosting.md) covers accounts,
credentials, backups and upgrades.

## Upgrading from 0.12

0.13 servers run only in the Compose shape above, accept only credentials stored
in the database and are reached only over HTTP. A 0.12 deployment, including one
on your own PostgreSQL, moves by backup and restore. Follow
[upgrading to 0.13](upgrading-to-0.13.md).
