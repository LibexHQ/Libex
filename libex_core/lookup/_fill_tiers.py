"""
Which stored books a search may add, how well each one matches, and where in
the results it goes.

The stored fill reads the books Audible still lists but no longer sells and
adds the ones a search plainly names to its results. This module is the pure
part of that: it grades a candidate the reader found (`tier`), orders the
graded ones, and gives each a place among Audible's rows (`place`). Nothing here
touches a store, a network or the clock.

A candidate is graded on the components the reader measured: `ws`, the word
similarity of the query inside the title, `cov`, how much of the title the query
covers, and the same two against the book's series name. They are pg_trgm's
32-bit floats, so a ratio of exactly 0.9 arrives as 0.8999999762; every
threshold below is rounded to a 32-bit float the same way before it is compared.

    T1  names the book: the query is this book's title, covers nearly all of
        it, or is its series name and position
    T2  the query is most of the title, or names the series
    T3  the query's words sit inside a much longer title
    P   a book by exactly the author or narrator asked for

The thresholds were measured on a dump of the catalog, against a battery of named
books, wrong near-misses, typos and one-word floods. The nearest wrong match
("Atlantis Code" for "Atlantis Complex") has a word similarity of 0.786, the
typo that must still match ("Atlantis Complx") 0.875 and the cut sits at 0.85.
Lowering the T2 word similarity to 0.8 would let in seven more typos with 0.014
of margin to the wrong match, so it stays.

Audible keeps the first row and at least every other row after it: each fill
gets an anchor, the number of Audible rows before it, and the anchors only ever
grow. T1 starts after the first row and follows every row; T2 and P start after
the second and follow every second row; T3 starts after the tenth and follows
every third, so a one-word query never puts a loose match in the first ten rows.

The text preparation (NFKC, stopwords, CJK) is the reader's own, imported when
it is needed, so this module still imports without the storage extra.
"""

# Standard library
import re
import struct
import unicodedata
from dataclasses import dataclass
from decimal import Decimal
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from libex_core.storage.read.search import FillCandidate

T1 = "T1"
T2 = "T2"
T3 = "T3"
PERSON = "P"


def _f4(value: float) -> float:
    """The nearest 32-bit float, which is what the server hands back."""
    return struct.unpack("f", struct.pack("f", value))[0]


# Latin text. A query covering at least this much of a title names it.
T1_COVERAGE = _f4(0.8)
# A series name matched this closely (word similarity, then coverage) is the
# series the query names, with or without a position.
SERIES_WS = _f4(0.9)
SERIES_COVERAGE = _f4(0.8)
# T2: most of the title, in words ...
T2_WS = _f4(0.9)
T2_COVERAGE = _f4(0.5)
# ... or a slightly looser band that catches one-letter typos of a title.
TYPO_WS = _f4(0.85)
TYPO_COVERAGE = _f4(0.35)
# One word is too common to name a book on its own.
T2_MIN_WORDS = 2
# T3: the query's words are in the title.
T3_WS = _f4(0.85)

# Japanese, Chinese and Korean text scores one number, the share of the stored
# title the query is. Its words cannot be told apart, so T3 does not exist.
CJK_T1_RATIO = _f4(0.75)
CJK_T2_RATIO = _f4(0.5)
CJK_T2_MIN_CHARS = 4

# Where a tier starts and how far apart its fills sit, counted in Audible rows.
PLACEMENT = {
    T1: (1, 1),
    T2: (2, 2),
    PERSON: (2, 2),
    T3: (10, 3),
}
# At the same anchor the stronger tier goes first.
_TIER_ORDER = {T1: 0, T2: 1, PERSON: 1, T3: 2}

# The words that mark a series position, English then the other languages the
# marketplaces use. "#" and the Japanese 第 may touch the number; a word may not
# touch the name before it, so "Casino 7" is not "Casi" and "no 7".
_MARKERS = (
    r"#\s*|第\s*|(?<!\w)(?:no\.?|nr\.?|bk\.?|vol\.?)\s*"
    r"|(?<!\w)(?:book|volume|band|tome|livre|libro|livro|volumen|teil|buch)\s+"
)
# A bare number is a position only after white space, so "Catch-22" and "1984"
# are titles and not a series called "Catch" at 22 or "1" at 984.
_POSITION = re.compile(
    rf"^(?P<name>.*?)[\s,:\-]*(?:{_MARKERS}|(?<=\s))(?P<number>\d{{1,3}})\s*巻?$",
    re.IGNORECASE,
)
_STORED_NUMBER = re.compile(r"\s*[0-9]{1,9}(\.[0-9]{1,9})?\s*")
_DIGITS = re.compile(r"\d+")


def _reader() -> Any:
    """The reader module, for its text preparation. Imported when a fill runs,
    which needs a store and so the storage extra."""
    from libex_core.storage.read import search

    return search


def clean(value: str) -> str:
    """The text compared and measured: NFKC and stripped, as the reader does."""
    return unicodedata.normalize("NFKC", value).strip()


def squash(value: str) -> str:
    """Case, accents, punctuation and spaces removed, for comparing two titles."""
    value = unicodedata.normalize("NFKD", value.lower())
    value = "".join(ch for ch in value if not unicodedata.combining(ch))
    return re.sub(r"[\W_]+", "", value)


def split_position(text: str) -> tuple[str, int | None]:
    """The text without a trailing series position, and that position. A text
    that is nothing but a number keeps it as the text."""
    stripped = text.strip()
    found = _POSITION.match(stripped)
    if found is None or not found.group("name").strip():
        return stripped, None
    return found.group("name").strip(), int(found.group("number"))


def _digit_runs(value: str) -> set[str]:
    return set(_DIGITS.findall(unicodedata.normalize("NFKC", value)))


def _stored_position(position: str | None) -> Decimal | None:
    if position is None or _STORED_NUMBER.fullmatch(position) is None:
        return None
    return Decimal(position.strip())


def tier(text: str, candidate: "FillCandidate", *, cjk: bool = False) -> str | None:
    """T1, T2, T3 or None (not added) for a title-mode candidate.

    Every digit run in the query has to be in the title and subtitle, or the
    candidate gets nothing: "Artemis Fowl 8" is not the seventh book, and a
    numbered sibling ("Collection 059" for "Collection 153") is not the one
    asked for. The one exemption is a query with a position and a book with a
    series position: the number is then checked against that position instead,
    and only the series name with that position grades the book, never the
    coverage of its title ("Artemis Fowl 7" is not the first book, titled
    "Artemis Fowl"). Runs compare as strings, so "2" does not match "002".
    """
    text = clean(text)
    if cjk:
        return _cjk_tier(text, candidate)
    _, number = split_position(text)
    if squash(text) in (squash(candidate.title), squash(candidate.folded_title)):
        return T1
    ws, cov = candidate.ws or 0, candidate.cov or 0
    series_ws, series_cov = candidate.series_ws or 0, candidate.series_cov or 0
    digits_ok = _digit_runs(text) <= _digit_runs(f"{candidate.title} {candidate.subtitle or ''}")
    names_position = (
        number is not None
        and candidate.series_position is not None
        and series_ws >= SERIES_WS
        and series_cov >= SERIES_COVERAGE
        and _stored_position(candidate.series_position) == number
    )
    if not digits_ok:
        # A number the title lacks can only be the series position, and only
        # that position being the stored one makes this the book.
        return T1 if names_position else None
    if cov >= T1_COVERAGE or names_position:
        return T1
    field = _reader()._field("title", text)
    words = len(field[0].split()) if field else 1
    if (
        words >= T2_MIN_WORDS
        and ((ws >= T2_WS and cov >= T2_COVERAGE) or (TYPO_WS <= ws < T2_WS and cov >= TYPO_COVERAGE))
    ):
        return T2
    if number is None and series_ws >= SERIES_WS and series_cov >= SERIES_COVERAGE:
        return T2
    if ws >= T3_WS:
        return T3
    return None


def _cjk_tier(text: str, candidate: "FillCandidate") -> str | None:
    ratio = candidate.ws or 0
    if ratio >= CJK_T1_RATIO:
        return T1
    if ratio >= CJK_T2_RATIO and len(text) >= CJK_T2_MIN_CHARS:
        return T2
    return None


def _order_key(candidate: "FillCandidate") -> tuple[Any, ...]:
    """Within a tier: coverage, word similarity, series position, title, ASIN.
    The ASIN is last, so the order is total and the same on every request."""
    position = _stored_position(candidate.series_position)
    return (
        -(candidate.cov or 0),
        -(candidate.ws or 0),
        position is None,
        position if position is not None else Decimal(0),
        candidate.title,
        candidate.asin,
    )


def rank(
    text: str | None, candidates: "list[FillCandidate]", *, cjk: bool = False
) -> list[tuple[str, "FillCandidate"]]:
    """The candidates worth adding, each with its tier, in the order they will
    be placed. A title search grades each candidate and orders the tiers
    within themselves; with no text (an author or narrator search) every
    candidate is P and the reader's own order, the series in order, is kept."""
    if text is None:
        return [(PERSON, c) for c in candidates]
    graded = [(t, c) for c in candidates if (t := tier(text, c, cjk=cjk)) is not None]
    graded.sort(key=lambda item: (_TIER_ORDER[item[0]], _order_key(item[1])))
    return graded


@dataclass(frozen=True, slots=True)
class Placed:
    """A fill and the number of Audible rows that come before it."""

    candidate: "FillCandidate"
    tier: str
    anchor: int


def place(ranked: "list[tuple[str, FillCandidate]]") -> list[Placed]:
    """Anchors for the ranked fills, in the order they sit in the results.

    The k-th fill of a tier is anchored at the tier's start plus k times its
    gap; all fills are ordered by anchor, then tier, then rank; and one pass
    makes the anchors strictly increase, the first at 1 or later. A fill is
    therefore never first while Audible has a result, and two never sit next to
    each other while it has more."""
    within: dict[str, int] = {}
    raw = []
    for t, candidate in ranked:
        k = within.get(t, 0)
        within[t] = k + 1
        start, gap = PLACEMENT[t]
        raw.append((start + k * gap, _TIER_ORDER[t], k, t, candidate))
    raw.sort(key=lambda item: item[:3])
    placed: list[Placed] = []
    previous = 0
    for anchor, _, _, t, candidate in raw:
        anchor = max(anchor, previous + 1)
        previous = anchor
        placed.append(Placed(candidate, t, anchor))
    return placed
