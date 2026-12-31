# Releasing

Upgrading must never ask anyone to connect again: people upgrade the CLI, a
server operator pulls the new image, and every agent already connected keeps
working. So a release keeps these unchanged:

- **Tokens.** Their format and how the server hashes them. Tokens do not expire;
  only revoking one ends it.
- **`/v1` and the MCP tools.** Routes, tool names and parameters are only added
  to, never renamed or removed. A change that cannot be additive is a new
  version (`/v2`) served next to the old one.
- **The database.** `contitext server run` brings the schema up to date when it
  starts; a migration never drops data a previous version wrote.

Before tagging, check the previous release against the new server: start the new
server on a scratch database, then with the previous CLI
(`uvx contitext==PREVIOUS`) sign in, create a project, `use` it, `record`,
`handoff` and `status`. If any step fails, the release breaks compatibility and
does not ship.

## Steps

1. Set the version in `src/contitext/__init__.py`, `server.json` and the image in
   `compose.yaml`, merge to `main`.
2. Tag and push: `git tag vX.Y.Z && git push origin vX.Y.Z`.
3. Approve the `oci` environment when the GHCR job asks.
4. Create the GitHub Release: `gh release create vX.Y.Z --generate-notes`.

The `publish` workflow (its file name is what PyPI trusts) then tests the tagged code and publishes:

| Channel | What | For |
| --- | --- | --- |
| PyPI `contitext` | the CLI and the server | `pipx install contitext` |
| `ghcr.io/contitext/contitext:X.Y.Z` (and `latest`) | the server image, amd64 and arm64 | self-hosting, Contitext Cloud |
| MCP Registry `io.github.contitext/contitext` | the Contitext Cloud remote endpoint | agents that install MCP servers from the registry |

Secrets and settings the workflows rely on:

- `pypi` environment with PyPI trusted publishing;
- `oci` environment for GHCR.

## The plugin

`plugins/contitext` is not part of a release: people get it from the `main` branch as
soon as a change is merged. Raise `version` in both of its `plugin.json` files with every
change, or installed copies are not updated.
