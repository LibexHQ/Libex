"""
books.description_html, books.summary_html and series.description_html: the
raw markup beside the stripped text. A longer answer replaces the stored markup,
a shorter, blank or missing one never does, a series named by a book's
relationships cannot clear it, and a manual entry's first Audible answer fills
it. The readers serve the stored values.

Run on SQLite and, when Docker is there, Postgres, since the merges are SQL
expressions the two backends execute separately.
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
from libex_core.storage.models import Book, Series
from libex_core.storage.read.books import get_book
from libex_core.storage.read.search import search_series_ranked
from libex_core.storage.read.series import get_series, search_series, series_to_dict
from libex_core.storage.read.shapes import book_to_dict
from libex_core.storage.store import LocalStore
from libex_core.storage.write import write_books, write_series_profile
from libex_core.storage.write.params import book_params, series_params
from tests.libex_core.storage._support import core_tables, create_extensions

pytest.importorskip("aiosqlite")

NOW = datetime(2026, 3, 1, 12, 0, tzinfo=timezone.utc)
ASIN = "B0HTMLST01"
SERIES_ASIN = "B0HTMLSER1"

SHORT = "<p>short</p>"
LONG = "<p>a good deal <b>longer</b> than the short one</p>"
LONGER = "<p>a good deal <b>longer</b> than the short one, and longer again</p>"

# (column, key in the writer dict)
BOOK_TWINS = [
    pytest.param("description_html", "descriptionHtml", id="description_html"),
    pytest.param("summary_html", "summaryHtml", id="summary_html"),
]
BLANKS = ["", "   ", "\t\n", None]


class _Backend:
    def __init__(self, name, write, read):
        self.name = name
        self.write = write
        self.read = read

    async def book(self, asin=ASIN):
        async with self.read() as session:
            return (await session.execute(select(Book).filter_by(asin=asin, region="us"))).scalar_one()

    async def series(self, asin=SERIES_ASIN):
        async with self.read() as session:
            return (await session.execute(select(Series).filter_by(asin=asin, region="us"))).scalar_one()


@pytest_asyncio.fixture(params=["sqlite", pytest.param("postgres", marks=pytest.mark.integration)])
async def backend(request):
    if request.param == "sqlite":
        store = LocalStore("sqlite+aiosqlite://")
        await store.upgrade()
        await store.open()
        yield _Backend("sqlite", store.write, store.session)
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

    yield _Backend("postgres", write, read)
    await engine.dispose()


def _book(**fields):
    return {"asin": ASIN, "region": "us", "title": "A Book", **fields}


async def _write(backend, *books, confirm=False):
    async with backend.write() as session:
        await write_books(session, list(books), confirm=confirm)


async def _write_series(backend, **fields):
    async with backend.write() as session:
        await write_series_profile(
            session, {"asin": SERIES_ASIN, "name": "A Series", "region": "us", **fields}
        )


# ============================================================
# BINDING
# ============================================================

def test_book_params_binds_the_twins_and_defaults_them_to_none():
    bound = book_params(_book(descriptionHtml=LONG, summaryHtml=SHORT), NOW)
    assert (bound["description_html"], bound["summary_html"]) == (LONG, SHORT)
    bare = book_params(_book(), NOW)
    assert bare["description_html"] is None and bare["summary_html"] is None


def test_series_params_binds_the_twin_and_a_series_named_by_a_book_binds_none():
    assert series_params(
        {"asin": SERIES_ASIN, "name": "S", "region": "us", "descriptionHtml": LONG}, NOW
    )["description_html"] == LONG
    assert series_params({"asin": SERIES_ASIN, "name": "S", "region": "us"}, NOW)["description_html"] is None


# ============================================================
# BOOK WRITER
# ============================================================

@pytest.mark.parametrize("column, key", BOOK_TWINS)
async def test_a_longer_later_html_replaces_the_stored_html(backend, column, key):
    await _write(backend, _book(**{key: LONG}))
    await _write(backend, _book(**{key: LONGER}))
    assert getattr(await backend.book(), column) == LONGER


@pytest.mark.parametrize("column, key", BOOK_TWINS)
async def test_a_null_column_is_filled_by_the_first_html(backend, column, key):
    await _write(backend, _book())
    assert getattr(await backend.book(), column) is None
    await _write(backend, _book(**{key: SHORT}))
    assert getattr(await backend.book(), column) == SHORT


@pytest.mark.parametrize("column, key", BOOK_TWINS)
@pytest.mark.parametrize("worse", ["shorter", *BLANKS], ids=repr)
@pytest.mark.parametrize("confirm", [False, True])
async def test_a_shorter_blank_or_missing_html_never_replaces_the_stored_html(
    backend, column, key, worse, confirm
):
    await _write(backend, _book(**{key: LONG}))
    incoming = SHORT if worse == "shorter" else worse
    await _write(backend, _book(title="Retitled", **{key: incoming}), confirm=confirm)
    row = await backend.book()
    assert getattr(row, column) == LONG
    assert row.title == "Retitled"  # the second write did run


@pytest.mark.parametrize("column, key", BOOK_TWINS)
async def test_a_write_that_omits_the_key_leaves_the_stored_html(backend, column, key):
    await _write(backend, _book(**{key: LONG}))
    await _write(backend, _book(title="Retitled"))
    assert getattr(await backend.book(), column) == LONG


async def test_the_two_twins_merge_independently(backend):
    await _write(backend, _book(descriptionHtml=LONG, summaryHtml=SHORT))
    await _write(backend, _book(descriptionHtml=SHORT, summaryHtml=LONG))
    row = await backend.book()
    assert (row.description_html, row.summary_html) == (LONG, LONG)


@pytest.mark.parametrize("column, key", BOOK_TWINS)
async def test_a_manual_entrys_first_audible_answer_fills_the_html_even_when_shorter(
    backend, column, key
):
    await _write(backend, _book(manualEntry=True, **{key: LONGER}))
    await _write(backend, _book(**{key: SHORT}), confirm=True)
    assert getattr(await backend.book(), column) == SHORT  # the relist, as for the text


@pytest.mark.parametrize("column, key", BOOK_TWINS)
@pytest.mark.parametrize("blank", BLANKS, ids=repr)
async def test_a_manual_entrys_relist_with_a_blank_keeps_the_typed_in_html(backend, column, key, blank):
    await _write(backend, _book(manualEntry=True, **{key: LONGER}))
    await _write(backend, _book(**{key: blank}), confirm=True)
    assert getattr(await backend.book(), column) == LONGER


async def test_a_manual_entry_with_no_html_is_filled_by_the_relist(backend):
    await _write(backend, _book(manualEntry=True, description="typed"))
    await _write(backend, _book(description="listed", descriptionHtml="<p>listed</p>"), confirm=True)
    row = await backend.book()
    assert row.description_html == "<p>listed</p>"


# ============================================================
# SERIES WRITER
# ============================================================

async def test_a_longer_later_series_html_replaces_and_a_worse_one_does_not(backend):
    await _write_series(backend, description="d", descriptionHtml=LONG)
    await _write_series(backend, description="d", descriptionHtml=LONGER)
    assert (await backend.series()).description_html == LONGER
    for worse in (SHORT, *BLANKS):
        await _write_series(backend, description="d", descriptionHtml=worse)
        assert (await backend.series()).description_html == LONGER, repr(worse)


async def test_a_series_named_by_a_books_relationships_does_not_clear_the_stored_html(backend):
    await _write_series(backend, description="d", descriptionHtml=LONG)
    ref = {"asin": SERIES_ASIN, "name": "A Series", "region": "us", "position": "1"}
    await _write(backend, _book(series=[ref]))
    row = await backend.series()
    assert row.description_html == LONG
    # And the reference is a real one: the link row it makes is what proves
    # the series upsert ran with a NULL bind.
    await _write(backend, _book(series=[{**ref, "description": "x", "descriptionHtml": None}]))
    assert (await backend.series()).description_html == LONG


async def test_a_series_first_stored_from_a_book_is_filled_by_a_later_profile(backend):
    await _write(backend, _book(series=[{"asin": SERIES_ASIN, "name": "A Series", "region": "us"}]))
    assert (await backend.series()).description_html is None
    await _write_series(backend, description="d", descriptionHtml=SHORT)
    assert (await backend.series()).description_html == SHORT


# ============================================================
# READERS
# ============================================================

def test_book_to_dict_serves_the_stored_twins_and_null_when_unset():
    served = book_to_dict(
        Book(asin=ASIN, region="us", title="T", description="d", summary="s",
             description_html=LONG, summary_html=SHORT), {}
    )
    assert (served["descriptionHtml"], served["summaryHtml"]) == (LONG, SHORT)
    assert (served["description"], served["summary"]) == ("d", "s")
    bare = book_to_dict(Book(asin=ASIN, region="us", title="T"), {})
    assert bare["descriptionHtml"] is None and bare["summaryHtml"] is None


def test_series_to_dict_serves_the_stored_twin_and_null_when_unset():
    served = series_to_dict(Series(asin=SERIES_ASIN, region="us", title="S", description="d", description_html=LONG))
    assert served["descriptionHtml"] == LONG and served["description"] == "d"
    assert series_to_dict(Series(asin=SERIES_ASIN, region="us", title="S"))["descriptionHtml"] is None


async def test_a_stored_row_reads_back_with_its_html_through_every_reader(backend):
    await _write(backend, _book(descriptionHtml=LONG, summaryHtml=SHORT))
    await _write_series(backend, description="d", descriptionHtml=LONGER)
    async with backend.read() as session:
        book = await get_book(session, ASIN, region="us")
        one = await get_series(session, SERIES_ASIN, region="us")
        found = await search_series(session, "A Series", region="us")
    assert (book["descriptionHtml"], book["summaryHtml"]) == (LONG, SHORT)
    assert one["descriptionHtml"] == LONGER
    assert [s["descriptionHtml"] for s in found] == [LONGER]


async def test_the_ranked_series_search_serves_the_stored_html_on_postgres(backend):
    if backend.name == "sqlite":
        pytest.skip("the ranked search needs Postgres")
    await _write_series(backend, description="d", descriptionHtml=LONGER)
    async with backend.read() as session:
        ranked = await search_series_ranked(session, "A Series", region="us")
    assert [s["descriptionHtml"] for s in ranked] == [LONGER]
