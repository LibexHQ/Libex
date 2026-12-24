"""
The stored fill's readers on SQLite.

The same three reads as the Postgres ones, returning the same candidates in the
same order, for a store whose database has no trigram operators. A read takes the
region's unsold books with a plain query, the columns the scoring needs and no
more, and scores them here with the port of pg_trgm in `_trigram`:

- the query asks for at most FILL_SQLITE_MAX_ROWS rows and one more. Getting the
  extra row means the region holds more than a local store should be scanned
  for, and the read is skipped as "too_many" rather than scoring a part of it;
- the scoring runs in a worker thread, so the event loop is never held, and
  checks its deadline every few hundred rows. Running past it skips the read as
  "timeout". In person mode only the name matching and the ordering run in the
  thread; the reads of the rows run on the loop, as every database read does.

Nothing here builds SQL from caller text, so there is no LIKE to escape: a
substring is a plain `in`, and a "％" or "＿" that NFKC turns into a "%" or "_"
is only ever a character. Japanese, Chinese and Korean text needs no index for
the same reason: the scan is bounded by the row cap and the deadline.

A tie the server breaks by the collation of its database is broken here by code
point, which is the order of a C collation.
"""

# Standard library
import asyncio
import re
import unicodedata
from datetime import datetime, timezone
from decimal import Decimal
from time import monotonic

# Third party
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

# Local
from libex_core.storage.models import UNSOLD_PRODUCT_STATE, Author, Book, Series, author_book, book_narrator, book_series
from libex_core.storage.read import _trigram as trigram
from libex_core.storage.read._unaccent import fold
from libex_core.storage.read.search import (
    WORD_SIMILARITY_THRESHOLD,
    FillCandidate,
    FillScan,
)

# Rows are scored in worker threads that look at the clock this often.
_CHECK_EVERY = 256

# Book keys are read back this many to a query.
_CHUNK = 500

# The same shape as the Postgres read's numeric position.
_NUMBER = re.compile(r"\s*[0-9]{1,9}(\.[0-9]{1,9})?\s*")


class _TimedOut(Exception):
    """The deadline passed while scoring."""


def _check(deadline: float) -> None:
    if monotonic() > deadline:
        raise _TimedOut


def _eligible(region: str) -> tuple:
    return (Book.region == region, Book.product_state == UNSOLD_PRODUCT_STATE)


async def _capped(session: AsyncSession, statement, max_rows: int) -> list | None:
    """The rows of the statement, or None when there are more than `max_rows`."""
    rows = (await session.execute(statement.limit(max_rows + 1))).all()
    return None if len(rows) > max_rows else rows


def _folded_title(title: str, subtitle: str | None) -> str:
    return fold(unicodedata.normalize("NFKC", title + " " + (subtitle or "")))


def _person_matches(query: frozenset[str], squashed: str, name: str) -> bool:
    """The exact-name rule of the Postgres read: the name is trigram-close to the
    query and the same once case, accents, punctuation and spaces are removed."""
    folded = fold(name)
    if trigram.squash(folded) != squashed:
        return False
    return trigram.word_similarity_of(query, trigram.trigram_sequence(folded)) >= WORD_SIMILARITY_THRESHOLD


def _people_rows_of(rows: list, query: str, deadline: float) -> set[str]:
    """The ASINs of the (asin, name) rows whose name is the query's."""
    folded = fold(query)
    grams, squashed = trigram.trigrams(folded), trigram.squash(folded)
    found = set()
    for i, (asin, name) in enumerate(rows):
        if not i % _CHECK_EVERY:
            _check(deadline)
        if asin not in found and _person_matches(grams, squashed, name):
            found.add(asin)
    return found


async def _people(
    session: AsyncSession, region: str, author: str | None, narrator: str | None, max_rows: int,
    *, author_region: bool = False,
) -> tuple[list | None, list | None] | None:
    """The (asin, name) rows of the region's unsold books for each person asked
    after, None for one not asked after; None overall when a read hit the cap.
    `author_region` also keeps only authors of the region, as a read that starts
    from the author does."""
    authors = narrators = None
    if author is not None:
        statement = (
            select(author_book.c.book_asin, Author.name)
            .select_from(author_book.join(Author, Author.id == author_book.c.author_id).join(
                Book, (Book.asin == author_book.c.book_asin) & (Book.region == author_book.c.book_region)))
            .where(*_eligible(region))
        )
        if author_region:
            statement = statement.where(Author.region == region)
        authors = await _capped(session, statement, max_rows)
        if authors is None:
            return None
    if narrator is not None:
        statement = (
            select(book_narrator.c.book_asin, book_narrator.c.narrator_name)
            .select_from(book_narrator.join(
                Book, (Book.asin == book_narrator.c.book_asin) & (Book.region == book_narrator.c.book_region)))
            .where(*_eligible(region))
        )
        narrators = await _capped(session, statement, max_rows)
        if narrators is None:
            return None
    return authors, narrators


def _both_people(
    rows: tuple[list | None, list | None], author: str | None, narrator: str | None, deadline: float,
) -> set[str] | None:
    """The books every supplied person is on, None when no person was supplied."""
    keep = None
    for given, found in ((author, rows[0]), (narrator, rows[1])):
        if given is not None:
            matched = _people_rows_of(found, given, deadline)
            keep = matched if keep is None else keep & matched
    return keep


# ============================================================
# TITLE MODE
# ============================================================

def _score_cjk(books: list, value: str, keep: set[str] | None, deadline: float) -> list[FillCandidate]:
    needle, folded_needle = value.lower(), fold(value)
    found = []
    for i, (asin, region, title, subtitle) in enumerate(books):
        if not i % _CHECK_EVERY:
            _check(deadline)
        if keep is not None and asin not in keep:
            continue
        folded = _folded_title(title, subtitle)
        if folded_needle not in folded:
            continue
        lengths = [len(n) for n in (unicodedata.normalize("NFKC", f) for f in (title, subtitle) if f is not None)
                   if needle in n.lower()]
        if not lengths:
            continue
        # A double, as the server divides a real by an integer.
        score = len(value) / max(min(lengths), 1)
        found.append(FillCandidate(asin, region, title, subtitle, folded, score, score, None, None, None, None))
    return found


def _score_latin(
    books: list, links: list, value: str, series_text: str, region: str,
    keep: set[str] | None, deadline: float,
) -> list[FillCandidate]:
    query, series_query = trigram.trigrams(fold(value)), trigram.trigrams(fold(series_text))
    series_of: dict[str, list] = {}
    measured: dict[tuple[str, str], tuple[float, float]] = {}
    for i, (book_asin, position, series_asin, series_region, series_title) in enumerate(links):
        if not i % _CHECK_EVERY:
            _check(deadline)
        key = (series_asin, series_region)
        if key not in measured:
            folded = fold(series_title)
            measured[key] = (
                trigram.word_similarity_of(series_query, trigram.trigram_sequence(folded)),
                trigram.similarity_of(series_query, trigram.trigrams(folded)),
            )
        ws, cov = measured[key]
        series_of.setdefault(book_asin, []).append((-ws, -cov, series_asin, series_title, position, series_region))
    found = []
    for i, (asin, book_region, title, subtitle) in enumerate(books):
        if not i % _CHECK_EVERY:
            _check(deadline)
        if keep is not None and asin not in keep:
            continue
        folded = _folded_title(title, subtitle)
        sequence = trigram.trigram_sequence(folded)
        grams = frozenset(sequence)
        via_title = trigram.could_reach(query, grams, WORD_SIMILARITY_THRESHOLD)
        ws = trigram.word_similarity_of(query, sequence) if via_title else 0.0
        series = sorted(series_of.get(asin, ()), key=lambda s: (*s[:3], s[3], s[4] or "", s[5]))
        via_series = any(-s[0] >= WORD_SIMILARITY_THRESHOLD and s[5] == region for s in series)
        if ws < WORD_SIMILARITY_THRESHOLD and not via_series:
            continue
        if not via_title:
            ws = trigram.word_similarity_of(query, sequence)
        best = series[0] if series else None
        found.append(FillCandidate(
            asin, book_region, title, subtitle, folded, ws, trigram.similarity_of(query, grams),
            best[3] if best else None, best[4] if best else None,
            -best[0] if best else None, -best[1] if best else None,
        ))
    return found


async def title_candidates(
    session: AsyncSession, region: str, value: str, cjk: bool, series_text: str,
    author: str | None, narrator: str | None, max_scan: int, max_rows: int, seconds: float,
) -> FillScan:
    deadline = monotonic() + seconds
    books = await _capped(
        session, select(Book.asin, Book.region, Book.title, Book.subtitle).where(*_eligible(region)), max_rows)
    if books is None:
        return FillScan([], "too_many")
    links: list = []
    if not cjk:
        links = await _capped(
            session,
            select(book_series.c.book_asin, book_series.c.position, Series.asin, Series.region, Series.title)
            .select_from(book_series.join(Series, (Series.asin == book_series.c.series_asin)
                                          & (Series.region == book_series.c.series_region)).join(
                Book, (Book.asin == book_series.c.book_asin) & (Book.region == book_series.c.book_region)))
            .where(*_eligible(region)), max_rows)
        if links is None:
            return FillScan([], "too_many")
    people = await _people(session, region, author, narrator, max_rows)
    if people is None:
        return FillScan([], "too_many")

    def score() -> list[FillCandidate]:
        keep = _both_people(people, author, narrator, deadline)
        found = (_score_cjk(books, value, keep, deadline) if cjk
                 else _score_latin(books, links, value, series_text, region, keep, deadline))
        found.sort(key=lambda c: (-c.cov, -c.ws, c.asin))
        return found

    try:
        found = await asyncio.to_thread(score)
    except _TimedOut:
        return FillScan([], "timeout")
    return FillScan([], "broad") if len(found) > max_scan else FillScan(found)


# ============================================================
# PERSON MODE
# ============================================================

def _position_number(position: str | None) -> Decimal | None:
    return Decimal(position.strip()) if position is not None and _NUMBER.fullmatch(position) else None


def _newest_first(released: datetime | None) -> float:
    if released is None:
        return float("inf")
    if released.tzinfo is None:
        released = released.replace(tzinfo=timezone.utc)
    return -released.timestamp()


def _order_people(
    books: list, first_series: dict[str, tuple[str, str, str | None]], deadline: float,
) -> list[FillCandidate]:
    """In series name, numeric series position, newest, title and ASIN order,
    books with no series, a number or a date last of their kind."""
    ranked = []
    for i, (asin, region, title, subtitle, released) in enumerate(books):
        if not i % _CHECK_EVERY:
            _check(deadline)
        series_asin, series_title, position = first_series.get(asin, (None, None, None))
        number = _position_number(position)
        ranked.append((
            (series_title is None, series_title or "", number is None, number or 0,
             _newest_first(released), title, asin),
            FillCandidate(asin, region, title, subtitle, _folded_title(title, subtitle), None, None,
                          series_title, position, None, None),
        ))
    ranked.sort(key=lambda pair: pair[0])
    return [candidate for _, candidate in ranked]


async def _book_rows(session: AsyncSession, region: str, asins: list[str], deadline: float) -> list:
    rows: list = []
    for start in range(0, len(asins), _CHUNK):
        _check(deadline)
        rows.extend((await session.execute(
            select(Book.asin, Book.region, Book.title, Book.subtitle, Book.release_date)
            .where(*_eligible(region), Book.asin.in_(asins[start:start + _CHUNK]))
        )).all())
    return rows


async def _first_series(
    session: AsyncSession, region: str, asins: list[str], deadline: float,
) -> dict[str, tuple[str, str, str | None]]:
    """For each book its first series by name then ASIN: (series_asin, series_title, position)."""
    first: dict[str, tuple[str, str, str | None]] = {}
    for start in range(0, len(asins), _CHUNK):
        _check(deadline)
        rows = (await session.execute(
            select(book_series.c.book_asin, Series.asin, Series.title, book_series.c.position)
            .select_from(book_series.join(Series, (Series.asin == book_series.c.series_asin)
                                          & (Series.region == book_series.c.series_region)))
            .where(book_series.c.book_region == region, book_series.c.book_asin.in_(asins[start:start + _CHUNK]))
        )).all()
        for book_asin, series_asin, title, position in rows:
            held = first.get(book_asin)
            if held is None or (title, series_asin) < (held[1], held[0]):
                first[book_asin] = (series_asin, title, position)
    return first


async def person_candidates(
    session: AsyncSession, region: str, author: str | None, narrator: str | None,
    limit: int, max_rows: int, seconds: float,
) -> FillScan:
    deadline = monotonic() + seconds
    people = await _people(session, region, author, narrator, max_rows, author_region=True)
    if people is None:
        return FillScan([], "too_many")
    try:
        keep = await asyncio.to_thread(_both_people, people, author, narrator, deadline)
        asins = sorted(keep or ())
        books = await _book_rows(session, region, asins, deadline)
        series = await _first_series(session, region, asins, deadline)
        ordered = await asyncio.to_thread(_order_people, books, series, deadline)
    except _TimedOut:
        return FillScan([], "timeout")
    return FillScan(ordered[:limit])
