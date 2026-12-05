# Project origin and engineering workflow

## The problem behind Contitext

Jessy Wang develops products by discussing ideas, market needs, architecture
and implementation with multiple AI systems. Working on several projects across
different interfaces meant repeatedly carrying decisions, review findings and
next steps from one environment to another. The maintainer became the manual
link between those conversations.

Contitext addresses project continuity: keeping explicit project state,
decisions, checkpoints and handoffs available across agents, sessions and
machines. It is an early open-source project grounded in that engineering
workflow. [Synauta](https://github.com/synauta/synauta) addresses coordination
between the agent environments themselves.

## Product and engineering responsibilities

Jessy defines product direction, evaluates architectural tradeoffs and directs
AI-assisted implementation. The working process is:

1. Discuss the problem, research the market and identify the product's direction
   and distinguishing value before choosing architecture and the technology stack.
2. Explore the same questions with one to three AI systems. Compare their
   proposals, combine them with the maintainer's own analysis and questions, and
   ask for further critique, typically over two or three rounds.
3. Develop against the resulting scope and specification, revisiting decisions
   when implementation exposes a problem.
4. Use different AI systems to review code and assess whether the result meets
   the specification and requirements. The maintainer evaluates the findings
   and directs corrections.

Review findings and verification results should identify what was actually
checked and which limitations remain. The [contribution workflow](../CONTRIBUTING.md)
defines the repository's checks and release process.

## Evidence and design

The [design overview](design-overview.md) links to implemented behavior and its
limits. The [documentation index](README.md) separates current release evidence
from historical validation. Those records describe specific checks; this
workflow does not claim a particular level of external adoption.
