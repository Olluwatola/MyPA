"""Person-name detection for de-identification: a port of the RMS name pass (`namePass.js`, after
Philter, Norgeot et al. 2020) without its care-document rules (record labels, credentials).

A capitalised word on its own is a name when it is a first name or a common surname and not also an
ordinary word. Any listed word is a name when something beside it says so (a title or relation before
it, a common name next to it). A found name grows over its neighbours so the whole name goes.
Lowercase words are never names here. Detection is not complete: an unusual name can get through.

`data/`: the name lists are copied from RMS (US Census surnames, SSA and Wikidata first names);
`common-words.txt` is the ordinary-word set of the `compromise` lexicon, exported once.
"""

import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

_DATA = Path(__file__).parent / "data"
_COMMON_SURNAMES = 5000

# Words that are never part of a name, whatever the lists say. Dates are deliberately not masked, so
# the month and day names that double as first names are here too.
_NEVER = frozenset(
    "the a an and or of by for to in at on with from as is was are be yes no not none per via re "
    "january february march april may june july august september october november december "
    "monday tuesday wednesday thursday friday saturday sunday today tomorrow "
    "subject user assistant".split()
)

# Verbs that open a to-do line and are also surnames: masked only after a title ("Mr Call"), or the
# model loses the action ("Call Bola" would go out as one name).
_TASK_VERBS = frozenset(
    "ask book call contact email invite meet message pay ping remind reply see send tell text thank visit".split()
)

# Titles and relations: a listed word right after one of these is a name.
_CUES = frozenset(
    "dr mr mrs ms miss mx prof mother father mom mum dad brother sister son daughter wife husband aunt uncle "
    "cousin grandmother grandfather grandma grandpa grandson granddaughter niece nephew stepmother stepfather "
    "fiance fiancee girlfriend boyfriend partner spouse boss colleague friend dear hi hello".split()
)

_WORD = re.compile(r"<<[A-Z]+_\d+>>|[^\W\d_](?:[^\W\d_]|['’.\-])*")
_GAP = re.compile(r"[ \t]*(?:,[ \t]*)?")


@dataclass
class _Word:
    start: int
    end: int
    raw: str
    key: str
    shape: str


def _read(name: str) -> list[str]:
    return [line for line in (_DATA / name).read_text(encoding="utf-8").splitlines() if line]


@lru_cache(maxsize=1)
def _lists() -> tuple[frozenset[str], frozenset[str], frozenset[str]]:
    surnames = _read("surnames.txt")
    first = [*_read("first-names.txt"), *_read("first-names-ssa.txt"), *_read("first-names-world.txt")]
    return (
        frozenset([*surnames, *first]),
        frozenset([*surnames[:_COMMON_SURNAMES], *first]),
        frozenset(_read("common-words.txt")) | _NEVER,
    )


def is_ordinary_word(word: str) -> bool:
    return word.lower() in _lists()[2]


def _shape(raw: str) -> str:
    if raw.startswith("<<"):
        return "person" if raw.startswith("<<PERSON_") else "token"
    word = raw.rstrip(".")
    if len(word) == 1:
        return "initial" if word.isupper() else "other"
    letters = [c for c in word if c.isalpha()]
    if all(c.isupper() for c in letters):
        return "caps"
    return "title" if word[0].isupper() and any(c.islower() for c in word) else "other"


def _bare(raw: str) -> str:
    return re.sub(r"['’]s?$", "", raw.rstrip(".")).lower()


def find_names(text: str) -> list[tuple[int, int]]:
    """(start, end) spans of the person names in `text`, in order."""
    names, frequent, common = _lists()
    words = [_Word(m.start(), m.end(), m[0], _bare(m[0]), _shape(m[0])) for m in _WORD.finditer(text)]
    # A word also written in lowercase in this text is an ordinary word here.
    lower_here = {w.key for w in words if w.shape == "other" and w.raw[0].islower()}

    def is_common(w: _Word) -> bool:
        return w.key in common or w.key in lower_here

    def near(a: _Word, b: _Word) -> bool:
        return bool(_GAP.fullmatch(text[a.end : b.start]))

    def name_shaped(w: _Word) -> bool:
        return w.shape in ("title", "caps")

    def cue_before(i: int) -> bool:
        if i == 0 or not re.fullmatch(r"[ \t]*(?::[ \t]*)?", text[words[i - 1].end : words[i].start]):
            return False
        return words[i - 1].raw.lower().rstrip(".") in _CUES

    def person_beside(i: int) -> bool:
        return any(
            0 <= j < len(words)
            and words[j].shape == "person"
            and near(*((words[j], words[i]) if j < i else (words[i], words[j])))
            for j in (i - 1, i + 1)
        )

    def frequent_neighbour(i: int) -> bool:
        for j in (i - 1, i + 1):
            if not 0 <= j < len(words):
                continue
            n, w = words[j], words[i]
            a, b = (n, w) if j < i else (w, n)
            if n.shape == w.shape and n.key in frequent and not is_common(n) and near(a, b):
                return True
        return False

    found = [False] * len(words)
    for i, w in enumerate(words):
        if not name_shaped(w) or len(w.key) < 2 or w.key in _NEVER or (w.key in _TASK_VERBS and not cue_before(i)):
            continue
        ordinary, listed, cued = is_common(w), w.key in names, cue_before(i)
        found[i] = (
            # ALL CAPS alone is usually a shout or an acronym; it needs a neighbour or a cue.
            (w.shape == "title" and w.key in frequent and not ordinary)
            or (listed and cued)
            or (listed and (w.shape == "title" or not ordinary) and frequent_neighbour(i))
            or (not ordinary and (person_beside(i) or (w.shape == "title" and cued)))
        )

    # Grow each name over neighbouring name-shaped words and initials, so "Peter K Quintero" goes whole.
    grew = True
    while grew:
        grew = False
        for i, w in enumerate(words):
            if found[i] or not (w.shape == "initial" or (name_shaped(w) and w.key not in _NEVER | _TASK_VERBS)):
                continue
            if w.shape != "initial" and is_common(w) and w.key not in names:
                continue
            if (i > 0 and found[i - 1] and near(words[i - 1], w)) or (
                i + 1 < len(words) and found[i + 1] and near(w, words[i + 1])
            ):
                found[i] = grew = True

    spans: list[tuple[int, int]] = []
    i = 0
    while i < len(words):
        if not found[i]:
            i += 1
            continue
        j = i
        while j + 1 < len(words) and found[j + 1] and near(words[j], words[j + 1]):
            j += 1
        start, end = words[i].start, words[j].end
        # A possessive and a sentence's full stop stay outside the name.
        possessive = re.search(r"['’]s?$", text[start:end])
        if possessive:
            end -= len(possessive[0])
        if words[j].shape != "initial" and text[end - 1] == ".":
            end -= 1
        spans.append((start, end))
        i = j + 1
    return spans
