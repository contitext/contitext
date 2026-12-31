"""Finds a project's entries by relevance, with PostgreSQL's full-text search.

An entry matches when it has any of the words; the more of them it has, and the
shorter it is, the higher it ranks. English words match in all their forms. Chinese,
Japanese and Korean have no spaces, so they are indexed as overlapping pairs of
characters. The rules are those of ai-memory (MIT licence,
github.com/akitaonrails/ai-memory); tests/test_search_quality.py measures them.
"""
from __future__ import annotations

import re
from os.path import commonprefix
from uuid import UUID

from sqlalchemy import func, literal_column, select
from sqlalchemy.dialects.postgresql import REGCONFIG
from sqlalchemy.orm import Session

from contitext.models import Event

CJK = re.compile("[\u1100-\u11ff\u2e80-\u2fff\u3005\u3006\u3031-\u3035\u303b\u3040-\u30ff\u3130-\u318f\u31f0-\u31ff"
                 "\u3400-\u4dbf\u4e00-\u9fff\ua960-\ua97f\uac00-\ud7ff\uf900-\ufaff\uff66-\uff9f"
                 "\U00020000-\U000323af]+")
WORD = re.compile(r"[^\W_]+")
STOPWORDS = frozenset(
    "a an and are as at be been but by can could did do does for from had has have how i if in is it its me my "
    "of on or our she should so that the their them they this to was we were what when where which who why will "
    "with would you your".split())
MAX_QUERY_CHARS = 4096
MAX_QUERY_TERMS = 64
ENGLISH, AS_IS = (literal_column(f"'{name}'", REGCONFIG) for name in ("english", "simple"))


def _pairs(run: str) -> list[str]:
    return [run[i:i + 2] for i in range(len(run) - 1)]


def vector(text: str):
    """What is stored with an entry to find it by. Names such as 0.21.1 or api.py are split
    here, because PostgreSQL would take them for one word."""
    words = " ".join(WORD.findall(CJK.sub(" ", text)))
    # The last character stands alone too, so that every single character can be found by prefix.
    pairs = " ".join(term for run in CJK.findall(text) for term in (*_pairs(run), run[-1]))
    return func.to_tsvector(ENGLISH, words).op("||")(func.to_tsvector(AS_IS, pairs))


def terms(query: str) -> list[str]:
    """What to look for: words, pairs of characters, and names such as 0.21.1 or api.py
    both whole and in parts. English words that say nothing are left out, unless there
    is nothing else."""
    found: dict[str, None] = {}
    stopped: dict[str, None] = {}
    for token in query[:MAX_QUERY_CHARS].lower().split():
        for run in CJK.findall(token):
            pairs = _pairs(run)
            found.update(dict.fromkeys((" ".join(pairs), *pairs) if pairs else (run,)))
        for part in CJK.split(token):
            words = WORD.findall(part)
            if len(words) > 1:
                found[" ".join(words)] = None
                words = [w for w in words if len(w) > 1 and not w.isdigit()]
            for word in words:
                (stopped if word in STOPWORDS else found)[word] = None
    return list(found or stopped)[:MAX_QUERY_TERMS]


def _any_of(words: list[str]):
    parts = [func.to_tsquery(AS_IS, f"{w}:*") if len(w) == 1 and CJK.fullmatch(w)
             else func.phraseto_tsquery(AS_IS if CJK.match(w) else ENGLISH, w) for w in words]
    query = parts[0]
    for part in parts[1:]:
        query = query.op("||")(part)
    return query


def rank(session: Session, project_id: UUID, query: str, *conditions, limit: int) -> list[Event]:
    """The entries that have any of the words, best first; newer first if equal."""
    words = terms(query)
    if not words:
        return []
    wanted = _any_of(words)
    by_length = 1  # divide by the logarithm of the entry's length
    return list(session.scalars(
        select(Event).where(Event.project_id == project_id, Event.search.op("@@")(wanted), *conditions)
        .order_by(func.ts_rank(Event.search, wanted, by_length).desc(), Event.seq.desc()).limit(limit)))


ALIKE = 0.2  # share of the shorter text's words from which two entries may be about the same


def alike(session: Session, project_id: UUID, text: str, *conditions, limit: int = 3) -> list[Event]:
    """Entries that may be about the same thing. Some are not: whoever wrote the text decides."""
    entries = rank(session, project_id, text, *conditions, limit=limit)
    if not entries:
        return []
    mine = set(session.scalar(select(func.tsvector_to_array(vector(text)))))
    words = dict(session.execute(select(Event.id, func.tsvector_to_array(Event.search))
                                 .where(Event.id.in_([e.id for e in entries]))).all())
    return [e for e in entries
            if len(mine.intersection(words[e.id])) >= ALIKE * min(len(mine), len(words[e.id]))]


def excerpt(text: str, query: str, size: int = 400) -> str:
    """The part of a long text that has the most of the words."""
    lowered = text.lower()
    # Without the ending, so that "backups" is found for "backup" and the other way round.
    words = {w: w[:max(4, len(w) - 2)] for w in terms(query) if " " not in w}
    # The more of a word is there, the better: "backup" should not lead to "go back".
    places = sorted((m.start(), w, len(commonprefix((w, lowered[m.start():m.start() + len(w)]))))
                    for w, begin in words.items() for m in re.finditer(re.escape(begin), lowered))
    best, start = (0, 0), 0
    for i, (place, _, _) in enumerate(places):
        near: dict[str, int] = {}
        for p, w, length in places[i:i + 200]:
            if p < place + size * 3 // 4:
                near[w] = max(length, near.get(w, 0))
        inside = (len(near), sum(near.values()))
        if inside > best:
            best, start = inside, place
    start = max(0, start - size // 8)
    end = start + size
    return ("…" if start else "") + text[start:end].strip() + ("…" if end < len(text) else "")
