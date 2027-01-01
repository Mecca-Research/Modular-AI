"""Trusted adapters for this finite grammar. These use no labels, IDs or split flags."""

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT.parent / "bcir-language-only"))
import course as c

# Opaque lexical IDs, no dictionary mapping numerals to singular or plural.
NUMBERS = [
    "one",
    "two",
    "three",
    "several",
    "एक",
    "दो",
    "तीन",
    "कई",
    "한",
    "두",
    "세",
    "여러",
]
QUERIES = [
    "more than",
    "multiple",
    "only one",
    "single",
    "सिर्फ एक",
    "एक से अधिक",
    "한 개뿐",
    "두 개 이상",
]
ROLES = ["doing", "affected", "करने वाला", "पर हुआ", "행동한", "행동의"]
MARKS = ["first", "second", "passive-first", "passive-second", "ने", "को", "가", "를"]
CUES = ["", *NUMBERS, *QUERIES, *ROLES, *MARKS]
SKILLS = ["vocabulary", "grammar", "binding", "reading"]
VARIANTS = ("same", "swapped", "negated", "swapped-negated", "absent", "conflict")
SEEDS = c.SEEDS


def only(items):
    (item,) = items
    return item


def participants(lang, sentence):
    words = sentence.split()
    if lang == "en":
        names = [word for word in words if word[0].isupper()]
        tags = MARKS[2:4] if "was" in words and "by" in words else MARKS[:2]
        result = list(zip(names, tags, strict=True))
    elif lang == "hi":
        result = [(words[i - 1], x) for i, x in enumerate(words) if x in ("ने", "को")][
            -2:
        ]
    else:
        c.require(lang == "ko", "unsupported language")
        result = [(x[:-1], x[-1]) for x in words if x[-1] in "가를"][-2:]
    c.require(len(result) == 2 and result[0][0] != result[1][0], "two participants")
    return result


def reverse(row):
    """Keep the question fixed while interchanging the names in the premise."""
    (a, _), (b, _) = participants(row["lang"], row["c"])
    swapped = row["c"].replace(a, "\0").replace(b, a).replace("\0", b)
    return dict(row, c=swapped, y=1 - row["y"])


FACTS = (
    r"(?:Currently |At present )?(\S+) (?:lives|resides) in (\S+) \.",
    r"(?:आजकल |इस समय )?(\S+) का घर (\S+) में है ।",
    r"(?:요즘 |지금 )?(\S+)는 (\S+)에 산다 \.",
)
QUESTIONS = (
    r"Does (\S+) (not )?live in (\S+) \?",
    r"Is (\S+) (not )?home for (\S+) \?",
    r"Is (\S+) now (not )?living in (\S+) \?",
    r"(?:आजकल |अभी )?क्या (\S+) का घर (\S+) में है \?",
    r"(?:요즘 |현재 )?(\S+)는 (\S+)에 사나요 \?",
)


def parse(text):
    for pattern in FACTS:
        m = re.fullmatch(pattern, text)
        if m:
            return m[1], "home", m[2]
    return None


def query(question, subject, place):
    for i, pattern in enumerate(QUESTIONS):
        m = re.fullmatch(pattern, question)
        if m:
            who, where = (m[3], m[1]) if i == 1 else (m[1], m[3] if i < 3 else m[2])
            c.require((who, where) == (subject, place), "bad query binding")
            return i < 3 and bool(m[2])
    raise ValueError("outside query grammar")


def features(skill, lang, premise, question, subject=None, place=None):
    """Nine unlabelled cues. Supplied slots are checked against the question."""
    from bcir.hosted.training.unicode_normalize import nfc_lf as canon

    q = canon(question)
    if skill == "vocabulary":
        word = only(x for x in canon(premise).split() if x in NUMBERS)
        ask = only(x for x in QUERIES if x in q)
        return [0, CUES.index(ask), CUES.index(word), 0, 0, 0, 0, 0, 0]
    if skill == "grammar":
        ask = only(x for x in ROLES if x in q)
        (a, t), (b, u) = participants(lang, canon(premise))
        tokens = [x.removesuffix("인가요") for x in q.split()]
        c.require((a in tokens) != (b in tokens), "unbound role request")
        return [
            1,
            CUES.index(ask),
            CUES.index(t),
            CUES.index(u),
            0,
            0,
            int(a in tokens),
            int(b in tokens),
            0,
        ]
    c.require(skill in ("binding", "reading"), "unknown skill")
    subject, place = map(canon, (subject, place))
    negative = query(q, subject, place)
    facts = []
    for sentence in premise:
        fact = parse(canon(sentence))
        c.require(fact, "unparseable assertion")
        if fact not in facts:
            facts.append(fact)
    c.require(len(facts) <= 2, "candidate overflow")
    facts += [("", "", "")] * (2 - len(facts))
    return [
        2,
        0,
        0,
        0,
        *[int(x[0] == subject) for x in facts],
        *[int(x[2] == place) for x in facts],
        int(negative),
    ]


def encode(row, sentences=None):
    if row["skill"] in ("reading", "binding"):
        if sentences is None:
            sentences = [s for _, s in row["docs"]]
            c.require(" ".join(sentences) == row["c"], "context drift")
        return features(
            row["skill"], row["lang"], sentences, row["q"], row["subject"], row["place"]
        )
    return features(row["skill"], row["lang"], row["c"], row["q"])


def support(x, label):
    """Auxiliary training targets. Evaluation uses this only to score spans."""
    if x[0] == 0:
        return 0
    if x[0] == 1:
        return x[6:8].index(1) if label else x[6:8].index(0)
    return 2 if label == 2 else x[4:6].index(1)
