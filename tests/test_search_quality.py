"""How well search does on a made-up project: 170 entries, a quarter of them in Chinese, and
130 questions written by someone who did not know how the search works.

Run with -s to see the numbers. Before 0.22, when an entry had to contain every word,
24 of the 80 questions in the entry's own language were answered in the first five."""
from collections import Counter
import json
from pathlib import Path

import pytest

from contitext import service
from test_service import do

SET = json.loads((Path(__file__).parent / "search_set.json").read_text(encoding="utf-8"))


@pytest.fixture
def project(factory, people):
    """The made-up project, and the id of each of its entries."""
    people.add("ann")
    ann = people.caller("ann")
    do(factory, service.create_project, ann, "p")
    ids = {}

    def write(session, caller):
        for e in SET["entries"]:
            fields = {k: v for k, v in e.items() if k not in ("key", "kind", "replaces")}
            if e["kind"] == "handoff":
                entry = service.handoff(session, caller, "p", **fields)
            else:
                entry = service.record(session, caller, "p", e["kind"], **fields,
                                       replaces=[ids[key] for key in e.get("replaces", [])])
            ids[e["key"]] = entry["id"]
    do(factory, write, ann)
    return ann, ids


def test_search_quality(factory, project):
    ann, ids = project

    def answered(query, answers):
        found = [e["id"] for e in do(factory, service.search, ann, "p", query, limit=5)]
        return any(ids[key] in found for key in answers)
    asked, good = Counter(), Counter()
    for q in SET["questions"]:
        if q["answers"]:
            asked[q["type"]] += 1
            # Words are not translated: an agent asks again in the project's other language.
            good[q["type"]] += answered(q["q"], q["answers"]) or answered(q.get("again") or "-", q["answers"])
    print("\n" + "\n".join(f"{kind:15} {good[kind]} of {asked[kind]} in the first five" for kind in asked))
    other = "cross-language"
    assert sum(good.values()) - good[other] >= 0.9 * (sum(asked.values()) - asked[other])
    assert good[other] >= 0.9 * asked[other]
    assert good["latest"] == asked["latest"]  # never the decision that was replaced


def test_changed_decisions_are_noticed(factory, project):
    """A decision changed in other words: the older one is among the similar ones."""
    ann, ids = project
    noticed = 0
    for change in SET["changes"]:
        answer = do(factory, service.record, ann, "p", "decision", change["text"])
        noticed += ids[change["replaces"]] in [e["id"] for e in answer.get("similar_decisions", [])]
        do(factory, service.replace, ann, "p", answer["id"], [ids[change["replaces"]]])
    print(f"\n{noticed} of {len(SET['changes'])} changed decisions noticed")
    assert noticed >= 0.9 * len(SET["changes"])
