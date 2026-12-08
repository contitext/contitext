# Homebrew installation and upgrades

Homebrew installs the `contitext` CLI on a computer that runs agents: the same
CLI as the PyPI package. No Homebrew account is required. This is a
project-maintained tap, not a Homebrew/core formula.

## Install

```sh
brew install jessysw/tap/contitext
"$(brew --prefix)/opt/contitext/bin/contitext" --version
brew test contitext
```

Homebrew supplies an isolated Python 3.14 environment and builds checksummed,
pinned dependencies. The initial build can take ten minutes or more. Do not install
extra Python packages into the formula's environment.

Installation does not start a service, create credentials or change agent
settings. The formula's `libpq` dependency is a PostgreSQL client library used
by the package, not a database server. A server runs in Docker Compose or on
Contitext Cloud; see [installation](installation.md).

If another `contitext` executable already exists, inspect `command -v contitext`.
Homebrew does not replace executables outside its prefix.

## Platform coverage

Release acceptance covers Apple Silicon macOS and x86-64 Linux. Intel macOS
Homebrew installation is not validated: Homebrew has stopped building new Intel
bottles, and dependency compilation can take substantially longer. Use the
[Python package](installation.md#install-the-cli) on Intel Macs.
See [Homebrew support tiers](https://docs.brew.sh/Support-Tiers). Linux ARM64
dependencies are resolved by the generator, but installation is not yet validated.

## Connect agents

Add a connection and install agent settings as in [installation](installation.md#connect-to-a-server):

```sh
contitext connection add …
contitext agents install --target claude
```

Agent settings and hooks generated from the linked Homebrew installation use its
stable `opt/contitext` path, so they follow formula upgrades. Do not replace it
with a versioned Cellar path. After changing installation method, run
`contitext agents install` again.

## Upgrade and uninstall

```sh
brew update
brew upgrade contitext
"$(brew --prefix)/opt/contitext/bin/contitext" --version
contitext agents install
```

Reload agents after an upgrade. A Homebrew upgrade changes only this computer's
CLI; it never upgrades a server.

```sh
brew uninstall contitext
```

Uninstall removes the package. It does not delete private configuration,
credentials, connections or agent settings. Remove agent settings first with
`contitext agents remove --target …` if you no longer use Contitext.

## Release automation and verification

A stable PyPI release triggers a formula update PR in
[jessysw/homebrew-tap](https://github.com/jessysw/homebrew-tap). The generator resolves
macOS/Linux dependencies for Python 3.14, pins source URLs and SHA256 hashes, and
uses system `libpq` with the source-built Psycopg driver. The tap checks macOS
Apple Silicon and x86-64 Linux before merging automated formula updates.
Candidate CI resolves dependencies from the built candidate's `PKG-INFO`,
independently of the published upgrade baseline, so new dependency bounds are
tested before publication. Published formulas continue to use versioned PyPI
metadata and checksummed public source archives.

The release job uses `HOMEBREW_TAP_TOKEN`: a fine-grained GitHub token owned by
the owner of `jessysw/homebrew-tap`, limited to **homebrew-tap**, with
**Contents: read/write** and **Pull requests: read/write**. Store it only as an Actions secret in the source
repository. The default repository-scoped `GITHUB_TOKEN` cannot push to the tap.
Rotate the token before expiry; no admin, workflows or organization permission
is needed. Dependency resolution runs before the token is supplied to the push
step. The tap's merge workflow never executes pull-request code with write access.

If a release update fails after PyPI publication, do not overwrite the published
package or tag. Fix the packaging problem and rerun **Update Homebrew tap** with
the existing stable version. A PR whose checks fail remains open for investigation.

CI uses disposable PostgreSQL and synthetic projects. It checks CLI startup,
real MCP initialization/write/read, all eight adapter command contracts, previous
formula upgrade when available, preservation of private files and context, and
uninstall. These are package/adapter tests; they do not claim interactive validation
inside all eight agent applications. Platform results must be reported separately
in the release acceptance record.
