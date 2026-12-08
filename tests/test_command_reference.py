"""docs/commands.md: every terminal example parses, and every visible command is documented."""
from __future__ import annotations

import argparse
import shlex
from pathlib import Path

import pytest

from contitext import cli

DOC = Path(__file__).resolve().parents[1] / "docs" / "commands.md"


def examples():
    """`contitext …` lines from sh code blocks, without comments or ssh wrappers."""
    lines, block = [], False
    for line in DOC.read_text().splitlines():
        if line.startswith("```"):
            block = line == "```sh"
            continue
        if block and line.startswith("contitext "):
            lines.append(line.split("  #")[0].strip())
    return lines


def concrete(line):
    """Fill placeholders and take the first choice of `a|b` so the parser sees one real command."""
    words = []
    for word in shlex.split(line)[1:]:
        if word.startswith("[") or word in {"…]", "…"}:
            break  # Optional parts are checked by their own examples.
        word = word.split("|")[0]
        words.append(word)
    return words


@pytest.mark.parametrize("line", examples())
def test_every_example_parses(line, monkeypatch):
    monkeypatch.setattr(cli, "dispatch", lambda parser, args: None)
    cli.main(concrete(line))


def visible(parser, path=()):
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            shown = {choice.dest for choice in action._choices_actions}
            for name, sub in action.choices.items():
                if name in shown:
                    yield (*path, name)
                    yield from visible(sub, (*path, name))


def test_every_visible_command_is_documented():
    text = DOC.read_text()
    missing = [" ".join(c) for c in visible(cli.build_parser()) if f"contitext {' '.join(c)}" not in text]
    assert missing == []


def test_examples_were_found_and_a_wrong_one_fails(monkeypatch):
    assert len(examples()) > 40
    monkeypatch.setattr(cli, "dispatch", lambda parser, args: None)
    with pytest.raises(SystemExit):
        cli.main(concrete("contitext project frobnicate PROJECT"))
