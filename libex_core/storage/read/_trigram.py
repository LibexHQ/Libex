"""
pg_trgm's similarity and word_similarity, for the stored fill on SQLite.

SQLite has no trigram operators, so the fill scores the rows itself. Both
functions follow pg_trgm 1.6 on text that is already folded (`libex_fold`):

- A word is a run of letters, digits and marks; each is padded with two blanks
  in front and one behind, and every three characters of that are a trigram.
- `similarity` is the shared trigrams over all the trigrams of either text.
- `word_similarity(q, t)` is the `similarity` between q's trigrams and the best
  unbroken stretch of t's, in order, so a query that sits inside a longer title
  scores high where `similarity` scores low.

Scores are rounded to a 32-bit float, as the server's are, so a score on the
edge of a threshold lands on the same side here. A trigram here is three
characters; the server hashes the ones that are not ASCII, which could in theory
let two different ones collide, and this does not.
"""

# Standard library
import re
import struct
import unicodedata
from functools import cache

# What pg_trgm takes for a word character on a UTF8 server: letters, decimal
# digits and combining marks. Python's \w is not that: it counts superscript
# and fraction numerals, and leaves out the marks Indic and Thai words are
# built from. Only the first three planes hold any of them in use.
_WORD_CATEGORIES = frozenset(("Lu", "Ll", "Lt", "Lm", "Lo", "Nd", "Mn", "Mc"))
_PLANES = 0x30000


@cache
def _word_pattern() -> "re.Pattern[str]":
    ranges: list[list[int]] = []
    for code in range(_PLANES):
        if unicodedata.category(chr(code)) in _WORD_CATEGORIES:
            if ranges and ranges[-1][1] == code - 1:
                ranges[-1][1] = code
            else:
                ranges.append([code, code])
    return re.compile("[" + "".join(f"\\U{a:08x}-\\U{b:08x}" for a, b in ranges) + "]+")


def float4(value: float) -> float:
    """The value as the server holds it, a 32-bit float."""
    return struct.unpack("f", struct.pack("f", value))[0]


def trigram_sequence(folded: str) -> list[str]:
    """Every trigram of the text, word by word and in order, repeats kept."""
    found: list[str] = []
    for word in _word_pattern().findall(folded):
        padded = f"  {word} "
        found.extend(padded[i:i + 3] for i in range(len(padded) - 2))
    return found


def trigrams(folded: str) -> frozenset[str]:
    """The distinct trigrams of the text."""
    return frozenset(trigram_sequence(folded))


def _ratio(shared: int, left: int, right: int) -> float:
    union = left + right - shared
    return float4(shared / union) if union > 0 else 0.0


def similarity(a: str, b: str) -> float:
    """pg_trgm's similarity(a, b) of two folded texts."""
    return similarity_of(trigrams(a), trigrams(b))


def similarity_of(a: frozenset[str], b: frozenset[str]) -> float:
    if not a or not b:
        return 0.0
    return _ratio(len(a & b), len(a), len(b))


def word_similarity(query: str, text: str) -> float:
    """pg_trgm's word_similarity(query, text) of two folded texts."""
    return word_similarity_of(trigrams(query), trigram_sequence(text))


def word_similarity_of(query: frozenset[str], sequence: list[str]) -> float:
    """word_similarity from the query's trigrams and the text's trigram
    sequence, so a query measured against many texts is split only once.

    This is pg_trgm's own walk, not a search for the best stretch: the window's
    start only ever moves forward, to whichever start scores best at the
    trigram just reached. It can therefore score a little under the best
    stretch, and the server's score is the one to match."""
    if not query or not sequence:
        return 0.0
    last: dict[str, int] = {}
    lower = -1
    distinct = count = 0
    best = 0.0
    for i, gram in enumerate(sequence):
        wanted = gram in query
        if lower >= 0 or wanted:
            if last.get(gram, -1) < 0:
                distinct += 1
                count += wanted
            last[gram] = i
        if not wanted:
            continue
        if lower == -1:
            lower = i
            distinct = 1
        current = count / (len(query) + distinct - count)
        left, left_count, left_distinct = lower, count, distinct
        for start in range(lower, i + 1):
            attempt = left_count / (len(query) + left_distinct - left_count)
            if attempt > current:
                current, distinct, lower, count = attempt, left_distinct, start, left_count
            dropped = sequence[start]
            if last[dropped] == start:
                left_distinct -= 1
                left_count -= dropped in query
        best = max(best, current)
        for start in range(left, lower):
            if last[sequence[start]] == start:
                last[sequence[start]] = -1
    return float4(best)


def could_reach(query: frozenset[str], text: frozenset[str], bar: float) -> bool:
    """False when no stretch of the text can reach `bar` against the query:
    word_similarity never exceeds the share of the query's trigrams the whole
    text holds. A cheap test to run before the exact score."""
    return bool(query) and len(query & text) / len(query) >= bar


def squash(folded: str) -> str:
    """The text with everything that is not a word character removed, which is
    how two spellings of a name ("J.R.R. Tolkien", "JRR Tolkien") are compared."""
    return "".join(_word_pattern().findall(folded))
