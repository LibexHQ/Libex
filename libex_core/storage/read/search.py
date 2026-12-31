"""
Ranked search over the stored catalog: books, authors and series.

Postgres only, except the stored fill at the end, which also reads a SQLite
store. The matching reads the folded expression indexes the search
migrations build (public.libex_fold: lowercased, accents removed) and pg_trgm's
word similarity, so every function and operator here is spelled with its schema
and nothing depends on search_path. Input is always a bound value, never part of
the SQL text and never a LIKE pattern unless it is escaped as one.

Every supplied field has to match. A book's score is the weighted mean of its
fields' scores (title 1, the rest one half) and the order is a total one: score,
then popularity, then asin and region, so a page is the same every time. Without
a region only each ASIN's primary row is searched, as /db/book answers with it;
with one, that marketplace's rows.

Three shapes keep the common cases fast. A title that matches a great many books
is answered from the popular end of the catalog first. A search by author,
narrator or series starts from the matching people or series and reaches their
books by primary key, instead of probing every book. Japanese, Chinese and
Korean text has no word boundaries, so word similarity is useless for it; it is
matched as a substring, after NFKC on both sides, and ranked by length.

The stored fill at the end of the module reads the other way round: the books
Audible no longer sells, as light candidate rows with their match components,
for the caller to tier and place.

The record returned is the one the single lookups return: the same relations, the
same dict builder, the series positions read for all of the books together.
"""

# Standard library
import json
import re
import unicodedata
from dataclasses import dataclass
from typing import Any

# Third party
from sqlalchemy import func, select, text, tuple_
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

# Local
from libex_core.storage.models import UNSOLD_PRODUCT_STATE, Author, Book, Series, book_series
from libex_core.storage.read._compat import dialect_name
from libex_core.storage.read.people import merge_author_rows
from libex_core.storage.read.series import series_to_dict
from libex_core.storage.read.shapes import (
    BOOK_RELATIONS,
    book_to_dict,
    series_positions_by_book,
)

MAX_LIMIT = 50

# Applied to each search with SET LOCAL. JIT compiles for tens of milliseconds
# and saves nothing on these statements; the larger work_mem keeps the sort of a
# wide candidate set in memory.
SEARCH_WORK_MEM = "64MB"

# word_similarity() at or above this counts as a match.
WORD_SIMILARITY_THRESHOLD = 0.6

# The popularity shortcut looks at this many of the most popular books, and is
# only tried when the planner expects at least POPULARITY_MIN_ESTIMATE matches.
POPULARITY_WINDOW = 20000
POPULARITY_MIN_ESTIMATE = 2000

WEIGHTS = {"title": 1.0, "author": 0.5, "narrator": 0.5, "series": 0.5}

# Which field a search starts from when the title cannot (or need not) drive it.
_ENTITY_FIELDS = ("author", "series", "narrator")

# Words that only dilute a title query. They are dropped when a real word is left.
_STOPWORDS = frozenset(
    "a an and at by for from in is of on or the to with".split()
)

# Hiragana, katakana, CJK ideographs and extensions, Hangul, halfwidth katakana.
_CJK = re.compile(
    "[぀-ヿ㐀-䶿一-鿿豈-﫿가-힯ｦ-ﾟ]"
)

_BOOK_FOLDED = "public.libex_fold(b.title || ' ' || coalesce(b.subtitle, ''))"

# Per field: the tables a book reaches it through, joined from the book (the
# lateral form) and the column holding its text.
_LATERAL = {
    "author": (
        "author_book ab JOIN authors au ON au.id = ab.author_id",
        "ab.book_asin = b.asin AND ab.book_region = b.region",
        "au.name",
    ),
    "narrator": (
        "book_narrator bn",
        "bn.book_asin = b.asin AND bn.book_region = b.region",
        "bn.narrator_name",
    ),
    "series": (
        "book_series bs JOIN series se ON se.asin = bs.series_asin AND se.region = bs.series_region",
        "bs.book_asin = b.asin AND bs.book_region = b.region",
        "se.title",
    ),
}

# Per field: the same tables entered from the person or series (the driven
# form), the column holding its text, and the book's asin and region.
_DRIVEN = {
    "author": (
        "authors au JOIN author_book ab ON ab.author_id = au.id",
        "au.name", "ab.book_asin", "ab.book_region",
    ),
    "narrator": (
        "narrators nr JOIN book_narrator bn ON bn.narrator_name = nr.name",
        "nr.name", "bn.book_asin", "bn.book_region",
    ),
    "series": (
        "series se JOIN book_series bs ON bs.series_asin = se.asin AND bs.series_region = se.region",
        "se.title", "bs.book_asin", "bs.book_region",
    ),
}


class _Sql:
    """Collects the bound values of one statement."""

    def __init__(self) -> None:
        self.params: dict[str, Any] = {}

    def bind(self, value: Any) -> str:
        name = f"p{len(self.params)}"
        self.params[name] = value
        return f":{name}"


# Every LIKE and ILIKE here names its escape character, so the pattern means the
# same whatever the server's default is. E'\\' is one backslash.
_ESCAPE = "ESCAPE E'\\\\'"


def _like_literal(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def contains_cjk(value: str) -> bool:
    """Whether the text has Japanese, Chinese or Korean characters, the ones
    matched as a substring because they have no word boundaries."""
    return _CJK.search(value) is not None


def _cjk_run(value: str) -> str | None:
    """The longest stretch of at least three CJK characters, or None. A
    trigram index can answer a LIKE only from three or more consecutive
    characters, and in text matched as a substring any such stretch has to be
    in a stored text that matches."""
    runs = re.findall(_CJK.pattern + "{3,}", value)
    return max(runs, key=len, default=None)


def _clean(value: str | None) -> str | None:
    """The text compared and measured: NFKC, so a full-width space or letter
    counts as the plain one, and stripped. None stays None."""
    return None if value is None else unicodedata.normalize("NFKC", value).strip()


def _without_stopwords(value: str) -> str:
    kept = [w for w in value.split() if w.strip(".,:;!?\"'()[]").lower() not in _STOPWORDS]
    return " ".join(kept) if kept else value


def _trigram_count(value: str) -> int:
    """How many trigrams pg_trgm takes from the LIKE pattern '%value%'. Words
    are runs of letters and digits, padded with two blanks before and one after
    except at the wildcards. A pattern with none can only be answered by reading
    the whole index."""
    words = [(m.start(), m.end()) for m in re.finditer(r"[^\W_]+", value)]
    total = 0
    for i, (start, end) in enumerate(words):
        before = 0 if i == 0 and start == 0 else 2
        after = 0 if i == len(words) - 1 and end == len(value) else 1
        total += max(0, (end - start) + before + after - 2)
    return total


def _match(
    sql: _Sql, value: str, folded: str, raw: tuple[str, ...], cjk: bool, nfkc: bool = True,
) -> tuple[str, str]:
    """(predicate, score) of `value` against a column. `folded` is the folded
    expression the trigram index covers, `raw` the plain columns for the
    substring form.

    The substring form matches a column as it is stored, which the raw columns'
    trigram indexes answer, or after NFKC, so a stored full-width letter or
    ideographic space is found by what a caller types. The second can only add
    to the first, and narrows through `folded`'s index: by a stretch of three or
    more CJK characters in the text, which NFKC leaves alone in the stored one,
    or else, for a text with spaces, by the text with each space written as an
    ideographic one, which has the trigrams of the plain space. Otherwise, or
    when the stored text spells the stretch in half-width or decomposed kana or
    a compatibility ideograph, or mixes both kinds of space, only the first way
    applies, as before NFKC was added. So it does when `nfkc` is False, for a
    server whose encoding is not UTF8, where normalize() raises."""
    if cjk:
        pattern = sql.bind("%" + _like_literal(value) + "%")
        arms = [f"{column} ILIKE {pattern} {_ESCAPE}" for column in raw]
        if not nfkc:
            length = sql.bind(float(len(value)))
            matched = ", ".join(f"CASE WHEN {c} ILIKE {pattern} {_ESCAPE} THEN char_length({c}) END" for c in raw)
            return "(" + " OR ".join(arms) + ")", f"(CAST({length} AS real) / greatest(least({matched}), 1))"
        normalized = [f"normalize({column}, NFKC)" for column in raw]
        run = _cjk_run(value)
        wide = "%" + _like_literal(value.replace(" ", "\u3000")) + "%"
        if run is not None:
            narrow = f"'%' || public.libex_fold(CAST({sql.bind(run)} AS text)) || '%'"
        elif " " in value and _trigram_count(value) > 0:
            narrow = f"public.libex_fold(CAST({sql.bind(wide)} AS text))"
        else:
            narrow = None
        if narrow is not None:
            after = " OR ".join(f"{n} ILIKE {pattern} {_ESCAPE}" for n in normalized)
            arms.append(f"({folded} LIKE {narrow} {_ESCAPE} AND ({after}))")
        predicate = "(" + " OR ".join(arms) + ")"
        length = sql.bind(float(len(value)))
        # Scored against the field that matched: the shorter one when both do.
        matched = ", ".join(
            f"CASE WHEN {c} ILIKE {pattern} {_ESCAPE} THEN char_length({c}) "
            f"WHEN {n} ILIKE {pattern} {_ESCAPE} THEN char_length({n}) END"
            for c, n in zip(raw, normalized)
        )
        return predicate, f"(CAST({length} AS real) / greatest(least({matched}), 1))"
    query = f"public.libex_fold(CAST({sql.bind(value)} AS text))"
    return f"{query} OPERATOR(public.<%) {folded}", f"public.word_similarity({query}, {folded})"


def _region_condition(sql: _Sql, region: str | None, alias: str) -> str:
    if region is None:
        return f"{alias}.is_primary"
    return f"{alias}.region = CAST({sql.bind(region)} AS region_enum)"


def _book_query(
    fields: dict[str, tuple[str, bool]], region: str | None, language: str | None,
    limit: int, drive: str | None, nfkc: bool = True,
) -> tuple[str, dict[str, Any]]:
    """The ranked statement. With `drive` the books are reached from that
    entity's matches; without it, from the books whose title matches."""
    sql = _Sql()
    joins: list[str] = []
    where: list[str] = []
    terms: list[str] = []
    weight = 0.0
    lateral_fields = [f for f in fields if f != "title" and f != drive]

    if drive is None:
        source = "books b"
    else:
        value, cjk = fields[drive]
        tables, column, book_asin, book_region = _DRIVEN[drive]
        predicate, score = _match(sql, value, f"public.libex_fold({column})", (column,), cjk, nfkc)
        pinned = f" AND {book_region} = CAST({sql.bind(region)} AS region_enum)" if region else ""
        source = "m JOIN books b ON b.asin = m.asin AND b.region = m.region"
        cte = (
            f"WITH m AS MATERIALIZED (SELECT {book_asin} AS asin, {book_region} AS region, max({score}) AS s "
            f"FROM {tables} WHERE {predicate}{pinned} GROUP BY 1, 2) "
        )
        terms.append(f"m.s * {WEIGHTS[drive]}")
        weight += WEIGHTS[drive]

    if "title" in fields:
        value, cjk = fields["title"]
        predicate, score = _match(sql, value, _BOOK_FOLDED, ("b.title", "b.subtitle"), cjk, nfkc)
        where.append(predicate)
        terms.append(f"{score} * {WEIGHTS['title']}")
        weight += WEIGHTS["title"]

    for field in lateral_fields:
        value, cjk = fields[field]
        tables, link, column = _LATERAL[field]
        predicate, score = _match(sql, value, f"public.libex_fold({column})", (column,), cjk, nfkc)
        joins.append(
            f"JOIN LATERAL (SELECT max({score}) AS s FROM {tables} WHERE {link} AND {predicate}) "
            f"l_{field} ON l_{field}.s IS NOT NULL"
        )
        terms.append(f"l_{field}.s * {WEIGHTS[field]}")
        weight += WEIGHTS[field]

    where.append(_region_condition(sql, region, "b"))
    if language is not None:
        where.append(f"b.language = {sql.bind(language)}")
    prefix = cte if drive is not None else ""
    statement = (
        f"{prefix}SELECT b.asin AS asin, CAST(b.region AS text) AS region, "
        f"(({' + '.join(terms)}) / {weight}) AS score FROM {source} {' '.join(joins)} "
        f"WHERE {' AND '.join(where)} "
        f"ORDER BY score DESC, b.num_ratings DESC NULLS LAST, b.asin, b.region LIMIT {int(limit)}"
    )
    return statement, sql.params


def _popular_query(
    title: str, region: str | None, language: str | None, limit: int
) -> tuple[str, dict[str, Any]]:
    """Titles that hold every trigram of the query score 1, the highest a title
    can. The window is a prefix of the popularity order, so when it yields
    `limit` such titles they are the first `limit` of the full ranking."""
    sql = _Sql()
    query = f"public.libex_fold(CAST({sql.bind(title)} AS text))"
    where = [_region_condition(sql, region, "b")]
    if language is not None:
        where.append(f"b.language = {sql.bind(language)}")
    statement = (
        "SELECT w.asin AS asin, CAST(w.region AS text) AS region FROM ("
        f"SELECT b.asin, b.region, b.num_ratings, {_BOOK_FOLDED} AS f FROM books b "
        f"WHERE {' AND '.join(where)} "
        f"ORDER BY b.num_ratings DESC NULLS LAST, b.asin, b.region LIMIT {POPULARITY_WINDOW}) w "
        f"WHERE {query} OPERATOR(public.<%) w.f AND public.word_similarity({query}, w.f) >= 1.0 "
        f"ORDER BY w.num_ratings DESC NULLS LAST, w.asin, w.region LIMIT {int(limit)}"
    )
    return statement, sql.params


def _entity_query(
    table: str, alias: str, column: str, value: str, cjk: bool, exact: bool,
    region: str | None, limit: int, key: str, nfkc: bool = True,
) -> tuple[str, dict[str, Any]]:
    """Authors or series ranked by name. `key` is the column returned as k; the
    readers pass asin, the plan tests also pass id."""
    sql = _Sql()
    folded = f"public.libex_fold({alias}.{column})"
    if exact:
        query = f"public.libex_fold(CAST({sql.bind(value)} AS text))"
        where = [f"{folded} = {query}"]
        order = f"{alias}.asin, {alias}.region"
        score = "1.0"
    else:
        predicate, score = _match(sql, value, folded, (f"{alias}.{column}",), cjk, nfkc)
        where = [predicate]
        order = f"score DESC, {alias}.asin, {alias}.region"
        if not cjk:
            similarity = f"public.similarity(public.libex_fold(CAST({sql.bind(value)} AS text)), {folded})"
            order = f"score DESC, {similarity} DESC, {alias}.asin, {alias}.region"
    if table == "authors":
        where.append(f"{alias}.asin IS NOT NULL")
        if region is None:
            # The first-stored row of each ASIN, ahead of the ranking and the limit.
            where.append(
                "NOT EXISTS (SELECT 1 FROM authors o WHERE o.asin = a.asin AND "
                "(o.created_at, CAST(o.region AS text), o.id) < (a.created_at, CAST(a.region AS text), a.id))"
            )
    if region is None:
        if table == "series":
            where.append(f"{alias}.is_primary")
    else:
        where.append(f"{alias}.region = CAST({sql.bind(region)} AS region_enum)")
    statement = (
        f"SELECT {alias}.{key} AS k, CAST({alias}.region AS text) AS region, {score} AS score "
        f"FROM {table} {alias} WHERE {' AND '.join(where)} ORDER BY {order} LIMIT {int(limit)}"
    )
    return statement, sql.params


def _plan_figures(plan: Any) -> tuple[float, float]:
    """(total cost, largest row estimate of a bitmap heap scan) from EXPLAIN (FORMAT JSON)."""
    if isinstance(plan, str):
        plan = json.loads(plan)
    root = plan[0]["Plan"]
    estimate = 0.0
    pending = [root]
    while pending:
        node = pending.pop()
        pending.extend(node.get("Plans", []))
        if node["Node Type"] == "Bitmap Heap Scan":
            estimate = max(estimate, node["Plan Rows"])
    return root["Total Cost"], estimate


async def _explain(session: AsyncSession, statement: str, params: dict[str, Any]) -> tuple[float, float]:
    result = await session.execute(text("EXPLAIN (FORMAT JSON) " + statement), params)
    return _plan_figures(result.scalar())


async def _rows(session: AsyncSession, statement: str, params: dict[str, Any]):
    return (await session.execute(text(statement), params)).all()


async def _prepare(session: AsyncSession, limit: int) -> None:
    if dialect_name(session) != "postgresql":
        raise NotImplementedError("ranked search needs PostgreSQL with the pg_trgm and unaccent extensions")
    if not 1 <= limit <= MAX_LIMIT:
        raise ValueError(f"limit must be between 1 and {MAX_LIMIT}")
    await session.execute(text("SET LOCAL jit = off"))
    await session.execute(text(f"SET LOCAL work_mem = '{SEARCH_WORK_MEM}'"))
    await session.execute(text(f"SET LOCAL pg_trgm.word_similarity_threshold = {WORD_SIMILARITY_THRESHOLD}"))


async def _server_is_utf8(session: AsyncSession) -> bool:
    """normalize() raises on a server whose encoding is not UTF8, so a CJK
    search asks before it uses it."""
    return (await session.execute(text("SELECT current_setting('server_encoding')"))).scalar() == "UTF8"


def _field(name: str, value: str | None, strip: bool = True) -> tuple[str, bool] | None:
    """(text to match, whether it is matched as a substring), or None when the
    field was not supplied. Stopwords go only where `strip`: an exact match
    compares the whole input."""
    value = _clean(value)
    if value is None:
        return None
    cjk = contains_cjk(value)
    if strip and name in ("title", "series") and not cjk:
        value = _without_stopwords(value)
    return value, cjk


def _matchable(*values: str | None) -> bool:
    """False when a supplied text has no letter or digit: it has no trigrams, so
    it cannot use an index and could only scan the table to find nothing useful."""
    return all(v is None or any(ch.isalnum() for ch in v) for v in values)


async def search_books_ranked(
    session: AsyncSession,
    *,
    title: str | None = None,
    author: str | None = None,
    narrator: str | None = None,
    series: str | None = None,
    region: str | None = None,
    language: str | None = None,
    limit: int = 10,
) -> list[dict[str, Any]]:
    """Books whose title, author, narrator and series all match what was
    given, best first, as full records. At least one text is required."""
    await _prepare(session, limit)
    given = {"title": title, "author": author, "narrator": narrator, "series": series}
    fields = {k: f for k, v in given.items() if (f := _field(k, v)) is not None}
    if not fields:
        raise ValueError("a title, author, narrator or series is required")
    if not _matchable(*(f[0] for f in fields.values())):
        return []

    nfkc = not any(cjk for _, cjk in fields.values()) or await _server_is_utf8(session)
    drive = next((f for f in _ENTITY_FIELDS if f in fields), None)
    if "title" not in fields:
        statement, params = _book_query(fields, region, language, limit, drive, nfkc)
        rows = await _rows(session, statement, params)
    elif drive is None:
        value, cjk = fields["title"]
        statement, params = _book_query(fields, region, language, limit, None, nfkc)
        rows = None
        if not cjk:
            _, estimate = await _explain(session, statement, params)
            if estimate >= POPULARITY_MIN_ESTIMATE:
                quick, quick_params = _popular_query(value, region, language, limit)
                rows = await _rows(session, quick, quick_params)
                if len(rows) < limit:
                    rows = None
        if rows is None:
            rows = await _rows(session, statement, params)
    else:
        shapes = [
            _book_query(fields, region, language, limit, None, nfkc),
            _book_query(fields, region, language, limit, drive, nfkc),
        ]
        costs = [(await _explain(session, s, p))[0] for s, p in shapes]
        statement, params = shapes[costs.index(min(costs))]
        rows = await _rows(session, statement, params)

    return await _hydrate_books(session, [(r.asin, r.region) for r in rows])


async def _hydrate_books(session: AsyncSession, keys: list[tuple[str, str]]) -> list[dict[str, Any]]:
    if not keys:
        return []
    result = await session.execute(
        select(Book).where(tuple_(Book.asin, Book.region).in_(keys)).options(*BOOK_RELATIONS)
    )
    books = {(b.asin, b.region): b for b in result.scalars().all()}
    positions = await series_positions_by_book(session, list(books.values()))
    return [book_to_dict(books[k], positions.get(k, {})) for k in keys if k in books]


async def search_authors_ranked(
    session: AsyncSession,
    name: str,
    *,
    region: str | None = None,
    exact: bool = False,
    limit: int = 10,
) -> list[dict[str, Any]]:
    """Authors whose name matches, best first. Rows with no ASIN are left out:
    the record is keyed by it. Without a region, an ASIN is answered by its
    first-stored row, so only that row's name is searched. Every row of a
    result's (asin, region) is merged, as get_author does."""
    await _prepare(session, limit)
    value, cjk = _field("name", name) or ("", False)
    if not _matchable(value):
        return []
    nfkc = not cjk or await _server_is_utf8(session)
    statement, params = _entity_query("authors", "a", "name", value, cjk, exact, region, limit, "asin", nfkc)
    # Best rank first, so the first sighting of an (asin, region) is its best.
    keys = list(dict.fromkeys((r.k, r.region) for r in await _rows(session, statement, params)))
    if not keys:
        return []
    result = await session.execute(
        select(Author)
        .where(tuple_(Author.asin, Author.region).in_(keys))
        .options(selectinload(Author.genres))
        .order_by(Author.id)
    )
    rows: dict[tuple[str, str], list[Author]] = {}
    for a in result.scalars().all():
        rows.setdefault((a.asin, a.region), []).append(a)
    return [merge_author_rows(rows[k]) for k in keys if k in rows]


async def search_series_ranked(
    session: AsyncSession,
    name: str,
    *,
    region: str | None = None,
    exact: bool = False,
    limit: int = 10,
) -> list[dict[str, Any]]:
    """Series whose title matches, best first, each with the number of stored
    books linked to it. Without a region, an ASIN is answered by its primary
    row, so only that row's title is searched."""
    await _prepare(session, limit)
    value, cjk = _field("series", name, strip=not exact) or ("", False)
    if not _matchable(value):
        return []
    nfkc = not cjk or await _server_is_utf8(session)
    statement, params = _entity_query("series", "s", "title", value, cjk, exact, region, limit, "asin", nfkc)
    keys = [(r.k, r.region) for r in await _rows(session, statement, params)]
    if not keys:
        return []
    found = await session.execute(select(Series).where(tuple_(Series.asin, Series.region).in_(keys)))
    series = {(s.asin, s.region): s for s in found.scalars().all()}
    counted = await session.execute(
        select(book_series.c.series_asin, book_series.c.series_region, func.count())
        .where(tuple_(book_series.c.series_asin, book_series.c.series_region).in_(keys))
        .group_by(book_series.c.series_asin, book_series.c.series_region)
    )
    counts = {(asin, region): n for asin, region, n in counted.all()}
    return [
        {**series_to_dict(s), "bookCount": counts.get(k, 0)}
        for k, s in ((k, series[k]) for k in keys if k in series)
    ]


# ============================================================
# STORED FILL: the unsold books a search may add
# ============================================================
# Reads the books Audible still lists but no longer sells. It returns light
# rows with the raw match components; tiering and placement are the caller's.
# A score never leaves this module in a response: the rows are built into
# records only by `hydrate_fill_books`, which returns the same dict every
# single lookup does.

# On Postgres every statement of a fill gives up after this long and the caller
# serves its other answer instead. SQLite has no statement timeout; its scoring
# has FILL_SQLITE_SECONDS.
FILL_STATEMENT_TIMEOUT_MS = 800

# A title search whose candidates reach FILL_MAX_SCAN + 1 is too broad to tier:
# ranking a truncated set could drop the best match, so it returns no
# candidates and says so. Measured on the 2026-12-22 dump (4.9M books, 204,252
# unsold) over 929 title reads: the must-hit battery tops out at 138
# candidates, series names at 251 (us "Halo", ca "Star Wars: Legends") and a
# series name with its position at 209, and no read that finished inside the
# old 300 ms timeout returned more than 209. What passes 500 is a one-word flood
# ("Le" 4,925, "Life" 3,197, "The" 25,321), which this cap turns away whatever
# the timeout is.
FILL_MAX_SCAN = 500

# A person's unsold books are read in series order, at most this many.
FILL_PERSON_LIMIT = 500

# Rows hydrated at once: a page of results is at most MAX_LIMIT, and the IN list
# sent to the driver stays that small.
FILL_HYDRATE_LIMIT = MAX_LIMIT

# SQLite has no trigram operators, so a fill scores the region's unsold books
# itself. It reads at most this many and skips ("too_many") when there are more,
# and gives up ("timeout") after this many seconds, the scoring done off the
# event loop.
FILL_SQLITE_MAX_ROWS = 20000
FILL_SQLITE_SECONDS = 2.0

# A series position that is a number, for ordering as one. Anything else sorts
# last and keeps its stored text.
_POSITION_NUMBER = (
    "CASE WHEN bs.position ~ '^\\s*[0-9]{1,9}(\\.[0-9]{1,9})?\\s*$' "
    "THEN CAST(bs.position AS numeric) END"
)

# A name with its case, accents, punctuation and spaces removed, for the exact
# comparison of two names ("J.R.R. Tolkien" and "J. R. R. Tolkien" agree).
_SQUASHED = "regexp_replace(public.libex_fold({name}), '[\\W_]+', '', 'g')"

_UNSOLD = f"product_state = '{UNSOLD_PRODUCT_STATE}'"

# The text the unsold index holds: the title and subtitle after NFKC, folded. The
# reader repeats it character for character, or the planner will not use the index.
_FILL_FOLDED = "public.libex_fold(normalize(b.title || ' ' || coalesce(b.subtitle, ''), NFKC))"


@dataclass(frozen=True, slots=True)
class FillCandidate:
    """One unsold book that may be added to a search, without its record.

    `ws` and `cov` are the title match components: None for a person match, and
    for a CJK title both hold the length score. `series_title` and
    `series_position` are None for a CJK title and for a book with no series;
    `series_ws` and `series_cov` are also None for a person match, which reads
    the first series by name. `folded_title` is the folded title and subtitle,
    after NFKC, that the title components were measured on. The components are
    pg_trgm's own float4 values, so a ratio of exactly 0.9 arrives as
    0.8999999762, and a rule compared against a
    threshold has to expect that. The length score of a CJK title is a double."""

    asin: str
    region: str
    title: str
    subtitle: str | None
    folded_title: str
    ws: float | None
    cov: float | None
    series_title: str | None
    series_position: str | None
    series_ws: float | None
    series_cov: float | None


@dataclass(frozen=True, slots=True)
class FillScan:
    """What a candidate read found. `skipped` is None for a read that ran, and
    otherwise says why none did: "broad" (the candidates reached the scan
    limit), "cjk_unindexed" (CJK text no trigram index can
    answer: two characters in one word, say), "unmatchable" (no letter or digit
    to match) or "unsupported_encoding" (a server whose encoding is not UTF8).
    A SQLite store has no index to miss and answers CJK text of any length; it
    adds "too_many" (more unsold books in the region than it will score) and
    "timeout" (scoring ran past its deadline)."""

    candidates: list[FillCandidate]
    skipped: str | None = None


async def _bound_fill_session(session: AsyncSession) -> None:
    """The first statements of a fill's transaction on Postgres: nothing it runs
    is unbounded, and nothing it runs can write."""
    await session.execute(text(f"SET LOCAL statement_timeout = {int(FILL_STATEMENT_TIMEOUT_MS)}"))
    await session.execute(text("SET LOCAL transaction_read_only = on"))


async def _prepare_fill(session: AsyncSession) -> bool:
    """Bounds and settles the session. The first statement is the timeout, so
    nothing a fill runs is unbounded. Returns whether the server can run it: the
    fill's index and text use normalize(), which needs a UTF8 server."""
    if dialect_name(session) != "postgresql":
        raise NotImplementedError("the stored fill needs PostgreSQL with the pg_trgm and unaccent extensions")
    await _bound_fill_session(session)
    encoding = (await session.execute(text(
        "SELECT set_config('jit', 'off', true), "
        f"set_config('work_mem', '{SEARCH_WORK_MEM}', true), "
        f"set_config('pg_trgm.word_similarity_threshold', '{WORD_SIMILARITY_THRESHOLD}', true), "
        "current_setting('server_encoding')"
    ))).one()[3]
    return encoding == "UTF8"


def _eligible(sql: _Sql, alias: str, region: str) -> str:
    """The one place that says which books are fill candidates."""
    return f"{alias}.region = CAST({sql.bind(region)} AS region_enum) AND {alias}.{_UNSOLD}"


def _person_condition(sql: _Sql, name_column: str, name: str) -> str:
    """Folded trigram prefilter (the index), then the exact squashed equality."""
    query = sql.bind(name)
    return (
        f"public.libex_fold(CAST({query} AS text)) OPERATOR(public.<%) public.libex_fold({name_column}) "
        f"AND {_SQUASHED.format(name=name_column)} = {_SQUASHED.format(name=f'CAST({query} AS text)')}"
    )


def _person_filters(sql: _Sql, author: str | None, narrator: str | None) -> list[str]:
    """Conditions on a book `b` that each supplied person is one of its people."""
    filters = []
    if author is not None:
        filters.append(
            "EXISTS (SELECT 1 FROM author_book ab JOIN authors au ON au.id = ab.author_id "
            "WHERE ab.book_asin = b.asin AND ab.book_region = b.region AND "
            f"{_person_condition(sql, 'au.name', author)})"
        )
    if narrator is not None:
        filters.append(
            "EXISTS (SELECT 1 FROM book_narrator bn WHERE bn.book_asin = b.asin AND bn.book_region = b.region AND "
            f"{_person_condition(sql, 'bn.narrator_name', narrator)})"
        )
    return filters


def _fill_title_query(
    title: str, series: str, cjk: bool, region: str, author: str | None, narrator: str | None, scan_limit: int,
) -> tuple[str, dict[str, Any]]:
    sql = _Sql()
    if cjk:
        # Narrowed through the unsold index by the whole text, which is NFKC
        # and folded on both sides, then compared as the text is, after NFKC.
        pattern = sql.bind("%" + _like_literal(title) + "%")
        narrow = f"public.libex_fold(CAST({pattern} AS text))"
        normalized = ("normalize(b.title, NFKC)", "normalize(b.subtitle, NFKC)")
        after = " OR ".join(f"{n} ILIKE {pattern} {_ESCAPE}" for n in normalized)
        predicate = f"{_FILL_FOLDED} LIKE {narrow} {_ESCAPE} AND ({after})"
        length = sql.bind(float(len(title)))
        matched = ", ".join(f"CASE WHEN {n} ILIKE {pattern} {_ESCAPE} THEN char_length({n}) END" for n in normalized)
        score = f"(CAST({length} AS real) / greatest(least({matched}), 1))"
        source = (
            f"WITH k AS (SELECT b.asin, b.region FROM books b WHERE {_eligible(sql, 'b', region)} AND {predicate}) "
        )
        ws = cov = score
        series_columns = (
            "CAST(NULL AS text) AS series_title, CAST(NULL AS text) AS series_position, "
            "CAST(NULL AS real) AS series_ws, CAST(NULL AS real) AS series_cov"
        )
        lateral = ""
    else:
        query = f"public.libex_fold(CAST({sql.bind(title)} AS text))"
        series_query = f"public.libex_fold(CAST({sql.bind(series)} AS text))"
        source = (
            f"WITH t AS (SELECT b.asin, b.region FROM books b WHERE {_eligible(sql, 'b', region)} "
            f"AND {query} OPERATOR(public.<%) {_FILL_FOLDED}), "
            "s AS (SELECT bs.book_asin AS asin, bs.book_region AS region FROM series se "
            "JOIN book_series bs ON bs.series_asin = se.asin AND bs.series_region = se.region "
            "JOIN books b ON b.asin = bs.book_asin AND b.region = bs.book_region "
            f"WHERE se.region = CAST({sql.bind(region)} AS region_enum) "
            f"AND {series_query} OPERATOR(public.<%) public.libex_fold(se.title) "
            f"AND {_eligible(sql, 'b', region)}), "
            "k AS (SELECT asin, region FROM t UNION SELECT asin, region FROM s) "
        )
        ws = f"public.word_similarity({query}, {_FILL_FOLDED})"
        cov = f"public.similarity({query}, {_FILL_FOLDED})"
        series_columns = "sr.series_title, sr.series_position, sr.series_ws, sr.series_cov"
        lateral = (
            "LEFT JOIN LATERAL (SELECT se.title AS series_title, bs.position AS series_position, "
            f"public.word_similarity({series_query}, public.libex_fold(se.title)) AS series_ws, "
            f"public.similarity({series_query}, public.libex_fold(se.title)) AS series_cov "
            "FROM book_series bs JOIN series se ON se.asin = bs.series_asin AND se.region = bs.series_region "
            "WHERE bs.book_asin = b.asin AND bs.book_region = b.region "
            "ORDER BY series_ws DESC, series_cov DESC, se.asin LIMIT 1) sr ON true "
        )
    where = _person_filters(sql, author, narrator)
    statement = (
        f"{source}SELECT b.asin AS asin, CAST(b.region AS text) AS region, b.title AS title, b.subtitle AS subtitle, "
        f"{_FILL_FOLDED} AS folded_title, {ws} AS ws, {cov} AS cov, {series_columns} "
        f"FROM k JOIN books b ON b.asin = k.asin AND b.region = k.region {lateral}"
        f"{'WHERE ' + ' AND '.join(where) + ' ' if where else ''}"
        f"ORDER BY cov DESC, ws DESC, b.asin LIMIT {int(scan_limit) + 1}"
    )
    return statement, sql.params


def _candidate(row: Any) -> FillCandidate:
    return FillCandidate(
        asin=row.asin, region=row.region, title=row.title, subtitle=row.subtitle,
        folded_title=row.folded_title, ws=row.ws, cov=row.cov,
        series_title=row.series_title, series_position=row.series_position,
        series_ws=row.series_ws, series_cov=row.series_cov,
    )


async def fill_title_candidates(
    session: AsyncSession,
    region: str,
    title: str,
    *,
    series: str | None = None,
    author: str | None = None,
    narrator: str | None = None,
    max_scan: int = FILL_MAX_SCAN,
    seconds: float = FILL_SQLITE_SECONDS,
) -> FillScan:
    """The unsold books of `region` whose title and subtitle, or whose series
    name, clear the match bar for the text, each with its match components. A
    supplied author or narrator must also match one of the book's people.

    `series` is the text the series name is matched against (the caller strips
    a trailing position from it); it defaults to the title text. Stopwords are
    dropped from the title side and kept on the series side, as they are
    measured. Candidates are ordered by coverage, then word similarity, then
    ASIN, so the order is the same on every request. Reaching `max_scan + 1`
    candidates returns none, flagged "broad": a truncated set is never scored.
    On SQLite the region's unsold books are scored here, within `seconds`.

    On Postgres the session should be fresh: the first statement run on it is
    the timeout."""
    field = _field("title", title)
    series_text = _clean(series if series is not None else title)
    people = [_clean(p) for p in (author, narrator)]
    if field is None or not _matchable(field[0], series_text, *people):
        return FillScan([], "unmatchable")
    value, cjk = field
    if dialect_name(session) == "sqlite":
        from libex_core.storage.read import _fill_sqlite

        return await _fill_sqlite.title_candidates(
            session, region, value, cjk, series_text or value, *people, max_scan, FILL_SQLITE_MAX_ROWS, seconds)
    if cjk and _trigram_count(value) == 0:
        return FillScan([], "cjk_unindexed")
    if not await _prepare_fill(session):
        return FillScan([], "unsupported_encoding")
    statement, params = _fill_title_query(value, series_text or value, cjk, region, *people, max_scan)
    rows = await _rows(session, statement, params)
    if len(rows) > max_scan:
        return FillScan([], "broad")
    return FillScan([_candidate(r) for r in rows])


def _fill_person_query(
    region: str, author: str | None, narrator: str | None, limit: int,
) -> tuple[str, dict[str, Any]]:
    sql = _Sql()
    if author is not None:
        driver = (
            "SELECT ab.book_asin AS asin, ab.book_region AS region FROM authors au "
            "JOIN author_book ab ON ab.author_id = au.id "
            f"WHERE au.region = CAST({sql.bind(region)} AS region_enum) AND {_person_condition(sql, 'au.name', author)}"
        )
        others = _person_filters(sql, None, narrator)
    else:
        driver = (
            "SELECT bn.book_asin AS asin, bn.book_region AS region FROM narrators nr "
            "JOIN book_narrator bn ON bn.narrator_name = nr.name "
            f"WHERE bn.book_region = CAST({sql.bind(region)} AS region_enum) AND {_person_condition(sql, 'nr.name', narrator)}"
        )
        others = []
    where = [_eligible(sql, "b", region), *others]
    statement = (
        f"WITH m AS (SELECT DISTINCT asin, region FROM ({driver}) d) "
        "SELECT b.asin AS asin, CAST(b.region AS text) AS region, b.title AS title, b.subtitle AS subtitle, "
        f"{_FILL_FOLDED} AS folded_title, CAST(NULL AS real) AS ws, CAST(NULL AS real) AS cov, "
        "sr.series_title, sr.series_position, CAST(NULL AS real) AS series_ws, CAST(NULL AS real) AS series_cov "
        "FROM m JOIN books b ON b.asin = m.asin AND b.region = m.region "
        "LEFT JOIN LATERAL (SELECT se.title AS series_title, bs.position AS series_position, "
        f"{_POSITION_NUMBER} AS number "
        "FROM book_series bs JOIN series se ON se.asin = bs.series_asin AND se.region = bs.series_region "
        "WHERE bs.book_asin = b.asin AND bs.book_region = b.region "
        "ORDER BY se.title, se.asin LIMIT 1) sr ON true "
        f"WHERE {' AND '.join(where)} "
        "ORDER BY sr.series_title NULLS LAST, sr.number NULLS LAST, b.release_date DESC NULLS LAST, b.title, b.asin "
        f"LIMIT {int(limit)}"
    )
    return statement, sql.params


async def fill_person_candidates(
    session: AsyncSession,
    region: str,
    *,
    author: str | None = None,
    narrator: str | None = None,
    limit: int = FILL_PERSON_LIMIT,
    seconds: float = FILL_SQLITE_SECONDS,
) -> FillScan:
    """The unsold books of `region` by exactly this author and, when given,
    narrator. A name matches when it is the same after case, accents,
    punctuation and spaces are removed, never when it is merely close.

    Ordered by series name, series position as a number, release date newest
    first, title and ASIN, so a series stays together and in order, and cut at
    `limit` (FILL_PERSON_LIMIT by default) in that order.

    On Postgres the session should be fresh: the first statement run on it is
    the timeout."""
    names = [_clean(n) for n in (author, narrator)]
    if author is None and narrator is None:
        raise ValueError("an author or a narrator is required")
    if not _matchable(*names):
        return FillScan([], "unmatchable")
    if dialect_name(session) == "sqlite":
        from libex_core.storage.read import _fill_sqlite

        return await _fill_sqlite.person_candidates(
            session, region, *names, limit, FILL_SQLITE_MAX_ROWS, seconds)
    if not await _prepare_fill(session):
        return FillScan([], "unsupported_encoding")
    statement, params = _fill_person_query(region, *names, limit)
    return FillScan([_candidate(r) for r in await _rows(session, statement, params)])


async def hydrate_fill_books(session: AsyncSession, candidates: list[FillCandidate]) -> list[dict[str, Any]]:
    """The full records of the fills a page will show, in the order given. The
    only way a fill leaves this module: the single lookups' own record. On
    Postgres the session should be fresh, as for the candidate reads: the first
    statement run on it is the timeout."""
    if len(candidates) > FILL_HYDRATE_LIMIT:
        raise ValueError(f"at most {FILL_HYDRATE_LIMIT} fills are hydrated at once")
    if candidates and dialect_name(session) == "postgresql":
        await _bound_fill_session(session)
    return await _hydrate_books(session, [(c.asin, c.region) for c in candidates])
