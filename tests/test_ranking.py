"""Search, replaced entries, and how much an agent gets to read."""
import json

import pytest

from conftest import auth
from contitext import ranking, service
from contitext.errors import Forbidden, Invalid, NotFound
from test_http import mcp
from test_service import do


@pytest.fixture
def ann(factory, people):
    people.add("ann")
    caller = people.caller("ann")
    do(factory, service.create_project, caller, "p")
    return caller


def texts(entries):
    return [e["payload"]["text"] for e in entries]


def test_search_finds_other_words_and_chinese(factory, ann):
    for text in ("Back up the databases every night", "Panel uses port 9000", "每天凌晨备份数据库，再复制一份",
                 "Release 0.21.1 fixes the login page", "面板的端口改成 9000"):
        do(factory, service.record, ann, "p", "note", text)

    def first(query):
        results = texts(do(factory, service.search, ann, "p", query))
        return results[0] if results else None
    assert first("database backup") == "Back up the databases every night"
    assert first("数据库备份怎么做的") == "每天凌晨备份数据库，再复制一份"
    assert first("库") == "每天凌晨备份数据库，再复制一份"
    assert first("0.21.1") == "Release 0.21.1 fixes the login page"
    assert first("端口") == "面板的端口改成 9000"
    assert first("kubernetes") is None
    # Whatever is typed, it is words and never an expression.
    for odd in ('"', "a AND", "NEAR(x", "text:port", "——", "*", "x" * 5000, "' OR 1=1", "a & !b | (c", "库:* &"):
        do(factory, service.search, ann, "p", odd)


def test_upgrade_makes_older_entries_searchable(database_url, factory, ann):
    from alembic import command
    from contitext.db import _alembic, upgrade
    do(factory, service.record, ann, "p", "note", "每天备份数据库 with backups")
    command.downgrade(_alembic(database_url), "0003_invitations")
    upgrade(database_url)
    for query in ("backup", "数据库备份"):
        assert len(do(factory, service.search, ann, "p", query)) == 1


def test_search_filters(factory, ann):
    do(factory, service.record, ann, "p", "note", "cache size")
    do(factory, service.record, ann, "p", "decision", "cache size is 10")
    assert [e["kind"] for e in do(factory, service.search, ann, "p", "cache", kinds=["decision"])] == ["decision"]
    assert do(factory, service.search, ann, "p", "cache", since="2999-01-01") == []
    assert len(do(factory, service.search, ann, "p", "cache", since="2020-01-01", limit=1)) == 1
    for wrong in ({"kinds": ["idea"]}, {"since": "yesterday"}):
        with pytest.raises(Invalid):
            do(factory, service.search, ann, "p", "cache", **wrong)


def test_replaced_decisions(factory, people, ann):
    old = do(factory, service.record, ann, "p", "decision", "The panel listens on port 8000")
    assert "similar_decisions" not in old
    do(factory, service.record, ann, "p", "decision", "Invoices are sent on Fridays")
    new = do(factory, service.record, ann, "p", "decision", "The panel listens on port 9000")
    assert [e["id"] for e in new["similar_decisions"]] == [old["id"]]
    do(factory, service.replace, ann, "p", new["id"], [old["id"]])
    assert texts(do(factory, service.search, ann, "p", "panel port")) == ["The panel listens on port 9000"]
    everything = do(factory, service.search, ann, "p", "panel port", replaced=True)
    assert {e.get("replaced_by") for e in everything} == {None, new["id"]}
    assert do(factory, service.search, ann, "p", old["id"])[0]["replaced_by"] == new["id"]
    status = do(factory, service.status, ann, "p")
    assert old["id"] not in [e["id"] for e in status["recent_decisions"] + status["since_handoff"]]
    # A copy keeps the links, and an answered question is no longer open.
    lines = do(factory, lambda s, c: list(service.export(s, c, "p")), ann)
    do(factory, service.import_project, ann, lines, name="copy")
    assert texts(do(factory, service.search, ann, "copy", "panel port")) == ["The panel listens on port 9000"]
    question = do(factory, service.record, ann, "p", "question", "Which colour?")
    assert len(do(factory, service.status, ann, "p")["open_questions"]) == 1
    do(factory, service.record, ann, "p", "decision", "Blue", replaces=[question["id"]])
    assert do(factory, service.status, ann, "p")["open_questions"] == []
    # Undone.
    do(factory, service.replace, ann, "p", new["id"], [])
    assert len(do(factory, service.search, ann, "p", "panel port")) == 2


def test_replace_is_checked(factory, people, ann):
    first = do(factory, service.record, ann, "p", "decision", "one")
    second = do(factory, service.record, ann, "p", "decision", "two")
    handoff = do(factory, service.handoff, ann, "p", "s", "n")
    do(factory, service.create_project, ann, "other")
    with pytest.raises(NotFound):  # an entry of another project
        do(factory, service.record, ann, "other", "decision", "x", replaces=[first["id"]])
    for entry, replaces, error in ((first["id"], [second["id"]], Invalid), (first["id"], [first["id"]], Invalid),
                                   (second["id"], ["nonsense"], NotFound), (second["id"], [handoff["id"]], Invalid)):
        with pytest.raises(error):
            do(factory, service.replace, ann, "p", entry, replaces)
    people.add("bob")
    do(factory, service.share, ann, "p", "bob", "reader")
    with pytest.raises(Forbidden):
        do(factory, service.replace, people.caller("bob"), "ann/p", second["id"], [first["id"]])
    do(factory, service.set_archived, ann, "p", True)
    with pytest.raises(Forbidden):
        do(factory, service.replace, ann, "p", second["id"], [first["id"]])


def test_agents_get_the_start_and_fetch_the_rest(client, people):
    people.add("ann")
    token = people.tokens["ann"]["context"]
    mcp(client, token, "project_create", name="p")
    long = "Plan for the move. " + "filler words here. " * 200 + "The certificate expires on 3 May. " + "more filler. " * 100
    entry = mcp(client, token, "context_record", project="p", kind="note", text=long)
    result, = mcp(client, token, "context_search", project="p", query="certificate expires")
    assert result["shortened"] and "3 May" in result["match"] and len(json.dumps(result)) < 1200
    whole, = mcp(client, token, "context_search", project="p", query=entry["id"])
    assert whole["payload"]["text"] == long.strip()
    # Over /v1 entries are whole.
    found = client.get("/v1/projects/ann/p/search", headers=auth(token), params={"q": "certificate"}).json()
    assert found[0]["payload"]["text"] == long.strip()


def test_context_has_a_limit(client, people):
    people.add("ann")
    token = people.tokens["ann"]["context"]
    mcp(client, token, "project_create", name="p")
    for n in range(12):
        mcp(client, token, "context_record", project="p", kind="decision", text=f"决定 {n} " + "很长的说明" * 300)
        mcp(client, token, "context_record", project="p", kind="question", text=f"Question {n} " + "long text " * 300)
    mcp(client, token, "context_handoff", project="p", summary="S" * 9000, next_action="Publish it",
        completed=["C" * 3000] * 5, blockers=["Waiting for Ann"])
    for n in range(35):
        mcp(client, token, "context_record", project="p", kind="note", text=f"note {n} " + "long text " * 50)
    status = mcp(client, token, "project_status", project="p")
    assert len(json.dumps(status, ensure_ascii=False)) <= service.MAX_CONTEXT + 100
    handoff = status["latest_handoff"]
    assert handoff["payload"]["next_action"] == "Publish it" and handoff["shortened"]
    assert status["since_handoff"][-1]["text"].startswith("note 34")
    assert status["recent_decisions"][0]["text"].startswith("决定 11")
    assert status["open_questions"][0]["text"].startswith("Question 11") and "left_out" in status
    whole, = mcp(client, token, "context_search", project="p", query=handoff["id"])
    assert len(whole["payload"]["completed"]) == 5


def test_very_long_entries(factory, ann):
    for text in ("字" * 21000, "x" * 60000, "word " * 12000, "备份" * 5000 + " needle"):
        do(factory, service.record, ann, "p", "note", text)
    assert len(do(factory, service.search, ann, "p", "needle")) == 1
    assert len(do(factory, service.search, ann, "p", "备份")) == 1


def test_the_part_that_matches_has_the_word_and_not_only_its_start():
    text = "To go back, undo the database upgrade first. " + "Nothing to see here. " * 40 + "Database backup: daily, to the NAS."
    assert "backup: daily" in ranking.excerpt(text, "database backup")
    assert "backup: daily" in ranking.excerpt(text, "database backups")
