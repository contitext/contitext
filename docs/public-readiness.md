# Public repository readiness

Prepared after the [0.11.0 release](https://github.com/contitext/contitext/releases/tag/v0.11.0).
Documentation and repository housekeeping do not publish another software release.

- The README now introduces the product, both deployment paths, common commands
  and connection selection before technical setup. Release behavior lives in the
  CHANGELOG and upgrade guides.
- Current identity-erasure documentation links the operation delivered in 0.10.
  Historical acceptance and upgrade records remain unchanged; older plans link
  the roadmap for current status.
- Issues #29 and #30 are assigned to 0.12.0. The implementation PR records
  Codex and Claude Code negative-input acceptance for #30; it remains open for
  review, and earlier host failures remain historical evidence. Reference-parser
  tests alone cannot close it. #6 and #69 are closed.
- Thirty remote branches were deleted only after rechecking the exact head against
  a merged PR. `codex/plan-09-core` and `feat/public-homepage` have unmerged heads
  and were preserved. Removing those requires a maintainer decision about that
  work. Automatic head-branch deletion is enabled for future merges.
- Weekly dependency groups and issue forms are proposed with this documentation.

## Website check

The published homepage links to `github.com/contitext/contitext`, as required.
It does **not** yet link to a beta application page. The website is maintained
outside this repository, and opening hosted applications remains on hold pending
the maintainer's migration and operational testing. Add the beta application link
when that separate launch is approved; do not advertise an application path that
is not yet available.

## Historical examples

Historical acceptance records and older plans preserve the original connection
names to keep their evidence accurate. Maintained examples use `personal`, `work`,
`team`, or `contitext-cloud`; the words private and hosted elsewhere describe
security properties or deployment choices, not special connection types.
