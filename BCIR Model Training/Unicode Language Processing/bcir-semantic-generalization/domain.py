"""Trusted finite text adapters. No access to gold answers, split or family."""

import re

from bcir.hosted.training.unicode_normalize import nfc_lf
from slm.evidence_batch import Query

QUESTIONS = (
    r"In (\d{4}), did (\S+) (not )?(live|work) in (\S+)\?",
    r"Was (\S+) (not )?the (home|workplace) of (\S+) in (\d{4})\?",
    r"As of (\d{4}), was (\S+) (not )?where (\S+) (lived|worked)\?",
    r"Did (\S+) (not )?(live|work) in (\S+) as of (\d{4})\?",
)
SLOTS = ((2, 4, 5, 3, 1), (4, 3, 1, 2, 5), (4, 5, 2, 3, 1), (1, 3, 4, 2, 5))


def extract(question):
    """No metadata arguments. Require a full question and an unambiguous binding."""
    import bridge

    text = nfc_lf(question)
    for pattern, (actor, verb, place, neg, year) in zip(QUESTIONS, SLOTS, strict=True):
        m = re.fullmatch(pattern, text)
        if m:
            relation = "home" if m[verb] in ("lived", "live", "home") else "work"
            return Query(m[actor], relation + "@" + m[year], m[place], bool(m[neg]))
    m = re.fullmatch(r"Does record (\S+) give (.+) as its birth locality\?", text)
    if m:
        return Query(m[1], "birth", m[2])
    m = re.fullmatch(r"Is (.+) the birth locality in record (\S+)\?", text)
    if m:
        return Query(m[2], "birth", m[1])
    for i, pattern in enumerate(bridge.QUESTIONS):
        m = re.fullmatch(pattern, text)
        if m:
            who, where = (m[3], m[1]) if i == 1 else (m[1], m[3] if i < 3 else m[2])
            return Query(who, "home", where, i < 3 and bool(m[2]))
    return None


def _locality(text):
    alias, sep, article = text.partition(" | ")
    if not sep or not alias or ".--" not in article or article.count("_b._") != 1:
        return None
    header, body = article.split(".--", 1)
    if not header or not header[0].isupper():
        return None
    # Dictionary ellipsis. The entry's title supplies the person. Keep
    # printed qualifiers up to a field boundary, including multiword towns.
    found = re.search(r"_b\._ (?:in|at|near) ([\w'’ -]+)(?=[.,;:])", body)
    if found and found[1].strip():
        return alias, "birth", found[1].strip()
    return None


def _timeline(text):
    """Emit (actor, relation, date, value). Both verbs inherit the overt actor."""
    if not text.endswith("."):
        return None
    events = []
    for clause in text[:-1].split(". "):
        m = re.fullmatch(r"In ([0-9]{4}), (\S+) (.+)", clause)
        if not m:
            return None
        date, who, rest = m.groups()
        predicates = re.split(" and | but still ", rest)
        if len(predicates) != 2:
            return None
        seen = set()
        for predicate in predicates:
            part = re.fullmatch(
                r"(lived in|moved to|worked in|started work in) ([^.\s]+)", predicate
            )
            if not part:
                return None
            role = "home" if part[1] in ("lived in", "moved to") else "work"
            if role in seen:
                return None
            events.append((who, role, int(date), part[2]))
            seen.add(role)
    return events


def parse(text, who, relation):
    import bridge

    text = nfc_lf(text)
    if relation == "home":
        return bridge.parse(text)
    if relation == "birth":
        return _locality(text)
    requested = re.fullmatch(r"(home|work)@([0-9]{4})", relation)
    if not requested:
        return None
    applicable = [
        (year, place)
        for actor, role, year, place in _timeline(text) or ()
        if actor == who and role == requested[1] and year <= int(requested[2])
    ]
    if not applicable:
        return None
    latest = max(date for date, _ in applicable)
    values = {place for date, place in applicable if date == latest}
    return (who, relation, values.pop()) if len(values) == 1 else None


def features(query, value):
    """Project evidence to the frozen reader's existing 9 integer cues."""
    fact = parse(value, *query.pair) if query and value else None
    match = bool(fact and fact[:2] == query.pair)
    return [
        2,
        0,
        0,
        0,
        int(match),
        0,
        int(match and fact[2] == query.target),
        0,
        int(query.negative) if query else 0,
    ]
