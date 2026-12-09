# Releasing

1. Set the version in `src/contitext/__init__.py` and `server.json`, merge to `main`.
2. Tag and push: `git tag vX.Y.Z && git push origin vX.Y.Z`.

The `publish` workflow (its file name is what PyPI trusts) then tests the tagged code and publishes:

| Channel | What | For |
| --- | --- | --- |
| PyPI `contitext` | the CLI and the server | `pipx install contitext` |
| `ghcr.io/contitext/contitext:X.Y.Z` (and `latest`) | the server image, amd64 and arm64 | self-hosting, Contitext Cloud |
| MCP Registry `io.github.contitext/contitext` | the Contitext Cloud remote endpoint | agents that install MCP servers from the registry |

Homebrew is not part of each release. When a release has proven stable, run the
**homebrew** workflow by hand with its version; it opens a pull request on
`jessysw/homebrew-tap`.

Secrets and settings the workflows rely on:

- `pypi` environment with PyPI trusted publishing;
- `oci` environment for GHCR;
- `HOMEBREW_TAP_TOKEN` for the tap pull request.
