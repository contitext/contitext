# Retired npm launcher

This installation channel is retired. It runs an old alpha launcher pinned to
Core 0.8.4 and does not provide the current Contitext behavior. Do not use it for
new installations. The published artifacts are retained for reproducibility.

Install the supported client with `brew install jessysw/tap/contitext` or
`uv tool install contitext`. See [installation and upgrade entry points](../docs/setup.md).
Remove the old launcher with `npm uninstall -g contitext` after installing and
verifying the replacement. Check `type -a contitext` for older wrappers; do not
replace an unrelated server wrapper accidentally.

Maintainers: deprecate every published npm version; do not publish another
launcher. The registry warning is separate from this source documentation:

```sh
npm deprecate 'contitext@*' 'This legacy launcher is retired. Install with Homebrew or Python tooling: https://github.com/contitext/contitext/blob/main/docs/installation.md'
```

## Historical implementation

# Contitext for npm

**Project continuity for AI agents.** Run the official Contitext Python CLI and
stdio MCP server from an npm entry point.

This is the first **alpha npm launcher**, version `0.8.4-alpha.1`. It runs the
published Python package `contitext==0.8.4`; it is not a JavaScript reimplementation
or a hosted service. The underlying CLI reports Python package version `0.8.4`.

## Requirements

- Node.js 20 or newer on macOS or Linux.
- [uv](https://docs.astral.sh/uv/getting-started/installation/) installed, with
  `uvx` on the process's `PATH` (including the MCP client's environment).
- For service/MCP operations: a configured PostgreSQL 16+ deployment, migrations,
  and credentials. `--help` and `--version` do not require a database.

When invoked, the launcher runs:

```sh
uvx --python 3.12 --from contitext==0.8.4 contitext <your arguments>
```

On first invocation, uv may download Python 3.12, Contitext and its dependencies
into its isolated cache. Follow uv's network/cache configuration for offline use.
The npm package has no runtime npm dependencies or install scripts. Installing it
does not start services or change your existing Contitext deployment.

## Use

```sh
npx contitext@alpha --help
npx contitext@alpha --version
```

For reproducible use, replace `@alpha` with `@0.8.4-alpha.1`.
If you already installed the Python/Homebrew `contitext` executable, prefer `npx`
over a global npm installation to avoid competing executables on `PATH`.

After completing the [official setup](https://github.com/contitext/contitext/blob/main/docs/installation.md):

```sh
npx contitext@alpha --env-file /absolute/private.env doctor
npx contitext@alpha --env-file /absolute/private.env mcp
```

The launcher forwards arguments without a shell and preserves the current
working directory, environment, standard streams, exit status and shutdown
signals. It prints no banner on stdout, preserving the MCP stdio channel.

## MCP configuration

For a client that accepts this configuration shape:

```json
{
  "mcpServers": {
    "contitext": {
      "command": "npx",
      "args": ["--yes", "contitext@0.8.4-alpha.1", "--env-file", "/absolute/private.env", "mcp"]
    }
  }
}
```

Keep the private environment file outside version control. Use the
[Registry setup guide](https://github.com/contitext/contitext/blob/main/docs/mcp-registry.md)
for required configuration. Installing this launcher does not create a database,
seed a project, bind a conversation, or install client hooks.

Chat instructions still use `contitext: <command>`; terminal arguments use the
Python CLI syntax. See the [command reference](https://github.com/contitext/contitext/blob/main/docs/commands.md).

## Development and publication

From this directory, run `npm test`, then `npm pack --dry-run` to inspect the
allowlisted package contents. CI tests the packed, installed launcher against the
published Python release. The repository's Python version and release process are
independent of this alpha npm package.

After review and successful checks, publish the tested tarball with an absolute
path: `npm publish /absolute/path/contitext-0.8.4-alpha.1.tgz --access public --tag alpha`.
Then verify registry metadata and install the exact version in a fresh directory.
