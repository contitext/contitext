# Task: public repository cleanup before inviting users

Do this after Core 0.11.0 is published. Every item is documentation, repository
settings or GitHub housekeeping. **No code change and no release is needed.**
Merge documentation changes to `main` in one PR (or a few small ones).

## 1. Rewrite the README opening

The first screen is currently a sequence of version notes (0.10.3, 0.10.4, 0.11,
0.10.1, 0.10.2). New visitors need to understand the product and start in a minute.

Replace everything above the first technical section with:

1. Name and one-line description: **Project continuity for AI agents.**
2. Two or three sentences on what it does: agents record decisions, checkpoints
   and handoffs; another agent, session or machine continues from them.
3. A short example conversation:
   ```
   contitext: use team/launch
   ... work ...
   contitext: handoff
   ```
   then, in another agent: `contitext: status` showing the handoff.
4. **Get started**, two paths with equal capability:
   - **Contitext Cloud** (official hosting, invitation beta): apply at
     contitext.com, then `contitext connection add contitext-cloud --preset contitext-cloud`.
   - **Self-host**: install with Homebrew, pip or the OCI image; link to the
     self-hosting guide.
5. **Common chat commands**: `list`, `use`, `status`, `checkpoint`, `handoff`,
   `search`, with one line each.
6. **Connections**: one paragraph and link to `docs/connections.md`.
7. Links: documentation index, CHANGELOG, security policy, license (Apache-2.0).

Move all version-specific notes from the README into `CHANGELOG.md` and the
upgrade guides; the README states only the current stable version and links to
the CHANGELOG. Remove the phrase "a small, self-hosted Python service" as the
primary description, since official hosting now exists; self-hosting remains a
first-class option.

Use neutral connection names in all examples: `personal`, `work`, `team`, and
`contitext-cloud` for the official service. Do not use `private` or `hosted` as
example names anywhere in `README.md` or `docs/`.

## 2. Correct stale identity-erasure statements

Identity erasure shipped in 0.10 (`src/contitext/erasure.py`, `OperatorV1`). These
statements still say it does not exist or is a future follow-up:

- `docs/hosting-lifecycle.md`, section "Suspension and purge": the paragraph
  beginning "Workspace purge is not complete account or principal erasure",
  which says Core 0.9.0 has no identity-erasure operation and that it is "targeted
  as a separate 0.10 follow-up". Rewrite it: workspace purge alone is not account
  erasure; since 0.10, operators use the identity-erasure operation (link its
  documentation) after purging or transferring the principal's workspaces.
- `docs/roadmap.md`: "The 0.10 plan retains the complete identity-erasure
  follow-up". State that 0.10 delivered identity erasure.

Then search the documentation for other outdated "follow-up", "planned" or
"not yet" statements about features that have shipped:

```sh
git grep -n -i -E 'follow-up|targeted|not yet|will be added|planned for' -- README.md docs/
```

Leave historical records (`docs/acceptance-*.md`, `docs/upgrading-to-*.md`,
released CHANGELOG entries, older `docs/v0.*-plan.md`) unchanged; they describe the
state at that time. Add one line at the top of each older plan:
`Historical plan. See the roadmap for current status.`

## 3. Roadmap

Update `docs/roadmap.md`: 0.11 delivered, 0.12 planned (link `docs/v0.12-plan.md`),
and the maintenance-mode policy after 0.12.

## 4. Issues

- Close **#6** "0.8.0 self-hosted release readiness" — superseded; 0.8.0 shipped.
- Close **#69** after 0.11.0 is published, linking the release.
- **#29** "Consider terminal punctuation tolerance for chat command names" —
  keep open and add it to the 0.12 milestone; it is in the 0.12 plan.
- **#30** "Follow up on strict command handling in authenticated agent chat" —
  read it against current behavior. If 0.10/0.11 already resolved it, close it
  with the commit or document reference. Otherwise add it to the 0.12 plan or
  close it with a recorded reason. Do not leave it unassigned.
- Create a **0.12.0** milestone and a tracking issue linking the 0.12 plan.

## 5. Branches

The repository has 33 remote branches. Delete every branch whose pull request has
been merged or closed. Keep `main`, plus any branch with an open pull request
(currently those of #70 and #71 until they are merged or closed).

Expected deletions after 0.11.0 is merged, if their PRs are closed:

```
codex/checkpoint-hooks codex/client-coverage codex/context-assembly
codex/hook-diagnostics codex/native-command-hooks codex/native-plugin-adapters
codex/plan-09-core codex/project-management codex/project-resolution
codex/reader-onboarding-071 codex/release-0.8.0 codex/release-0.8.1
codex/release-0.8.2 codex/self-hosting-completion codex/session-start
codex/upgrade-0104 docs/collaboration-roadmap docs/reader-link-behavior
feat/authenticated-audit feat/authorized-sharing feat/collaboration-actors
feat/connection-usability feat/conversation-routing feat/identity-erasure
feat/named-connections feat/project-portability feat/public-homepage
feat/remote-sharing-cli fix/0.10.2-public-version release/0.10.0
release/0.10.2 test/0.10-integration
```

Verify each against its PR state before deleting; do not delete a branch that holds
unmerged work without asking the owner. Tags are not affected.

In repository settings, enable **Automatically delete head branches** so merged
branches are removed from now on.

## 6. Repository settings and community files

- Add `.github/dependabot.yml`: weekly updates for `pip` (pyproject), `npm`
  (`npm/`), `github-actions` and the Dockerfiles, grouped into one PR per ecosystem.
- Add issue templates under `.github/ISSUE_TEMPLATE/`: bug report (version, install
  method, host, connection type: self-hosted or Contitext Cloud, steps, expected
  and actual), feature request, and a `config.yml` that links security reports to
  `SECURITY.md` and Contitext Cloud account questions to support@contitext.org.
- Check `SECURITY.md` names a working reporting route and the supported versions
  (current minor only).
- Repository "About": description "Project continuity for AI agents", website
  `https://contitext.com`, topics (`mcp`, `ai-agents`, `context`, `model-context-protocol`,
  `postgresql`, `codex`, `claude-code`).
- Organization profile (`contitext/.github`, `profile/README.md`): short project
  description, links to the repository and contitext.com, and
  "Created and maintained by Jessy Wang".

## 7. Website link check

`contitext.com` should link to the GitHub repository at `github.com/contitext/contitext`
(not `jessysw/contitext`) and to the Contitext Cloud beta application page. The
website lives outside this repository; report any mismatch to the owner.

## Done when

- README first screen matches section 1 and contains no version history.
- `git grep` for the stale erasure statements returns nothing.
- Only `main` and branches with open PRs remain; auto-delete is enabled.
- #6 closed; #29 and #30 resolved or assigned; 0.12 milestone exists.
- Dependabot and issue templates are on `main`.
