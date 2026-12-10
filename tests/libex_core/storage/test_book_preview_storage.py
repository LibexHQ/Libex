"""
books.goodreads_ratings, books.sample_url and books.is_preview_enabled. An
incoming non-null value wins (is_preview_enabled going true to false is a value
Audible stated, not a loss) and a NULL keeps what is stored, so a write that
does not carry the fields never clears them. The readers serve them as
camelCase, None for a row never fetched.

Run on SQLite and, when Docker is there, Postgres, since the merges are SQL
expressions the two backends execute separately.
"""

# Standard library
from datetime import datetime, timezone

# Third party
import pytest

# Local
from libex_core.storage.models import Book
from libex_core.storage.read.books import get_book, search_books
from libex_core.storage.read.shapes import book_to_dict
from libex_core.storage.write.params import book_params
from tests.libex_core.storage.test_description_html_storage import (  # noqa: F401
    ASIN,
    _book,
    _write,
    backend,
)

NOW = datetime(2026, 3, 1, 12, 0, tzinfo=timezone.utc)
RATINGS = {"count": "395,108 ratings", "rating": "4.0 on", "rating_num": 4.0}
NEWER = {"count": "400,000 ratings", "rating": "4.1 on", "rating_num": 4.1}
URL = "https://samples.example/a.mp3"
OTHER_URL = "https://samples.example/b.mp3"

# (column, key in the writer dict, first value, a later different value)
FIELDS = [
    pytest.param("goodreads_ratings", "goodreadsRatings", RATINGS, NEWER, id="goodreads_ratings"),
    pytest.param("sample_url", "sampleUrl", URL, OTHER_URL, id="sample_url"),
    pytest.param("is_preview_enabled", "isPreviewEnabled", True, False, id="is_preview_enabled"),
]


def test_book_params_binds_the_three_and_defaults_them_to_none():
    bound = book_params(
        _book(goodreadsRatings=RATINGS, sampleUrl=URL, isPreviewEnabled=False), NOW
    )
    assert (bound["goodreads_ratings"], bound["sample_url"], bound["is_preview_enabled"]) == (
        RATINGS, URL, False,
    )
    bare = book_params(_book(), NOW)
    assert bare["goodreads_ratings"] is None and bare["sample_url"] is None
    assert bare["is_preview_enabled"] is None


@pytest.mark.parametrize("column, key, first, later", FIELDS)
async def test_a_new_value_fills_a_null_and_replaces_a_stored_one(backend, column, key, first, later):  # noqa: F811
    await _write(backend, _book())
    assert getattr(await backend.book(), column) is None
    await _write(backend, _book(**{key: first}))
    assert getattr(await backend.book(), column) == first
    await _write(backend, _book(**{key: later}))
    assert getattr(await backend.book(), column) == later


@pytest.mark.parametrize("column, key, first, later", FIELDS)
@pytest.mark.parametrize("confirm", [False, True])
async def test_a_missing_or_null_value_keeps_the_stored_one(backend, column, key, first, later, confirm):  # noqa: F811
    await _write(backend, _book(**{key: first}))
    await _write(backend, _book(title="Retitled"), confirm=confirm)
    await _write(backend, _book(title="Retitled", **{key: None}), confirm=confirm)
    row = await backend.book()
    assert getattr(row, column) == first
    assert row.title == "Retitled"  # the later writes did run


async def test_a_blank_sample_url_never_replaces_the_stored_one(backend):  # noqa: F811
    await _write(backend, _book(sampleUrl=URL))
    for blank in ("", "   "):
        await _write(backend, _book(sampleUrl=blank))
        assert (await backend.book()).sample_url == URL, repr(blank)


async def test_preview_false_replaces_true_and_is_not_read_as_missing(backend):  # noqa: F811
    await _write(backend, _book(isPreviewEnabled=True))
    await _write(backend, _book(isPreviewEnabled=False))
    assert (await backend.book()).is_preview_enabled is False
    await _write(backend, _book())
    assert (await backend.book()).is_preview_enabled is False


async def test_the_three_merge_independently(backend):  # noqa: F811
    await _write(backend, _book(goodreadsRatings=RATINGS, sampleUrl=URL))
    await _write(backend, _book(isPreviewEnabled=False))
    row = await backend.book()
    assert (row.goodreads_ratings, row.sample_url, row.is_preview_enabled) == (RATINGS, URL, False)


async def test_an_ingest_shaped_write_that_names_none_of_them_never_clears_them(backend):  # noqa: F811
    await _write(backend, _book(goodreadsRatings=RATINGS, sampleUrl=URL, isPreviewEnabled=True))
    await _write(backend, {"asin": ASIN, "region": "us", "title": "A Book", "isListenable": True})
    row = await backend.book()
    assert (row.goodreads_ratings, row.sample_url, row.is_preview_enabled) == (RATINGS, URL, True)


def test_book_to_dict_serves_the_three_camel_cased_and_none_when_unset():
    served = book_to_dict(
        Book(asin=ASIN, region="us", title="T", goodreads_ratings=RATINGS,
             sample_url=URL, is_preview_enabled=False), {}
    )
    assert served["goodreadsRatings"] == RATINGS
    assert served["sampleUrl"] == URL
    assert served["isPreviewEnabled"] is False
    bare = book_to_dict(Book(asin=ASIN, region="us", title="T"), {})
    assert bare["goodreadsRatings"] is None and bare["sampleUrl"] is None
    assert bare["isPreviewEnabled"] is None


async def test_a_stored_row_reads_back_through_every_reader_and_an_unfetched_one_as_none(backend):  # noqa: F811
    await _write(backend, _book(goodreadsRatings=RATINGS, sampleUrl=URL, isPreviewEnabled=True))
    await _write(backend, {"asin": "B0BARE0001", "region": "us", "title": "Bare Thing"})
    async with backend.read() as session:
        one = await get_book(session, ASIN, region="us")
        bare = await get_book(session, "B0BARE0001", region="us")
        found = await search_books(session, title="A Book", region="us")
    for served in (one, found[0]):
        assert served["goodreadsRatings"] == RATINGS
        assert served["sampleUrl"] == URL
        assert served["isPreviewEnabled"] is True
    assert bare["goodreadsRatings"] is None and bare["sampleUrl"] is None
    assert bare["isPreviewEnabled"] is None
