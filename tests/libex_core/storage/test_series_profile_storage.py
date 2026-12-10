"""
The series profile fields: authors, narrators and genres merge by name (incoming
NULL or [] never clears; a superset wins with its order; a stored name the
incoming list lacks is kept, appended), the three counters coalesce, a series
named by a book never clears any of them, and the profile_checked_at stamps
move only on a confirmed profile write. The reader serves the six content
fields with None for an unfetched row and never serves the stamp.

Run on SQLite and, when Docker is there, Postgres: the merge is a SQL
expression each backend executes separately.
"""

# Standard library
from contextlib import asynccontextmanager
from datetime import datetime, timezone

# Third party
import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

# Local
from libex_core.storage.base import Base
from libex_core.storage.models import Author, Series
from libex_core.storage.read.series import get_series, search_series, series_to_dict
from libex_core.storage.store import LocalStore
from libex_core.storage.write import write_author_profile, write_books, write_series_profile
from libex_core.storage.write.params import series_params
from tests.libex_core.storage._support import core_tables, create_extensions

pytest.importorskip("aiosqlite")

NOW = datetime(2026, 3, 1, 12, 0, tzinfo=timezone.utc)
SERIES_ASIN = "B0PROFSER1"
LISTS = ["authors", "narrators", "genres"]
COLUMN = {"authors": "profile_authors", "narrators": "narrators", "genres": "genres"}


def _p(*names):
    return [{"name": n} for n in names]


class _Backend:
    def __init__(self, write, read):
        self.write = write
        self.read = read

    async def series(self):
        async with self.read() as session:
            return (await session.execute(select(Series).filter_by(asin=SERIES_ASIN, region="us"))).scalar_one()

    async def author(self):
        async with self.read() as session:
            return (await session.execute(select(Author).filter_by(asin="B0PROFAUT1", region="us"))).scalar_one()


@pytest_asyncio.fixture(params=["sqlite", pytest.param("postgres", marks=pytest.mark.integration)])
async def backend(request):
    if request.param == "sqlite":
        store = LocalStore("sqlite+aiosqlite://")
        await store.upgrade()
        await store.open()
        yield _Backend(store.write, store.session)
        await store.close()
        return
    url = request.getfixturevalue("postgres_url")
    engine = create_async_engine(url, poolclass=NullPool)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all, tables=core_tables())
        await create_extensions(conn)
        await conn.run_sync(Base.metadata.create_all, tables=core_tables())
    factory = async_sessionmaker(engine, expire_on_commit=False)

    @asynccontextmanager
    async def write():
        async with factory() as session:
            yield session
            await session.commit()

    @asynccontextmanager
    async def read():
        async with factory() as session:
            yield session

    yield _Backend(write, read)
    await engine.dispose()


async def _profile(backend, **fields):
    async with backend.write() as session:
        await write_series_profile(
            session, {"asin": SERIES_ASIN, "name": "A Series", "region": "us", **fields}, confirm=True
        )


async def _names(backend, key):
    return [e["name"] for e in getattr(await backend.series(), COLUMN[key])]


# ============================================================
# BINDING
# ============================================================

def test_series_params_binds_the_six_fields_and_a_series_named_by_a_book_binds_none():
    bound = series_params(
        {"asin": "S", "name": "n", "region": "us", "authors": _p("a"), "narrators": _p("n"),
         "genres": _p("g"), "rating": 4.5, "numRatings": 7, "numReviews": 3}, NOW)
    assert (bound["authors"], bound["narrators"], bound["genres"]) == (_p("a"), _p("n"), _p("g"))
    assert (bound["rating"], bound["num_ratings"], bound["num_reviews"]) == (4.5, 7, 3)
    bare = series_params({"asin": "S", "name": "n", "region": "us"}, NOW)
    assert all(bare[k] is None for k in ("authors", "narrators", "genres", "rating", "num_ratings", "num_reviews"))


# ============================================================
# THE NAME MERGE
# ============================================================

@pytest.mark.parametrize("key", LISTS)
async def test_a_superset_wins_with_its_own_order_and_additions(backend, key):
    await _profile(backend, **{key: _p("A", "B")})
    await _profile(backend, **{key: _p("C", "B", "A")})
    assert await _names(backend, key) == ["C", "B", "A"]


@pytest.mark.parametrize("key", LISTS)
async def test_an_incoming_list_missing_a_stored_name_keeps_it_appended(backend, key):
    await _profile(backend, **{key: _p("A", "B", "C")})
    await _profile(backend, **{key: _p("C", "X")})
    assert await _names(backend, key) == ["C", "X", "A", "B"]


@pytest.mark.parametrize("key", LISTS)
async def test_the_kept_element_is_the_stored_one_whole(backend, key):
    await _profile(backend, **{key: [{"name": "A", "asin": "B0AAAAAAAA"}, {"name": "B"}]})
    await _profile(backend, **{key: _p("B")})
    assert getattr(await backend.series(), COLUMN[key]) == [{"name": "B"}, {"name": "A", "asin": "B0AAAAAAAA"}]


@pytest.mark.parametrize("key", LISTS)
@pytest.mark.parametrize("empty", [None, []], ids=["null", "empty"])
async def test_a_null_or_empty_incoming_list_never_clears_the_stored_one(backend, key, empty):
    await _profile(backend, **{key: _p("A", "B")})
    await _profile(backend, **{key: empty})
    assert await _names(backend, key) == ["A", "B"]


@pytest.mark.parametrize("key", LISTS)
async def test_a_stored_null_is_filled_and_an_empty_first_answer_is_kept_as_empty(backend, key):
    await _profile(backend)
    assert getattr(await backend.series(), COLUMN[key]) is None
    await _profile(backend, **{key: []})
    assert getattr(await backend.series(), COLUMN[key]) == []
    await _profile(backend, **{key: _p("A")})
    assert await _names(backend, key) == ["A"]


@pytest.mark.parametrize("key", LISTS)
async def test_a_same_name_element_with_a_null_subfield_keeps_the_stored_one(backend, key):
    await _profile(backend, **{key: [{"name": "A", "asin": "B0AAAAAAAA"}, {"name": "B", "asin": "B0BBBBBBBB"}]})
    await _profile(backend, **{key: [{"name": "A", "asin": None}, {"name": "C", "asin": None}]})
    assert getattr(await backend.series(), COLUMN[key]) == [
        {"name": "A", "asin": "B0AAAAAAAA"}, {"name": "C", "asin": None}, {"name": "B", "asin": "B0BBBBBBBB"},
    ]


@pytest.mark.parametrize("key", LISTS)
async def test_a_same_name_element_with_a_new_value_takes_it_and_other_names_are_untouched(backend, key):
    await _profile(backend, **{key: [{"name": "A", "asin": "B0AAAAAAAA", "x": 1}, {"name": "B", "asin": "B0BBBBBBBB"}]})
    await _profile(backend, **{key: [{"name": "B", "asin": "B0NEWNEWNE"}, {"name": "A", "asin": None}]})
    assert getattr(await backend.series(), COLUMN[key]) == [
        {"name": "B", "asin": "B0NEWNEWNE"}, {"name": "A", "asin": "B0AAAAAAAA", "x": 1},
    ]


@pytest.mark.parametrize("key", LISTS)
async def test_two_stored_elements_of_one_name_overlay_onto_the_first(backend, key):
    await _profile(backend, **{key: [{"name": "A", "asin": "B0FIRSTAAA"}, {"name": "A", "asin": "B0SECONDAAA"}]})
    await _profile(backend, **{key: [{"name": "A", "asin": None, "x": 1}]})
    assert getattr(await backend.series(), COLUMN[key]) == [{"name": "A", "asin": "B0FIRSTAAA", "x": 1}]


async def test_names_match_exactly_so_a_case_difference_is_a_different_name(backend):
    await _profile(backend, authors=_p("Ann"))
    await _profile(backend, authors=_p("ann"))
    assert await _names(backend, "authors") == ["ann", "Ann"]


async def test_the_three_lists_merge_independently(backend):
    await _profile(backend, authors=_p("A"), narrators=_p("N"), genres=_p("G"))
    await _profile(backend, authors=_p("B"), narrators=[], genres=_p("G", "H"))
    assert await _names(backend, "authors") == ["B", "A"]
    assert await _names(backend, "narrators") == ["N"]
    assert await _names(backend, "genres") == ["G", "H"]


# ============================================================
# SCALARS AND THE BOOK PATH
# ============================================================

async def test_the_counters_coalesce_so_none_keeps_and_a_value_replaces_even_zero(backend):
    await _profile(backend, rating=4.5, numRatings=10, numReviews=4)
    await _profile(backend, rating=None, numRatings=None, numReviews=None)
    row = await backend.series()
    assert (row.rating, row.num_ratings, row.num_reviews) == (4.5, 10, 4)
    await _profile(backend, rating=0, numRatings=0, numReviews=0)
    row = await backend.series()
    assert (row.rating, row.num_ratings, row.num_reviews) == (0, 0, 0)


async def test_a_book_naming_the_series_after_a_profile_leaves_all_seven_intact(backend):
    await _profile(backend, authors=_p("A"), narrators=_p("N"), genres=_p("G"),
                   rating=4.5, numRatings=10, numReviews=4)
    before = await backend.series()
    stamp = before.profile_checked_at
    assert stamp is not None
    async with backend.write() as session:
        await write_books(session, [{
            "asin": "B0PROFBOOK", "region": "us", "title": "T",
            "series": [{"asin": SERIES_ASIN, "name": "A Series", "position": "1"}],
        }])
    row = await backend.series()
    assert row.profile_authors == _p("A") and row.narrators == _p("N") and row.genres == _p("G")
    assert (row.rating, row.num_ratings, row.num_reviews) == (4.5, 10, 4)
    assert row.profile_checked_at == stamp


async def test_a_series_first_named_by_a_book_has_every_new_column_null(backend):
    async with backend.write() as session:
        await write_books(session, [{
            "asin": "B0PROFBOOK", "region": "us", "title": "T",
            "series": [{"asin": SERIES_ASIN, "name": "A Series", "position": "1"}],
        }])
    row = await backend.series()
    assert [row.profile_authors, row.narrators, row.genres, row.rating, row.num_ratings,
            row.num_reviews, row.profile_checked_at] == [None] * 7


# ============================================================
# THE STAMPS
# ============================================================

async def test_the_series_stamp_is_set_by_a_confirmed_profile_only(backend):
    async with backend.write() as session:
        await write_series_profile(session, {"asin": SERIES_ASIN, "name": "S", "region": "us"})
    assert (await backend.series()).profile_checked_at is None
    await _profile(backend)
    assert (await backend.series()).profile_checked_at is not None


async def test_the_author_stamp_is_set_by_a_confirmed_profile_only_and_never_by_a_book(backend):
    async with backend.write() as session:
        await write_books(session, [{
            "asin": "B0PROFBOOK", "region": "us", "title": "T",
            "authors": [{"asin": "B0PROFAUT1", "name": "An Author", "region": "us"}],
        }])
    assert (await backend.author()).profile_checked_at is None
    async with backend.write() as session:
        await write_author_profile(session, {"asin": "B0PROFAUT1", "name": "An Author", "region": "us"})
    assert (await backend.author()).profile_checked_at is None
    async with backend.write() as session:
        await write_author_profile(session, {"asin": "B0PROFAUT1", "name": "An Author", "region": "us"}, confirm=True)
    first = (await backend.author()).profile_checked_at
    assert first is not None
    async with backend.write() as session:
        await write_author_profile(session, {"asin": "B0PROFAUT1", "name": "An Author", "region": "us"})
    assert (await backend.author()).profile_checked_at == first


# ============================================================
# READS
# ============================================================

async def test_reads_serve_the_six_fields_and_none_for_an_unfetched_row_and_never_the_stamp(backend):
    async with backend.write() as session:
        await write_series_profile(session, {"asin": SERIES_ASIN, "name": "S", "region": "us"})
    async with backend.read() as session:
        bare = await get_series(session, SERIES_ASIN, region="us")
    assert bare["authors"] is None and bare["narrators"] is None and bare["genres"] is None
    assert bare["rating"] is None and bare["numRatings"] is None and bare["numReviews"] is None
    await _profile(backend, authors=_p("A"), narrators=_p("N"), genres=_p("G"),
                   rating=4.5, numRatings=10, numReviews=4)
    async with backend.read() as session:
        full = await get_series(session, SERIES_ASIN, region="us")
        found = await search_series(session, "Series", region="us")
    expected = {"authors": _p("A"), "narrators": _p("N"), "genres": _p("G"),
                "rating": 4.5, "numRatings": 10, "numReviews": 4}
    assert {k: full[k] for k in expected} == expected
    assert {k: found[0][k] for k in expected} == expected
    assert not [k for k in full if "heck" in k] and "profile_authors" not in full
    assert series_to_dict(await backend.series())["authors"] == _p("A")
