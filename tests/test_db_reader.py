"""
DB reader service unit tests.
Tests dict reconstruction, field mapping, and error handling.
All DB interactions are mocked — we test our logic not SQLAlchemy.
"""

# Standard library
import logging
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

# Third party
import pytest
from sqlalchemy.exc import IntegrityError

# Local
from libex_core.storage.read.shapes import series_positions_by_book
from app.services.db.reader import (
    _book_to_dict,
    _audible_link,
    get_book_from_db,
    get_books_from_db,
    get_author_from_db,
    get_author_books_from_db,
    get_series_from_db,
    get_series_books_from_db,
    search_series_from_db,
    get_track_from_db,
    get_db_stats,
    search_books_from_db,
    get_books_by_sku_from_db,
    get_distinct_plans_from_db,
    get_distinct_genres_from_db,
    get_books_by_plan_from_db,
    get_vvab_books_from_db,
    get_new_releases_from_db,
    get_coming_soon_from_db,
    get_stored_genres,
)


# ============================================================
# MOCK FACTORIES
# ============================================================

def _make_genre(asin="G001", name="Science Fiction", type_="Genres"):
    g = MagicMock()
    g.asin = asin
    g.name = name
    g.type = type_
    g.updated_at = datetime(2024, 1, 1, tzinfo=timezone.utc)
    return g


def _make_narrator(name="Test Narrator"):
    n = MagicMock()
    n.name = name
    n.updated_at = datetime(2024, 1, 1, tzinfo=timezone.utc)
    return n


def _make_author(id_=1, asin="B000APF21M", name="Frank Herbert", region="us"):
    a = MagicMock()
    a.id = id_
    a.asin = asin
    a.name = name
    a.region = region
    a.description = "An author."
    a.image = "https://example.com/img.jpg"
    a.updated_at = datetime(2024, 1, 1, tzinfo=timezone.utc)
    a.genres = []
    return a


def _make_series(asin="B00SERIES1", title="Dune Chronicles", region="us", audible_extras=None, extras_withheld=None):
    s = MagicMock()
    s.audible_extras = audible_extras
    s.extras_withheld = extras_withheld
    s.asin = asin
    s.title = title
    s.description = "A great series."
    s.region = region
    s.updated_at = datetime(2024, 1, 1, tzinfo=timezone.utc)
    return s


def _make_book(asin="B08G9PRS1K", title="Test Book", region="us"):
    b = MagicMock()
    b.asin = asin
    b.title = title
    b.subtitle = None
    b.region = region
    b.description = "A description."
    b.summary = "A summary."
    b.description_html = "<p>A description.</p>"
    b.summary_html = "<p>A summary.</p>"
    b.goodreads_ratings = None
    b.sample_url = None
    b.is_preview_enabled = None
    b.publisher = "Test Publisher"
    b.copyright = None
    b.isbn = "9780000000000"
    b.language = "english"
    b.rating = 4.5
    b.release_date = datetime(2021, 1, 1, tzinfo=timezone.utc)
    b.length_minutes = 600
    b.explicit = False
    b.whisper_sync = False
    b.has_pdf = False
    b.image = "https://example.com/cover.jpg"
    b.book_format = None
    b.content_type = "Product"
    b.content_delivery_type = "SinglePartBook"
    b.episode_number = None
    b.episode_type = None
    b.sku = None
    b.sku_group = None
    b.is_listenable = True
    b.is_buyable = True
    b.is_vvab = False
    b.plans = ["US Minerva"]
    b.num_ratings = 1234
    b.num_reviews = 56
    b.publication_name = "A Publication"
    b.publication_datetime = datetime(2021, 1, 1, tzinfo=timezone.utc)
    b.extended_product_description = "An extended description."
    b.product_state = "AVAILABLE"
    b.audible_extras = {}
    b.extras_withheld = None
    b.updated_at = datetime(2024, 1, 1, tzinfo=timezone.utc)
    b.authors = [_make_author()]
    b.narrators = [_make_narrator()]
    b.genres = [_make_genre()]
    b.series = [_make_series()]
    return b


def _make_session_with_book(book=None):
    """Session that returns a single book from scalar_one_or_none."""
    session = AsyncMock()
    scalar_result = MagicMock()
    scalar_result.scalar_one_or_none.return_value = book
    positions_result = MagicMock()
    positions_result.fetchall.return_value = []
    session.execute = AsyncMock(side_effect=[scalar_result, positions_result])
    return session


def _make_session_with_books(books=None):
    """Session that returns multiple books from scalars().all()."""
    session = AsyncMock()
    scalars_result = MagicMock()
    scalars_result.scalars.return_value.all.return_value = books or []
    positions_result = MagicMock()
    positions_result.fetchall.return_value = []
    # For each book we need a positions query, so side_effect rotates
    session.execute = AsyncMock(side_effect=[scalars_result] + [positions_result] * len(books or []))
    return session


class _FakeDriverOrig:
    """A DBAPI-shaped `.orig`, populated the way asyncpg actually populates one
    on a constraint violation -- schema_name/table_name/column_name/
    constraint_name are real attributes on the driver exception, not
    fabricated for the test."""

    def __init__(self):
        self.sqlstate = "23502"
        self.schema_name = "public"
        self.table_name = "books"
        self.column_name = "region"
        self.constraint_name = None


def _dbapi_shaped_error():
    """An IntegrityError carrying a populated `.orig`, so _failure_fields
    exercises the branch where schema/table/column/constraint are real
    values rather than the all-None shape a bare Exception produces."""
    return IntegrityError("INSERT", {}, _FakeDriverOrig())


def _session_raising(error):
    session = AsyncMock()
    session.execute = AsyncMock(side_effect=error)
    return session


# ============================================================
# _audible_link
# ============================================================

def test_audible_link_us_region():
    """US region produces correct Audible URL."""
    assert _audible_link("B08G9PRS1K", "us") == "https://audible.com/pd/B08G9PRS1K"


def test_audible_link_uk_region():
    """UK region produces correct Audible URL."""
    assert _audible_link("B08G9PRS1K", "uk") == "https://audible.co.uk/pd/B08G9PRS1K"


def test_audible_link_unknown_region_falls_back_to_com():
    """Unknown region falls back to .com TLD."""
    assert _audible_link("B08G9PRS1K", "xx") == "https://audible.com/pd/B08G9PRS1K"


# ============================================================
# _book_to_dict
# ============================================================

def test_book_to_dict_returns_asin():
    """Converted dict includes book ASIN."""
    book = _make_book()
    result = _book_to_dict(book, {})
    assert result["asin"] == "B08G9PRS1K"


def test_book_to_dict_returns_title():
    """Converted dict includes book title."""
    book = _make_book()
    result = _book_to_dict(book, {})
    assert result["title"] == "Test Book"


def test_book_to_dict_release_date_is_iso():
    """Release date is converted to ISO 8601 string."""
    book = _make_book()
    result = _book_to_dict(book, {})
    assert result["releaseDate"] is not None
    assert "T" in result["releaseDate"]


def test_book_to_dict_release_date_none_when_missing():
    """Missing release date returns None."""
    book = _make_book()
    book.release_date = None
    result = _book_to_dict(book, {})
    assert result["releaseDate"] is None


def test_book_to_dict_region_in_regions_list():
    """regions list contains the book's region."""
    book = _make_book()
    result = _book_to_dict(book, {})
    assert result["regions"] == ["us"]


def test_book_to_dict_authors_mapped():
    """Authors are mapped to list of dicts with correct fields."""
    book = _make_book()
    result = _book_to_dict(book, {})
    assert isinstance(result["authors"], list)
    assert len(result["authors"]) == 1
    assert result["authors"][0]["name"] == "Frank Herbert"
    assert result["authors"][0]["asin"] == "B000APF21M"
    assert "regions" in result["authors"][0]


def test_book_to_dict_narrators_mapped():
    """Narrators are mapped to list of dicts."""
    book = _make_book()
    result = _book_to_dict(book, {})
    assert isinstance(result["narrators"], list)
    assert result["narrators"][0]["name"] == "Test Narrator"


def test_book_to_dict_genres_include_better_type():
    """Genre dicts include betterType with trailing s stripped."""
    book = _make_book()
    result = _book_to_dict(book, {})
    assert result["genres"][0]["betterType"] == "genre"


def test_book_to_dict_genre_tags_better_type():
    """Tag genre type produces betterType of 'tag'."""
    book = _make_book()
    book.genres = [_make_genre(type_="Tags")]
    result = _book_to_dict(book, {})
    assert result["genres"][0]["betterType"] == "tag"


def test_book_to_dict_series_position_from_positions_dict():
    """Series position is pulled from the positions dict."""
    book = _make_book()
    result = _book_to_dict(book, {"B00SERIES1": "3"})
    assert result["series"][0]["position"] == "3"


def test_book_to_dict_series_position_none_when_missing():
    """Series position is None when not in positions dict."""
    book = _make_book()
    result = _book_to_dict(book, {})
    assert result["series"][0]["position"] is None


def test_book_to_dict_podcast_exposes_episode_fields():
    """Podcast content type exposes episode_number and episode_type."""
    book = _make_book()
    book.content_type = "Podcast"
    book.episode_number = "42"
    book.episode_type = "full"
    result = _book_to_dict(book, {})
    assert result["episodeNumber"] == "42"
    assert result["episodeType"] == "full"


def test_book_to_dict_non_podcast_hides_episode_fields():
    """Non-podcast content type hides episode fields."""
    book = _make_book()
    book.content_type = "Product"
    book.episode_number = "42"
    book.episode_type = "full"
    result = _book_to_dict(book, {})
    assert result["episodeNumber"] is None
    assert result["episodeType"] is None


def test_book_to_dict_audible_link_is_present():
    """Converted dict includes an Audible link."""
    book = _make_book()
    result = _book_to_dict(book, {})
    assert result["link"].startswith("https://audible")
    assert "B08G9PRS1K" in result["link"]


def test_book_to_dict_is_available_mirrors_is_buyable():
    """isAvailable field mirrors isBuyable."""
    book = _make_book()
    book.is_buyable = True
    result = _book_to_dict(book, {})
    assert result["isAvailable"] == result["isBuyable"]


def test_book_to_dict_empty_relationships():
    """Book with no authors/narrators/genres/series returns empty lists."""
    book = _make_book()
    book.authors = []
    book.narrators = []
    book.genres = []
    book.series = []
    result = _book_to_dict(book, {})
    assert result["authors"] == []
    assert result["narrators"] == []
    assert result["genres"] == []
    assert result["series"] == []


# ============================================================
# get_book_from_db
# ============================================================

@pytest.mark.asyncio
async def test_get_book_from_db_returns_dict_on_hit():
    """Returns a dict when book is found."""
    book = _make_book()
    session = _make_session_with_book(book)
    result = await get_book_from_db(session, "B08G9PRS1K")
    assert result is not None
    assert result["asin"] == "B08G9PRS1K"


@pytest.mark.asyncio
async def test_get_book_from_db_serves_the_stored_html_twins_beside_the_plain_text():
    session = _make_session_with_book(_make_book())
    result = await get_book_from_db(session, "B08G9PRS1K")
    assert result["descriptionHtml"] == "<p>A description.</p>"
    assert result["summaryHtml"] == "<p>A summary.</p>"
    assert (result["description"], result["summary"]) == ("A description.", "A summary.")


@pytest.mark.asyncio
async def test_get_book_from_db_serves_the_goodreads_sample_and_preview_fields():
    book = _make_book()
    book.goodreads_ratings = {"count": "395,108 ratings", "rating": "4.0 on", "rating_num": 4.0}
    book.sample_url = "https://samples.example/a.mp3"
    book.is_preview_enabled = False
    result = await get_book_from_db(_make_session_with_book(book), "B08G9PRS1K")
    assert result["goodreadsRatings"] == {"count": "395,108 ratings", "rating": "4.0 on", "rating_num": 4.0}
    assert result["sampleUrl"] == "https://samples.example/a.mp3"
    assert result["isPreviewEnabled"] is False


@pytest.mark.asyncio
async def test_get_book_from_db_serves_none_for_a_row_never_fetched_since_those_fields_existed():
    result = await get_book_from_db(_make_session_with_book(_make_book()), "B08G9PRS1K")
    assert result["goodreadsRatings"] is None and result["sampleUrl"] is None
    assert result["isPreviewEnabled"] is None


@pytest.mark.asyncio
async def test_get_book_from_db_serves_null_twins_for_a_row_never_refetched():
    book = _make_book()
    book.description_html = None
    book.summary_html = None
    result = await get_book_from_db(_make_session_with_book(book), "B08G9PRS1K")
    assert result["descriptionHtml"] is None and result["summaryHtml"] is None


@pytest.mark.asyncio
async def test_get_book_from_db_coerces_null_plans_to_empty_list():
    """A stored NULL in the nullable plans column must not reach the response
    model as None. BookResponse declares plans as a list, and its
    default_factory only applies when the key is absent — an explicit None
    raises ResponseValidationError, which escapes the middleware stack as a
    dropped connection rather than a 5xx, so the caller gets nothing at all."""
    book = _make_book()
    book.plans = None
    session = _make_session_with_book(book)
    result = await get_book_from_db(session, "B08G9PRS1K")
    assert result["plans"] == []


@pytest.mark.asyncio
async def test_get_book_from_db_null_plans_row_satisfies_the_response_model():
    """The reader's output for a NULL-plans row must validate against the
    response model that the route declares — the reader returning [] is only
    half the contract."""
    from libex_core.models import BookResponse

    book = _make_book()
    book.plans = None
    session = _make_session_with_book(book)
    result = await get_book_from_db(session, "B08G9PRS1K")
    assert BookResponse.model_validate(result).plans == []


@pytest.mark.asyncio
async def test_get_book_from_db_preserves_populated_plans():
    """Coercing NULL must not flatten a real plan list."""
    book = _make_book()
    book.plans = ["US Minerva", "Radio"]
    session = _make_session_with_book(book)
    result = await get_book_from_db(session, "B08G9PRS1K")
    assert result["plans"] == ["US Minerva", "Radio"]


@pytest.mark.asyncio
async def test_get_book_from_db_returns_none_on_miss():
    """Returns None when book is not found."""
    session = _make_session_with_book(None)
    result = await get_book_from_db(session, "B08G9PRS1K")
    assert result is None


@pytest.mark.asyncio
async def test_get_book_from_db_returns_none_on_exception():
    """Returns None when DB raises an exception."""
    session = AsyncMock()
    session.execute = AsyncMock(side_effect=Exception("DB error"))
    result = await get_book_from_db(session, "B08G9PRS1K")
    assert result is None


# ============================================================
# get_books_from_db
# ============================================================

@pytest.mark.asyncio
async def test_get_books_from_db_returns_list():
    """Returns a list of dicts for multiple ASINs."""
    books = [_make_book("B08G9PRS1K"), _make_book("B08G9PRS2K")]
    session = _make_session_with_books(books)
    result = await get_books_from_db(session, ["B08G9PRS1K", "B08G9PRS2K"])
    assert isinstance(result, list)
    assert len(result) == 2


@pytest.mark.asyncio
async def test_get_books_from_db_returns_empty_list_on_exception():
    """Returns empty list when DB raises an exception."""
    session = AsyncMock()
    session.execute = AsyncMock(side_effect=Exception("DB error"))
    result = await get_books_from_db(session, ["B08G9PRS1K"])
    assert result == []


# ============================================================
# get_author_from_db
# ============================================================

@pytest.mark.asyncio
async def test_get_author_from_db_returns_dict_on_hit():
    """Returns a dict when author is found."""
    author = _make_author()
    session = AsyncMock()
    result_mock = MagicMock()
    result_mock.scalars.return_value.all.return_value = [author]
    session.execute = AsyncMock(return_value=result_mock)

    result = await get_author_from_db(session, "B000APF21M", "us")
    assert result is not None
    assert result["asin"] == "B000APF21M"
    assert result["name"] == "Frank Herbert"


@pytest.mark.asyncio
async def test_get_author_from_db_returns_none_on_miss():
    """Returns None when author is not found."""
    session = AsyncMock()
    result_mock = MagicMock()
    result_mock.scalars.return_value.all.return_value = []
    session.execute = AsyncMock(return_value=result_mock)

    result = await get_author_from_db(session, "B000APF21M", "us")
    assert result is None


@pytest.mark.asyncio
async def test_get_author_from_db_maps_genres():
    """Author genres are mapped to dicts with betterType — not hardcoded empty list."""
    author = _make_author()
    author.genres = [_make_genre()]
    session = AsyncMock()
    result_mock = MagicMock()
    result_mock.scalars.return_value.all.return_value = [author]
    session.execute = AsyncMock(return_value=result_mock)

    result = await get_author_from_db(session, "B000APF21M", "us")
    assert isinstance(result["genres"], list)
    assert len(result["genres"]) == 1
    assert result["genres"][0]["name"] == "Science Fiction"
    assert result["genres"][0]["betterType"] == "genre"


@pytest.mark.asyncio
async def test_get_author_from_db_empty_genres_returns_empty_list():
    """Author with no genres returns empty list, not None."""
    author = _make_author()
    author.genres = []
    session = AsyncMock()
    result_mock = MagicMock()
    result_mock.scalars.return_value.all.return_value = [author]
    session.execute = AsyncMock(return_value=result_mock)

    result = await get_author_from_db(session, "B000APF21M", "us")
    assert result["genres"] == []


@pytest.mark.asyncio
async def test_get_author_from_db_includes_regions_list():
    """Author dict includes regions list."""
    author = _make_author()
    session = AsyncMock()
    result_mock = MagicMock()
    result_mock.scalars.return_value.all.return_value = [author]
    session.execute = AsyncMock(return_value=result_mock)

    result = await get_author_from_db(session, "B000APF21M", "us")
    assert result["regions"] == ["us"]


@pytest.mark.asyncio
async def test_get_author_from_db_returns_none_on_exception():
    """Returns None when DB raises an exception."""
    session = AsyncMock()
    session.execute = AsyncMock(side_effect=Exception("DB error"))
    result = await get_author_from_db(session, "B000APF21M", "us")
    assert result is None


@pytest.mark.asyncio
async def test_get_author_from_db_single_row_output_unchanged():
    """A single matching row produces the exact dict the pre-merge code did —
    the multi-row merge path must be a no-op in the overwhelmingly common case."""
    author = _make_author()
    author.genres = [_make_genre()]
    session = AsyncMock()
    result_mock = MagicMock()
    result_mock.scalars.return_value.all.return_value = [author]
    session.execute = AsyncMock(return_value=result_mock)

    result = await get_author_from_db(session, "B000APF21M", "us")

    assert result == {
        "id": author.id,
        "asin": author.asin,
        "name": author.name,
        "description": author.description,
        "image": author.image,
        "region": author.region,
        "regions": [author.region],
        "genres": [
            {
                "asin": "G001",
                "name": "Science Fiction",
                "type": "Genres",
                "betterType": "genre",
                "updatedAt": author.genres[0].updated_at.isoformat(),
            }
        ],
        "updatedAt": author.updated_at.isoformat(),
    }


@pytest.mark.asyncio
async def test_get_author_from_db_merges_duplicate_rows_content_independent_of_identity():
    """When two rows share (asin, region) under different name spellings, the
    oldest row supplies identity regardless of which row carries more content
    — but description and image are still pulled from whichever row actually
    holds them, and both rows' genres are unioned into the result."""
    sparse = _make_author(id_=2, name="Frank  Herbert")
    sparse.description = None
    sparse.image = None
    sparse.genres = [_make_genre(asin="G002", name="Fantasy")]

    rich = _make_author(id_=5, name="Frank Herbert")
    rich.description = "A full biography."
    rich.image = "https://example.com/rich.jpg"
    rich.genres = [_make_genre(asin="G001", name="Science Fiction")]

    session = AsyncMock()
    result_mock = MagicMock()
    result_mock.scalars.return_value.all.return_value = [sparse, rich]
    session.execute = AsyncMock(return_value=result_mock)

    result = await get_author_from_db(session, "B000APF21M", "us")

    # Identity is the oldest row (sparse, id 2) even though it contributes
    # neither description nor image to the merged output.
    assert result["id"] == 2
    assert result["name"] == "Frank  Herbert"
    assert result["description"] == "A full biography."
    assert result["image"] == "https://example.com/rich.jpg"
    assert {g["asin"] for g in result["genres"]} == {"G001", "G002"}


@pytest.mark.asyncio
async def test_get_author_from_db_description_coalesces_from_sibling_when_base_lacks_one():
    """A base row whose own description is absent still gets a real one from
    a sibling row, since the base's null measures as absent against the
    sibling's real text. The base row's own image is left untouched here
    because it already carries a real value — image's own id-order
    preference is exercised separately, not by this fixture."""
    base = _make_author(id_=1)
    base.description = None
    base.image = "https://example.com/img.jpg"

    sibling = _make_author(id_=9)
    sibling.description = "Filled in from the sibling."
    sibling.image = None

    session = AsyncMock()
    result_mock = MagicMock()
    result_mock.scalars.return_value.all.return_value = [base, sibling]
    session.execute = AsyncMock(return_value=result_mock)

    result = await get_author_from_db(session, "B000APF21M", "us")

    assert result["id"] == 1
    assert result["description"] == "Filled in from the sibling."
    assert result["image"] == "https://example.com/img.jpg"


@pytest.mark.asyncio
async def test_get_author_from_db_base_identity_is_always_the_oldest_row():
    """Identity (id/name/region) always comes from the oldest row — there is
    no scoring or tie-break involved, the choice is unconditional."""
    older = _make_author(id_=3)
    newer = _make_author(id_=7)

    session = AsyncMock()
    result_mock = MagicMock()
    result_mock.scalars.return_value.all.return_value = [newer, older]
    session.execute = AsyncMock(return_value=result_mock)

    result = await get_author_from_db(session, "B000APF21M", "us")
    assert result["id"] == 3


@pytest.mark.asyncio
async def test_get_author_from_db_no_duplicate_log_on_single_row(caplog):
    """No duplicate-collapse warning fires for the common single-row case."""
    author = _make_author()
    session = AsyncMock()
    result_mock = MagicMock()
    result_mock.scalars.return_value.all.return_value = [author]
    session.execute = AsyncMock(return_value=result_mock)

    with caplog.at_level(logging.WARNING):
        result = await get_author_from_db(session, "B000APF21M", "us")

    assert result is not None
    assert not any("Multiple author rows" in r.getMessage() for r in caplog.records)


@pytest.mark.asyncio
async def test_get_author_from_db_logs_duplicate_collapse_with_structured_fields(caplog):
    """The duplicate-collapse log carries asin/region/row_count as structured
    extra fields rather than interpolated into the message, so Axiom can
    aggregate across authors instead of grouping every asin separately."""
    rich = _make_author(id_=5)
    sparse = _make_author(id_=2)

    session = AsyncMock()
    result_mock = MagicMock()
    result_mock.scalars.return_value.all.return_value = [sparse, rich]
    session.execute = AsyncMock(return_value=result_mock)

    with caplog.at_level(logging.WARNING):
        result = await get_author_from_db(session, "B000APF21M", "us")

    assert result is not None
    matches = [r for r in caplog.records if "Multiple author rows" in r.getMessage()]
    assert len(matches) == 1
    record = matches[0]
    assert "B000APF21M" not in record.getMessage()
    assert record.asin == "B000APF21M"
    assert record.region == "us"
    assert record.row_count == 2


@pytest.mark.asyncio
async def test_get_author_from_db_image_prefers_base_but_description_does_not():
    """Image selection is purely order-based (first truthy value in id
    order), so the base row's own populated image always wins when present.
    Description selection is length-based and does not care which row
    supplies identity — a longer sibling description replaces the base's own
    shorter one, because content selection and identity selection are
    independent criteria."""
    base = _make_author(id_=1)
    base.description = "Base bio."
    base.image = "https://example.com/base.jpg"

    sibling = _make_author(id_=9)
    sibling.description = "Sibling bio, considerably longer than the base row's own text."
    sibling.image = "https://example.com/sibling.jpg"

    session = AsyncMock()
    result_mock = MagicMock()
    result_mock.scalars.return_value.all.return_value = [base, sibling]
    session.execute = AsyncMock(return_value=result_mock)

    result = await get_author_from_db(session, "B000APF21M", "us")

    assert result["id"] == 1
    assert result["image"] == "https://example.com/base.jpg"
    assert result["description"] == sibling.description


@pytest.mark.asyncio
async def test_get_author_from_db_genre_union_dedups_by_asin_not_name_or_type():
    """Genre identity for the union is the genre's asin, not its name or type —
    two rows carrying the same genre asin under a different name/type collapse
    into one entry (first-seen wins), while two different genre asins that
    happen to share a name stay distinct."""
    base = _make_author(id_=1)
    base.genres = [
        _make_genre(asin="G001", name="Science Fiction", type_="Genres"),
        _make_genre(asin="G003", name="Adventure", type_="Genres"),
    ]

    sibling = _make_author(id_=9)
    sibling.genres = [
        _make_genre(asin="G001", name="Sci-Fi", type_="Tags"),
        _make_genre(asin="G004", name="Adventure", type_="Genres"),
    ]

    session = AsyncMock()
    result_mock = MagicMock()
    result_mock.scalars.return_value.all.return_value = [base, sibling]
    session.execute = AsyncMock(return_value=result_mock)

    result = await get_author_from_db(session, "B000APF21M", "us")

    genre_asins = {g["asin"] for g in result["genres"]}
    assert genre_asins == {"G001", "G003", "G004"}
    g001 = next(g for g in result["genres"] if g["asin"] == "G001")
    assert g001["name"] == "Science Fiction"


@pytest.mark.asyncio
async def test_get_author_from_db_merges_three_duplicate_rows():
    """The merge generalizes past two rows — three duplicate spellings still
    converge on the oldest id as base identity, select the longest available
    description and the first available image across all three (not just a
    pair), and union genres from all three. Fed out of id order to prove the
    defensive sort, not just the ORDER BY, is doing the work."""
    a1 = _make_author(id_=10, name="Frank Herbert")
    a1.description = None
    a1.image = None
    a1.genres = [_make_genre(asin="G001", name="Science Fiction")]

    a2 = _make_author(id_=4, name="Frank  Herbert")
    a2.description = "Filled from a2."
    a2.image = None
    a2.genres = [_make_genre(asin="G002", name="Fantasy")]

    a3 = _make_author(id_=7, name="Frank Herbert ")
    a3.description = None
    a3.image = "https://example.com/a3.jpg"
    a3.genres = [_make_genre(asin="G003", name="Horror")]

    session = AsyncMock()
    result_mock = MagicMock()
    result_mock.scalars.return_value.all.return_value = [a1, a2, a3]
    session.execute = AsyncMock(return_value=result_mock)

    result = await get_author_from_db(session, "B000APF21M", "us")

    # Identity is unconditionally the oldest id: a2 (4). a2 also happens to
    # hold the only description, so it wins that too. Image comes from a3
    # (7) — the first id-ordered row after a2 that actually has one.
    assert result["id"] == 4
    assert result["description"] == "Filled from a2."
    assert result["image"] == "https://example.com/a3.jpg"
    assert {g["asin"] for g in result["genres"]} == {"G001", "G002", "G003"}


@pytest.mark.asyncio
async def test_get_author_from_db_empty_string_never_shadows_real_content():
    """An empty-string description/image is exactly as sparse as a null one:
    it must not block a genuinely populated sibling from supplying either
    field. Identity still comes from the oldest row regardless of which row
    supplied the content."""
    empty = _make_author(id_=2)
    empty.description = ""
    empty.image = ""

    populated = _make_author(id_=6)
    populated.description = "Has content."
    populated.image = "https://example.com/img.jpg"

    session = AsyncMock()
    result_mock = MagicMock()
    result_mock.scalars.return_value.all.return_value = [empty, populated]
    session.execute = AsyncMock(return_value=result_mock)

    result = await get_author_from_db(session, "B000APF21M", "us")

    assert result["id"] == 2
    assert result["description"] == "Has content."
    assert result["image"] == "https://example.com/img.jpg"


@pytest.mark.asyncio
async def test_get_author_from_db_whitespace_only_description_loses_to_real_content():
    """A whitespace-only description measures as absent, exactly like
    _longer_wins on the write path — it must not block a real description
    held by another row, even though the whitespace-only row is the older one
    and therefore still supplies identity."""
    whitespace = _make_author(id_=3)
    whitespace.description = "   "
    whitespace.image = None

    real = _make_author(id_=8)
    real.description = "A real biography."
    real.image = None

    session = AsyncMock()
    result_mock = MagicMock()
    result_mock.scalars.return_value.all.return_value = [whitespace, real]
    session.execute = AsyncMock(return_value=result_mock)

    result = await get_author_from_db(session, "B000APF21M", "us")

    assert result["id"] == 3
    assert result["description"] == "A real biography."


@pytest.mark.asyncio
async def test_get_author_from_db_older_row_with_shorter_description_loses_to_longer_sibling():
    """The mainline duplicate case: both rows carry a real description (e.g.
    upsert_author_profile writes both description and image on every profile
    fetch, so two name spellings both end up fully populated). The older row
    still supplies identity, but the longer description wins regardless of
    which row is older — content and identity are not the same decision."""
    older_short = _make_author(id_=2)
    older_short.description = "A short stub."
    older_short.image = None

    newer_long = _make_author(id_=9)
    newer_long.description = (
        "A much longer biography with considerably more detail than the "
        "short stub the older row happened to be written with."
    )
    newer_long.image = None

    session = AsyncMock()
    result_mock = MagicMock()
    result_mock.scalars.return_value.all.return_value = [older_short, newer_long]
    session.execute = AsyncMock(return_value=result_mock)

    result = await get_author_from_db(session, "B000APF21M", "us")

    assert result["id"] == 2
    assert result["description"] == newer_long.description


@pytest.mark.asyncio
async def test_get_author_from_db_output_is_order_independent():
    """The same candidate rows fed to the merge in a different order produce
    byte-identical output — determinism does not depend on the order the
    query happens to return rows in."""
    a = _make_author(id_=2)
    a.description = "Short."
    a.image = None
    a.genres = [_make_genre(asin="G001", name="Science Fiction")]

    b = _make_author(id_=9)
    b.description = "A considerably longer biography than the other row."
    b.image = "https://example.com/img.jpg"
    b.genres = [_make_genre(asin="G002", name="Fantasy")]

    forward_session = AsyncMock()
    forward_result_mock = MagicMock()
    forward_result_mock.scalars.return_value.all.return_value = [a, b]
    forward_session.execute = AsyncMock(return_value=forward_result_mock)

    reversed_session = AsyncMock()
    reversed_result_mock = MagicMock()
    reversed_result_mock.scalars.return_value.all.return_value = [b, a]
    reversed_session.execute = AsyncMock(return_value=reversed_result_mock)

    forward = await get_author_from_db(forward_session, "B000APF21M", "us")
    reversed_ = await get_author_from_db(reversed_session, "B000APF21M", "us")

    assert forward == reversed_


@pytest.mark.asyncio
async def test_get_author_from_db_whitespace_only_image_loses_to_real_url():
    """A whitespace-only image on the older row must not shadow a real URL
    held by a sibling — the same absent-measurement that protects description
    against a whitespace-only value applies to image too."""
    whitespace = _make_author(id_=1)
    whitespace.description = "An author."
    whitespace.image = "   "

    real = _make_author(id_=4)
    real.description = "An author."
    real.image = "https://example.com/real.jpg"

    session = AsyncMock()
    result_mock = MagicMock()
    result_mock.scalars.return_value.all.return_value = [whitespace, real]
    session.execute = AsyncMock(return_value=result_mock)

    result = await get_author_from_db(session, "B000APF21M", "us")

    assert result["id"] == 1
    assert result["image"] == "https://example.com/real.jpg"


@pytest.mark.asyncio
async def test_get_author_from_db_single_row_empty_string_image_stays_empty_string():
    """A lone row's blank-but-not-null image (`""`) is returned verbatim, not
    coerced to null — that distinction is what tells "Audible answered blank"
    apart from "Audible never answered", and the single-row path must match
    what returning that row's raw field would have produced."""
    author = _make_author()
    author.image = ""
    session = AsyncMock()
    result_mock = MagicMock()
    result_mock.scalars.return_value.all.return_value = [author]
    session.execute = AsyncMock(return_value=result_mock)

    result = await get_author_from_db(session, "B000APF21M", "us")

    assert result["image"] == ""


@pytest.mark.asyncio
async def test_get_author_from_db_updated_at_is_the_max_across_candidates():
    """updatedAt reflects the most recently changed candidate row, not
    necessarily the base row's own timestamp — content can come from a newer
    sibling, so the caller-visible updatedAt must move too."""
    base = _make_author(id_=1)
    base.updated_at = datetime(2023, 1, 1, tzinfo=timezone.utc)

    newer_sibling = _make_author(id_=5)
    newer_sibling.updated_at = datetime(2025, 6, 1, tzinfo=timezone.utc)

    older_sibling = _make_author(id_=8)
    older_sibling.updated_at = datetime(2020, 1, 1, tzinfo=timezone.utc)

    session = AsyncMock()
    result_mock = MagicMock()
    result_mock.scalars.return_value.all.return_value = [base, newer_sibling, older_sibling]
    session.execute = AsyncMock(return_value=result_mock)

    result = await get_author_from_db(session, "B000APF21M", "us")

    assert result["id"] == 1
    assert result["updatedAt"] == newer_sibling.updated_at.isoformat()


@pytest.mark.asyncio
async def test_get_author_from_db_description_tie_at_equal_length_keeps_older_row():
    """Two candidates with descriptions of exactly equal trimmed length do not
    replace each other — the comparison is strict '>', so the older row's
    text is kept rather than the later-processed row's equally-long one."""
    older = _make_author(id_=2)
    older.description = "Nine char."

    newer = _make_author(id_=7)
    newer.description = "Ten chars!"
    assert len(older.description) == len(newer.description)

    session = AsyncMock()
    result_mock = MagicMock()
    result_mock.scalars.return_value.all.return_value = [older, newer]
    session.execute = AsyncMock(return_value=result_mock)

    result = await get_author_from_db(session, "B000APF21M", "us")

    assert result["description"] == "Nine char."


@pytest.mark.asyncio
async def test_get_author_from_db_all_none_updated_at_returns_record_not_none():
    """Every candidate row missing updated_at must not crash the whole read —
    the record still comes back, just with updatedAt: None, rather than the
    author collapsing to None the way an uncaught exception in this function
    would. This guards the max() default against ever being dropped again."""
    older = _make_author(id_=2)
    older.updated_at = None

    newer = _make_author(id_=7)
    newer.updated_at = None

    session = AsyncMock()
    result_mock = MagicMock()
    result_mock.scalars.return_value.all.return_value = [older, newer]
    session.execute = AsyncMock(return_value=result_mock)

    result = await get_author_from_db(session, "B000APF21M", "us")

    assert result is not None
    assert result["updatedAt"] is None


# ============================================================
# get_author_books_from_db
# ============================================================

@pytest.mark.asyncio
async def test_get_author_books_from_db_returns_list():
    """Returns a list of book dicts for an author."""
    books = [_make_book()]
    session = _make_session_with_books(books)
    result = await get_author_books_from_db(session, "B000APF21M", "us")
    assert isinstance(result, list)
    assert len(result) == 1
    assert result[0]["asin"] == "B08G9PRS1K"


@pytest.mark.asyncio
async def test_get_author_books_from_db_returns_empty_list_on_miss():
    """Returns empty list when author has no books."""
    session = _make_session_with_books([])
    result = await get_author_books_from_db(session, "B000APF21M", "us")
    assert result == []


@pytest.mark.asyncio
async def test_get_author_books_from_db_returns_empty_list_on_exception():
    """Returns empty list when DB raises an exception."""
    session = AsyncMock()
    session.execute = AsyncMock(side_effect=Exception("DB error"))
    result = await get_author_books_from_db(session, "B000APF21M", "us")
    assert result == []


# ============================================================
# get_series_from_db
# ============================================================

@pytest.mark.asyncio
async def test_get_series_from_db_returns_dict_on_hit():
    """Returns a dict when series is found."""
    series = _make_series()
    session = AsyncMock()
    result_mock = MagicMock()
    result_mock.scalar_one_or_none.return_value = series
    session.execute = AsyncMock(return_value=result_mock)

    result = await get_series_from_db(session, "B00SERIES1")
    assert result is not None
    assert result["asin"] == "B00SERIES1"
    assert result["name"] == "Dune Chronicles"


@pytest.mark.asyncio
async def test_get_series_from_db_serves_audible_extras_and_extras_withheld_from_their_columns():
    extras = {"language": "english"}
    withheld = {"relationships": {"episode": 1}}
    series = _make_series(audible_extras=extras, extras_withheld=withheld)
    session = AsyncMock()
    result_mock = MagicMock()
    result_mock.scalar_one_or_none.return_value = series
    session.execute = AsyncMock(return_value=result_mock)

    result = await get_series_from_db(session, "B00SERIES1")
    assert result["audibleExtras"] == extras
    assert result["extrasWithheld"] == withheld


@pytest.mark.asyncio
async def test_get_series_from_db_serves_none_for_columns_nothing_has_written():
    series = _make_series()
    session = AsyncMock()
    result_mock = MagicMock()
    result_mock.scalar_one_or_none.return_value = series
    session.execute = AsyncMock(return_value=result_mock)

    result = await get_series_from_db(session, "B00SERIES1")
    assert "audibleExtras" in result and result["audibleExtras"] is None
    assert "extrasWithheld" in result and result["extrasWithheld"] is None


@pytest.mark.asyncio
async def test_get_series_from_db_returns_none_on_miss():
    """Returns None when series is not found."""
    session = AsyncMock()
    result_mock = MagicMock()
    result_mock.scalar_one_or_none.return_value = None
    session.execute = AsyncMock(return_value=result_mock)

    result = await get_series_from_db(session, "B00SERIES1")
    assert result is None


@pytest.mark.asyncio
async def test_get_series_from_db_title_mapped_to_name():
    """Series title column is mapped to name field in response."""
    series = _make_series(title="Dune Chronicles")
    session = AsyncMock()
    result_mock = MagicMock()
    result_mock.scalar_one_or_none.return_value = series
    session.execute = AsyncMock(return_value=result_mock)

    result = await get_series_from_db(session, "B00SERIES1")
    assert result["name"] == "Dune Chronicles"
    assert "title" not in result


@pytest.mark.asyncio
async def test_get_series_from_db_returns_none_on_exception():
    """Returns None when DB raises an exception."""
    session = AsyncMock()
    session.execute = AsyncMock(side_effect=Exception("DB error"))
    result = await get_series_from_db(session, "B00SERIES1")
    assert result is None


# ============================================================
# get_series_books_from_db
# ============================================================

@pytest.mark.asyncio
async def test_get_series_books_from_db_returns_list():
    """Returns a list of book dicts for a series."""
    books = [_make_book()]
    session = _make_session_with_books(books)
    result = await get_series_books_from_db(session, "B00SERIES1")
    assert isinstance(result, list)
    assert len(result) == 1
    assert result[0]["asin"] == "B08G9PRS1K"


@pytest.mark.asyncio
async def test_get_series_books_from_db_returns_empty_list_on_miss():
    """Returns empty list when series has no books."""
    session = _make_session_with_books([])
    result = await get_series_books_from_db(session, "B00SERIES1")
    assert result == []


@pytest.mark.asyncio
async def test_get_series_books_from_db_returns_empty_list_on_exception():
    """Returns empty list when DB raises an exception."""
    session = AsyncMock()
    session.execute = AsyncMock(side_effect=Exception("DB error"))
    result = await get_series_books_from_db(session, "B00SERIES1")
    assert result == []


# ============================================================
# search_series_from_db
# ============================================================

@pytest.mark.asyncio
async def test_search_series_from_db_returns_list():
    """Returns a list of series dicts matching the name."""
    series_list = [_make_series(), _make_series(asin="B00SERIES2", title="Dune Messiah")]
    session = AsyncMock()
    result_mock = MagicMock()
    result_mock.scalars.return_value.all.return_value = series_list
    session.execute = AsyncMock(return_value=result_mock)

    result = await search_series_from_db(session, "Dune")
    assert isinstance(result, list)
    assert len(result) == 2


@pytest.mark.asyncio
async def test_search_series_from_db_maps_title_to_name():
    """Series title is mapped to name in search results."""
    series_list = [_make_series(title="Dune Chronicles")]
    session = AsyncMock()
    result_mock = MagicMock()
    result_mock.scalars.return_value.all.return_value = series_list
    session.execute = AsyncMock(return_value=result_mock)

    result = await search_series_from_db(session, "Dune")
    assert result[0]["name"] == "Dune Chronicles"
    assert "title" not in result[0]


@pytest.mark.asyncio
async def test_search_series_from_db_serves_each_rows_own_extras():
    series_list = [
        _make_series(audible_extras={"a": 1}, extras_withheld={"w": 1}),
        _make_series(asin="B00SERIES2", title="Dune Messiah"),
    ]
    session = AsyncMock()
    result_mock = MagicMock()
    result_mock.scalars.return_value.all.return_value = series_list
    session.execute = AsyncMock(return_value=result_mock)

    result = await search_series_from_db(session, "Dune")
    assert (result[0]["audibleExtras"], result[0]["extrasWithheld"]) == ({"a": 1}, {"w": 1})
    assert (result[1]["audibleExtras"], result[1]["extrasWithheld"]) == (None, None)


@pytest.mark.asyncio
async def test_search_series_from_db_returns_empty_list_on_exception():
    """Returns empty list when DB raises an exception."""
    session = AsyncMock()
    session.execute = AsyncMock(side_effect=Exception("DB error"))
    result = await search_series_from_db(session, "Dune")
    assert result == []


# ============================================================
# get_track_from_db
# ============================================================

@pytest.mark.asyncio
async def test_get_track_from_db_returns_chapters_on_hit():
    """Returns the chapters JSONB dict when track is found."""
    track = MagicMock()
    track.chapters = {"chapters": [], "runtimeLengthMs": 4800000}
    session = AsyncMock()
    result_mock = MagicMock()
    result_mock.scalar_one_or_none.return_value = track
    session.execute = AsyncMock(return_value=result_mock)

    result = await get_track_from_db(session, "B08G9PRS1K")
    assert result == {"chapters": [], "runtimeLengthMs": 4800000}


@pytest.mark.asyncio
async def test_get_track_from_db_returns_none_on_miss():
    """Returns None when no track data exists."""
    session = AsyncMock()
    result_mock = MagicMock()
    result_mock.scalar_one_or_none.return_value = None
    session.execute = AsyncMock(return_value=result_mock)

    result = await get_track_from_db(session, "B08G9PRS1K")
    assert result is None


@pytest.mark.asyncio
async def test_get_track_from_db_returns_none_on_exception():
    """Returns None when DB raises an exception."""
    session = AsyncMock()
    session.execute = AsyncMock(side_effect=Exception("DB error"))
    result = await get_track_from_db(session, "B08G9PRS1K")
    assert result is None


# ============================================================
# get_db_stats
# ============================================================


def _stats_count_result(count: int) -> MagicMock:
    result = MagicMock()
    result.scalar_one.return_value = count
    return result


def _cache_miss_result() -> MagicMock:
    """Mimics cache.get's underlying select finding no live row."""
    result = MagicMock()
    result.scalar_one_or_none.return_value = None
    return result


class _TransactionAbortingSession:
    """
    Models Postgres's real transaction-abort semantics for the cache-error
    path: once a statement raises inside a transaction, Postgres aborts that
    transaction and every later statement fails too — with
    InFailedSQLTransactionError — until rollback() actually runs. A plain
    AsyncMock side_effect queue doesn't model this: queued results come back
    regardless of whether the handler ever calls rollback(), which would let
    a test pass even if the rollback() call were deleted from product code.
    Measured live: an un-rolled-back cache-read error returns all zeros to
    the public stats endpoint, not the live counts.
    """

    def __init__(self, first_error: Exception, live_results: list):
        self._first_error = first_error
        self._live_results = list(live_results)
        self._first_call_made = False
        self._aborted = False
        self.rollback_called = False

    async def execute(self, *args, **kwargs):
        if not self._first_call_made:
            self._first_call_made = True
            self._aborted = True
            raise self._first_error
        if self._aborted:
            raise Exception(
                "current transaction is aborted, commands ignored until end of transaction block"
            )
        return self._live_results.pop(0)

    async def rollback(self):
        self.rollback_called = True
        self._aborted = False

    async def commit(self):
        pass


@pytest.mark.asyncio
async def test_get_db_stats_returns_counts_for_all_six_metrics():
    """Maps each of the six count queries to its own response key, in order."""
    session = AsyncMock()
    session.execute = AsyncMock(side_effect=[
        _cache_miss_result(),      # cache read (miss)
        _stats_count_result(150),  # books
        _stats_count_result(42),   # authors
        _stats_count_result(85),   # narrators
        _stats_count_result(18),   # series
        _stats_count_result(7),    # booksWithChapters
        _stats_count_result(140),  # distinctBookAsins
        MagicMock(),                # cache write
    ])

    result = await get_db_stats(session)

    assert result.stats == {
        "books": 150,
        "distinctBookAsins": 140,
        "authors": 42,
        "narrators": 85,
        "series": 18,
        "booksWithChapters": 7,
    }
    # A fresh live query followed by a successful cache write: the caller
    # gets a real expiry to quote, not the None that means "nothing was
    # actually persisted."
    assert result.cache_expires_at is not None
    remaining = (result.cache_expires_at - datetime.now(timezone.utc)).total_seconds()
    assert 0 < remaining <= 300


@pytest.mark.asyncio
async def test_get_db_stats_books_with_chapters_counts_tracks_table():
    """
    booksWithChapters must be a count of the tracks table — one row per book
    that actually has chapter data stored. A count of
    Book.chapters_checked_at IS NOT NULL is a different, larger population
    (it includes books that were checked and found to have no chapters, e.g.
    ISBN-keyed records that 404 and bundle ASINs that will never have
    chapters) and would overstate what Libex holds, so the underlying query
    must target the tracks table rather than filter the books table.
    """
    session = AsyncMock()
    session.execute = AsyncMock(side_effect=[
        _cache_miss_result(),
        _stats_count_result(150),
        _stats_count_result(42),
        _stats_count_result(85),
        _stats_count_result(18),
        _stats_count_result(7),
        _stats_count_result(140),
        MagicMock(),
    ])

    await get_db_stats(session)

    # Index 5: cache-read miss (0), then books/authors/narrators/series (1-4),
    # then booksWithChapters (5), before the cache write.
    books_with_chapters_stmt = session.execute.call_args_list[5][0][0]
    froms = books_with_chapters_stmt.get_final_froms()
    assert [f.name for f in froms] == ["tracks"]
    assert "chapters_checked_at" not in str(books_with_chapters_stmt).lower()


@pytest.mark.asyncio
async def test_get_db_stats_fallback_on_exception_includes_books_with_chapters():
    """
    The literal fallback dict returned on DB error must carry every
    StatsResponse key. A key missing here degrades the all-zeros fallback
    into a response the caller can no longer treat as complete.
    """
    session = AsyncMock()
    session.execute = AsyncMock(side_effect=Exception("DB error"))

    result = await get_db_stats(session)

    assert result.stats == {
        "books": 0,
        "distinctBookAsins": 0,
        "authors": 0,
        "narrators": 0,
        "series": 0,
        "booksWithChapters": 0,
    }
    # The all-zeros fallback is never backed by a live cache entry -- the
    # router must treat this as no-store, never quote a lifetime for it.
    assert result.cache_expires_at is None


@pytest.mark.asyncio
async def test_get_db_stats_returns_cached_value_without_querying_counts():
    """A fresh, key-complete cache hit skips all five count queries, and
    carries the entry's own expiry back out rather than inventing one."""
    session = AsyncMock()
    cached = {
        "books": 150,
        "distinctBookAsins": 140,
        "authors": 42,
        "narrators": 85,
        "series": 18,
        "booksWithChapters": 7,
    }
    cached_expires_at = datetime.now(timezone.utc) + timedelta(seconds=123)
    hit = MagicMock()
    hit.scalar_one_or_none.return_value = MagicMock(value=cached, expires_at=cached_expires_at)
    session.execute = AsyncMock(return_value=hit)

    result = await get_db_stats(session)

    assert result.stats == cached
    assert result.cache_expires_at == cached_expires_at
    assert session.execute.call_count == 1


@pytest.mark.asyncio
async def test_get_db_stats_stale_cache_shape_is_treated_as_miss():
    """
    A cached entry missing a key (e.g. written before a new stat existed)
    must not be served as-is — StatsResponse's per-field `= 0` default would
    silently render zero for the missing stat on a public badge. It's treated
    as a miss and the live counts are recomputed instead.
    """
    session = AsyncMock()
    stale_cached = {"books": 150, "authors": 42, "narrators": 85, "series": 18}
    hit = MagicMock()
    hit.scalar_one_or_none.return_value = MagicMock(value=stale_cached)

    session.execute = AsyncMock(side_effect=[
        hit,
        _stats_count_result(150),
        _stats_count_result(42),
        _stats_count_result(85),
        _stats_count_result(18),
        _stats_count_result(7),
        _stats_count_result(140),
        MagicMock(),
    ])

    result = await get_db_stats(session)

    assert result.stats == {
        "books": 150,
        "distinctBookAsins": 140,
        "authors": 42,
        "narrators": 85,
        "series": 18,
        "booksWithChapters": 7,
    }


@pytest.mark.asyncio
async def test_get_db_stats_cache_read_error_falls_back_to_live_query():
    """
    A cache read failure must not fail the request — falls back to live
    counts. Uses _TransactionAbortingSession rather than a plain AsyncMock
    side_effect queue: the queue would let this pass even without the
    handler's rollback() call, since queued results come back regardless of
    transaction state. Here, every execute() after the cache-read error
    keeps raising until rollback() actually runs, so the test can only pass
    if get_db_stats really rolls back before issuing the live queries.
    """
    session = _TransactionAbortingSession(
        first_error=Exception("cache unavailable"),
        live_results=[
            _stats_count_result(150),
            _stats_count_result(42),
            _stats_count_result(85),
            _stats_count_result(18),
            _stats_count_result(7),
            _stats_count_result(140),
            MagicMock(),
        ],
    )

    result = await get_db_stats(session)

    assert result.stats == {
        "books": 150,
        "distinctBookAsins": 140,
        "authors": 42,
        "narrators": 85,
        "series": 18,
        "booksWithChapters": 7,
    }
    assert session.rollback_called is True


@pytest.mark.asyncio
async def test_get_db_stats_cache_write_error_still_returns_live_counts():
    """A cache write failure must not fail the request — the live result
    still returns, but with no expiry to quote, since nothing was actually
    persisted for a header to describe."""
    session = AsyncMock()
    session.execute = AsyncMock(side_effect=[
        _cache_miss_result(),
        _stats_count_result(150),
        _stats_count_result(42),
        _stats_count_result(85),
        _stats_count_result(18),
        _stats_count_result(7),
        _stats_count_result(140),
        Exception("cache write unavailable"),
    ])

    result = await get_db_stats(session)

    assert result.cache_expires_at is None
    assert result.stats == {
        "books": 150,
        "distinctBookAsins": 140,
        "authors": 42,
        "narrators": 85,
        "series": 18,
        "booksWithChapters": 7,
    }


# ============================================================
# get_db_stats — region scoping
# ============================================================


def _region_stats_side_effect(books=100, authors=200, narrators=999, series=300,
                               chapters=400, distinct=90):
    """The execute() side-effect queue for one full region-scoped live
    query: cache miss, then books/authors/narrators/series/chapters and the
    distinct-ASIN count in the order get_db_stats issues them, then the
    cache write. seriesRegionUnknown is a constant 0 and costs no query."""
    return [
        _cache_miss_result(),
        _stats_count_result(books),
        _stats_count_result(authors),
        _stats_count_result(narrators),
        _stats_count_result(series),
        _stats_count_result(chapters),
        _stats_count_result(distinct),
        MagicMock(),
    ]


@pytest.mark.asyncio
async def test_get_db_stats_no_region_returns_exactly_the_unscoped_keys():
    """
    The unscoped guarantee: region=None returns the five keys get_db_stats
    has always returned plus distinctBookAsins, and nothing else.
    seriesRegionUnknown only exists for a
    region-scoped call — its presence here would mean an unscoped caller
    silently gets a shape it never asked for and no schema pinned it against.
    """
    session = AsyncMock()
    session.execute = AsyncMock(side_effect=[
        _cache_miss_result(),
        _stats_count_result(150),
        _stats_count_result(42),
        _stats_count_result(85),
        _stats_count_result(18),
        _stats_count_result(7),
        _stats_count_result(140),
        MagicMock(),
    ])

    result = await get_db_stats(session, region=None)

    assert set(result.stats.keys()) == {
        "books", "distinctBookAsins", "authors", "narrators", "series", "booksWithChapters",
    }
    assert "seriesRegionUnknown" not in result.stats


@pytest.mark.asyncio
async def test_get_db_stats_no_region_cache_key_is_unsuffixed():
    """A region=None call must read and write the bare `db_stats` cache key
    -- any suffix here would mean the existing, unscoped cache population
    silently stops being read on the next deploy."""
    session = AsyncMock()
    session.execute = AsyncMock(side_effect=[
        _cache_miss_result(),
        _stats_count_result(150),
        _stats_count_result(42),
        _stats_count_result(85),
        _stats_count_result(18),
        _stats_count_result(7),
        _stats_count_result(140),
        MagicMock(),
    ])

    await get_db_stats(session, region=None)

    cache_read_stmt = session.execute.call_args_list[0][0][0]
    cache_write_stmt = session.execute.call_args_list[7][0][0]
    assert cache_read_stmt.compile().params["key_1"] == "db_stats"
    assert cache_write_stmt.compile().params["key"] == "db_stats"


@pytest.mark.asyncio
async def test_get_db_stats_region_scoped_cache_key_carries_the_region():
    """The region-scoped cache key must be `db_stats:<region>` -- this is
    the only thing standing between a US and a DE request sharing a cache
    row."""
    session = AsyncMock()
    session.execute = AsyncMock(side_effect=_region_stats_side_effect())

    await get_db_stats(session, region="us")

    cache_read_stmt = session.execute.call_args_list[0][0][0]
    cache_write_stmt = session.execute.call_args_list[7][0][0]
    assert cache_read_stmt.compile().params["key_1"] == "db_stats:us"
    assert cache_write_stmt.compile().params["key"] == "db_stats:us"


@pytest.mark.asyncio
async def test_get_db_stats_different_regions_use_different_cache_keys():
    """Two different regions must never resolve to the same cache key --
    the specific failure mode this guards is one region's counts being
    served back under another region's badge."""
    us_session = AsyncMock()
    us_session.execute = AsyncMock(side_effect=_region_stats_side_effect())
    de_session = AsyncMock()
    de_session.execute = AsyncMock(side_effect=_region_stats_side_effect())

    await get_db_stats(us_session, region="us")
    await get_db_stats(de_session, region="de")

    us_key = us_session.execute.call_args_list[7][0][0].compile().params["key"]
    de_key = de_session.execute.call_args_list[7][0][0].compile().params["key"]

    assert us_key == "db_stats:us"
    assert de_key == "db_stats:de"
    assert us_key != de_key


@pytest.mark.asyncio
async def test_get_db_stats_region_cache_entry_is_never_served_to_a_different_region():
    """
    Behavioral proof, not just a key-string check: a cache row written for
    one region must be invisible to a request for another region, even
    though both carry the full region-scoped key set (books/authors/
    narrators/series/booksWithChapters/seriesRegionUnknown) and so cannot be
    told apart by shape the way a stale global entry is. A shared session
    and an in-memory store keyed by the literal cache key is what actually
    proves isolation here -- an AsyncMock side_effect queue would hand back
    whatever is queued next regardless of which key either call used, so it
    would pass even if both regions silently shared one row.
    """

    class _KeyedCacheSession:
        def __init__(self):
            self.store: dict[str, dict] = {}

        @staticmethod
        def _is_cache_select(stmt):
            return "FROM cache" in str(stmt)

        @staticmethod
        def _is_cache_insert(stmt):
            return hasattr(stmt, "table") and getattr(stmt.table, "name", None) == "cache"

        async def execute(self, stmt):
            result = MagicMock()
            if self._is_cache_insert(stmt):
                params = stmt.compile().params
                self.store[params["key"]] = dict(params["value"])
                return result
            if self._is_cache_select(stmt):
                key = stmt.compile().params["key_1"]
                cached = self.store.get(key)
                result.scalar_one_or_none.return_value = (
                    MagicMock(value=cached) if cached is not None else None
                )
                return result
            # A live count query. The region actually bound into the
            # statement (if any) picks which region's canned figures come
            # back, so a query issued for "de" cannot accidentally answer
            # with "us" figures either.
            region = stmt.compile().params.get("region_1")
            figures = {"us": 100, "de": 111}.get(region, 999)
            result.scalar_one.return_value = figures
            return result

        async def rollback(self):
            pass

        async def commit(self):
            pass

    session = _KeyedCacheSession()

    us_result = await get_db_stats(session, region="us")
    de_result = await get_db_stats(session, region="de")
    us_result_again = await get_db_stats(session, region="us")

    assert us_result.stats["books"] == 100
    assert de_result.stats["books"] == 111
    assert us_result_again.stats == us_result.stats
    assert set(session.store.keys()) == {"db_stats:us", "db_stats:de"}


@pytest.mark.asyncio
async def test_get_db_stats_region_scoped_second_call_reads_cache_without_live_queries():
    """
    Behavioral proof that a fresh, key-complete region cache entry is
    actually read back on a later call, not merely written and left unread.
    test_get_db_stats_region_cache_entry_is_never_served_to_a_different_region
    only asserts the *values* agree across repeated calls for the same
    region -- that assertion still holds even if every call silently
    recomputes from a live query instead of hitting the cache, since
    recomputing returns the same canned figures. It cannot tell a real cache
    hit apart from a permanent miss that happens to answer identically.

    This asserts the thing that distinguishes them: the count of live count
    queries issued must not grow on the second call. Validating a
    region-scoped entry's shape against the wrong key set (_STAT_KEYS
    instead of _REGION_STAT_KEYS) makes a six-key region entry never match
    a five-key expected set, so the cache is treated as permanently missing
    and every request pays the live count queries again -- exactly the
    silent-recompute failure mode this guards against.
    """

    class _KeyedCacheSessionCountingLiveQueries:
        def __init__(self):
            self.store: dict[str, dict] = {}
            self.live_query_count = 0

        @staticmethod
        def _is_cache_select(stmt):
            return "FROM cache" in str(stmt)

        @staticmethod
        def _is_cache_insert(stmt):
            return hasattr(stmt, "table") and getattr(stmt.table, "name", None) == "cache"

        async def execute(self, stmt):
            result = MagicMock()
            if self._is_cache_insert(stmt):
                params = stmt.compile().params
                self.store[params["key"]] = dict(params["value"])
                return result
            if self._is_cache_select(stmt):
                key = stmt.compile().params["key_1"]
                cached = self.store.get(key)
                result.scalar_one_or_none.return_value = (
                    MagicMock(value=cached) if cached is not None else None
                )
                return result
            self.live_query_count += 1
            result.scalar_one.return_value = 100
            return result

        async def rollback(self):
            pass

        async def commit(self):
            pass

    session = _KeyedCacheSessionCountingLiveQueries()

    first_result = await get_db_stats(session, region="us")
    queries_after_first_call = session.live_query_count
    assert queries_after_first_call == 6  # books, authors, narrators, series, chapters, seriesRegionUnknown

    second_result = await get_db_stats(session, region="us")

    assert session.live_query_count == queries_after_first_call
    assert second_result.stats == first_result.stats


@pytest.mark.asyncio
async def test_get_db_stats_region_scoped_filters_books_authors_series_by_region():
    """books, authors and series must each be scoped by their own `region`
    column when a region is given."""
    session = AsyncMock()
    session.execute = AsyncMock(side_effect=_region_stats_side_effect())

    await get_db_stats(session, region="us")

    books_stmt = session.execute.call_args_list[1][0][0]
    authors_stmt = session.execute.call_args_list[2][0][0]
    series_stmt = session.execute.call_args_list[4][0][0]

    for stmt, table in ((books_stmt, "books"), (authors_stmt, "authors"), (series_stmt, "series")):
        compiled = str(stmt.compile(compile_kwargs={"literal_binds": True}))
        assert f"FROM {table}" in compiled
        assert f"{table}.region = 'us'" in compiled


@pytest.mark.asyncio
async def test_get_db_stats_region_scoped_books_with_chapters_joins_tracks_to_books():
    """booksWithChapters has no region column of its own -- it must join
    tracks to books on asin and filter on Book.region, not on some
    nonexistent tracks.region."""
    session = AsyncMock()
    session.execute = AsyncMock(side_effect=_region_stats_side_effect())

    await get_db_stats(session, region="us")

    chapters_stmt = session.execute.call_args_list[5][0][0]
    compiled = str(chapters_stmt.compile(compile_kwargs={"literal_binds": True}))

    assert "FROM tracks" in compiled
    assert "JOIN books" in compiled
    assert "books.asin = tracks.asin" in compiled or "tracks.asin = books.asin" in compiled
    assert "books.region = 'us'" in compiled


@pytest.mark.asyncio
async def test_get_db_stats_narrators_stays_global_when_region_given():
    """
    narrators is deliberately never scoped by region -- the Narrator table
    has no region column and its primary key is the narrator's name, so
    there is no per-region narrator to count. This pins that as intentional:
    the narrators statement issued during a region-scoped call must be
    identical to the unscoped one, not silently start filtering through
    book_narrator/books the next time someone assumes every stat here
    should be region-aware.
    """
    session = AsyncMock()
    session.execute = AsyncMock(side_effect=_region_stats_side_effect(narrators=85))

    result = await get_db_stats(session, region="us")

    narrators_stmt = session.execute.call_args_list[3][0][0]
    compiled = str(narrators_stmt.compile(compile_kwargs={"literal_binds": True}))

    assert compiled == "SELECT count(*) AS count_1 \nFROM narrators"
    assert result.stats["narrators"] == 85


@pytest.mark.asyncio
async def test_get_db_stats_region_scoped_carries_series_region_unknown_as_zero():
    """A region-scoped response keeps seriesRegionUnknown so the shape does
    not change under a caller. A series row has a region by construction now
    -- it is part of the key -- so the count is a constant 0 and costs no
    query."""
    session = AsyncMock()
    session.execute = AsyncMock(side_effect=_region_stats_side_effect(series=300))

    result = await get_db_stats(session, region="us")

    assert result.stats["seriesRegionUnknown"] == 0
    assert result.stats["series"] == 300
    assert result.stats["distinctBookAsins"] == 90
    assert session.execute.call_count == 8


@pytest.mark.asyncio
async def test_get_db_stats_region_scoped_fallback_on_exception_includes_series_region_unknown():
    """The all-zeros DB-error fallback for a region-scoped call must carry
    seriesRegionUnknown too, or a live outage degrades a region response
    into one the region-aware cache-key-set check would then treat as
    permanently stale."""
    session = AsyncMock()
    session.execute = AsyncMock(side_effect=Exception("DB error"))

    result = await get_db_stats(session, region="us")

    assert result.stats == {
        "books": 0,
        "distinctBookAsins": 0,
        "authors": 0,
        "narrators": 0,
        "series": 0,
        "booksWithChapters": 0,
        "seriesRegionUnknown": 0,
    }
    assert result.cache_expires_at is None


# ============================================================
# get_db_stats — refresh=True
# ============================================================
# The flag the background refresher (app/services/db/stats_refresh.py) uses.
# Its whole job is to replace an entry that is still live, before it lapses,
# so the cache-aside read has to be skipped -- and the DB-failure path has to
# leave whatever is stored exactly where it is, because that stored value goes
# on serving for whatever is left of its expiry. Only that much: cache.get_entry
# filters on expires_at > now, so once the row lapses the request path treats it
# as a miss, and what spares a reader from there is the edge's stale-if-error
# window, not the row.


@pytest.mark.asyncio
async def test_get_db_stats_refresh_false_is_the_unchanged_cache_aside_read():
    """The default path is byte-identical to what it was before the flag
    existed: a fresh, key-complete hit is served without running a single
    count. Passing the flag explicitly is asserted alongside the default so
    a later change that made refresh=False mean something subtly different
    from "not passed" fails here."""
    cached = {
        "books": 150,
        "distinctBookAsins": 140,
        "authors": 42,
        "narrators": 85,
        "series": 18,
        "booksWithChapters": 7,
    }
    cached_expires_at = datetime.now(timezone.utc) + timedelta(seconds=123)

    for kwargs in ({}, {"refresh": False}):
        session = AsyncMock()
        hit = MagicMock()
        hit.scalar_one_or_none.return_value = MagicMock(value=cached, expires_at=cached_expires_at)
        session.execute = AsyncMock(return_value=hit)

        result = await get_db_stats(session, **kwargs)

        assert result.stats == cached
        assert result.cache_expires_at == cached_expires_at
        assert session.execute.call_count == 1


@pytest.mark.asyncio
async def test_get_db_stats_refresh_skips_the_cache_read_entirely():
    """
    Not "misses the cache" -- never asks. The refresher runs against
    entries that are all still live, so a cache-aside read would hand back
    the very value it is there to supersede and the loop would renew
    nothing while looking like it worked. The first statement issued must
    be a count, and the execute queue below carries no cache-read result
    at all, so a version that still read the cache would run out of queued
    results rather than quietly passing.
    """
    session = AsyncMock()
    session.execute = AsyncMock(side_effect=[
        _stats_count_result(150),
        _stats_count_result(42),
        _stats_count_result(85),
        _stats_count_result(18),
        _stats_count_result(7),
        _stats_count_result(140),
        MagicMock(),
    ])

    result = await get_db_stats(session, refresh=True)

    first_statement = str(session.execute.call_args_list[0][0][0])
    assert "FROM books" in first_statement
    assert "cache" not in first_statement
    assert result.stats == {
        "books": 150,
        "distinctBookAsins": 140,
        "authors": 42,
        "narrators": 85,
        "series": 18,
        "booksWithChapters": 7,
    }
    assert result.cache_expires_at is not None


@pytest.mark.asyncio
async def test_get_db_stats_refresh_writes_the_fresh_counts_over_the_stored_entry():
    """The point of the pass: the same key is overwritten in place with the
    new figures. A refresh that computed counts and did not store them
    would leave every reader on the old entry until it lapsed -- which is
    the cold request this whole change exists to remove."""
    session = AsyncMock()
    session.execute = AsyncMock(side_effect=[
        _stats_count_result(150),
        _stats_count_result(42),
        _stats_count_result(85),
        _stats_count_result(18),
        _stats_count_result(7),
        _stats_count_result(140),
        MagicMock(),
    ])

    await get_db_stats(session, refresh=True)

    write_params = session.execute.call_args_list[6][0][0].compile().params
    assert write_params["key"] == "db_stats"
    assert write_params["value"] == {
        "books": 150,
        "distinctBookAsins": 140,
        "authors": 42,
        "narrators": 85,
        "series": 18,
        "booksWithChapters": 7,
    }


@pytest.mark.asyncio
async def test_get_db_stats_refresh_never_clears_the_key_first():
    """
    Invalidate-then-recompute is the intuitive way to force a refresh and
    it trades away the guarantee below for nothing: the write here is an
    upsert, so a successful refresh overwrites the entry either way, while
    a clear-first version turns every failed pass into the cold state the
    refresher exists to prevent -- at the moment the database is already
    unwell. No DELETE may be issued on this path.
    """
    session = AsyncMock()
    session.execute = AsyncMock(side_effect=[
        _stats_count_result(150),
        _stats_count_result(42),
        _stats_count_result(85),
        _stats_count_result(18),
        _stats_count_result(7),
        _stats_count_result(140),
        MagicMock(),
    ])

    await get_db_stats(session, refresh=True)

    statements = [str(call[0][0]) for call in session.execute.call_args_list]
    assert not any("DELETE" in statement.upper() for statement in statements)


@pytest.mark.asyncio
async def test_get_db_stats_refresh_failure_writes_nothing_at_all():
    """
    A failed refresh must leave the stored entry intact, so it goes on
    serving for whatever is left of its expiry -- that remainder, and not
    "until a later pass succeeds", is what is being preserved here.
    The DB-failure handler returns the all-zeros fallback BEFORE cache.set
    is reached, so nothing is written -- one execute, the count that fell
    over, and no more. Move that return below the write, or write the
    fallback "for consistency", and the badges show zeros for five minutes
    every time a count times out under a corpus refresh's write load.
    """
    session = AsyncMock()
    session.execute = AsyncMock(side_effect=Exception("statement timeout"))

    result = await get_db_stats(session, refresh=True)

    assert result.cache_expires_at is None
    assert result.stats == {
        "books": 0,
        "distinctBookAsins": 0,
        "authors": 0,
        "narrators": 0,
        "series": 0,
        "booksWithChapters": 0,
    }
    assert session.execute.call_count == 1
    session.rollback.assert_awaited()


class _CacheWriteAbortingSession:
    """
    Models Postgres's transaction-abort semantics around a FAILED CACHE
    WRITE, which is the one get_db_stats handler that used to leave the
    session unusable.

    Once a statement raises inside a transaction Postgres aborts it and
    every later statement fails with 25P02 until rollback() actually runs.
    A plain AsyncMock side-effect queue does not model that -- queued
    results come back regardless of transaction state -- so a test built on
    one passes whether or not the handler rolls back. Here the second
    get_db_stats call can only succeed if the first one's write handler
    really rolled back, which is the interaction the background refresher
    exposes and the request path never did: on the request path the session
    is closed immediately afterwards, so the aborted transaction cost
    nothing and went unnoticed.
    """

    FAIL = object()

    def __init__(self, results):
        self._results = list(results)
        self._aborted = False
        self.rollback_count = 0

    async def execute(self, *args, **kwargs):
        if self._aborted:
            raise Exception(
                "current transaction is aborted, commands ignored until end of transaction block"
            )
        result = self._results.pop(0)
        if result is self.FAIL:
            self._aborted = True
            raise Exception("cache write unavailable")
        return result

    async def rollback(self):
        self.rollback_count += 1
        self._aborted = False

    async def commit(self):
        pass


@pytest.mark.asyncio
async def test_get_db_stats_cache_write_failure_rolls_the_session_back():
    """
    The handler that was missing it. A failed cache.set leaves the session's
    transaction aborted, and until this rollback the only reason that never
    showed was that the request path closes the session straight afterwards.
    """
    session = AsyncMock()
    session.execute = AsyncMock(side_effect=[
        _stats_count_result(150),
        _stats_count_result(42),
        _stats_count_result(85),
        _stats_count_result(18),
        _stats_count_result(7),
        _stats_count_result(140),
        Exception("cache write unavailable"),
    ])

    result = await get_db_stats(session, refresh=True)

    assert result.cache_expires_at is None
    session.rollback.assert_awaited()


@pytest.mark.asyncio
async def test_get_db_stats_cache_write_failure_leaves_the_session_usable_for_the_next_entry():
    """
    Why that rollback matters, in the shape that actually bites. The
    refresher walks up to twelve entries on ONE session, so an aborted
    transaction left behind by entry three fails entry four on 25P02 -- and
    entry four is healthy, so the pass records a real entry as a failure and
    leaves its stored value to go stale for a reason that has nothing to do
    with it. This drives two calls on a session that models the abort: the
    second returns real counts only if the first rolled back, and returns
    the all-zeros fallback if it did not.
    """
    session = _CacheWriteAbortingSession([
        # First entry: counts fine, cache write fails.
        _stats_count_result(150),
        _stats_count_result(42),
        _stats_count_result(85),
        _stats_count_result(18),
        _stats_count_result(7),
        _stats_count_result(140),
        _CacheWriteAbortingSession.FAIL,
        # Second entry, on the same session, healthy throughout.
        _stats_count_result(151),
        _stats_count_result(43),
        _stats_count_result(86),
        _stats_count_result(19),
        _stats_count_result(8),
        _stats_count_result(141),
        MagicMock(),
    ])

    first = await get_db_stats(session, refresh=True)
    second = await get_db_stats(session, refresh=True)

    assert first.cache_expires_at is None
    assert session.rollback_count >= 1
    assert second.stats == {
        "books": 151,
        "distinctBookAsins": 141,
        "authors": 43,
        "narrators": 86,
        "series": 19,
        "booksWithChapters": 8,
    }
    assert second.cache_expires_at is not None


@pytest.mark.asyncio
async def test_get_db_stats_refresh_scoped_keeps_its_own_key_and_key_set():
    """A region-scoped refresh writes the region's own entry and carries
    the scoped key set with it. Writing scoped counts to the global key --
    or dropping seriesRegionUnknown on the refresh path -- would make the
    stored entry fail the shape check on the next read, so every later
    request would recompute from cold and the refresher would be worse than
    doing nothing."""
    session = AsyncMock()
    session.execute = AsyncMock(side_effect=[
        _stats_count_result(100),
        _stats_count_result(200),
        _stats_count_result(999),
        _stats_count_result(300),
        _stats_count_result(400),
        _stats_count_result(90),
        MagicMock(),
    ])

    result = await get_db_stats(session, region="us", refresh=True)

    write_params = session.execute.call_args_list[6][0][0].compile().params
    assert write_params["key"] == "db_stats:us"
    assert set(result.stats) == {
        "books", "distinctBookAsins", "authors", "narrators", "series", "booksWithChapters",
        "seriesRegionUnknown",
    }
    assert result.stats["seriesRegionUnknown"] == 0


# ============================================================
# series_positions_by_book — chunked IN query
# ============================================================
# The batch reads series positions for every book its caller holds, and
# get_author_books_from_db applies no limit, so the ASIN list is as long as
# a stored catalogue. asyncpg refuses a statement carrying more than 32767
# bind parameters, so the list is chunked at 5000 -- the same ceiling the
# seeder's _get_missing_asins uses, pinned in test_seeder_new_releases.py.
# What a mocked session can show is the statements that were sent, which is
# exactly where this failure lives: an oversized IN list raises before it
# returns a row.

def _positions_session():
    """A session whose every execute answers with no rows, so what a test
    reads back is the statements sent rather than the result built."""
    session = AsyncMock()

    def _execute(_stmt):
        result = MagicMock()
        result.fetchall.return_value = []
        return result

    session.execute = AsyncMock(side_effect=_execute)
    return session


def _books_of(asins):
    """Stand-ins for stored books: the reader only reads their asin."""
    return [SimpleNamespace(asin=asin) for asin in asins]


def _executed_asin_chunks(session):
    """The ASIN list bound into each statement, one entry per execute call."""
    return [
        call.args[0].whereclause.right.value
        for call in session.execute.call_args_list
    ]


@pytest.mark.asyncio
async def test_series_positions_by_book_fires_no_query_for_no_books():
    """An empty book list short-circuits: an IN () query would cost a round
    trip to answer nothing, and every author with no stored books takes
    this path."""
    session = _positions_session()

    assert await series_positions_by_book(session, []) == {}
    session.execute.assert_not_called()


@pytest.mark.asyncio
async def test_series_positions_by_book_sends_one_statement_at_the_chunk_ceiling():
    """5000 ASINs is the chunk size, so they still travel as one statement.
    Chunking that started early would cost the batch its whole point --
    this function exists to replace one query per book."""
    session = _positions_session()

    await series_positions_by_book(session, _books_of([f"B{i:09d}" for i in range(5000)]))

    assert [len(chunk) for chunk in _executed_asin_chunks(session)] == [5000]


@pytest.mark.asyncio
async def test_series_positions_by_book_splits_the_list_one_past_the_ceiling():
    """One ASIN past the ceiling is two statements, split 5000 then 1. The
    boundary is the assertion: a huge list asserting merely 'more than one
    statement' passes against a chunk size of 2 and against one of 30000,
    and the second of those still exceeds the bind-parameter cap. The
    concatenation check proves the chunking splits the list rather than
    dropping part of it -- a lost ASIN reads downstream as a book with no
    series rather than as an error."""
    asins = [f"B{i:09d}" for i in range(5001)]
    session = _positions_session()

    await series_positions_by_book(session, _books_of(asins))

    chunks = _executed_asin_chunks(session)
    assert [len(chunk) for chunk in chunks] == [5000, 1]
    assert [asin for chunk in chunks for asin in chunk] == asins

# ============================================================
# THE NINE READERS WHOSE except-BRANCH WAS PREVIOUSLY UNPROVEN
#
# Every other reader's failure path is exercised above by driving a session
# to raise and letting the real function body construct its own extra={}.
# These nine were, until now, only ever reached through a route-layer mock
# that patched the reader out entirely -- so extra={} never actually ran.
# Both exception shapes are driven for each: a bare Exception with no .orig
# (the shape _failure_fields degrades to all-None optional fields for) and
# an IntegrityError with a populated .orig (the shape that actually carries
# schema_name/table_name/column_name/constraint_name).
# ============================================================

@pytest.mark.asyncio
async def test_search_books_from_db_returns_empty_list_on_exception():
    session = _session_raising(Exception("DB error"))
    result = await search_books_from_db(session)
    assert result == []


@pytest.mark.asyncio
async def test_search_books_from_db_logs_structured_fields_on_dbapi_error(caplog):
    session = _session_raising(_dbapi_shaped_error())

    with caplog.at_level(logging.WARNING):
        result = await search_books_from_db(session)

    assert result == []
    matches = [r for r in caplog.records if "DB search failed for books" in r.getMessage()]
    assert len(matches) == 1
    record = matches[0]
    assert record.error_type == "IntegrityError"
    assert record.schema_name == "public"
    assert record.table_name == "books"
    assert record.column_name == "region"


@pytest.mark.asyncio
async def test_get_books_by_sku_from_db_returns_empty_list_on_exception():
    session = _session_raising(Exception("DB error"))
    result = await get_books_by_sku_from_db(session, "SKU-GROUP-1")
    assert result == []


@pytest.mark.asyncio
async def test_get_books_by_sku_from_db_logs_structured_fields_on_dbapi_error(caplog):
    session = _session_raising(_dbapi_shaped_error())

    with caplog.at_level(logging.WARNING):
        result = await get_books_by_sku_from_db(session, "SKU-GROUP-1")

    assert result == []
    matches = [r for r in caplog.records if "DB read failed for sku_group" in r.getMessage()]
    assert len(matches) == 1
    record = matches[0]
    assert record.sku_group == "SKU-GROUP-1"
    assert record.error_type == "IntegrityError"
    assert record.table_name == "books"


@pytest.mark.asyncio
async def test_get_distinct_plans_from_db_returns_empty_list_on_exception():
    session = _session_raising(Exception("DB error"))
    result = await get_distinct_plans_from_db(session)
    assert result == []


@pytest.mark.asyncio
async def test_get_distinct_plans_from_db_logs_structured_fields_on_dbapi_error(caplog):
    session = _session_raising(_dbapi_shaped_error())

    with caplog.at_level(logging.WARNING):
        result = await get_distinct_plans_from_db(session)

    assert result == []
    matches = [r for r in caplog.records if "DB read failed for distinct plans" in r.getMessage()]
    assert len(matches) == 1
    record = matches[0]
    assert record.error_type == "IntegrityError"
    assert record.column_name == "region"


@pytest.mark.asyncio
async def test_get_distinct_genres_from_db_returns_empty_list_on_exception():
    session = _session_raising(Exception("DB error"))
    result = await get_distinct_genres_from_db(session)
    assert result == []


@pytest.mark.asyncio
async def test_get_distinct_genres_from_db_logs_structured_fields_on_dbapi_error(caplog):
    session = _session_raising(_dbapi_shaped_error())

    with caplog.at_level(logging.WARNING):
        result = await get_distinct_genres_from_db(session)

    assert result == []
    matches = [r for r in caplog.records if "DB read failed for distinct genres" in r.getMessage()]
    assert len(matches) == 1
    record = matches[0]
    assert record.error_type == "IntegrityError"
    assert record.schema_name == "public"


@pytest.mark.asyncio
async def test_get_author_from_db_failure_logs_structured_fields_not_the_message(caplog):
    """Postgres puts row content in its error text, so the author read logs the
    same structured fields as every other read and never the message itself."""
    session = _session_raising(Exception("Failing row contains (B000APF21M, secret)"))

    with caplog.at_level(logging.WARNING):
        result = await get_author_from_db(session, "B000APF21M", "us")

    assert result is None
    matches = [r for r in caplog.records if "DB read failed for author" == r.getMessage()]
    assert len(matches) == 1
    record = matches[0]
    assert record.error_type == "Exception"
    assert not hasattr(record, "error")
    assert "Failing row" not in str(vars(record))


@pytest.mark.asyncio
async def test_get_books_by_plan_from_db_returns_empty_list_on_exception():
    session = _session_raising(Exception("DB error"))
    result = await get_books_by_plan_from_db(session, "Plus Catalog")
    assert result == []


@pytest.mark.asyncio
async def test_get_books_by_plan_from_db_logs_structured_fields_on_dbapi_error(caplog):
    session = _session_raising(_dbapi_shaped_error())

    with caplog.at_level(logging.WARNING):
        result = await get_books_by_plan_from_db(session, "Plus Catalog")

    assert result == []
    matches = [r for r in caplog.records if "DB read failed for plan" in r.getMessage()]
    assert len(matches) == 1
    record = matches[0]
    assert record.plan_name == "Plus Catalog"
    assert record.error_type == "IntegrityError"
    assert record.table_name == "books"


@pytest.mark.asyncio
async def test_get_vvab_books_from_db_returns_empty_list_on_exception():
    session = _session_raising(Exception("DB error"))
    result = await get_vvab_books_from_db(session)
    assert result == []


@pytest.mark.asyncio
async def test_get_vvab_books_from_db_logs_structured_fields_on_dbapi_error(caplog):
    session = _session_raising(_dbapi_shaped_error())

    with caplog.at_level(logging.WARNING):
        result = await get_vvab_books_from_db(session)

    assert result == []
    matches = [r for r in caplog.records if "DB read failed for VVAB books" in r.getMessage()]
    assert len(matches) == 1
    record = matches[0]
    assert record.error_type == "IntegrityError"
    assert record.column_name == "region"


@pytest.mark.asyncio
async def test_get_new_releases_from_db_returns_empty_list_on_exception():
    session = _session_raising(Exception("DB error"))
    result = await get_new_releases_from_db(session)
    assert result == []


@pytest.mark.asyncio
async def test_get_new_releases_from_db_logs_structured_fields_on_dbapi_error(caplog):
    session = _session_raising(_dbapi_shaped_error())

    with caplog.at_level(logging.WARNING):
        result = await get_new_releases_from_db(session)

    assert result == []
    matches = [r for r in caplog.records if "DB read failed for new releases" in r.getMessage()]
    assert len(matches) == 1
    record = matches[0]
    assert record.error_type == "IntegrityError"
    assert record.schema_name == "public"


@pytest.mark.asyncio
async def test_get_coming_soon_from_db_returns_empty_list_on_exception():
    session = _session_raising(Exception("DB error"))
    result = await get_coming_soon_from_db(session)
    assert result == []


@pytest.mark.asyncio
async def test_get_coming_soon_from_db_logs_structured_fields_on_dbapi_error(caplog):
    session = _session_raising(_dbapi_shaped_error())

    with caplog.at_level(logging.WARNING):
        result = await get_coming_soon_from_db(session)

    assert result == []
    matches = [r for r in caplog.records if "DB read failed for coming soon" in r.getMessage()]
    assert len(matches) == 1
    record = matches[0]
    assert record.error_type == "IntegrityError"
    assert record.table_name == "books"


@pytest.mark.asyncio
async def test_get_stored_genres_returns_empty_tuple_on_exception():
    session = _session_raising(Exception("DB error"))
    result = await get_stored_genres(session, "us")
    assert result == ([], None)


@pytest.mark.asyncio
async def test_get_stored_genres_logs_structured_fields_on_dbapi_error(caplog):
    session = _session_raising(_dbapi_shaped_error())

    with caplog.at_level(logging.WARNING):
        result = await get_stored_genres(session, "us")

    assert result == ([], None)
    matches = [r for r in caplog.records if "DB read failed for catalog_genres" in r.getMessage()]
    assert len(matches) == 1
    record = matches[0]
    assert record.region == "us"
    assert record.error_type == "IntegrityError"
    assert record.column_name == "region"


# ============================================================
# get_stored_genres — THE QUERY BEHIND THE FRESHNESS GATE
#
# Both halves of this query now decide whether Audible is called at all, not
# merely what /categories displays. The region predicate picks the marketplace
# whose taxonomy is read and whose staleness is judged; the min() picks the
# timestamp that judges it. Widen the first and one region's tree answers for
# another while suppressing its refresh; turn the second into max() and a
# single fresh row hides every stale one behind it. Neither shows up in a
# response body, so nothing downstream can notice.
# ============================================================

_GENRE_STAMP = datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc)


def _stored_genres_session(rows):
    """AsyncSession whose one execute returns the given catalog_genres rows."""
    result = MagicMock()
    result.fetchall.return_value = rows
    session = AsyncMock()
    session.execute = AsyncMock(return_value=result)
    return session


@pytest.mark.asyncio
async def test_get_stored_genres_filters_by_the_requested_region():
    """The read is scoped to the caller's region.

    Read out of the compiled statement rather than out of the returned rows,
    because a mocked session hands back whatever it was given no matter what
    the WHERE clause says -- rows of another region come back either way, so
    the result alone certifies nothing. The predicate itself is the thing
    that has to be there."""
    session = _stored_genres_session([
        ("P1", "", "Arts", _GENRE_STAMP),
        ("P2", "", "Kunst", _GENRE_STAMP),
    ])

    await get_stored_genres(session, "de")

    compiled = str(
        session.execute.call_args_list[0][0][0].compile(compile_kwargs={"literal_binds": True})
    )
    assert "FROM catalog_genres" in compiled
    assert "catalog_genres.region = 'de'" in compiled


@pytest.mark.asyncio
async def test_get_stored_genres_returns_the_oldest_last_checked_not_the_newest():
    """The timestamp handed back is the oldest stamp in the region, so one
    stale node holds the whole region stale -- the conservative direction.

    The rows are fed newest, oldest, middle so the assertion separates min()
    from max() and from simply taking the first or the last row: each of
    those four picks a different one of these three timestamps."""
    oldest = datetime(2026, 1, 1, tzinfo=timezone.utc)
    middle = datetime(2026, 3, 1, tzinfo=timezone.utc)
    newest = datetime(2026, 6, 1, tzinfo=timezone.utc)
    session = _stored_genres_session([
        ("P1", "", "Arts", newest),
        ("C1", "P1", "Design", oldest),
        ("C2", "P1", "Film", middle),
    ])

    genres, last_checked = await get_stored_genres(session, "us")

    assert last_checked == oldest
    assert [g["genre_id"] for g in genres] == ["P1", "C1", "C2"]


# ============================================================
# REGION PASS-THROUGH
# ============================================================

@pytest.mark.asyncio
async def test_single_record_readers_log_the_region_they_were_asked_for(caplog):
    session = AsyncMock()
    session.execute = AsyncMock(side_effect=Exception("boom"))
    with caplog.at_level(logging.WARNING):
        assert await get_book_from_db(session, "B0X", region="uk") is None
        assert await get_track_from_db(session, "B0X", region="uk") is None
        assert await get_series_from_db(session, "B0X", region="uk") is None
    records = [r for r in caplog.records if "DB read failed" in r.getMessage()]
    assert len(records) == 3
    assert all(r.region == "uk" and r.asin == "B0X" for r in records)


@pytest.mark.asyncio
async def test_failed_guarded_read_rolls_back_so_the_next_statement_runs():
    """
    A failed read leaves Postgres's transaction aborted, so the cache lookup
    the services make next on the same session would fail too. Rolling back
    in the reader is what lets that second statement through.
    """
    live = _cache_miss_result()
    session = _TransactionAbortingSession(
        first_error=Exception("statement timeout"), live_results=[live]
    )

    assert await get_books_from_db(session, ["B08G9PRS1K"]) == []
    assert session.rollback_called is True
    assert await session.execute("SELECT 1") is live


@pytest.mark.asyncio
async def test_failed_stored_genres_read_rolls_back_so_the_next_statement_runs():
    live = _cache_miss_result()
    session = _TransactionAbortingSession(
        first_error=Exception("statement timeout"), live_results=[live]
    )

    assert await get_stored_genres(session, "us") == ([], None)
    assert session.rollback_called is True
    assert await session.execute("SELECT 1") is live


@pytest.mark.asyncio
async def test_failed_rollback_after_a_failed_read_is_logged_not_raised(caplog):
    session = AsyncMock()
    session.execute = AsyncMock(side_effect=Exception("statement timeout"))
    session.rollback = AsyncMock(side_effect=Exception("connection lost"))

    with caplog.at_level(logging.WARNING):
        assert await get_books_from_db(session, ["B08G9PRS1K"]) == []

    messages = [r.getMessage() for r in caplog.records]
    assert "Rollback after failed DB read failed" in messages
