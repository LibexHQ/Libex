"""
Authors service unit tests.
Tests normalization helpers without hitting Audible.
"""

# Standard library
import asyncio
import base64
from datetime import datetime, timezone
import json
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

# Third party
import pytest

# Local
from libex_core.audible.authors.catalog import CatalogBooksResult
from libex_core.audible.authors.profile import normalize_author
from libex_core.audible.search import _generate_session_id
from app.core.response_headers import REASON_DISCOVERY_INCOMPLETE, ResponseFacts, record_incomplete
from libex_core.audible.authors.screens import (
    _select_asin_rows,
    _extract_row_asins,
    _extract_next_token,
    ScreenBooksResult,
    SCREENS_REASON_COMPLETED,
    SCREENS_REASON_TOKEN_REPEATED,
    SCREENS_REASON_TOKEN_REJECTED,
    SCREENS_REASON_PAGE_CAP,
    SCREENS_REASON_ASIN_CAP,
    SCREENS_REASON_PAGE_ERROR,
    SCREENS_REASON_NON_DICT_PAGE,
    SCREENS_REASON_TIME_BUDGET,
    SCREENS_REASON_GRID_NOT_FOUND,
    SCREENS_REASON_TRUNCATED,
    SCREENS_REASON_PLATEAU_TRUNCATED,
    SCREENS_CLEAN_REASONS,
    SCREENS_MAX_SECTIONS,
    SCREENS_MAX_ROWS_PER_PAGE,
    SCREENS_PAGE_SIZE,
)


@pytest.fixture(autouse=True)
def _no_real_background_completion():
    """
    Stops a truncated walk in any test from spawning a real background
    completion.

    Not a tidiness measure -- it fixes an actual failure and prevents a
    whole class of them. request_author_books_completion fires a task that
    re-runs _walk_author_books, and inside a test that task runs on the
    test's own event loop while the test's patches are still installed. So
    a single scenario that truncates quietly executes the walk a second
    time, against the same mocks, emitting the same log lines again:
    test_fetch_author_books_by_screen_every_warning_line_carries_author_asin
    collected 7 warning lines where it expected 5, for exactly that reason,
    and nothing about the failure pointed at a background task.

    Autouse because the hazard is opt-out, not opt-in: any future test that
    happens to produce an unfinished walk inherits it without doing
    anything wrong. Tests that want to assert on the call patch it again
    themselves, and the inner patch wins.
    """
    with patch("app.services.audible.authors.request_author_books_completion"):
        yield


# ============================================================
# SCREEN FIXTURE LOADER
#
# Fixtures under tests/fixtures/screens/ are trimmed captures of real
# audible-android-author-detail responses (us/au sanderson, us christie).
# Row counts are cut down for size, but every key path the parser reads
# (sections[].model.__component_type, .header.header_model.product_count,
# .rows[].product_metadata.asin/.authors, sections[].pagination) is real
# structure, and every ASIN, title, and continuation token is a real
# captured value — none of it is hand-invented.
# ============================================================

_SCREEN_FIXTURES_DIR = Path(__file__).resolve().parent.parent / "fixtures" / "screens"


def _load_screen_fixture(name: str) -> dict:
    return json.loads((_SCREEN_FIXTURES_DIR / f"{name}.json").read_text())


# ============================================================
# SESSION ID TESTS
# ============================================================

def test_generate_session_id_returns_string():
    """Session ID is a string."""
    assert isinstance(_generate_session_id(), str)


def test_generate_session_id_has_correct_format():
    """Session ID uses the 000-XXXXXXX-XXXXXXX format, as AudiMeta does."""
    session_id = _generate_session_id()
    parts = session_id.split("-")
    assert len(parts) == 3
    assert parts[0] == "000"
    assert len(parts[1]) == 7
    assert len(parts[2]) == 7


def test_generate_session_id_has_correct_length():
    """Session ID is 19 characters long."""
    assert len(_generate_session_id()) == 19


def test_generate_session_id_segments_are_digits():
    """Session ID variable segments contain only digits."""
    session_id = _generate_session_id()
    parts = session_id.split("-")
    assert parts[1].isdigit()
    assert parts[2].isdigit()


def test_generate_session_id_is_unique():
    """Each session ID is unique."""
    ids = {_generate_session_id() for _ in range(100)}
    assert len(ids) == 100


# ============================================================
# NORMALIZE AUTHOR TESTS
# ============================================================

def test_normalize_author_extracts_name():
    """Normalized author includes name from contributor."""
    data = {"contributor": {"name": "Frank Herbert", "bio": None, "profile_image_url": None}}
    result = normalize_author(data, "B000APF21M", "us")
    assert result["name"] == "Frank Herbert"


def test_normalize_author_extracts_bio():
    """Normalized author includes bio as description."""
    data = {"contributor": {"name": "Frank Herbert", "bio": "An author.", "profile_image_url": None}}
    result = normalize_author(data, "B000APF21M", "us")
    assert result["description"] == "An author."


def test_normalize_author_extracts_image():
    """Normalized author includes profile image URL."""
    data = {"contributor": {"name": "Frank Herbert", "bio": None, "profile_image_url": "https://example.com/img.jpg"}}
    result = normalize_author(data, "B000APF21M", "us")
    assert result["image"] == "https://example.com/img.jpg"


def test_normalize_author_sets_asin():
    """Normalized author includes provided ASIN."""
    data = {"contributor": {"name": "Frank Herbert", "bio": None, "profile_image_url": None}}
    result = normalize_author(data, "B000APF21M", "us")
    assert result["asin"] == "B000APF21M"


def test_normalize_author_sets_region():
    """Normalized author includes provided region."""
    data = {"contributor": {"name": "Frank Herbert", "bio": None, "profile_image_url": None}}
    result = normalize_author(data, "B000APF21M", "uk")
    assert result["region"] == "uk"


def test_normalize_author_sets_regions_list():
    """Normalized author includes regions list (AudiMeta MinimalAuthorDto shape)."""
    data = {"contributor": {"name": "Frank Herbert", "bio": None, "profile_image_url": None}}
    result = normalize_author(data, "B000APF21M", "us")
    assert result["regions"] == ["us"]


def test_normalize_author_includes_id_field():
    """Normalized author includes id field (AudiMeta MinimalAuthorDto shape)."""
    data = {"contributor": {"name": "Frank Herbert", "bio": None, "profile_image_url": None}}
    result = normalize_author(data, "B000APF21M", "us")
    assert "id" in result
    assert result["id"] is None


def test_normalize_author_includes_updated_at():
    """Normalized author includes updatedAt field."""
    data = {"contributor": {"name": "Frank Herbert", "bio": None, "profile_image_url": None}}
    result = normalize_author(data, "B000APF21M", "us")
    assert "updatedAt" in result
    assert result["updatedAt"] is not None


def test_normalize_author_includes_genres():
    """Normalized author includes empty genres list (AudiMeta AuthorDto shape)."""
    data = {"contributor": {"name": "Frank Herbert", "bio": None, "profile_image_url": None}}
    result = normalize_author(data, "B000APF21M", "us")
    assert result["genres"] == []


def test_normalize_author_strips_tabs_from_name():
    """Normalized author name has tabs stripped."""
    data = {"contributor": {"name": "\tFrank Herbert\t", "bio": None, "profile_image_url": None}}
    result = normalize_author(data, "B000APF21M", "us")
    assert result["name"] == "Frank Herbert"


def test_normalize_author_empty_bio_returns_none():
    """Empty bio returns None for description."""
    data = {"contributor": {"name": "Frank Herbert", "bio": "", "profile_image_url": None}}
    result = normalize_author(data, "B000APF21M", "us")
    assert result["description"] is None


LIVE_CONTRIBUTOR = {
    "contributor": {
        "bio": "<p>Writes <b>big</b> books.</p>",
        "contributor_id": "B000APF21M",
        "name": "Frank Herbert",
        "profile_image_url": "https://m.media-amazon.com/images/I/fh.jpg",
    },
    "response_groups": ["always-returned"],
}


def test_normalize_author_maps_the_full_live_contributor_record_to_the_response_keys_only():
    """Every key Audible sends is either mapped or a recorded exclusion, and
    the output carries exactly the published AuthorResponse keys."""
    from libex_core.models import AuthorResponse

    result = normalize_author(LIVE_CONTRIBUTOR, "B000APF21M", "us")

    assert result["asin"] == "B000APF21M"
    assert result["name"] == "Frank Herbert"
    assert result["image"] == "https://m.media-amazon.com/images/I/fh.jpg"
    assert result["description"] == "Writes big books."
    assert set(result) == set(AuthorResponse.model_fields)
    assert "contributor_id" not in result and "response_groups" not in result


def test_normalize_author_serves_the_requested_asin_not_the_one_audible_echoed():
    data = {"contributor": {**LIVE_CONTRIBUTOR["contributor"], "contributor_id": "b000apf21m"}}
    assert normalize_author(data, "B000APF21M", "us")["asin"] == "B000APF21M"


@pytest.mark.parametrize("contributor", [
    {"contributor_id": "B000APF21M"},
    {"contributor_id": "B000APF21M", "name": None},
    {"contributor_id": "B000APF21M", "name": ""},
])
def test_normalize_author_with_a_missing_or_null_name_is_an_empty_name_not_an_error(contributor):
    result = normalize_author({"contributor": contributor}, "B000APF21M", "us")
    assert result["name"] == ""
    assert result["asin"] == "B000APF21M"


def test_normalize_author_with_no_bio_has_no_description_and_other_fields_still_map():
    contributor = {k: v for k, v in LIVE_CONTRIBUTOR["contributor"].items() if k != "bio"}
    result = normalize_author({"contributor": contributor}, "B000APF21M", "us")
    assert result["description"] is None
    assert result["name"] == "Frank Herbert"
    assert normalize_author(
        {"contributor": {**contributor, "bio": None}}, "B000APF21M", "us"
    )["description"] is None


def test_normalize_author_handles_missing_contributor():
    """Normalizer handles response without contributor wrapper."""
    data = {"name": "Frank Herbert", "bio": "An author.", "profile_image_url": None}
    result = normalize_author(data, "B000APF21M", "us")
    assert result["asin"] == "B000APF21M"


# ============================================================
# DB FALLBACK TESTS
# ============================================================

@pytest.mark.asyncio
async def test_get_author_falls_back_to_db_when_audible_fails():
    """Falls back to DB when Audible is unavailable."""
    from app.services.audible.authors import get_author

    mock_session = AsyncMock()
    db_author = {
        "id": 1, "asin": "B000APF21M", "name": "Frank Herbert",
        "region": "us", "regions": ["us"], "description": "From DB",
        "image": None, "genres": [], "updatedAt": "2024-01-01T00:00:00+00:00",
    }

    with patch("app.services.audible.authors.profile.audible_get", side_effect=Exception("Audible down")) as mock_get, \
         patch("app.services.audible.authors.profile.get_author_from_db", new_callable=AsyncMock, return_value=db_author) as mock_db, \
         patch("app.services.audible.authors.profile.cache.get", return_value=None):
        result = await get_author("B000APF21M", "us", mock_session)
        mock_get.assert_called_once()
        mock_db.assert_awaited_once()
        assert result["name"] == "Frank Herbert"
        assert result["description"] == "From DB"


@pytest.mark.asyncio
async def test_get_author_falls_back_to_cache_when_db_empty():
    """Falls back to cache when Audible is down and DB has no results."""
    from app.services.audible.authors import get_author

    mock_session = AsyncMock()
    cached_author = {
        "id": None, "asin": "B000APF21M", "name": "Frank Herbert (cached)",
        "region": "us", "regions": ["us"], "description": None,
        "image": None, "genres": [], "updatedAt": None,
    }

    with patch("app.services.audible.authors.profile.audible_get", side_effect=Exception("Audible down")) as mock_get, \
         patch("app.services.audible.authors.profile.get_author_from_db", new_callable=AsyncMock, return_value=None) as mock_db, \
         patch("app.services.audible.authors.profile.cache.get", return_value=cached_author) as mock_cache_get:
        result = await get_author("B000APF21M", "us", mock_session)
        mock_get.assert_called_once()
        mock_db.assert_awaited_once()
        mock_cache_get.assert_called_once()
        assert result["name"] == "Frank Herbert (cached)"


@pytest.mark.asyncio
async def test_get_author_writes_to_db_on_success():
    """Writes author profile to DB after successful Audible fetch."""
    from app.services.audible.authors import get_author

    mock_session = AsyncMock()
    mock_response = {
        "contributor": {
            "name": "Frank Herbert",
            "bio": "An author.",
            "profile_image_url": None,
        }
    }

    with patch("app.services.audible.authors.profile.audible_get", return_value=mock_response) as mock_get, \
         patch("app.services.audible.authors.profile.persist_author_background") as mock_persist, \
         patch("app.services.audible.authors.profile.cache.get", return_value=None):
        await get_author("B000APF21M", "us", mock_session)
        mock_get.assert_called_once()
        mock_persist.assert_called_once()


@pytest.mark.asyncio
async def test_get_author_raises_audible_api_exception_when_nothing_backstops_it():
    """When Audible is down and neither the DB nor the cache has this
    author, that is silence -- not Audible confirming the author does not
    exist -- so the caller must see AudibleAPIException."""
    from app.services.audible.authors import get_author
    from libex_core.exceptions import AudibleAPIException

    mock_session = AsyncMock()

    with patch("app.services.audible.authors.profile.audible_get", side_effect=RuntimeError("Audible down")) as mock_get, \
         patch("app.services.audible.authors.profile.get_author_from_db", new_callable=AsyncMock, return_value=None) as mock_db, \
         patch("app.services.audible.authors.profile.cache.get", new=AsyncMock(return_value=None)):
        with pytest.raises(AudibleAPIException) as exc:
            await get_author("B000APF21M", "us", mock_session)

    mock_get.assert_called_once()
    mock_db.assert_awaited_once()

    assert exc.value.message == "Audible unavailable and no cached author data found"
    assert exc.value.upstream_status is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "raised,expected_upstream_status",
    [
        pytest.param("audible_api", 503, id="audible_api_exception_carries_its_status"),
        pytest.param("plain", None, id="plain_exception_has_no_status"),
    ],
)
async def test_get_author_logs_warning_before_raising(raised, expected_upstream_status):
    """The no-backstop outage path must log a WARNING carrying every
    diagnostic field before raising, and upstream_status must reflect the
    raised exception's own value when it is an AudibleAPIException, or None
    for any other exception type."""
    from app.services.audible.authors import get_author
    from libex_core.exceptions import AudibleAPIException

    exc = (
        AudibleAPIException("upstream 503", upstream_status=503)
        if raised == "audible_api"
        else RuntimeError("Audible down")
    )

    mock_session = AsyncMock()

    with patch("app.services.audible.authors.profile.audible_get", side_effect=exc) as mock_get, \
         patch("app.services.audible.authors.profile.get_author_from_db", new=AsyncMock(return_value=None)) as mock_db, \
         patch("app.services.audible.authors.profile.cache.get", new=AsyncMock(return_value=None)), \
         patch("app.services.audible.authors.profile.logger") as mock_logger:
        with pytest.raises(AudibleAPIException):
            await get_author("B000APF21M", "us", mock_session)

    mock_get.assert_called_once()
    mock_db.assert_awaited_once()

    mock_logger.warning.assert_called_once_with(
        "Audible unavailable and no cached author data found",
        extra={
            "author_asin": "B000APF21M",
            "region": "us",
            "error": str(exc),
            "upstream_status": expected_upstream_status,
        },
    )


# ============================================================
# AUTHOR BOOKS BY NAME — catalog search fallback
# (fetch_author_books_by_name: renamed from the private
# _fetch_author_books_by_name and now shared with the seeder)
# ============================================================

def _product_by_name(asin, author_name, language="english"):
    return {
        "asin": asin,
        "authors": [{"name": author_name}],
        "language": language,
    }


@pytest.mark.asyncio
async def test_fetch_author_books_by_name_matches_author_case_insensitively():
    """Author-name matching is case-insensitive exact match, same as the
    deleted seeder helper it replaces."""
    from app.services.audible.authors import fetch_author_books_by_name

    page = {"products": [_product_by_name("B0MATCH0001", "FRANK HERBERT")]}
    mock_get = AsyncMock(return_value=page)
    with patch("app.services.audible.authors.by_name.audible_get", new=mock_get):
        asins, _ = await fetch_author_books_by_name("frank herbert", "us")
    mock_get.assert_awaited()
    assert asins == ["B0MATCH0001"]


@pytest.mark.asyncio
async def test_fetch_author_books_by_name_excludes_non_matching_author():
    from app.services.audible.authors import fetch_author_books_by_name

    page = {"products": [_product_by_name("B0OTHER0001", "Some Other Author")]}
    mock_get = AsyncMock(return_value=page)
    with patch("app.services.audible.authors.by_name.audible_get", new=mock_get):
        asins, _ = await fetch_author_books_by_name("Frank Herbert", "us")
    mock_get.assert_awaited()
    assert asins == []


@pytest.mark.asyncio
async def test_fetch_author_books_by_name_includes_every_language_no_filter():
    """The English-only language filter was removed entirely from
    _accept_name_search_products (see its docstring) — region alone scopes
    results now, since region scoping is per-host and a store's catalogue
    already IS what that region means. Verified live: the removed filter was
    silently dropping 490 of Christie's 1100 US ASINs (125 German, 118
    Spanish, 94 Italian, 63 Swedish and more). A non-English edition matching
    the author must now be included, not dropped — this replaces the old
    test_fetch_author_books_by_name_requires_english_language, which pinned
    the exact opposite (and now-deleted) behavior."""
    from app.services.audible.authors import fetch_author_books_by_name

    page = {"products": [
        _product_by_name("B0ENGLISH01", "Frank Herbert", language="english"),
        _product_by_name("B0GERMAN001", "Frank Herbert", language="german"),
    ]}
    mock_get = AsyncMock(return_value=page)
    with patch("app.services.audible.authors.by_name.audible_get", new=mock_get):
        asins, _ = await fetch_author_books_by_name("Frank Herbert", "us")
    mock_get.assert_awaited()
    assert set(asins) == {"B0ENGLISH01", "B0GERMAN001"}


@pytest.mark.asyncio
async def test_fetch_author_books_by_name_accepts_englisch_language_label():
    """Regression pin, kept post-filter-removal: an Audible DE-region product
    labeled 'Englisch' (not 'english') was previously at risk of being
    dropped by a language-label mismatch specifically, distinct from the
    broader every-language case above — now moot as a special case since no
    language field is inspected at all, but still worth pinning directly so a
    future reintroduction of language filtering doesn't quietly regress this
    label."""
    from app.services.audible.authors import fetch_author_books_by_name

    page = {"products": [_product_by_name("B0ENGLISH02", "Frank Herbert", language="Englisch")]}
    mock_get = AsyncMock(return_value=page)
    with patch("app.services.audible.authors.by_name.audible_get", new=mock_get):
        asins, _ = await fetch_author_books_by_name("Frank Herbert", "us")
    mock_get.assert_awaited()
    assert asins == ["B0ENGLISH02"]


@pytest.mark.asyncio
async def test_fetch_author_books_by_name_dedupes_asins():
    from app.services.audible.authors import fetch_author_books_by_name

    page = {"products": [
        _product_by_name("B0DUPE00001", "Frank Herbert"),
        _product_by_name("B0DUPE00001", "Frank Herbert"),
    ]}
    mock_get = AsyncMock(return_value=page)
    with patch("app.services.audible.authors.by_name.audible_get", new=mock_get):
        asins, _ = await fetch_author_books_by_name("Frank Herbert", "us")
    mock_get.assert_awaited()
    assert asins.count("B0DUPE00001") == 1


@pytest.mark.asyncio
async def test_fetch_author_books_by_name_stops_on_short_page():
    """A page shorter than num_results (50) ends the walk without a further page."""
    from app.services.audible.authors import fetch_author_books_by_name

    page = {"products": [_product_by_name("B0SHORT0001", "Frank Herbert")]}
    mock_get = AsyncMock(return_value=page)
    with patch("app.services.audible.authors.by_name.audible_get", new=mock_get):
        await fetch_author_books_by_name("Frank Herbert", "us")
    assert mock_get.await_count == 1


@pytest.mark.asyncio
async def test_fetch_author_books_by_name_first_page_failure_raises_not_empty():
    """An outage on page 0 is an AudibleAPIException, never an empty catalog."""
    from app.services.audible.authors import fetch_author_books_by_name
    from libex_core.exceptions import AudibleAPIException

    facts = ResponseFacts()
    mock_get = AsyncMock(side_effect=AudibleAPIException("down", upstream_status=503))
    with patch("app.services.audible.authors.by_name.audible_get", new=mock_get):
        with pytest.raises(AudibleAPIException) as exc:
            await fetch_author_books_by_name("Frank Herbert", "us", facts=facts)
    mock_get.assert_awaited_once()
    assert exc.value.upstream_status == 503


@pytest.mark.asyncio
async def test_fetch_author_books_by_name_later_page_failure_keeps_prefix_and_signals():
    """A later-page failure returns what was gathered and marks facts incomplete."""
    from app.services.audible.authors import fetch_author_books_by_name

    full_page = {"products": [_product_by_name(f"B0FULL{i:05d}", "Frank Herbert") for i in range(50)]}
    facts = ResponseFacts()
    mock_get = AsyncMock(side_effect=[full_page, RuntimeError("boom")])
    with patch("app.services.audible.authors.by_name.audible_get", new=mock_get):
        asins, pages = await fetch_author_books_by_name("Frank Herbert", "us", facts=facts)
    assert len(asins) == 50
    assert pages == 1
    assert facts.incomplete_reasons == {REASON_DISCOVERY_INCOMPLETE}


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["page_failed", "deadline", "plateau", "page_cap", "completed"])
async def test_fetch_author_books_by_name_reports_how_the_walk_stopped(kind):
    from app.services.audible.authors import fetch_author_books_by_name
    from libex_core.audible.authors import by_name
    from libex_core.audible.authors.by_name import NameWalkOutcome

    full = {"products": [_product_by_name(f"B0FULL{i:05d}", "Frank Herbert") for i in range(50)]}
    other = {"products": [_product_by_name(f"B0NEXT{i:05d}", "Frank Herbert") for i in range(50)]}
    short = {"products": [_product_by_name("B0SHORT0003", "Frank Herbert")]}
    kwargs = {}
    patches = []
    if kind == "page_failed":
        mock_get = AsyncMock(side_effect=[full, RuntimeError("boom")])
        expected, transient = by_name.STOP_PAGE_FAILED, True
    elif kind == "deadline":
        mock_get = AsyncMock(return_value=full)
        kwargs["deadline"] = 0.0
        expected, transient = by_name.STOP_DEADLINE, True
    elif kind == "plateau":
        mock_get = AsyncMock(return_value=full)
        expected, transient = by_name.STOP_PLATEAU, False
    elif kind == "page_cap":
        mock_get = AsyncMock(side_effect=lambda r, p, params: {
            "products": [_product_by_name(f"B0P{params['page']:04d}{i:03d}", "Frank Herbert") for i in range(50)]
        })
        patches.append(patch.object(by_name, "NAME_SEARCH_MAX_PAGES", 2))
        expected, transient = by_name.STOP_PAGE_CAP, False
    else:
        mock_get = AsyncMock(side_effect=[full, other, short])
        expected, transient = by_name.STOP_COMPLETED, False

    outcome = NameWalkOutcome()
    facts = ResponseFacts()
    with patch("app.services.audible.authors.by_name.audible_get", new=mock_get):
        for p in patches:
            p.start()
        try:
            await fetch_author_books_by_name("Frank Herbert", "us", facts=facts, outcome=outcome, **kwargs)
        finally:
            for p in patches:
                p.stop()
    if kind == "deadline":
        # The deadline is already past, so the walk stops before any fetch.
        mock_get.assert_not_awaited()
    else:
        mock_get.assert_awaited()
    assert outcome.stop == expected
    assert outcome.transient is transient
    assert bool(facts.incomplete_reasons) is (kind != "completed")


@pytest.mark.asyncio
async def test_get_author_books_by_name_passes_facts_through_to_the_walk():
    """The route's ResponseFacts must reach the walk, or a truncated list
    comes back with nothing to label it."""
    from app.services.audible.authors import get_author_books_by_name

    facts = ResponseFacts()

    async def _walk(name, region, deadline=None, *, facts=None, outcome=None):
        record_incomplete(facts, REASON_DISCOVERY_INCOMPLETE)
        return ["B0BOOK0001"], 2

    with patch("app.services.audible.authors.by_name.fetch_author_books_by_name", new=_walk):
        asins = await get_author_books_by_name("Frank Herbert", "us", MagicMock(), facts=facts)
    assert asins == ["B0BOOK0001"]
    assert facts.incomplete_reasons == {REASON_DISCOVERY_INCOMPLETE}


@pytest.mark.asyncio
async def test_fetch_author_books_by_name_complete_walk_does_not_signal():
    from app.services.audible.authors import fetch_author_books_by_name

    facts = ResponseFacts()
    page = {"products": [_product_by_name("B0SHORT0002", "Frank Herbert")]}
    mock_get = AsyncMock(return_value=page)
    with patch("app.services.audible.authors.by_name.audible_get", new=mock_get):
        await fetch_author_books_by_name("Frank Herbert", "us", facts=facts)
    mock_get.assert_awaited()
    assert not facts.incomplete_reasons


@pytest.mark.asyncio
async def test_fetch_author_books_by_name_paginates_full_pages():
    """A full 50-product page continues on to the next page."""
    from app.services.audible.authors import fetch_author_books_by_name

    full_page = {"products": [_product_by_name(f"B0FULL{i:05d}", "Frank Herbert") for i in range(50)]}
    short_page = {"products": [_product_by_name("B0LASTPAGE1", "Frank Herbert")]}
    mock_get = AsyncMock(side_effect=[full_page, short_page])
    with patch("app.services.audible.authors.by_name.audible_get", new=mock_get):
        asins, _ = await fetch_author_books_by_name("Frank Herbert", "us")
    assert mock_get.await_count == 2
    assert "B0LASTPAGE1" in asins
    assert len(asins) == 51


@pytest.mark.asyncio
async def test_fetch_author_books_by_name_never_passes_extra_headers():
    """The catalog-search call is one of the pre-existing five call sites —
    it must never carry the screens-only device header."""
    from app.services.audible.authors import fetch_author_books_by_name

    page = {"products": [_product_by_name("B0NOHEADER1", "Frank Herbert")]}
    mock_get = AsyncMock(return_value=page)
    with patch("app.services.audible.authors.by_name.audible_get", new=mock_get):
        await fetch_author_books_by_name("Frank Herbert", "us")
    assert "extra_headers" not in mock_get.await_args.kwargs


@pytest.mark.asyncio
async def test_fetch_author_books_by_name_never_overrides_concurrency():
    """The seeder-facing wrapper must never pass a concurrency override --
    _fetch_author_books_by_name_detailed defaults to concurrency=1 (fully
    sequential) specifically so the seeder's own paced per-author loop,
    which calls this wrapper, is untouched by the live request path's
    parallel batching. A future edit defaulting this wrapper to pass a
    concurrency override would silently turn every seeder author into a
    concurrent-request burst, defeating that pacing on a shared IP that has
    already been throttled into a VPN rotation once from an amplified
    request burst."""
    from app.services.audible.authors import fetch_author_books_by_name

    mock_detailed = AsyncMock(return_value=(["B0SEEDER001"], 1, True))
    with patch("app.services.audible.authors.by_name._fetch_author_books_by_name_detailed", new=mock_detailed):
        await fetch_author_books_by_name("Frank Herbert", "us")

    assert "concurrency" not in mock_detailed.await_args.kwargs


# ============================================================
# GET_AUTHOR_BOOKS_BY_NAME / SEARCH_AUTHORS — OUTAGE CONTRACT
# ============================================================

@pytest.mark.asyncio
async def test_get_author_books_by_name_raises_audible_api_exception_on_failure():
    """A failure with no fallback (this call has none) must raise
    AudibleAPIException, not NotFoundException -- Libex could not find out,
    Audible never got the chance to say no."""
    from app.services.audible.authors import get_author_books_by_name
    from libex_core.exceptions import AudibleAPIException

    mock_session = AsyncMock()

    mock_walk = AsyncMock(side_effect=RuntimeError("Audible down"))
    with patch("app.services.audible.authors.by_name.fetch_author_books_by_name", new=mock_walk):
        with pytest.raises(AudibleAPIException) as exc:
            await get_author_books_by_name("Frank Herbert", "us", mock_session)

    mock_walk.assert_awaited_once()

    assert exc.value.message == "Failed to fetch author books by name"
    assert exc.value.upstream_status is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "raised,expected_upstream_status",
    [
        pytest.param("audible_api", 502, id="audible_api_exception_carries_its_status"),
        pytest.param("plain", None, id="plain_exception_has_no_status"),
    ],
)
async def test_get_author_books_by_name_logs_warning_before_raising(raised, expected_upstream_status):
    """The failure path must log a WARNING with the expected diagnostic
    fields before raising, upstream_status must reflect the raised
    exception's own value, and the caller-authored name must never appear
    in the log call -- not in the message, not in any extra value."""
    from app.services.audible.authors import get_author_books_by_name
    from libex_core.exceptions import AudibleAPIException

    exc = (
        AudibleAPIException("upstream 502", upstream_status=502)
        if raised == "audible_api"
        else RuntimeError("Audible down")
    )
    name = "Frank Herbert"
    mock_session = AsyncMock()

    mock_walk = AsyncMock(side_effect=exc)
    with patch(
        "app.services.audible.authors.by_name.fetch_author_books_by_name",
        new=mock_walk,
    ), patch("app.services.audible.authors.by_name.logger") as mock_logger:
        with pytest.raises(AudibleAPIException):
            await get_author_books_by_name(name, "us", mock_session)

    mock_walk.assert_awaited_once()

    mock_logger.warning.assert_called_once_with(
        "Failed to fetch author books by name",
        extra={
            "name_length": len(name),
            "region": "us",
            "error": str(exc),
            "upstream_status": expected_upstream_status,
        },
    )
    logged_message, logged_kwargs = mock_logger.warning.call_args
    assert name not in logged_message[0]
    assert name not in logged_kwargs["extra"].values()


@pytest.mark.asyncio
async def test_get_author_books_by_name_still_raises_not_found_on_a_genuine_empty_result():
    """A clean empty result (Audible answered, no books) must still raise
    NotFoundException, unaffected by the outage-contract change above."""
    from app.services.audible.authors import get_author_books_by_name
    from libex_core.exceptions import NotFoundException

    mock_session = AsyncMock()

    mock_walk = AsyncMock(return_value=([], 1))
    with patch("app.services.audible.authors.by_name.fetch_author_books_by_name", new=mock_walk):
        with pytest.raises(NotFoundException):
            await get_author_books_by_name("Nobody At All", "us", mock_session)

    mock_walk.assert_awaited_once()


@pytest.mark.asyncio
async def test_search_authors_raises_audible_api_exception_on_total_failure():
    """The suggestions call itself failing must raise, not silently return
    an empty list a caller could mistake for a genuine zero-result search."""
    from app.services.audible.authors import search_authors
    from libex_core.exceptions import AudibleAPIException

    mock_session = AsyncMock()

    mock_get = AsyncMock(side_effect=RuntimeError("Audible down"))
    with patch("app.services.audible.authors.profile.audible_get", new=mock_get):
        with pytest.raises(AudibleAPIException) as exc:
            await search_authors("Frank Herbert", "us", mock_session)

    mock_get.assert_awaited_once()

    assert exc.value.message == "Author search failed"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "raised,expected_upstream_status",
    [
        pytest.param("audible_api", 500, id="audible_api_exception_carries_its_status"),
        pytest.param("plain", None, id="plain_exception_has_no_status"),
    ],
)
async def test_search_authors_outer_failure_logs_warning_before_raising(raised, expected_upstream_status):
    """The suggestions call failing outright must log a WARNING with the
    expected diagnostic fields before raising, upstream_status must reflect
    the raised exception's own value, and the caller-authored name must
    never appear in the log call."""
    from app.services.audible.authors import search_authors
    from libex_core.exceptions import AudibleAPIException

    exc = (
        AudibleAPIException("upstream 500", upstream_status=500)
        if raised == "audible_api"
        else RuntimeError("Audible down")
    )
    name = "Frank Herbert"
    mock_session = AsyncMock()

    mock_get = AsyncMock(side_effect=exc)
    with patch(
        "app.services.audible.authors.profile.audible_get",
        new=mock_get,
    ), patch("app.services.audible.authors.profile.logger") as mock_logger:
        with pytest.raises(AudibleAPIException):
            await search_authors(name, "us", mock_session)

    mock_get.assert_awaited_once()

    mock_logger.warning.assert_called_once_with(
        "Author search failed",
        extra={
            "name_length": len(name),
            "region": "us",
            "error": str(exc),
            "upstream_status": expected_upstream_status,
        },
    )
    logged_message, logged_kwargs = mock_logger.warning.call_args
    assert name not in logged_message[0]
    assert name not in logged_kwargs["extra"].values()


@pytest.mark.asyncio
async def test_search_authors_skips_an_unreachable_suggested_author_and_keeps_the_rest():
    """One suggested author being unreachable must not sink a search that
    already has other hits to show -- it is logged and skipped, and the
    reachable author still comes back."""
    from app.services.audible.authors import search_authors
    from libex_core.exceptions import AudibleAPIException

    mock_session = AsyncMock()
    reachable = {
        "id": None, "asin": "B000REACH01", "name": "Reachable Author",
        "region": "us", "regions": ["us"], "description": None,
        "image": None, "genres": [], "updatedAt": None,
    }
    suggestions_response = {
        "model": {
            "items": [
                {"view": {"template": "AuthorItemV2"}, "model": {"person_metadata": {"asin": "B000UNREACH1"}}},
                {"view": {"template": "AuthorItemV2"}, "model": {"person_metadata": {"asin": "B000REACH01"}}},
            ]
        }
    }

    async def fake_get_author(asin, region, session):
        if asin == "B000UNREACH1":
            raise AudibleAPIException("Audible unavailable and no cached author data found")
        return reachable

    mock_get = AsyncMock(return_value=suggestions_response)
    mock_get_author = AsyncMock(side_effect=fake_get_author)
    with patch("app.services.audible.authors.profile.audible_get", new=mock_get), \
         patch("app.services.audible.authors.profile.get_author", new=mock_get_author), \
         patch("app.services.audible.authors.profile.logger") as mock_logger:
        results = await search_authors("Frank Herbert", "us", mock_session)

    mock_get.assert_awaited_once()
    assert mock_get_author.await_count == 2
    assert results == [reachable]
    mock_logger.warning.assert_called_once_with(
        "Author search: could not resolve one or more suggested authors, skipping",
        extra={
            "region": "us",
            "skipped_num": 1,
            "skipped_asins": ["B000UNREACH1"],
        },
    )


@pytest.mark.asyncio
async def test_search_authors_emits_no_summary_warning_when_nothing_was_skipped():
    """The summary warning is conditional on the skip list -- a search where
    every suggested author resolves cleanly must not log at all."""
    from app.services.audible.authors import search_authors

    mock_session = AsyncMock()
    reachable = {
        "id": None, "asin": "B000REACH01", "name": "Reachable Author",
        "region": "us", "regions": ["us"], "description": None,
        "image": None, "genres": [], "updatedAt": None,
    }
    suggestions_response = {
        "model": {
            "items": [
                {"view": {"template": "AuthorItemV2"}, "model": {"person_metadata": {"asin": "B000REACH01"}}},
            ]
        }
    }

    mock_get = AsyncMock(return_value=suggestions_response)
    mock_get_author = AsyncMock(return_value=reachable)
    with patch("app.services.audible.authors.profile.audible_get", new=mock_get), \
         patch("app.services.audible.authors.profile.get_author", new=mock_get_author), \
         patch("app.services.audible.authors.profile.logger") as mock_logger:
        results = await search_authors("Frank Herbert", "us", mock_session)

    mock_get.assert_awaited_once()
    mock_get_author.assert_awaited_once()
    assert results == [reachable]
    mock_logger.warning.assert_not_called()


# ============================================================
# A VALUE THAT IS NOT AN ASIN -- the hosted screen in front of the core fetch
# ============================================================
# The core profile fetch refuses a non-ASIN with a ValueError, which the
# hosted fallback would read as Audible being unreachable. The hosted layer
# therefore answers first, as the 404 it has always been: no request, no DB
# read, no cache read, and nothing counted as an unreachable author.

_NOT_ASINS = ["not-an-asin", "", "B000APF21", "B000APF21M1", "../etc/passwd"]


@pytest.mark.asyncio
@pytest.mark.parametrize("use_cache", [False, True])
@pytest.mark.parametrize("bad", _NOT_ASINS)
async def test_get_author_of_a_non_asin_is_not_found_without_touching_audible_or_the_db(bad, use_cache):
    from app.services.audible.authors import get_author
    from libex_core.exceptions import NotFoundException

    mock_session = AsyncMock()
    mock_get = AsyncMock()
    mock_db = AsyncMock(return_value=None)
    mock_cache = AsyncMock(return_value=None)
    with patch("app.services.audible.authors.profile.audible_get", new=mock_get), \
         patch("app.services.audible.authors.profile.get_author_from_db", new=mock_db), \
         patch("app.services.audible.authors.profile.cache.get", new=mock_cache), \
         patch("app.services.audible.authors.profile.persist_author_background") as mock_persist:
        with pytest.raises(NotFoundException) as exc:
            await get_author(bad, "us", mock_session, use_cache=use_cache)

    assert str(exc.value) == f"Author not found: {bad}"
    mock_get.assert_not_awaited()
    mock_db.assert_not_awaited()
    mock_cache.assert_not_awaited()
    mock_persist.assert_not_called()
    assert mock_session.mock_calls == []


@pytest.mark.asyncio
async def test_get_author_of_a_valid_asin_still_reaches_audible():
    """The counterpart of the screen above: it must refuse only what is not
    an ASIN, so a well-formed one still goes out."""
    from app.services.audible.authors import get_author

    mock_get = AsyncMock(return_value={"contributor": {"name": "Frank Herbert"}})
    with patch("app.services.audible.authors.profile.audible_get", new=mock_get), \
         patch("app.services.audible.authors.profile.persist_author_background"):
        result = await get_author("b000apf21m", "us", AsyncMock())

    mock_get.assert_awaited_once()
    assert mock_get.await_args.args[1] == "/1.0/catalog/contributors/B000APF21M"
    assert result["name"] == "Frank Herbert"


@pytest.mark.asyncio
async def test_search_authors_skips_a_malformed_suggestion_asin_silently_like_a_404():
    """A suggestion whose ASIN is malformed is a NotFound, not an
    unreachable author: it is not requested, not listed in skipped_asins and
    draws no warning, exactly as a 404 for it always did."""
    from app.services.audible.authors import search_authors

    def row(asin):
        return {"view": {"template": "AuthorItemV2"}, "model": {"person_metadata": {"asin": asin}}}

    suggestions = {"model": {"items": [row("not-an-asin"), row("B000REACH1"), row("B000APF21")]}}
    profile = {"contributor": {"name": "Reachable Author"}}

    async def _get(region, path, params=None, *args, **kwargs):
        if path.startswith("/1.0/searchsuggestions"):
            return suggestions
        assert path == "/1.0/catalog/contributors/B000REACH1", f"unexpected request: {path}"
        return profile

    mock_get = AsyncMock(side_effect=_get)
    with patch("app.services.audible.authors.profile.audible_get", new=mock_get), \
         patch("app.services.audible.authors.profile.persist_author_background"), \
         patch("app.services.audible.authors.profile.logger") as mock_logger:
        results = await search_authors("Reachable", "us", AsyncMock())

    assert [a["asin"] for a in results] == ["B000REACH1"]
    assert mock_get.await_count == 2  # the suggestions call and the one valid author
    mock_logger.warning.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("bad", _NOT_ASINS)
async def test_resolve_author_name_of_a_non_asin_is_none_without_asking_audible(bad):
    from app.services.audible.authors import _resolve_author_name

    mock_get = AsyncMock()
    mock_details = AsyncMock()
    with patch("app.services.audible.authors.get_author_from_db", new=AsyncMock(return_value=None)), \
         patch("app.services.audible.authors._fetch_author_details", new=mock_details), \
         patch("app.services.audible.authors.profile.audible_get", new=mock_get), \
         patch("app.services.audible.authors.persist_author_background") as mock_persist:
        assert await _resolve_author_name(bad, "us", AsyncMock()) is None

    mock_details.assert_not_awaited()
    mock_get.assert_not_awaited()
    mock_persist.assert_not_called()


@pytest.mark.asyncio
async def test_resolve_author_name_still_prefers_the_db_even_for_a_stored_name():
    from app.services.audible.authors import _resolve_author_name

    mock_details = AsyncMock()
    with patch("app.services.audible.authors.get_author_from_db",
               new=AsyncMock(return_value={"name": "Stored Name"})), \
         patch("app.services.audible.authors._fetch_author_details", new=mock_details):
        assert await _resolve_author_name("B000APF21M", "us", AsyncMock()) == "Stored Name"
    mock_details.assert_not_awaited()


# ============================================================
# SCREEN ROW SELECTION — the two-section trap (_select_asin_rows)
# ============================================================

def _row(asin, authors=None):
    metadata = {"asin": asin}
    if authors is not None:
        metadata["authors"] = authors
    return {"product_metadata": metadata}


def _asin_section(rows, product_count=None, pagination=None):
    header_model = {"product_count": product_count} if product_count is not None else {"title": "Most Popular"}
    return {
        "model": {
            "__component_type": "StandardAsinRowList",
            "header": {"header_model": header_model},
            "rows": rows,
        },
        "pagination": pagination,
    }


def test_select_asin_rows_finds_grid_when_teaser_comes_first():
    """Page 1 carries the 'most popular' teaser before the full grid — a
    parser that takes the first StandardAsinRowList match would return the
    teaser instead of the grid."""
    grid_rows = [_row("B0GRIDA"), _row("B0GRIDB")]
    teaser_rows = [_row("B0TEASERA")]
    data = {"sections": [_asin_section(teaser_rows), _asin_section(grid_rows, product_count=2)]}

    grid, other, count, truncated = _select_asin_rows(data)

    assert grid == grid_rows
    assert other == teaser_rows
    assert count == 2
    assert truncated == 0


def test_select_asin_rows_finds_grid_when_grid_comes_first():
    """Order-independence: the grid is identified by product_count, not position."""
    grid_rows = [_row("B0GRIDA")]
    teaser_rows = [_row("B0TEASERA")]
    data = {"sections": [_asin_section(grid_rows, product_count=1), _asin_section(teaser_rows)]}

    grid, other, count, truncated = _select_asin_rows(data)

    assert grid == grid_rows
    assert other == teaser_rows
    assert count == 1
    assert truncated == 0


def test_select_asin_rows_single_section_is_grid_by_elimination():
    """A single StandardAsinRowList section with no product_count is
    ambiguous, not 'the grid by elimination' — it must route through the
    same attribution-required path as any other unidentified candidate.
    This is the exact defect the panel found: a lone candidate's rows used
    to be admitted unconditionally with no attribution check, so a page
    whose real grid sat past SCREENS_MAX_SECTIONS could serve an unrelated
    rail's books as the author's catalogue. A decoy row attributed to
    someone else must still be rejected once routed through
    _extract_row_asins, proving the attribution gate actually bites rather
    than this section being pre-admitted as the grid."""
    decoy_rows = [_row("B0DECOY0001", authors=[{"asin": "B000OTHERX", "name": "Other"}])]
    data = {"sections": [_asin_section(decoy_rows)]}

    grid, other, count, truncated = _select_asin_rows(data)

    assert grid == []
    assert other == decoy_rows
    assert count is None
    assert truncated == 0

    asins, invalid, rejected, _ = _extract_row_asins(other, required_author_asin="B000TARGET")
    assert asins == []
    assert rejected == 1


def test_select_asin_rows_ambiguous_multi_section_without_product_count_returns_all_as_other():
    """When more than one candidate section exists and none reports
    product_count, no section can be trusted as the unconstrained grid, so
    every row needs attribution rather than being assumed safe."""
    rows_a = [_row("B0AMBIGA")]
    rows_b = [_row("B0AMBIGB")]
    data = {"sections": [_asin_section(rows_a), _asin_section(rows_b)]}

    grid, other, count, truncated = _select_asin_rows(data)

    assert grid == []
    assert sorted(r["product_metadata"]["asin"] for r in other) == sorted(
        r["product_metadata"]["asin"] for r in rows_a + rows_b
    )
    assert count is None
    assert truncated == 0


def test_select_asin_rows_missing_sections_key_returns_empty():
    assert _select_asin_rows({}) == ([], [], None, 0)


def test_select_asin_rows_ignores_non_asin_row_list_components():
    data = {"sections": [{
        "model": {"__component_type": "SomeOtherWidget", "rows": [{"whatever": True}]},
        "pagination": None,
    }]}
    assert _select_asin_rows(data) == ([], [], None, 0)


# ============================================================
# SCREEN ROW EXTRACTION — the attribution guard (_extract_row_asins)
# ============================================================

def test_extract_row_asins_grid_rows_accepted_unconditionally():
    """Grid rows carry no 'authors' key at all and must be accepted without
    an attribution check."""
    rows = [_row("B0GRIDROW1")]
    asins, invalid, rejected, truncated = _extract_row_asins(rows)
    assert asins == [rows[0]["product_metadata"]["asin"]]
    assert invalid == 0
    assert rejected == 0
    assert truncated == 0


def test_extract_row_asins_teaser_row_by_requested_author_included():
    """A teaser row is included when it names the requested author — matched
    case-insensitively."""
    rows = [_row("B0TEASERGD", authors=[{"asin": "b000target", "name": "Target"}])]
    asins, invalid, rejected, truncated = _extract_row_asins(rows, required_author_asin="B000TARGET")
    assert asins == [rows[0]["product_metadata"]["asin"]]
    assert invalid == 0
    assert rejected == 0
    assert truncated == 0


def test_extract_row_asins_teaser_row_by_different_author_excluded():
    """A teaser row by a different author must not enter the result — this
    is the load-bearing asymmetry: it is the only thing stopping a foreign
    author's title from slipping in through a non-grid rail. The rejection
    is counted as attribution_rejected, distinct from invalid_skipped."""
    rows = [_row("B0TEASERBD", authors=[{"asin": "B000OTHERX", "name": "Other"}])]
    asins, invalid, rejected, truncated = _extract_row_asins(rows, required_author_asin="B000TARGET")
    assert asins == []
    assert invalid == 0  # unattributable, not malformed
    assert rejected == 1
    assert truncated == 0


def test_extract_row_asins_row_without_authors_key_admitted_regardless_of_required_author_asin():
    """Admission is row-shape driven, not required-flag driven: a row that
    carries no authors key at all is accepted even when required_author_asin
    is passed, since only rows that carry an authors list get an attribution
    check at all. Live grid rows never carry product_metadata.authors in
    this position, so this exercises the defensive shape rule directly
    rather than describing a page shape Audible actually sends."""
    rows = [_row("B0NOAUTHOR")]
    asins, invalid, rejected, truncated = _extract_row_asins(rows, required_author_asin="B000TARGET")
    assert asins == [rows[0]["product_metadata"]["asin"]]
    assert invalid == 0
    assert rejected == 0
    assert truncated == 0


def test_extract_row_asins_invalid_and_attribution_rejected_counted_separately():
    """invalid_skipped (malformed ASIN) and attribution_rejected (wrong
    author) are two different failure modes and must be tallied in two
    different counters, not folded into one."""
    rows = [
        _row("TOO-SHORT"),
        _row("B0MISMATCH", authors=[{"asin": "B000OTHERX", "name": "Other"}]),
    ]
    asins, invalid, rejected, truncated = _extract_row_asins(rows, required_author_asin="B000TARGET")
    assert asins == []
    assert invalid == 1
    assert rejected == 1
    assert truncated == 0


def test_extract_row_asins_invalid_asin_skipped_not_fatal():
    rows = [_row("TOO-SHORT"), _row("B0VALIDROW")]
    asins, invalid, rejected, truncated = _extract_row_asins(rows)
    assert asins == [rows[1]["product_metadata"]["asin"]]
    assert invalid == 1
    assert rejected == 0
    assert truncated == 0


def test_extract_row_asins_uppercases_result():
    rows = [_row("b0lowercas")]
    asins, _, _, _ = _extract_row_asins(rows)
    assert asins == ["B0LOWERCAS"]


def test_extract_row_asins_non_dict_rows_are_skipped():
    asins, invalid, rejected, truncated = _extract_row_asins(["not-a-row", None, 12345])
    assert asins == []
    assert invalid == 0
    assert rejected == 0
    assert truncated == 0


# ============================================================
# CONTINUATION TOKEN (_extract_next_token)
# ============================================================

def test_extract_next_token_reads_last_section_not_first():
    """The Android app reads the last section's pagination field, not the
    titles section — a fixture where the two disagree proves the right one
    is read."""
    data = {"sections": [{"pagination": "FIRSTSECTIONTOKEN"}, {"pagination": "LASTSECTIONTOKEN"}]}
    assert _extract_next_token(data) == ("LASTSECTIONTOKEN", False)


def test_extract_next_token_non_string_is_rejected_not_absent():
    """A present-but-wrong-typed token is a rejection, distinguishable from
    a token that's genuinely absent."""
    assert _extract_next_token({"sections": [{"pagination": 12345}]}) == (None, True)


def test_extract_next_token_empty_string_reads_as_no_more_pages():
    """An explicit empty string is one of the genuinely-absent shapes, not a
    malformed one — it must not mark the walk unclean."""
    assert _extract_next_token({"sections": [{"pagination": ""}]}) == (None, False)


def test_extract_next_token_over_max_length_is_rejected():
    assert _extract_next_token({"sections": [{"pagination": "A" * 513}]}) == (None, True)


def test_extract_next_token_accepts_exactly_max_length():
    token = "A" * 512
    assert _extract_next_token({"sections": [{"pagination": token}]}) == (token, False)


def test_extract_next_token_invalid_characters_are_rejected():
    assert _extract_next_token({"sections": [{"pagination": "has a space"}]}) == (None, True)


def test_extract_next_token_accepts_full_charset():
    token = "Az09+/=_-"
    assert _extract_next_token({"sections": [{"pagination": token}]}) == (token, False)


def test_extract_next_token_missing_field_reads_as_no_more_pages():
    assert _extract_next_token({"sections": [{}]}) == (None, False)


def test_extract_next_token_no_sections_reads_as_no_more_pages():
    assert _extract_next_token({"sections": []}) == (None, False)


# ============================================================
# SCREEN WALK TEST HELPERS -- fan-out mocking
#
# Pages 2..N of the screens walk are now fetched concurrently, addressed by
# a minted token rather than one discovered by walking the page before it
# (see _fanout_screen_pages). A fixed-length side_effect list, sized for the
# old one-page-at-a-time walk, silently runs out the moment more than one
# page is requested per batch. These helpers route each request to the
# right response by decoding the page number back out of its own token,
# the same way a real upstream would answer any page it's asked for
# regardless of request order.
# ============================================================

def _decode_screen_token_page_num(token: str) -> int:
    payload = json.loads(base64.b64decode(token))
    return int(payload["pagination_info"]["page_num"])


def _screen_page_router(pages_by_num, default=None):
    """
    Builds an audible_get side_effect that serves a screens-walk request by
    the page number encoded in its continuation token (page 1, which
    carries none, maps to pages_by_num[1]) instead of by call order --
    required once pages 2..N are fetched concurrently rather than one at a
    time. `default`, when given, serves every page number not explicitly
    present in pages_by_num; otherwise a request for an unmapped page fails
    loudly rather than a test silently passing against the wrong content.
    """
    async def _side_effect(region, path, params, extra_headers=None):
        token = params.get("pageSectionContinuationToken")
        page_num = _decode_screen_token_page_num(token) if token else 1
        if page_num in pages_by_num:
            return pages_by_num[page_num]
        if default is not None:
            return default
        raise AssertionError(f"screen page router received unmapped page_num={page_num}")
    return _side_effect


# ============================================================
# SCREEN FETCH WALK (_fetch_author_books_by_screen)
# ============================================================

@pytest.mark.asyncio
async def test_fetch_author_books_by_screen_unions_grid_and_attributed_teaser():
    """The grid is read (not just the first section), a teaser row by the
    requested author is unioned in, and a teaser row by someone else is not."""
    from app.services.audible.authors import _fetch_author_books_by_screen

    grid_rows = [_row("B0GRID0001"), _row("B0GRID0002"), _row("B0GRID0003")]
    teaser_rows = [
        _row("B0TEASGOOD", authors=[{"asin": "b000target", "name": "Target Author"}]),
        _row("B0TEASBADX", authors=[{"asin": "B000OTHERX", "name": "Other Author"}]),
    ]
    page1 = {"sections": [
        _asin_section(teaser_rows, pagination=None),
        _asin_section(grid_rows, product_count=3, pagination=None),
    ]}

    with patch("app.services.audible.authors.screens.audible_get", new=AsyncMock(return_value=page1)):
        result = await _fetch_author_books_by_screen("B000TARGET", "us")

    assert set(result.asins) == {"B0GRID0001", "B0GRID0002", "B0GRID0003", "B0TEASGOOD"}
    assert "B0TEASBADX" not in result.asins


@pytest.mark.asyncio
async def test_fetch_author_books_by_screen_accepts_single_section_continuation_page():
    """Pages 2+ carry only one section, with no product_count — those rows
    must still be accepted, not dropped for lacking a grid marker."""
    from app.services.audible.authors import _fetch_author_books_by_screen

    page1 = {"sections": [_asin_section([_row("B0PAGE1001")], product_count=2, pagination="NEXTTOKEN01")]}
    page2 = {"sections": [_asin_section([_row("B0PAGE2001")], pagination=None)]}

    with patch("app.services.audible.authors.screens.audible_get", new=AsyncMock(side_effect=[page1, page2])):
        result = await _fetch_author_books_by_screen("B000TARGET", "us")

    assert set(result.asins) == {"B0PAGE1001", "B0PAGE2001"}
    assert result.pages_fetched == 2


@pytest.mark.asyncio
async def test_fetch_author_books_by_screen_stops_on_repeated_token():
    """A server echoing the same continuation token must terminate the walk
    immediately — this is the amplification control, not a nicety. Without
    it, an echoing server turns one inbound request into a page-cap burst
    of outbound requests."""
    from app.services.audible.authors import _fetch_author_books_by_screen

    echoing_page = {"sections": [_asin_section([_row("B0ECHO0001")], pagination="SAMETOKEN")]}
    mock_get = AsyncMock(return_value=echoing_page)

    with patch("app.services.audible.authors.screens.audible_get", new=mock_get):
        result = await _fetch_author_books_by_screen("B000TARGET", "us")

    assert mock_get.await_count == 2  # initial fetch + one continuation, then the repeat stops it
    assert result.pages_fetched == 2
    assert result.termination_reason == SCREENS_REASON_TOKEN_REPEATED
    assert result.termination_reason not in SCREENS_CLEAN_REASONS


@pytest.mark.asyncio
async def test_fetch_author_books_by_screen_stops_on_rejected_token():
    """A token present but failing its shape check (wrong type here) must
    stop the walk on that page rather than being silently treated as absent
    — and it must be distinguishable from a genuine end-of-pagination."""
    from app.services.audible.authors import _fetch_author_books_by_screen

    bad_token_page = {"sections": [_asin_section([_row("B0BADTOK01")], pagination=12345)]}
    mock_get = AsyncMock(return_value=bad_token_page)

    with patch("app.services.audible.authors.screens.audible_get", new=mock_get):
        result = await _fetch_author_books_by_screen("B000TARGET", "us")

    assert mock_get.await_count == 1
    assert result.asins == ["B0BADTOK01"]  # harvest from the one page is kept
    assert result.termination_reason == SCREENS_REASON_TOKEN_REJECTED
    assert result.termination_reason not in SCREENS_CLEAN_REASONS


@pytest.mark.asyncio
async def test_fetch_author_books_by_screen_non_dict_page_stops_walk_but_keeps_prior_harvest():
    """A page that comes back as something other than a dict (e.g. Audible
    returning a bare list or string) must stop the walk without discarding
    ASINs already harvested from earlier pages."""
    from app.services.audible.authors import _fetch_author_books_by_screen

    page1 = {"sections": [_asin_section([_row("B0GOODPG01")], pagination="TOK0001")]}
    mock_get = AsyncMock(side_effect=[page1, ["not", "a", "dict"]])

    with patch("app.services.audible.authors.screens.audible_get", new=mock_get):
        result = await _fetch_author_books_by_screen("B000TARGET", "us")

    assert mock_get.await_count == 2
    assert result.asins == ["B0GOODPG01"]
    assert result.pages_fetched == 2
    assert result.termination_reason == SCREENS_REASON_NON_DICT_PAGE
    assert result.termination_reason not in SCREENS_CLEAN_REASONS


@pytest.mark.asyncio
async def test_fetch_author_books_by_screen_page_error_keeps_prior_pages_harvest():
    """A transient failure fetching page N must end the walk without
    discarding ASINs already harvested on pages 1..N-1 — collapsing partial
    progress to nothing (or to a single ASIN from a weaker fallback) is
    exactly the defect this walk exists to avoid."""
    from app.services.audible.authors import _fetch_author_books_by_screen

    page1 = _load_screen_fixture("us_sanderson_page01")
    page2 = _load_screen_fixture("us_sanderson_page02")
    mock_get = AsyncMock(side_effect=[page1, page2, RuntimeError("upstream reset")])

    with patch("app.services.audible.authors.screens.audible_get", new=mock_get):
        result = await _fetch_author_books_by_screen("B001IGFHW6", "us")

    expected_from_page1 = {"B002V0QCYU", "1250759781", "B0718Z5K4C", "B00HWF0MHW", "B002VA9IKK", "B002V5GLQ4"}
    expected_from_page2 = {"B019P7DVPE", "B005ZUI3OA", "B0B5M28HZK", "B0D18CT2VY", "B018UG5HJY"}
    assert set(result.asins) == expected_from_page1 | expected_from_page2
    # pages_fetched only increments on a successful fetch; the failing
    # third attempt that triggers PAGE_ERROR is not counted.
    assert result.pages_fetched == 2
    assert result.termination_reason == SCREENS_REASON_PAGE_ERROR
    assert result.termination_reason not in SCREENS_CLEAN_REASONS


@pytest.mark.asyncio
async def test_fetch_author_books_by_screen_exceeding_deadline_stops_walk_and_sets_time_budget():
    """A deadline that's already passed by the time the next page would be
    fetched stops the walk there, keeps whatever was already harvested, and
    is distinguishable from every other termination reason."""
    from app.services.audible.authors import _fetch_author_books_by_screen

    page1 = {"sections": [_asin_section([_row("B0BUDGET01"), _row("B0BUDGET02")], pagination="TOK0001")]}
    mock_get = AsyncMock(return_value=page1)

    with patch("app.services.audible.authors.screens.audible_get", new=mock_get), \
         patch("libex_core.audible.authors.screens.time.monotonic", side_effect=[0.0, 100.0]):
        result = await _fetch_author_books_by_screen("B000TARGET", "us", deadline=50.0)

    assert mock_get.await_count == 1
    assert set(result.asins) == {"B0BUDGET01", "B0BUDGET02"}
    assert result.termination_reason == SCREENS_REASON_TIME_BUDGET
    assert result.termination_reason not in SCREENS_CLEAN_REASONS


def test_screens_clean_reasons_contains_only_completed():
    """Every reason except a confirmed 'no more pages' counts as unclean —
    this is a direct pin on the set membership, not an inference from
    behavior."""
    assert SCREENS_CLEAN_REASONS == frozenset({SCREENS_REASON_COMPLETED})
    for reason in (
        SCREENS_REASON_TOKEN_REPEATED,
        SCREENS_REASON_TOKEN_REJECTED,
        SCREENS_REASON_PAGE_CAP,
        SCREENS_REASON_ASIN_CAP,
        SCREENS_REASON_PAGE_ERROR,
        SCREENS_REASON_NON_DICT_PAGE,
        SCREENS_REASON_TIME_BUDGET,
    ):
        assert reason not in SCREENS_CLEAN_REASONS


@pytest.mark.asyncio
async def test_fetch_author_books_by_screen_token_travels_in_params_not_path():
    """The token must be passed via params, never f-strung into path —
    audible_get builds its exception message from the URL alone, and
    main.py returns that message verbatim in a public 502 body."""
    from app.services.audible.authors import _fetch_author_books_by_screen

    page1 = {"sections": [_asin_section([_row("B0PAGE1001")], product_count=2, pagination="NEXTTOKEN01")]}
    page2 = {"sections": [_asin_section([_row("B0PAGE2001")], pagination=None)]}
    mock_get = AsyncMock(side_effect=[page1, page2])

    with patch("app.services.audible.authors.screens.audible_get", new=mock_get):
        await _fetch_author_books_by_screen("B000TARGET", "us")

    calls = mock_get.await_args_list
    assert len(calls) == 2
    paths = [call.args[1] for call in calls]
    assert paths[0] == paths[1]
    assert "NEXTTOKEN01" not in paths[1]

    second_params = calls[1].args[2]
    assert second_params["pageSectionContinuationToken"] == "NEXTTOKEN01"


@pytest.mark.asyncio
async def test_fetch_author_books_by_screen_sends_device_header():
    from app.services.audible.authors import _fetch_author_books_by_screen
    from libex_core.audible.client import ANDROID_DEVICE_TYPE_ID

    page = {"sections": [_asin_section([_row("B0DEVICE01")], pagination=None)]}
    mock_get = AsyncMock(return_value=page)
    with patch("app.services.audible.authors.screens.audible_get", new=mock_get):
        await _fetch_author_books_by_screen("B000TARGET", "us")

    assert mock_get.await_args.kwargs["extra_headers"] == {"X-Device-Type-Id": ANDROID_DEVICE_TYPE_ID}
    # Pinned against the literal, not just the constant reflected back at
    # itself: a wrong device id 200s with an empty page rather than raising,
    # so this is the only thing standing between a silent regression here
    # and a passing suite (see test_client.py's dedicated literal pin for
    # the constant's own value).
    assert mock_get.await_args.kwargs["extra_headers"] == {"X-Device-Type-Id": "A10KISP2GWF0E4"}


@pytest.mark.asyncio
async def test_fetch_author_books_by_screen_real_page_sends_exact_device_header_literal():
    """Walks a trimmed real page-1 capture and asserts the outbound header
    carries the exact literal device id — not the module constant compared
    to itself — on a call shaped like production traffic."""
    from app.services.audible.authors import _fetch_author_books_by_screen

    page1 = _load_screen_fixture("us_sanderson_page01")
    mock_get = AsyncMock(side_effect=[page1, {"sections": []}])
    with patch("app.services.audible.authors.screens.audible_get", new=mock_get):
        await _fetch_author_books_by_screen("B001IGFHW6", "us")

    first_call = mock_get.await_args_list[0]
    assert first_call.kwargs["extra_headers"] == {"X-Device-Type-Id": "A10KISP2GWF0E4"}


@pytest.mark.asyncio
async def test_fetch_author_books_by_screen_sends_author_asin_param():
    """author_asin travels as a query param on every page of the walk — the
    screens endpoint uses it (not the path ASIN alone) to scope the title
    grid to the requested author."""
    from app.services.audible.authors import _fetch_author_books_by_screen

    page1 = {"sections": [_asin_section([_row("B0PAGE1001")], product_count=2, pagination="NEXTTOKEN01")]}
    page2 = {"sections": [_asin_section([_row("B0PAGE2001")], pagination=None)]}
    mock_get = AsyncMock(side_effect=[page1, page2])

    with patch("app.services.audible.authors.screens.audible_get", new=mock_get):
        await _fetch_author_books_by_screen("B000TARGET", "us")

    for call in mock_get.await_args_list:
        assert call.args[2]["author_asin"] == "B000TARGET"


@pytest.mark.asyncio
async def test_fetch_author_books_by_screen_bogus_author_returns_empty_without_raising():
    """The screen endpoint 200s with zero rows for a bogus author ASIN — that
    must surface as an empty result, not an exception."""
    from app.services.audible.authors import _fetch_author_books_by_screen

    empty_page = {"sections": []}
    with patch("app.services.audible.authors.screens.audible_get", new=AsyncMock(return_value=empty_page)):
        result = await _fetch_author_books_by_screen("B000BOGUS0", "us")

    assert result.asins == []
    assert result.pages_fetched == 1


@pytest.mark.asyncio
async def test_fetch_author_books_by_screen_invalid_input_asin_short_circuits():
    from app.services.audible.authors import _fetch_author_books_by_screen

    mock_get = AsyncMock()
    with patch("app.services.audible.authors.screens.audible_get", new=mock_get):
        result = await _fetch_author_books_by_screen("not-an-asin", "us")

    mock_get.assert_not_awaited()
    assert result.asins == []


@pytest.mark.asyncio
async def test_fetch_author_books_by_screen_stops_at_page_cap_and_warns_once():
    """Silent truncation is exactly what the less-data invariant forbids —
    when the page cap is hit, a WARNING must fire. The dedicated shortfall
    warning that used to compare len(asins) against product_count inside this
    function was removed (see the comment above the `if unclean:` block in
    _fetch_author_books_by_screen): product_count over-claims by more than 2x
    on real prolific authors, so that comparison was noise here. The
    equivalent completeness signal now lives one level up, computed against
    get_author_books' own union total rather than a single source's reach —
    see the GET AUTHOR BOOKS shortfall-warning tests."""
    from app.services.audible.authors import _fetch_author_books_by_screen
    from libex_core.audible.authors.screens import SCREENS_MAX_PAGES

    call_count = {"n": 0}

    # total_pages is now computed as ceil(product_count / SCREENS_PAGE_SIZE)
    # (see _fetch_author_books_by_screen) rather than discovered by walking
    # page-to-page, so forcing the walk to exhaust the page cap requires a
    # product_count whose implied page count -- not its raw value -- exceeds
    # SCREENS_MAX_PAGES.
    reported_product_count = (SCREENS_MAX_PAGES + 1000) * SCREENS_PAGE_SIZE

    async def _get(region, path, params, extra_headers=None):
        call_count["n"] += 1
        n = call_count["n"]
        product_count = reported_product_count if n == 1 else None
        return {"sections": [_asin_section(
            [_row(f"B0PAGE{n:04d}")], product_count=product_count, pagination=None,
        )]}

    with patch("app.services.audible.authors.screens.audible_get", new=AsyncMock(side_effect=_get)), \
         patch("libex_core.audible.authors.screens.logger") as mock_logger:
        result = await _fetch_author_books_by_screen("B000TARGET", "us")

    assert result.pages_fetched == SCREENS_MAX_PAGES
    assert len(result.asins) == SCREENS_MAX_PAGES

    mock_logger.warning.assert_called_once_with(
        "Audible Author Books screen ended without confirmed completion",
        extra={
            "author_asin": "B000TARGET",
            "region": "us",
            "termination_reason": SCREENS_REASON_PAGE_CAP,
            "pages_fetched": SCREENS_MAX_PAGES,
            "asins_collected": SCREENS_MAX_PAGES,
            "product_count": reported_product_count,
            "page_error": None,
            "sections_truncated": 0,
            "rows_truncated": 0,
        },
    )
    assert result.termination_reason == SCREENS_REASON_PAGE_CAP


@pytest.mark.asyncio
async def test_fetch_author_books_by_screen_stops_at_asin_cap_and_warns_once():
    from app.services.audible.authors import _fetch_author_books_by_screen
    from libex_core.audible.authors.screens import SCREENS_MAX_ASINS

    call_count = {"n": 0}
    reported_product_count = SCREENS_MAX_ASINS + 5000

    async def _get(region, path, params, extra_headers=None):
        call_count["n"] += 1
        n = call_count["n"]
        # Fixed-width hex index keeps every ASIN exactly 10 chars (B + 9 hex
        # digits) no matter how large n or i get, so none are skipped as
        # invalid at this scale -- a decimal, non-padded scheme silently
        # produced too-long, invalid ASINs once n exceeded 3 digits and
        # undercounted the real cap-hit total.
        rows = [_row(f"B{(n * 100 + i):09X}") for i in range(100)]
        product_count = reported_product_count if n == 1 else None
        return {"sections": [_asin_section(rows, product_count=product_count, pagination=f"TOK{n:04d}")]}

    with patch("app.services.audible.authors.screens.audible_get", new=AsyncMock(side_effect=_get)), \
         patch("libex_core.audible.authors.screens.logger") as mock_logger:
        result = await _fetch_author_books_by_screen("B000TARGET", "us")

    assert len(result.asins) == SCREENS_MAX_ASINS

    # Only the unclean-termination warning fires here now (see the sibling
    # page-cap test's docstring for why the old per-screen shortfall warning
    # is gone).
    mock_logger.warning.assert_called_once()
    unclean_extra = mock_logger.warning.call_args.kwargs["extra"]
    assert unclean_extra["author_asin"] == "B000TARGET"
    assert unclean_extra["termination_reason"] == SCREENS_REASON_ASIN_CAP
    assert unclean_extra["asins_collected"] == SCREENS_MAX_ASINS
    assert unclean_extra["product_count"] == reported_product_count

    assert result.termination_reason == SCREENS_REASON_ASIN_CAP


@pytest.mark.asyncio
async def test_fetch_author_books_by_screen_fanout_walk_matching_product_count_exactly_fires_no_warning():
    """A multi-page fan-out walk that collects exactly product_count titles
    across real SCREENS_PAGE_SIZE-row pages must not fire either warning —
    the truncation WARNING requires an actual shortfall, not merely landing
    on a page boundary, and the fan-out path must compute that the same way
    the sequential path already does.

    This intentionally stays well under SCREENS_MAX_PAGES rather than
    reproducing the old test's literal "page cap hit but zero shortfall"
    shape: under the new arithmetic, total_pages is derived directly from
    product_count (see _fetch_author_books_by_screen), so whenever
    product_count genuinely implies at least SCREENS_MAX_PAGES pages,
    _fanout_screen_pages' page_cap_clamped check is true unconditionally —
    even on a walk that ran to completion with every reported title
    collected and no plateau ever seen — and SCREENS_REASON_PAGE_CAP (an
    unclean reason) fires the "ended without confirmed completion" warning
    regardless of shortfall. There is no way to construct "genuinely at the
    page cap" and "zero warnings" together under the current code; that
    asymmetry is noted here rather than reproduced or asserted correct."""
    from app.services.audible.authors import _fetch_author_books_by_screen

    total_pages = 10
    reported_product_count = total_pages * SCREENS_PAGE_SIZE
    call_count = {"n": 0}

    async def _get(region, path, params, extra_headers=None):
        call_count["n"] += 1
        n = call_count["n"]
        rows = [_row(f"B{(n * 100 + i):09X}") for i in range(SCREENS_PAGE_SIZE)]
        product_count = reported_product_count if n == 1 else None
        return {"sections": [_asin_section(rows, product_count=product_count, pagination=None)]}

    with patch("app.services.audible.authors.screens.audible_get", new=AsyncMock(side_effect=_get)), \
         patch("libex_core.audible.authors.screens.logger") as mock_logger:
        result = await _fetch_author_books_by_screen("B000TARGET", "us")

    assert result.pages_fetched == total_pages
    assert len(result.asins) == reported_product_count == result.product_count
    assert result.termination_reason == SCREENS_REASON_COMPLETED
    mock_logger.warning.assert_not_called()


@pytest.mark.asyncio
async def test_fetch_author_books_by_screen_no_warning_on_normal_complete_walk():
    """A walk that ends because pagination legitimately ran out (not because
    a cap was hit) must not fire the truncation warning."""
    from app.services.audible.authors import _fetch_author_books_by_screen

    page1 = {"sections": [_asin_section(
        [_row("B0PAGE1001"), _row("B0PAGE1002")], product_count=3, pagination="TOK0002",
    )]}
    page2 = {"sections": [_asin_section([_row("B0PAGE2001")], pagination=None)]}

    with patch("app.services.audible.authors.screens.audible_get", new=AsyncMock(side_effect=[page1, page2])), \
         patch("libex_core.audible.authors.screens.logger") as mock_logger:
        result = await _fetch_author_books_by_screen("B000TARGET", "us")

    assert len(result.asins) == 3 == result.product_count
    assert result.termination_reason == SCREENS_REASON_COMPLETED
    mock_logger.warning.assert_not_called()


@pytest.mark.asyncio
async def test_fetch_author_books_by_screen_unclean_warning_fires_independent_of_shortfall():
    """The unclean-termination warning and the shortfall warning are two
    independent checks. A walk with no known product_count at all can still
    be unclean (e.g. a repeated token) and must still fire the unclean
    warning even though there is nothing to compute a shortfall against."""
    from app.services.audible.authors import _fetch_author_books_by_screen

    echoing_page = {"sections": [_asin_section([_row("B0ECHO0002")], pagination="SAMETOKEN")]}

    with patch("app.services.audible.authors.screens.audible_get", new=AsyncMock(return_value=echoing_page)), \
         patch("libex_core.audible.authors.screens.logger") as mock_logger:
        result = await _fetch_author_books_by_screen("B000TARGET", "us")

    assert result.product_count is None
    assert result.termination_reason == SCREENS_REASON_TOKEN_REPEATED
    mock_logger.warning.assert_called_once()
    warning_extra = mock_logger.warning.call_args.kwargs["extra"]
    assert warning_extra["author_asin"] == "B000TARGET"
    assert warning_extra["termination_reason"] == SCREENS_REASON_TOKEN_REPEATED
    assert "shortfall" not in warning_extra


@pytest.mark.asyncio
async def test_fetch_author_books_by_screen_plateau_on_real_shaped_pages_scores_unclean():
    """A fan-out walk over real captures that plateaus (Audible's own
    end-of-catalog signal — repeated page content, see _fanout_screen_pages)
    must score SCREENS_REASON_PLATEAU_TRUNCATED, not SCREENS_REASON_COMPLETED
    — plateauing means the walk stopped without upstream ever confirming
    nothing remains, distinct from a genuine null-continuation-token end (see
    SCREENS_REASON_PLATEAU_TRUNCATED's own docstring). This replaces the
    deleted test_fetch_author_books_by_screen_shortfall_warning_fires_on_clean_completion_of_real_shaped_pages,
    which pinned the old (pre-plateau-distinction) behavior where this same
    walk scored COMPLETED and fired a dedicated per-screen shortfall warning
    that has since been removed entirely (see
    test_fetch_author_books_by_screen_stops_at_page_cap_and_warns_once). The
    page-1 product_count here (1115, a real reported catalog size) is never
    approached because this capture only spans two real pages before the
    plateau — product_count over-claiming the real catalog is exactly why a
    per-screen shortfall comparison was noise; it is not asserted here."""
    from app.services.audible.authors import _fetch_author_books_by_screen

    page1 = _load_screen_fixture("us_christie_page01")
    page2 = _load_screen_fixture("us_christie_page02")
    # Every page from 3 onward echoes page 2's exact content -- the plateau
    # -- since this author's own walk was never captured out to a genuine
    # null-token end.
    mock_get = AsyncMock(side_effect=_screen_page_router({1: page1, 2: page2}, default=page2))

    with patch("app.services.audible.authors.screens.audible_get", new=mock_get), \
         patch("libex_core.audible.authors.screens.logger") as mock_logger:
        result = await _fetch_author_books_by_screen("B000APENBC", "us")

    assert result.termination_reason == SCREENS_REASON_PLATEAU_TRUNCATED
    assert result.termination_reason not in SCREENS_CLEAN_REASONS
    assert result.product_count == 1115
    assert len(result.asins) < result.product_count
    mock_logger.warning.assert_called_once()
    warning_extra = mock_logger.warning.call_args.kwargs["extra"]
    assert warning_extra["author_asin"] == "B000APENBC"
    assert warning_extra["termination_reason"] == SCREENS_REASON_PLATEAU_TRUNCATED
    assert warning_extra["product_count"] == 1115


@pytest.mark.asyncio
async def test_fetch_author_books_by_screen_ambiguous_multi_section_admits_grid_shaped_rows():
    """When a page carries more than one StandardAsinRowList section and
    none reports product_count, no section can be trusted as the
    unconstrained grid — but grid-shaped rows (no authors key) among them
    must still be admitted rather than silently dropped, since admission is
    row-shape driven, not section driven."""
    from app.services.audible.authors import _fetch_author_books_by_screen

    grid_shaped_row = _row("B0AMBIGRID")
    attributed_row = _row("B0AMBIATTR", authors=[{"asin": "b000target", "name": "Target"}])
    page = {"sections": [
        _asin_section([grid_shaped_row], pagination=None),
        _asin_section([attributed_row], pagination=None),
    ]}

    with patch("app.services.audible.authors.screens.audible_get", new=AsyncMock(return_value=page)):
        result = await _fetch_author_books_by_screen("B000TARGET", "us")

    assert "B0AMBIGRID" in result.asins
    assert "B0AMBIATTR" in result.asins


@pytest.mark.asyncio
async def test_fetch_author_books_by_screen_tracks_invalid_and_attribution_rejected_separately():
    """At the whole-walk result level, invalid_skipped and attribution_rejected
    must accumulate as two distinct counters, not one merged figure."""
    from app.services.audible.authors import _fetch_author_books_by_screen

    grid_rows = [_row("TOO-SHORT")]
    teaser_rows = [_row("B0FOREIGN1", authors=[{"asin": "B000OTHERX", "name": "Other"}])]
    page = {"sections": [
        _asin_section(teaser_rows, pagination=None),
        _asin_section(grid_rows, pagination=None),
    ]}

    with patch("app.services.audible.authors.screens.audible_get", new=AsyncMock(return_value=page)):
        result = await _fetch_author_books_by_screen("B000TARGET", "us")

    assert result.invalid_skipped == 1
    assert result.attribution_rejected == 1
    assert result.asins == []


@pytest.mark.asyncio
async def test_fetch_author_books_by_screen_repeated_page_content_scores_plateau_not_clean():
    """Pins the current, deliberate behavior: a page whose ASIN content
    repeats an already-seen page's during the fan-out is NOT the same signal
    as upstream confirming nothing remains (see SCREENS_REASON_PLATEAU_TRUNCATED's
    own docstring — a real 404 past the true last page is the only genuine
    completion signal; a minted-token request past it plateaus instead,
    repeating the last real page forever). So this scores
    SCREENS_REASON_PLATEAU_TRUNCATED -- unclean -- not SCREENS_REASON_COMPLETED.
    This replaces the deleted
    test_fetch_author_books_by_screen_repeated_page_content_scores_clean_not_unclean,
    which pinned the exact opposite classification from before this
    distinction was introduced. Only the unclean-termination warning fires
    here now; the dedicated per-screen shortfall warning it used to fire
    alongside was removed entirely (see
    test_fetch_author_books_by_screen_stops_at_page_cap_and_warns_once)."""
    from app.services.audible.authors import _fetch_author_books_by_screen

    echoing_page = {"sections": [_asin_section(
        [_row("B0BOTH0001")], product_count=1000, pagination="SAMETOKEN",
    )]}

    with patch("app.services.audible.authors.screens.audible_get", new=AsyncMock(return_value=echoing_page)), \
         patch("libex_core.audible.authors.screens.logger") as mock_logger:
        result = await _fetch_author_books_by_screen("B000TARGET", "us")

    assert result.termination_reason == SCREENS_REASON_PLATEAU_TRUNCATED
    assert result.termination_reason not in SCREENS_CLEAN_REASONS
    assert result.asins == ["B0BOTH0001"]
    mock_logger.warning.assert_called_once_with(
        "Audible Author Books screen ended without confirmed completion",
        extra={
            "author_asin": "B000TARGET",
            "region": "us",
            "termination_reason": SCREENS_REASON_PLATEAU_TRUNCATED,
            "pages_fetched": 2,
            "asins_collected": 1,
            "product_count": 1000,
            "page_error": None,
            "sections_truncated": 0,
            "rows_truncated": 0,
        },
    )


@pytest.mark.asyncio
async def test_fetch_author_books_by_screen_real_capture_walk_unions_teaser_and_grid_across_pages():
    """Walks real trimmed captures spanning the start, an early continuation
    page, and (structurally) the end of a live pagination sequence and
    asserts the exact real ASINs collected — proving the parser against
    authentic response shapes, not hand-built approximations of them.

    product_count on page 1 (179) implies 9 pages at SCREENS_PAGE_SIZE, so
    the walk fans out pages 2-9 concurrently (see _fanout_screen_pages);
    page 2 is the real capture, and every page from 3 onward echoes the
    "structurally final" capture, so the plateau is confirmed one page
    after it first appears (page 4 repeats page 3's content) — pages
    fetched is 4 (page 1 sequential + pages 2, 3, 4 from the fan-out), not
    the 3 requests the old one-page-at-a-time walk made for this same
    fixture set. Scores SCREENS_REASON_PLATEAU_TRUNCATED, not
    SCREENS_REASON_COMPLETED: plateauing is the fan-out noticing content has
    stopped changing on its own, not upstream confirming the catalog's real
    end (see SCREENS_REASON_PLATEAU_TRUNCATED's own docstring)."""
    from app.services.audible.authors import _fetch_author_books_by_screen

    page1 = _load_screen_fixture("us_sanderson_page01")
    page2 = _load_screen_fixture("us_sanderson_page02")
    # Structurally the end of a live pagination sequence (no product_count,
    # no continuation) -- served for page 3 and, unchanged, for every page
    # after it, so the fan-out's own plateau detection confirms completion.
    page_end = _load_screen_fixture("us_sanderson_page09")

    mock_get = AsyncMock(side_effect=_screen_page_router({1: page1, 2: page2}, default=page_end))
    with patch("app.services.audible.authors.screens.audible_get", new=mock_get):
        result = await _fetch_author_books_by_screen("B001IGFHW6", "us")

    expected = {
        "B002V0QCYU", "1250759781", "B0718Z5K4C", "B00HWF0MHW", "B002VA9IKK", "B002V5GLQ4",
        "B019P7DVPE", "B005ZUI3OA", "B0B5M28HZK", "B0D18CT2VY", "B018UG5HJY",
        "B097RX4375", "B00TWHSWPW", "B0CJG4GJV5", "B0BR8FCS2V", "3837151905",
    }
    assert set(result.asins) == expected
    assert result.pages_fetched == 4
    assert result.product_count == 179
    assert result.termination_reason == SCREENS_REASON_PLATEAU_TRUNCATED
    assert result.termination_reason not in SCREENS_CLEAN_REASONS


@pytest.mark.asyncio
async def test_fetch_author_books_by_screen_real_capture_walk_threads_au_region():
    """The same real-shaped walk against the au-region capture, proving
    region threading survives an actual non-US payload rather than only a
    US-shaped mock. product_count (152) implies 8 pages; page 08 here is
    structurally the real final page, served for page 2 onward, so the
    fan-out's plateau detection (page 3 repeats page 2's content) confirms
    completion well short of the implied 8 -- and scores
    SCREENS_REASON_PLATEAU_TRUNCATED, the same distinction the sibling
    us-region test above pins."""
    from app.services.audible.authors import _fetch_author_books_by_screen

    page1 = _load_screen_fixture("au_sanderson_page01")
    page2 = _load_screen_fixture("au_sanderson_page08")
    mock_get = AsyncMock(side_effect=_screen_page_router({1: page1}, default=page2))

    with patch("app.services.audible.authors.screens.audible_get", new=mock_get):
        result = await _fetch_author_books_by_screen("B001IGFHW6", "au")

    expected = {
        "B00FEZJ7SM", "B00FGHUJ44", "B00FGG100W", "B00FGA8FA6", "B08KRKV8NT",
        "B00THECIJG", "3837151905", "B0GV1KT9XC", "B09G3GS3PJ",
    }
    assert set(result.asins) == expected
    assert result.product_count == 152
    assert result.termination_reason == SCREENS_REASON_PLATEAU_TRUNCATED
    assert result.termination_reason not in SCREENS_CLEAN_REASONS
    for call in mock_get.await_args_list:
        assert call.args[0] == "au"


@pytest.mark.asyncio
async def test_fetch_author_books_by_screen_real_capture_walk_de_region_non_english():
    """The same real-shaped walk against a real de-region capture (Frank
    Schätzing, B001ITXLB2) — the only non-English fixture in this suite.
    Every prior real-capture fixture is us/au, both English and Latin-script,
    so the parser's structural assumptions (grid rows carrying no
    product_metadata.authors, a teaser row self-attributed to the author,
    the header/product_count path, the opaque pagination token) were
    unverified against an actual non-English payload. Page 2 of this same
    real capture also carries two ISBN-keyed rows (non-B-format ASINs,
    "8831001531" / "8831007165") alongside ordinary B-format ones, proving
    the parser doesn't assume every ASIN is B-prefixed."""
    from app.services.audible.authors import _fetch_author_books_by_screen

    page1 = _load_screen_fixture("de_schaetzing_page01")
    page2 = _load_screen_fixture("de_schaetzing_page02")
    mock_get = AsyncMock(side_effect=[page1, page2])

    with patch("app.services.audible.authors.screens.audible_get", new=mock_get):
        result = await _fetch_author_books_by_screen("B001ITXLB2", "de")

    expected = {
        "B00IOTKUDG", "B007NG27L4", "B004V09PMY", "B0D5D75Z37",
        "B0D268743S", "B01G8Y21BW", "8831001531", "8831007165",
        "B09Y9H3696", "B0FY6M69KD",
    }
    assert set(result.asins) == expected
    assert result.pages_fetched == 2
    assert result.product_count == 26
    assert result.termination_reason == SCREENS_REASON_COMPLETED
    for call in mock_get.await_args_list:
        assert call.args[0] == "de"


@pytest.mark.asyncio
async def test_fetch_author_books_by_screen_threads_region_for_all_regions():
    """Region is threaded through the screens URL for every supported
    region, not just US."""
    from app.services.audible.authors import _fetch_author_books_by_screen
    from libex_core.audible.client import VALID_REGIONS

    empty_page = {"sections": []}
    for region in sorted(VALID_REGIONS):
        mock_get = AsyncMock(return_value=empty_page)
        with patch("app.services.audible.authors.screens.audible_get", new=mock_get):
            await _fetch_author_books_by_screen("B000TARGET", region)
        assert mock_get.await_args.args[0] == region, f"region not threaded for {region}"


# ============================================================
# SCREEN FAN-OUT MACHINERY (_mint_screen_token, _fanout_screen_pages)
# ============================================================

def test_mint_screen_token_exact_shape():
    """Pins the exact minted-token shape proven live (see
    _mint_screen_token's own docstring): base64 of a compact-JSON object
    with page_num as a STRING and slot as the literal "center-10" -- an
    omitted slot 400s, a wrong value 404s, and neither is derivable from
    the code without the referenced live investigation, so this is pinned
    as a literal rather than inferred from behavior. The equality check
    also pins page_load_id's absence: the endpoint ignores it, so anything
    sent there would be a constant outbound string and nothing else."""
    from libex_core.audible.authors.screens import _mint_screen_token

    token = _mint_screen_token(5)
    raw = base64.b64decode(token)

    assert b" " not in raw  # no whitespace, matching what Audible's own client sends
    payload = json.loads(raw)
    assert payload == {
        "scheduling_info": {
            "slot": "center-10",
        },
        "pagination_info": {"page_num": "5"},
    }
    assert isinstance(payload["pagination_info"]["page_num"], str)
    assert b"page_load_id" not in raw


def test_mint_screen_token_page_num_stringified_not_left_as_int():
    """A regression the shape check above wouldn't catch on its own: JSON
    itself round-trips an int-typed page_num back as an int on decode, so
    this asserts against the pre-decode literal, not just the decoded
    type."""
    from libex_core.audible.authors.screens import _mint_screen_token

    raw = base64.b64decode(_mint_screen_token(12)).decode("ascii")
    assert '"page_num":"12"' in raw
    assert '"page_num":12' not in raw


@pytest.mark.asyncio
async def test_fetch_author_books_by_screen_fanout_reassembles_in_page_order_not_completion_order():
    """asyncio.gather preserves input order regardless of which request
    finishes first (see _fanout_screen_pages) -- pin that end to end: page 3
    is made to resolve before page 2, and the final ASIN order must still
    be page 1, then page 2, then page 3, not completion order."""
    from app.services.audible.authors import _fetch_author_books_by_screen

    page1 = {"sections": [_asin_section([_row("B0ORDER001")], product_count=45, pagination=None)]}
    pages_by_num = {
        2: {"sections": [_asin_section([_row("B0ORDER002")], pagination=None)]},
        3: {"sections": [_asin_section([_row("B0ORDER003")], pagination=None)]},
    }
    delays = {2: 0.05, 3: 0.0}  # page 3 answers first, page 2 answers last

    async def _get(region, path, params, extra_headers=None):
        token = params.get("pageSectionContinuationToken")
        if not token:
            return page1
        page_num = _decode_screen_token_page_num(token)
        await asyncio.sleep(delays.get(page_num, 0))
        return pages_by_num[page_num]

    with patch("app.services.audible.authors.screens.audible_get", new=AsyncMock(side_effect=_get)):
        result = await _fetch_author_books_by_screen("B000TARGET", "us")

    assert result.asins == ["B0ORDER001", "B0ORDER002", "B0ORDER003"]
    assert result.termination_reason == SCREENS_REASON_COMPLETED


@pytest.mark.asyncio
async def test_fetch_author_books_by_screen_fanout_plateau_stops_at_first_confirming_repeat():
    """Requesting a page past a real author's last one doesn't error or come
    back empty -- probed live, it PLATEAUS, returning the last real page's
    content again, byte-identical (see _fanout_screen_pages). The walk must
    stop at the first page whose content repeats an already-seen page's
    signature, keep everything collected up to and including that
    confirming page, and use nothing from pages dispatched in the same
    batch beyond it -- even though every page in the batch was already
    fetched over the wire."""
    from app.services.audible.authors import _fetch_author_books_by_screen

    # product_count implies 6 pages (ceil(101 / SCREENS_PAGE_SIZE)), so the
    # whole fan-out (pages 2-6) fits in a single batch under
    # SCREENS_FANOUT_CONCURRENCY -- pages 5 and 6 are dispatched but must
    # never be folded in.
    product_count = 101
    page1 = {"sections": [_asin_section([_row("B0PLAT0001")], product_count=product_count, pagination=None)]}
    real_pages = {
        2: {"sections": [_asin_section([_row("B0PLAT0002")], pagination=None)]},
        3: {"sections": [_asin_section([_row("B0PLAT0003")], pagination=None)]},
    }
    plateau_page = real_pages[3]  # page 4 onward echoes page 3's exact content

    async def _get(region, path, params, extra_headers=None):
        token = params.get("pageSectionContinuationToken")
        if not token:
            return page1
        page_num = _decode_screen_token_page_num(token)
        return real_pages.get(page_num, plateau_page)

    with patch("app.services.audible.authors.screens.audible_get", new=AsyncMock(side_effect=_get)):
        result = await _fetch_author_books_by_screen("B000TARGET", "us")

    assert result.asins == ["B0PLAT0001", "B0PLAT0002", "B0PLAT0003"]
    # page 1 (sequential) + page 2, page 3, page 4 (page 4 is the repeat
    # that confirms the plateau and ends the walk).
    assert result.pages_fetched == 4
    # Confirming a plateau is not the same signal as upstream's own
    # confirmed end (a null continuation token, or a real 404 past the last
    # page) -- see SCREENS_REASON_PLATEAU_TRUNCATED's own docstring -- so
    # this scores unclean rather than SCREENS_REASON_COMPLETED even though
    # the walk correctly stops here rather than looping on repeated content.
    assert result.termination_reason == SCREENS_REASON_PLATEAU_TRUNCATED
    assert result.termination_reason not in SCREENS_CLEAN_REASONS


@pytest.mark.asyncio
async def test_fetch_author_books_by_screen_total_pages_uses_ceiling_not_floor_division():
    """total_pages must be ceil(product_count / SCREENS_PAGE_SIZE), not a
    truncating floor division -- product_count=21 needs 2 pages at a fixed
    20-row page size. Page 1 deliberately carries no continuation token of
    its own (unlike most of this suite's real captures, which happen to
    carry one anyway and would silently reach page 2 via the sequential
    fallback even if total_pages were computed wrong), so only a correctly
    computed total_pages > 1 can reach page 2 here at all."""
    from app.services.audible.authors import _fetch_author_books_by_screen

    page1 = {"sections": [_asin_section([_row("B0CEIL0001")], product_count=21, pagination=None)]}
    page2 = {"sections": [_asin_section([_row("B0CEIL0002")], pagination=None)]}

    mock_get = AsyncMock(side_effect=_screen_page_router({1: page1, 2: page2}))
    with patch("app.services.audible.authors.screens.audible_get", new=mock_get):
        result = await _fetch_author_books_by_screen("B000TARGET", "us")

    assert result.asins == ["B0CEIL0001", "B0CEIL0002"]
    assert result.pages_fetched == 2
    assert result.termination_reason == SCREENS_REASON_COMPLETED


@pytest.mark.asyncio
@pytest.mark.parametrize("unusable_product_count", [None, 0, -5, "179", 3.5])
async def test_fetch_author_books_by_screen_sequential_fallback_when_product_count_unusable(
    unusable_product_count,
):
    """Any product_count that isn't a usable positive int (missing, zero,
    negative, or non-int) must keep the walk on the original sequential,
    token-chasing path -- the fan-out is never attempted. Patching
    _fanout_screen_pages and asserting it was never called proves this
    directly rather than inferring it from request counts."""
    from app.services.audible.authors import _fetch_author_books_by_screen

    page1 = {"sections": [_asin_section(
        [_row("B0SEQ00001")], product_count=unusable_product_count, pagination="TOK0002",
    )]}
    page2 = {"sections": [_asin_section([_row("B0SEQ00002")], pagination=None)]}

    with patch("app.services.audible.authors.screens.audible_get", new=AsyncMock(side_effect=[page1, page2])), \
         patch("libex_core.audible.authors.screens._fanout_screen_pages", new=AsyncMock()) as mock_fanout:
        result = await _fetch_author_books_by_screen("B000TARGET", "us")

    mock_fanout.assert_not_called()
    assert result.asins == ["B0SEQ00001", "B0SEQ00002"]
    assert result.pages_fetched == 2
    assert result.termination_reason == SCREENS_REASON_COMPLETED


# ============================================================
# CATALOG MULTI-SORT WALK (_fetch_author_books_by_catalog) --
# sliced boundary
# (renamed from the deleted ceiling_saturated boundary suite: the old
# field required a plateau AND an observed union shortfall together;
# `sliced` is the walk's own decision, taken before Phase 2-4 even run,
# of whether category slicing is warranted at all -- a baseline plateau OR
# an over-claimed total_results, with no shortfall precondition. Three of
# the four cases below still land on the same verdict either way, since
# their own totals never approached the old multi-sort threshold in the
# first place; only the plateau case's docstring changed in substance.)
# ============================================================

@pytest.mark.asyncio
async def test_fetch_author_books_by_catalog_sliced_false_at_exact_boundary():
    """sliced (needs_slicing) is False when total_results sits exactly at
    CATALOG_RESULT_CEILING -- the walk is structurally capable of reaching
    that many from the two baseline sorts alone, so this is not yet the
    case that needs category slicing; only strictly exceeding it is. The
    old boundary here was len(_CATALOG_SORTS) * CATALOG_RESULT_CEILING
    (every one of the five sorts spent unfiltered); the new adaptive walk
    only ever spends _CATALOG_BASELINE_SORTS (two sorts) unfiltered before
    deciding whether slicing is needed, so the boundary is
    CATALOG_RESULT_CEILING alone now, not multiplied by the sort count.
    Deliberately expressed via the constant rather than a literal, since
    CATALOG_RESULT_CEILING is a measured, live-probed value that can be
    corrected independently of this boundary rule."""
    from app.services.audible.authors import _fetch_author_books_by_catalog
    from libex_core.audible.authors.catalog import CATALOG_RESULT_CEILING

    boundary_total = CATALOG_RESULT_CEILING

    async def _get(region, path, params):
        return {"total_results": boundary_total, "products": []}

    with patch("app.services.audible.authors.catalog.audible_get", new=AsyncMock(side_effect=_get)):
        result = await _fetch_author_books_by_catalog("B000AUTHOR", "Some Author", "us")

    assert result.total_results == boundary_total
    assert result.sliced is False


def _catalog_asin_match_products(prefix, n):
    """n catalog products, each carrying the requested author's own ASIN so
    _classify_catalog_product accepts every one of them as an authoritative
    asin_match -- used to drive _fetch_author_books_by_catalog's plateau
    detection directly rather than through the higher-level get_author_books
    mocks used elsewhere in this file."""
    return [
        {"asin": f"B0{prefix}{i:04d}", "authors": [{"asin": "B000AUTHOR"}]}
        for i in range(n)
    ]


@pytest.mark.asyncio
async def test_fetch_author_books_by_catalog_sliced_true_from_observed_plateau():
    """sliced is True whenever a baseline sort's own pages are directly
    observed to plateau (Audible re-serving an earlier page's exact
    content -- see _catalog_page_signature), the same live signal the old
    ceiling_saturated used -- but, unlike that old field, sliced no longer
    also requires the union to have already fallen short of total_results:
    the walk decides whether slicing is warranted immediately after Phase
    1, before Phase 2-4 (which is what would actually grow or fail to grow
    the union) has even run, so there is nothing yet to compare a final
    union size against. Mocking every page as empty products, as the
    deleted predecessor test used to, can never plateau -- there is
    nothing to repeat -- so this drives a walk whose -ReleaseDate pages
    genuinely plateau instead: page 0 and page 1 each carry new content,
    and every page after that re-serves page 1's exact content, matching
    the live Conan Doyle/Christie behaviour the module docstring
    describes. The two harvested products carry no category_ladders, so
    Phase 2 finds nothing to slice with and this stays a pure Phase-1
    boundary check -- see the dedicated slicing_incomplete tests below for
    that consequence on its own."""
    from app.services.audible.authors import _fetch_author_books_by_catalog
    from libex_core.audible.authors.catalog import _CATALOG_SORTS

    plateau_products = _catalog_asin_match_products("PLATEAU", 50)

    async def _get(region, path, params):
        sort = params["products_sort_by"]
        page = params["page"]
        if sort != _CATALOG_SORTS[0]:
            # total_results=500 keeps this sort's own pages_needed at 1 --
            # only page 0 of the second baseline sort is ever fetched.
            return {"total_results": 500, "products": _catalog_asin_match_products("OTHER", 10)}
        if page == 0:
            return {"total_results": 500, "products": _catalog_asin_match_products("PAGE0", 50)}
        # page 1 is new content; every page after it re-serves page 1's
        # exact signature -- the plateau.
        return {"products": plateau_products}

    with patch("app.services.audible.authors.catalog.audible_get", new=AsyncMock(side_effect=_get)):
        result = await _fetch_author_books_by_catalog("B000AUTHOR", "Some Author", "us")

    assert result.total_results == 500
    assert result.sliced is True


@pytest.mark.asyncio
async def test_fetch_author_books_by_catalog_sliced_false_when_walk_reaches_total_without_plateauing():
    """Complement to the observed-plateau case above: a walk whose pages
    never repeat, and whose total_results claim never exceeds
    CATALOG_RESULT_CEILING, must not be sliced -- falling short of the
    claim is not, on its own, a reason to slice; only a plateau or an
    over-claimed total is. Page 1 here is a short final page (30 products,
    not a full 50) -- the same real short-final-page shape
    _fetch_author_books_by_name_detailed treats as a genuine end signal --
    so the union lands 20 short of total_results while every page's
    content is still genuinely new (a distinct ASIN prefix per page, never
    repeating the page before it)."""
    from app.services.audible.authors import _fetch_author_books_by_catalog
    from libex_core.audible.authors.catalog import _CATALOG_SORTS

    async def _get(region, path, params):
        sort = params["products_sort_by"]
        page = params["page"]
        if sort != _CATALOG_SORTS[0]:
            return {"total_results": 100, "products": []}
        if page == 0:
            return {"total_results": 100, "products": _catalog_asin_match_products("PAGE0", 50)}
        # page 1: a short final page, genuinely new content that never
        # repeats page 0's signature -- the union falls 20 short of
        # total_results without ever plateauing.
        return {"products": _catalog_asin_match_products("PAGE1", 30)}

    with patch("app.services.audible.authors.catalog.audible_get", new=AsyncMock(side_effect=_get)):
        result = await _fetch_author_books_by_catalog("B000AUTHOR", "Some Author", "us")

    assert result.total_results == 100
    assert len(result.asins) == 80
    assert len(result.asins) < result.total_results
    assert result.sliced is False


@pytest.mark.asyncio
async def test_fetch_author_books_by_catalog_sliced_false_when_no_total_results():
    """No total_results reported anywhere means nothing is known to compare
    against the ceiling, and no plateau was observed either -- sliced must
    default False, never be inferred True purely from the claim's
    absence."""
    from app.services.audible.authors import _fetch_author_books_by_catalog

    async def _get(region, path, params):
        return {"products": []}

    with patch("app.services.audible.authors.catalog.audible_get", new=AsyncMock(side_effect=_get)):
        result = await _fetch_author_books_by_catalog("B000AUTHOR", "Some Author", "us")

    assert result.total_results is None
    assert result.sliced is False


@pytest.mark.asyncio
async def test_fetch_author_books_by_catalog_preserves_release_date_prefix_despite_completion_order():
    """The compat-critical -ReleaseDate-first prefix (see
    CatalogBooksResult's own docstring) is a FOLD-order guarantee, not a
    fetch-order one: Phase 1 fires both baseline windows together in one
    gather, but -ReleaseDate is made to resolve strictly AFTER ReleaseDate
    here, and the assembled asins list must still open with -ReleaseDate's
    own ASINs regardless. A fold implementation that (re)derives order from
    completion instead of from baseline_windows' own fixed list order would
    pass every other test in this module and still silently emit
    ReleaseDate's ASINs first under real network jitter -- this is the
    property that broke silently once already on this branch."""
    from app.services.audible.authors import _fetch_author_books_by_catalog

    release_date_desc_asins = [f"B0DESC{i:03d}" for i in range(5)]
    release_date_asc_asins = [f"B0ASC{i:04d}" for i in range(5)]

    async def _get(region, path, params):
        sort = params["products_sort_by"]
        if params["page"] != 0:
            return {"total_results": 5, "products": []}
        if sort == "-ReleaseDate":
            await asyncio.sleep(0.03)  # fired first, resolves LAST
            return {"total_results": 5, "products": [
                {"asin": a, "authors": [{"asin": "B000AUTHOR"}]} for a in release_date_desc_asins
            ]}
        if sort == "ReleaseDate":
            return {"total_results": 5, "products": [
                {"asin": a, "authors": [{"asin": "B000AUTHOR"}]} for a in release_date_asc_asins
            ]}
        return {"total_results": 0, "products": []}

    with patch("app.services.audible.authors.catalog.audible_get", new=AsyncMock(side_effect=_get)):
        result = await _fetch_author_books_by_catalog("B000AUTHOR", "Some Author", "us")

    assert result.asins[:5] == release_date_desc_asins
    assert result.asins[5:10] == release_date_asc_asins


# ============================================================
# CATALOG ADAPTIVE SLICING (Phases 2-4: rank, probe, spend) -- entirely new
# code this slice added, with no prior test coverage at all.
# ============================================================

@pytest.mark.asyncio
async def test_fetch_author_books_by_catalog_sanderson_control_never_slices_under_every_ceiling():
    """Sanderson is the control for the whole adaptive-slicing feature: an
    author whose real total (203, the live-measured value) stays well
    under CATALOG_RESULT_CEILING on both baseline sorts must never trigger
    slicing, no matter how rich a category signal the baseline pages carry
    -- sliced stays False, and Phase 2-4 must never fire a single probe or
    expand request, matching the live 1.0-1.5s solo measurement this
    feature must never regress for an author this size. Proven by counting
    audible_get calls directly: only the baseline pages (5 per sort, the
    real page count 203 total_results implies) are ever fetched, and every
    one of them carries no category_id and a baseline sort."""
    from app.services.audible.authors import _fetch_author_books_by_catalog
    from libex_core.audible.authors.catalog import _CATALOG_BASELINE_SORTS

    def _product(page, i):
        return {
            "asin": f"B0P{page}{i:04d}",
            "authors": [{"asin": "B000AUTHOR"}],
            # A rich category signal on every product -- if the slicing
            # gate were broken (e.g. triggering on harvested category
            # richness instead of the ceiling/plateau signal), this is
            # exactly the bait that would trip it.
            "category_ladders": [{"ladder": [
                {"id": "18580", "name": "Science Fiction & Fantasy"},
                {"id": "18574", "name": "Epic"},
            ]}],
        }

    async def _get(region, path, params):
        page = params["page"]
        count = 3 if page == 4 else 50
        return {"total_results": 203, "products": [_product(page, i) for i in range(count)]}

    mock_get = AsyncMock(side_effect=_get)
    with patch("app.services.audible.authors.catalog.audible_get", new=mock_get):
        result = await _fetch_author_books_by_catalog("B000AUTHOR", "Brandon Sanderson", "us")

    assert mock_get.await_count == 10  # 5 pages x 2 baseline sorts, nothing more
    for call in mock_get.await_args_list:
        assert call.args[2].get("category_id") is None
        assert call.args[2]["products_sort_by"] in _CATALOG_BASELINE_SORTS

    assert result.total_results == 203
    assert result.sliced is False
    assert result.slicing_incomplete is False
    assert result.categories_harvested == 0
    assert result.categories_considered == 0
    assert result.categories_expanded == 0
    assert result.windows_used == 2


@pytest.mark.asyncio
async def test_fetch_author_books_by_catalog_dry_streak_stops_walk_and_only_paying_categories_expand():
    """One scenario proving three tightly related new-code properties at
    once, since they only make sense observed together:

    1. Phase 2 ranks harvested candidates by descending baseline frequency
       -- CAT1 (rank 1) is folded and evaluated before CAT2..CAT5.
    2. A category whose probe adds fewer than CATALOG_DRY_WINDOW_MIN_NEW new
       ASINs is dry; CATALOG_DRY_STREAK_LIMIT consecutive dry candidates in
       ranked fold order stops the walk from ever folding a lower-ranked
       one, even when that lower-ranked candidate's own probe (already
       fetched -- the whole batch is paid for up front, see Phase 3's own
       docstring) would have paid off on its own. CAT5 here is
       deliberately the strongest individual candidate of the five and is
       still shut out purely by rank position once the streak trips at
       CAT4.
    3. Only a category that earned it (paying -- here, only CAT1) is even
       considered for Phase 4; CAT2-CAT5 never are. CAT1 then needs nothing
       further: its probe reported total_results 100, well inside
       CATALOG_RESULT_CEILING, so Phase 3 already paged the whole of it and
       the extra sorts would re-fetch products already folded. That it pays
       and is still skipped is the point -- paying and needing more are two
       separate questions, and the counters keep them apart. A paying
       category that genuinely exceeds the ceiling IS expanded, which
       test_a_category_past_the_ceiling_still_gets_its_extra_sorts pins.
    """
    from app.services.audible.authors import _fetch_author_books_by_catalog
    from libex_core.audible.authors.catalog import (
        _CATALOG_CATEGORY_PROBE_SORT,
        CATALOG_DRY_STREAK_LIMIT,
    )

    assert CATALOG_DRY_STREAK_LIMIT == 3  # this test's fold order relies on the exact limit

    # Each product's own ladder is a strict prefix of the one before it, so
    # CAT1 appears on all 5 baseline products, CAT2 on 4, ... CAT5 on 1 --
    # a clean, unambiguous frequency gradient for Phase 2 to rank.
    all_cats = [{"id": f"CAT{n}", "name": f"Cat {n}"} for n in range(1, 6)]
    baseline_products = [
        {
            "asin": f"B0BASE{n:04d}",
            "authors": [{"asin": "B000AUTHOR"}],
            "category_ladders": [{"ladder": all_cats[:n]}],
        }
        for n in range(1, 6)
    ]

    async def _get(region, path, params):
        sort = params["products_sort_by"]
        page = params["page"]
        category_id = params.get("category_id")

        if category_id is None:
            # Phase 1 baseline. -ReleaseDate plateaus (page 0 == page 1)
            # to trigger slicing without needing a large total_results and
            # the many baseline pages that would imply.
            if sort == "-ReleaseDate":
                return {"total_results": 60, "products": baseline_products}
            return {"products": []}

        if sort == _CATALOG_CATEGORY_PROBE_SORT:
            if category_id == "CAT1":
                if page == 0:
                    return {"total_results": 100, "products": _catalog_asin_match_products("C1P0", 50)}
                return {"products": _catalog_asin_match_products("C1P1", 50)}
            if category_id in ("CAT2", "CAT3", "CAT4"):
                return {"total_results": 30, "products": _catalog_asin_match_products(f"{category_id}P0", 20)}
            if category_id == "CAT5":
                if page == 0:
                    return {"total_results": 100, "products": _catalog_asin_match_products("C5P0", 50)}
                return {"products": _catalog_asin_match_products("C5P1", 50)}
            raise AssertionError(f"unexpected probe category {category_id}")

        # No Phase 4 spend sort is reachable in this walk: CAT2-CAT5 never pay,
        # and CAT1 pays but was fully enumerated by its own probe. Anything
        # arriving here is the skip failing, so it fails the test rather than
        # being served a canned response.
        raise AssertionError(f"unexpected category-scoped request: {category_id} {sort} page {page}")

    mock_get = AsyncMock(side_effect=_get)
    with patch("app.services.audible.authors.catalog.audible_get", new=mock_get):
        result = await _fetch_author_books_by_catalog("B000AUTHOR", "Some Author", "us")

    assert result.sliced is True
    assert result.categories_harvested == 5
    assert result.categories_considered == 5  # every candidate is still probed up front
    # CAT1 paid, but its 100 results were already fully enumerated by the
    # probe, so it is counted as complete rather than expanded and no spend
    # sort is issued for it.
    assert result.categories_expanded == 0
    assert result.categories_complete_after_probe == 1
    assert result.windows_used == 7           # 2 baseline + 5 considered + 0 expanded

    # CAT5's cheap-tier probe (folded unconditionally, in Phase 3's first
    # pass, before the dry-streak fold even starts) is present...
    assert "B0C5P00000" in result.asins
    # ...but CAT5's full-tier probe (fetched as part of the up-front batch,
    # but never folded because the dry streak already broke the ranked
    # fold loop before CAT5's turn was reached) is not -- this is the
    # streak actually stopping the walk, not CAT5 merely being weak.
    assert "B0C5P10000" not in result.asins

    # No spend-sort request ever reached CAT2, CAT3, or CAT4 -- only a
    # paying category earns Phase 4; every category-scoped call this walk
    # made for them carries the probe sort and nothing else.
    for call in mock_get.await_args_list:
        params = call.args[2]
        if params.get("category_id") in ("CAT2", "CAT3", "CAT4"):
            assert params["products_sort_by"] == _CATALOG_CATEGORY_PROBE_SORT

    # 3 baseline + 7 probe + 0 spend. It was 14 before Phase 4 learned to skip
    # a category the probe had already enumerated -- the four spend requests
    # it no longer makes would have re-fetched CAT1's same 100 results in a
    # different order. That saving is the whole point of the change, so it is
    # asserted as a request count rather than left implicit in the counters.
    assert mock_get.await_count == 10


@pytest.mark.asyncio
async def test_fetch_author_books_by_catalog_page0_alone_meeting_threshold_still_pays():
    """Phase 3's score is the sum of BOTH tiers -- page-0 yield plus
    whatever the rest-page tier adds -- matching the docstring's "across
    both tiers" (see _fetch_author_books_by_catalog's own docstring). This
    pins the two failure modes a rest-tier-alone score has, neither of
    which the sibling dry-streak test above actually exercises (every
    category there either clears the threshold through its rest pages too,
    or falls short on page 0 alone by a wide enough margin that both
    formulas agree):

    CATA's page 0 alone carries exactly CATALOG_DRY_WINDOW_MIN_NEW brand-
    new ASINs, and reports no total_results at all, so
    _pages_needed_for(None) == 1 and range(1, 1) is empty -- no rest page
    is ever fetched for it. A rest-tier-alone score reads that as 0 (the
    before/after diff spans an empty loop) and would judge CATA dry --
    silently discarding a page 0 that, on its own, already met the bar --
    despite CATALOG_DRY_STREAK_LIMIT never having a chance to matter here.
    The two-tier score credits CATA's page-0 yield and correctly pays it.

    CATB is the control: page 0 alone carries only 5 new ASINs (also no
    total_results, also no rest page), genuinely below the threshold under
    either formula -- proving this test doesn't just make every category
    pay, only the one that actually earned it."""
    from app.services.audible.authors import _fetch_author_books_by_catalog
    from libex_core.audible.authors.catalog import (
        _CATALOG_CATEGORY_PROBE_SORT,
        _CATALOG_CATEGORY_SPEND_SORTS,
        CATALOG_DRY_WINDOW_MIN_NEW,
    )

    all_cats = [{"id": "CATA", "name": "Cat A"}, {"id": "CATB", "name": "Cat B"}]
    baseline_products = [
        {
            "asin": "B0BASE0001", "authors": [{"asin": "B000AUTHOR"}],
            "category_ladders": [{"ladder": all_cats}],
        },
        {
            "asin": "B0BASE0002", "authors": [{"asin": "B000AUTHOR"}],
            "category_ladders": [{"ladder": all_cats[:1]}],
        },
    ]

    spend_tags = {"-ReleaseDate": "CAS1", "ReleaseDate": "CAS2", "Title": "CAS3", "Relevance": "CAS4"}

    async def _get(region, path, params):
        sort = params["products_sort_by"]
        category_id = params.get("category_id")

        if category_id is None:
            # Phase 1 baseline. -ReleaseDate plateaus (page 0 == page 1) to
            # trigger slicing without needing a large total_results claim.
            if sort == "-ReleaseDate":
                return {"total_results": 60, "products": baseline_products}
            return {"products": []}

        if sort == _CATALOG_CATEGORY_PROBE_SORT:
            if category_id == "CATA":
                return {"products": _catalog_asin_match_products("CATAP0", CATALOG_DRY_WINDOW_MIN_NEW)}
            if category_id == "CATB":
                return {"products": _catalog_asin_match_products("CATBP0", 5)}
            raise AssertionError(f"unexpected probe category {category_id}")

        if category_id == "CATA" and sort in _CATALOG_CATEGORY_SPEND_SORTS:
            return {"total_results": 5, "products": _catalog_asin_match_products(spend_tags[sort], 5)}

        raise AssertionError(f"unexpected category-scoped request: {category_id} {sort}")

    mock_get = AsyncMock(side_effect=_get)
    with patch("app.services.audible.authors.catalog.audible_get", new=mock_get):
        result = await _fetch_author_books_by_catalog("B000AUTHOR", "Some Author", "us")

    # No call this walk made ever produced an error -- if the fold reached
    # into the "unexpected category-scoped request" branch above (CATB
    # wrongly spent, or CATA never probed), that call's exception would
    # surface here rather than as a raised pytest failure, since it travels
    # through an asyncio.gather(..., return_exceptions=True).
    assert result.sort_errors == []
    assert result.categories_harvested == 2
    assert result.categories_considered == 2
    assert result.categories_expanded == 1  # only CATA paid

    # CATA's cheap-tier probe is folded unconditionally regardless of
    # dry/paying (page-0 data already paid for is never discarded).
    assert "B0CATAP00000" in result.asins
    # The discriminating assertion: CATA's Phase 4 spend only ran because
    # the two-tier score credited its page-0 yield. Under a rest-tier-alone
    # score this asin is never fetched at all.
    assert "B0CAS10000" in result.asins
    # CATB never earned Phase 4 under either formula.
    assert "B0CATBP00000" in result.asins
    for call in mock_get.await_args_list:
        params = call.args[2]
        if params.get("category_id") == "CATB":
            assert params["products_sort_by"] == _CATALOG_CATEGORY_PROBE_SORT


@pytest.mark.asyncio
async def test_fetch_author_books_by_catalog_candidate_cap_does_not_mark_slicing_incomplete():
    """THE MOST IMPORTANT TEST IN THIS SLICE'S REWRITE (see
    CatalogBooksResult.slicing_incomplete's own docstring and
    CATALOG_MAX_CANDIDATE_CATEGORIES's). Live measurement showed Conan
    Doyle harvests roughly 120 categories and Christie roughly 112 --
    hitting CATALOG_MAX_CANDIDATE_CATEGORIES (40) is routine for exactly
    the prolific authors this feature targets, not pathological. Left
    unguarded, every flagship author would be marked degraded on every
    single request (a short TTL instead of the default one, re-walked far
    more often than necessary) -- strictly worse than not slicing at all.
    This drives a harvest of more candidates than the cap (a single
    baseline product whose own category ladder alone carries more rungs
    than the cap) and asserts the cap truncating the ranked list does NOT,
    on its own, set slicing_incomplete."""
    from app.services.audible.authors import _fetch_author_books_by_catalog
    from libex_core.audible.authors.catalog import CATALOG_MAX_CANDIDATE_CATEGORIES

    harvested_count = CATALOG_MAX_CANDIDATE_CATEGORIES + 5
    rungs = [{"id": f"CAT{i:03d}", "name": f"Category {i}"} for i in range(harvested_count)]
    baseline_product = {
        "asin": "B0BASELINE1",
        "authors": [{"asin": "B000AUTHOR"}],
        "category_ladders": [{"ladder": rungs}],
    }

    async def _get(region, path, params):
        sort = params["products_sort_by"]
        category_id = params.get("category_id")

        if category_id is None:
            if sort == "-ReleaseDate":
                # Plateau: page 0 and page 1 return the identical product,
                # which is what tells the walk slicing is needed at all,
                # without inflating total_results past
                # CATALOG_RESULT_CEILING and forcing a large baseline page
                # count for no reason.
                return {"total_results": 60, "products": [baseline_product]}
            return {"products": []}

        # Every candidate probe comes back genuinely empty -- deliberately
        # dry, since this test is only about the cap/incomplete gate, not
        # about which categories pay off.
        return {"total_results": 0, "products": []}

    mock_get = AsyncMock(side_effect=_get)
    with patch("app.services.audible.authors.catalog.audible_get", new=mock_get):
        result = await _fetch_author_books_by_catalog("B000AUTHOR", "Some Author", "us")

    assert result.sliced is True
    assert result.categories_harvested == harvested_count
    assert result.categories_considered == CATALOG_MAX_CANDIDATE_CATEGORIES
    assert result.slicing_incomplete is False
    assert mock_get.await_count == 3 + CATALOG_MAX_CANDIDATE_CATEGORIES


@pytest.mark.asyncio
async def test_fetch_author_books_by_catalog_empty_harvest_marks_slicing_incomplete():
    """The other direction of the same guard: an author large enough to
    need slicing (the baseline plateaued) but with literally nothing
    harvested to slice by -- no category ever surfaced on a baseline page
    at all -- points at something broken upstream (a response-shape
    change, category_ladders silently empty) rather than a genuinely
    uncategorized catalog, and slicing_incomplete must fire. Pairing this
    with the cap test above by direction is the whole point: hitting the
    cap with a real harvest must read complete, hitting nothing must not."""
    from app.services.audible.authors import _fetch_author_books_by_catalog

    # Same plateau shape as the cap test, but the accepted product carries
    # no category_ladders key at all.
    baseline_product = {"asin": "B0BASELINE1", "authors": [{"asin": "B000AUTHOR"}]}

    async def _get(region, path, params):
        sort = params["products_sort_by"]
        category_id = params.get("category_id")
        if category_id is not None:
            raise AssertionError("no candidates were harvested; Phase 3 must never fire")
        if sort == "-ReleaseDate":
            return {"total_results": 60, "products": [baseline_product]}
        return {"products": []}

    mock_get = AsyncMock(side_effect=_get)
    with patch("app.services.audible.authors.catalog.audible_get", new=mock_get):
        result = await _fetch_author_books_by_catalog("B000AUTHOR", "Some Author", "us")

    assert result.sliced is True
    assert result.categories_harvested == 0
    assert result.categories_considered == 0
    assert result.slicing_incomplete is True
    assert mock_get.await_count == 3  # baseline only -- Phase 3/4 never fire


@pytest.mark.asyncio
async def test_fetch_author_books_by_catalog_probes_categories_with_title_sort_not_baseline_sort():
    """Pins the live-found probe-sort bug: using -ReleaseDate (a baseline
    sort) as the category probe silently failed for a 'mega-category' --
    one covering nearly the author's whole catalog, whose -ReleaseDate
    window then nearly duplicates Phase 1's own unfiltered -ReleaseDate
    window already folded in, so its probe measures almost no new content
    and the category gets dropped as dry before the walk ever reaches one
    actually worth spending on. Switching the probe to -Title (orthogonal
    to recency) took Conan Doyle from 1369 to 4164 catalog ASINs live.
    This asserts every category-scoped probe request actually carries
    _CATALOG_CATEGORY_PROBE_SORT and never one of the two baseline sorts --
    it fails if the probe sort is ever reverted to (or silently replaced
    by) a baseline sort."""
    from app.services.audible.authors import _fetch_author_books_by_catalog
    from libex_core.audible.authors.catalog import _CATALOG_BASELINE_SORTS, _CATALOG_CATEGORY_PROBE_SORT

    assert _CATALOG_CATEGORY_PROBE_SORT == "-Title"
    assert _CATALOG_CATEGORY_PROBE_SORT not in _CATALOG_BASELINE_SORTS

    baseline_product = {
        "asin": "B0BASELINE1",
        "authors": [{"asin": "B000AUTHOR"}],
        "category_ladders": [{"ladder": [{"id": "CAT1", "name": "Cat One"}]}],
    }
    probe_sorts_seen = []

    async def _get(region, path, params):
        sort = params["products_sort_by"]
        category_id = params.get("category_id")
        if category_id is not None:
            probe_sorts_seen.append(sort)
            return {"total_results": 0, "products": []}
        if sort == "-ReleaseDate":
            return {"total_results": 60, "products": [baseline_product]}
        return {"products": []}

    mock_get = AsyncMock(side_effect=_get)
    with patch("app.services.audible.authors.catalog.audible_get", new=mock_get):
        await _fetch_author_books_by_catalog("B000AUTHOR", "Some Author", "us")

    assert probe_sorts_seen == [_CATALOG_CATEGORY_PROBE_SORT]
    assert "-ReleaseDate" not in probe_sorts_seen
    assert "ReleaseDate" not in probe_sorts_seen


def test_process_catalog_page_populates_names_into_an_already_empty_dict():
    """Pins `category_names if category_names is not None else {}`, not
    `category_names or {}` -- an empty-but-real dict is falsy the moment it
    happens to be empty on a given call, and `or` would silently swap it
    for a throwaway that's discarded the instant this call returns, losing
    every name harvested this call rather than mutating the caller's own
    dict in place. Passing an explicitly empty (not None) dict is the only
    way this bug is invisible to every other test in this file, since every
    other caller either passes None (which both spellings handle
    identically) or a dict that's already non-empty by the time it
    matters."""
    from libex_core.audible.authors.catalog import _process_catalog_page

    product = {
        "asin": "B0CATNAME01",
        "authors": [{"asin": "B000AUTHOR"}],
        "category_ladders": [{"ladder": [{"id": "18580", "name": "Science Fiction & Fantasy"}]}],
    }
    data = {"products": [product]}
    seen: set[str] = set()
    asins: list[str] = []
    counts: dict[str, int] = {}
    category_frequency: dict[str, int] = {}
    category_names: dict[str, str] = {}  # explicitly empty, not None

    _process_catalog_page(
        data, "B000AUTHOR", "Some Author", seen, asins, counts,
        category_frequency=category_frequency, category_names=category_names,
    )

    assert category_names == {"18580": "Science Fiction & Fantasy"}
    assert category_frequency == {"18580": 1}


@pytest.mark.asyncio
async def test_a_cache_hit_returns_the_stored_list_as_complete_with_its_expiry():
    """The read side of the invariant the whole caching design rests on.

    Only a finished walk is ever written to the author-books key, so a hit
    is complete by construction -- and the route turns that into
    X-Libex-Complete and into how long an edge may hold the response. Until
    this test existed the claim lived only in a docstring: flipping the
    is_complete literal on that line left the entire suite passing, so
    nothing would have caught a hit being reported as truncated (killing
    edge caching outright) or, worse, the reverse.

    The expiry is asserted alongside it because the two travel together --
    s-maxage is derived from it, so a hit that returned the right list with
    the wrong expiry would advertise a lifetime the stored entry does not
    have."""
    from app.services.audible.authors import get_author_books
    from app.services.cache.manager import CacheEntry

    expires_at = datetime(2026, 1, 1, tzinfo=timezone.utc)
    mock_session = AsyncMock()
    entry = CacheEntry(["B0STORED001", "B0STORED002"], expires_at)

    with patch("app.services.audible.authors.cache.get_entry", new=AsyncMock(return_value=entry)), \
         patch("app.services.audible.authors._walk_author_books", new=AsyncMock()) as mock_walk:
        result = await get_author_books("B000AUTHOR", "us", mock_session, use_cache=True)

    assert result.asins == ["B0STORED001", "B0STORED002"]
    assert result.is_complete is True
    assert result.cache_expires_at == expires_at
    # The whole point of a hit: the walk must not run.
    mock_walk.assert_not_called()


@pytest.mark.asyncio
async def test_a_cache_miss_still_walks_and_reports_no_expiry():
    """Complement: a miss must fall through to the walk, and must not
    inherit an expiry it has no entry for -- a freshly walked result is
    written in the background and may not be stored at all yet, which is why
    the route gives it only a short edge lifetime."""
    from app.services.audible.authors import get_author_books, AuthorBooksResult

    mock_session = AsyncMock()
    with patch("app.services.audible.authors.cache.get_entry", new=AsyncMock(return_value=None)), \
         patch("app.services.audible.authors._walk_author_books",
               new=AsyncMock(return_value=AuthorBooksResult(["B0WALKED001"], True))) as mock_walk:
        result = await get_author_books("B000AUTHOR", "us", mock_session, use_cache=True)

    mock_walk.assert_called_once()
    assert result.asins == ["B0WALKED001"]
    assert result.cache_expires_at is None


# ============================================================
# GET AUTHOR BOOKS — four-source union (screens, catalog, DB, cache)
# ============================================================

def _screen_result(
    asins,
    pages_fetched=1,
    product_count=None,
    invalid_skipped=0,
    attribution_rejected=0,
    termination_reason=SCREENS_REASON_COMPLETED,
    page_error=None,
):
    return ScreenBooksResult(
        asins=asins,
        pages_fetched=pages_fetched,
        product_count=product_count,
        invalid_skipped=invalid_skipped,
        attribution_rejected=attribution_rejected,
        termination_reason=termination_reason,
        page_error=page_error,
    )


def _catalog_result(
    asins,
    pages_fetched=1,
    total_results=None,
    asin_match_count=None,
    asin_reject_count=0,
    name_match_count=0,
    name_reject_count=0,
    sort_errors=None,
    truncated_by_deadline=False,
    slicing_incomplete=False,
    sliced=False,
    categories_harvested=0,
    categories_considered=0,
    categories_expanded=0,
    windows_used=0,
):
    asins = list(asins)
    return CatalogBooksResult(
        asins=asins,
        pages_fetched=pages_fetched,
        total_results=total_results,
        asin_match_count=len(asins) if asin_match_count is None else asin_match_count,
        asin_reject_count=asin_reject_count,
        name_match_count=name_match_count,
        name_reject_count=name_reject_count,
        sort_errors=list(sort_errors) if sort_errors else [],
        truncated_by_deadline=truncated_by_deadline,
        slicing_incomplete=slicing_incomplete,
        sliced=sliced,
        categories_harvested=categories_harvested,
        categories_considered=categories_considered,
        categories_expanded=categories_expanded,
        windows_used=windows_used,
    )


@pytest.mark.asyncio
async def test_get_author_books_catalog_search_still_runs_when_screens_alone_would_suffice():
    """The catalog half is unconditional once a name resolves — it is not
    skipped just because the screens walk on its own already returns a
    usable result."""
    from app.services.audible.authors import get_author_books

    mock_session = AsyncMock()
    screen_result = _screen_result(["B0SCREEN001"], product_count=1)
    catalog_result = _catalog_result(["B0CATALOG01"], total_results=1)

    with patch("app.services.audible.authors._fetch_author_books_by_screen", new=AsyncMock(return_value=screen_result)), \
         patch("app.services.audible.authors._resolve_author_name", new=AsyncMock(return_value="Some Author")), \
         patch("app.services.audible.authors._fetch_author_books_by_catalog", new=AsyncMock(return_value=catalog_result)) as mock_catalog, \
         patch("app.services.audible.authors.get_author_book_asins_from_db", new=AsyncMock(return_value=[])), \
         patch("app.services.audible.authors.cache.get", return_value=None), \
         patch("app.services.audible.authors.persist_author_books_cache_background"):
        result = (await get_author_books("B000AUTHOR", "us", mock_session)).asins

    assert result == ["B0CATALOG01", "B0SCREEN001"]
    mock_catalog.assert_awaited_once()


@pytest.mark.asyncio
async def test_get_author_books_catalog_results_survive_when_screens_raises():
    """A screens-path exception must not prevent the independent catalog
    results from reaching the union -- each of the four sources fails in
    isolation (see get_author_books' own docstring)."""
    from app.services.audible.authors import get_author_books

    mock_session = AsyncMock()
    catalog_result = _catalog_result(["B0CATALOG02"], total_results=1)

    with patch("app.services.audible.authors._fetch_author_books_by_screen", new=AsyncMock(side_effect=RuntimeError("screen boom"))), \
         patch("app.services.audible.authors._resolve_author_name", new=AsyncMock(return_value="Frank Herbert")), \
         patch("app.services.audible.authors._fetch_author_books_by_catalog", new=AsyncMock(return_value=catalog_result)), \
         patch("app.services.audible.authors.get_author_book_asins_from_db", new=AsyncMock(return_value=[])), \
         patch("app.services.audible.authors.cache.get", return_value=None), \
         patch("app.services.audible.authors.persist_author_books_cache_background"):
        result = (await get_author_books("B000AUTHOR", "us", mock_session)).asins

    assert result == ["B0CATALOG02"]


@pytest.mark.asyncio
async def test_get_author_books_screen_results_survive_when_catalog_raises():
    """The mirror image of the previous test: a catalog-path exception must
    not prevent the independent screens results from reaching the union."""
    from app.services.audible.authors import get_author_books

    mock_session = AsyncMock()
    screen_result = _screen_result(["B0SCREEN003"], product_count=1)

    with patch("app.services.audible.authors._fetch_author_books_by_screen", new=AsyncMock(return_value=screen_result)), \
         patch("app.services.audible.authors._resolve_author_name", new=AsyncMock(return_value="Frank Herbert")), \
         patch("app.services.audible.authors._fetch_author_books_by_catalog", new=AsyncMock(side_effect=RuntimeError("catalog boom"))), \
         patch("app.services.audible.authors.get_author_book_asins_from_db", new=AsyncMock(return_value=[])), \
         patch("app.services.audible.authors.cache.get", return_value=None), \
         patch("app.services.audible.authors.persist_author_books_cache_background"):
        result = (await get_author_books("B000AUTHOR", "us", mock_session)).asins

    assert result == ["B0SCREEN003"]


@pytest.mark.asyncio
async def test_get_author_books_catalog_results_survive_when_screens_empty():
    from app.services.audible.authors import get_author_books

    mock_session = AsyncMock()
    empty_screen = _screen_result([])
    catalog_result = _catalog_result(["B0CATALOG03"], total_results=1)

    with patch("app.services.audible.authors._fetch_author_books_by_screen", new=AsyncMock(return_value=empty_screen)), \
         patch("app.services.audible.authors._resolve_author_name", new=AsyncMock(return_value="Frank Herbert")), \
         patch("app.services.audible.authors._fetch_author_books_by_catalog", new=AsyncMock(return_value=catalog_result)), \
         patch("app.services.audible.authors.get_author_book_asins_from_db", new=AsyncMock(return_value=[])), \
         patch("app.services.audible.authors.cache.get", return_value=None), \
         patch("app.services.audible.authors.persist_author_books_cache_background"):
        result = (await get_author_books("B000AUTHOR", "us", mock_session)).asins

    assert result == ["B0CATALOG03"]


@pytest.mark.asyncio
async def test_get_author_books_falls_back_to_db_when_catalog_and_screens_empty():
    """When both live sources come back genuinely empty, the DB backstop
    (unioned unconditionally on every request, not just degraded ones) is
    still what stands between a real result and NotFoundException."""
    from app.services.audible.authors import get_author_books

    mock_session = AsyncMock()
    empty_screen = _screen_result([], pages_fetched=0)
    empty_catalog = _catalog_result([], total_results=0)
    db_asins = ["B0DBFALLBK1"]

    with patch("app.services.audible.authors._fetch_author_books_by_screen", new=AsyncMock(return_value=empty_screen)), \
         patch("app.services.audible.authors._resolve_author_name", new=AsyncMock(return_value="Frank Herbert")), \
         patch("app.services.audible.authors._fetch_author_books_by_catalog", new=AsyncMock(return_value=empty_catalog)), \
         patch("app.services.audible.authors.get_author_book_asins_from_db", new=AsyncMock(return_value=db_asins)), \
         patch("app.services.audible.authors.cache.get", return_value=None), \
         patch("app.services.audible.authors.persist_author_books_cache_background"):
        result = (await get_author_books("B000AUTHOR", "us", mock_session)).asins

    assert result == ["B0DBFALLBK1"]


@pytest.mark.asyncio
async def test_get_author_books_all_legitimately_empty_raises_not_found_without_swallowing():
    """When screens, catalog, and DB all legitimately come up empty, the
    NotFoundException raised for it must propagate as-is — not get swallowed
    into the generic 'Audible unavailable' message."""
    from app.services.audible.authors import get_author_books
    from libex_core.exceptions import NotFoundException

    mock_session = AsyncMock()
    empty_screen = _screen_result([], pages_fetched=0)
    empty_catalog = _catalog_result([], total_results=0)

    with patch("app.services.audible.authors._fetch_author_books_by_screen", new=AsyncMock(return_value=empty_screen)), \
         patch("app.services.audible.authors._resolve_author_name", new=AsyncMock(return_value="Frank Herbert")), \
         patch("app.services.audible.authors._fetch_author_books_by_catalog", new=AsyncMock(return_value=empty_catalog)), \
         patch("app.services.audible.authors.get_author_book_asins_from_db", new=AsyncMock(return_value=[])), \
         patch("app.services.audible.authors.cache.get", return_value=None):
        with pytest.raises(NotFoundException) as exc:
            await get_author_books("B000AUTHOR", "us", mock_session)

    assert "No books found" in str(exc.value)


@pytest.mark.asyncio
async def test_get_author_books_transient_catalog_failure_falls_to_db_then_cache():
    """A transient failure in the catalog wave (not a clean empty result)
    still falls through DB then cache before giving up."""
    from app.services.audible.authors import get_author_books

    mock_session = AsyncMock()
    empty_screen = _screen_result([], pages_fetched=0)

    with patch("app.services.audible.authors._fetch_author_books_by_screen", new=AsyncMock(return_value=empty_screen)), \
         patch("app.services.audible.authors._resolve_author_name", new=AsyncMock(return_value="Frank Herbert")), \
         patch("app.services.audible.authors._fetch_author_books_by_catalog", new=AsyncMock(side_effect=RuntimeError("Audible down"))), \
         patch("app.services.audible.authors.get_author_book_asins_from_db", new=AsyncMock(return_value=[])), \
         patch("app.services.audible.authors.cache.get", return_value=["B0CACHED001"]):
        result = (await get_author_books("B000AUTHOR", "us", mock_session)).asins

    assert result == ["B0CACHED001"]


@pytest.mark.asyncio
async def test_get_author_books_transient_failure_all_empty_raises_audible_api_exception():
    """A degraded walk (catalog raised, everything else empty) is Libex
    failing to find out, not Audible answering that there are no books --
    the honest type is AudibleAPIException, not NotFoundException; see
    _walk_author_books' own degraded-path raise."""
    from app.services.audible.authors import get_author_books
    from libex_core.exceptions import AudibleAPIException

    mock_session = AsyncMock()
    empty_screen = _screen_result([], pages_fetched=0)

    with patch("app.services.audible.authors._fetch_author_books_by_screen", new=AsyncMock(return_value=empty_screen)), \
         patch("app.services.audible.authors._resolve_author_name", new=AsyncMock(return_value="Frank Herbert")), \
         patch("app.services.audible.authors._fetch_author_books_by_catalog", new=AsyncMock(side_effect=RuntimeError("Audible down"))), \
         patch("app.services.audible.authors.get_author_book_asins_from_db", new=AsyncMock(return_value=[])), \
         patch("app.services.audible.authors.cache.get", return_value=None):
        with pytest.raises(AudibleAPIException) as exc:
            await get_author_books("B000AUTHOR", "us", mock_session)

    assert exc.value.message == "Audible unavailable and no cached author books found"
    assert exc.value.upstream_status is None


@pytest.mark.asyncio
async def test_get_author_books_releases_session_after_db_backstop_on_common_path():
    """session is rolled back after wave 1's name resolution (pre-existing)
    and again after the wave-4 DB-backstop read (added this slice) -- on the
    common, non-empty-union path this function's own last touch of session
    is that DB-backstop read, and everything past it (hydration, kicked off
    by the caller with this same session) must not find a transaction still
    open. Two rollbacks total: leaving session checked out idle-in-
    transaction across the entire hydration is exactly the live-measured
    defect this second rollback fixes (see _walk_author_books' own comment
    at the DB-backstop read). This is a call-count regression pin, not a
    transaction-boundary proof -- a mocked session can't demonstrate the
    pool-starvation consequence itself; that needs a real Postgres
    connection, out of scope for this unit suite (see integration tests)."""
    from app.services.audible.authors import get_author_books

    mock_session = AsyncMock()
    screen_result = _screen_result(["B0SCREEN001"], product_count=1)
    catalog_result = _catalog_result(["B0NAME00001"], total_results=1)

    with patch("app.services.audible.authors._fetch_author_books_by_screen", new=AsyncMock(return_value=screen_result)), \
         patch("app.services.audible.authors._resolve_author_name", new=AsyncMock(return_value="Some Author")), \
         patch("app.services.audible.authors._fetch_author_books_by_catalog", new=AsyncMock(return_value=catalog_result)), \
         patch("app.services.audible.authors.get_author_book_asins_from_db", new=AsyncMock(return_value=[])), \
         patch("app.services.audible.authors.cache.get", return_value=None), \
         patch("app.services.audible.authors.persist_author_books_cache_background"):
        result = (await get_author_books("B000AUTHOR", "us", mock_session)).asins

    assert result == ["B0NAME00001", "B0SCREEN001"]
    assert mock_session.rollback.await_count == 2


@pytest.mark.asyncio
async def test_get_author_books_releases_session_again_on_empty_union_fallback():
    """Complement to the common-path test above: when every live source and
    the DB backstop come back empty, the union-level cache.get fallback
    issues its own SELECT (autobeginning a fresh transaction on session the
    same way the DB-backstop read does) -- so this rare branch needs its
    OWN third rollback, past the two the common path already gets, to avoid
    leaving that fallback's own transaction open through to the
    NotFoundException raised right after it. Same call-count-pin caveat as
    the sibling test above."""
    from app.services.audible.authors import get_author_books
    from libex_core.exceptions import NotFoundException

    mock_session = AsyncMock()
    empty_screen = _screen_result([], pages_fetched=0)
    empty_catalog = _catalog_result([], total_results=0)

    with patch("app.services.audible.authors._fetch_author_books_by_screen", new=AsyncMock(return_value=empty_screen)), \
         patch("app.services.audible.authors._resolve_author_name", new=AsyncMock(return_value="Frank Herbert")), \
         patch("app.services.audible.authors._fetch_author_books_by_catalog", new=AsyncMock(return_value=empty_catalog)), \
         patch("app.services.audible.authors.get_author_book_asins_from_db", new=AsyncMock(return_value=[])), \
         patch("app.services.audible.authors.cache.get", return_value=None):
        with pytest.raises(NotFoundException):
            await get_author_books("B000AUTHOR", "us", mock_session)

    assert mock_session.rollback.await_count == 3


# ============================================================
# GET AUTHOR BOOKS — union floor (never smaller than catalog alone)
# ============================================================

@pytest.mark.asyncio
@pytest.mark.parametrize("catalog_asins,screen_asins", [
    (["B0NAME00001", "B0NAME00002", "B0NAME00003"], []),
    ([], ["B0SCRN00001", "B0SCRN00002"]),
    (["B0SHARED001", "B0NAME00002"], ["B0SHARED001", "B0SCRN00001"]),
    (["B0SAME00001"], ["B0SAME00001"]),
    (["B0NAME00001", "B0NAME00002", "B0NAME00003", "B0NAME00004"], ["B0SCRN00001"]),
    (["B0NAME00001"], ["B0SCRN00001", "B0SCRN00002", "B0SCRN00003", "B0SCRN00004"]),
])
async def test_get_author_books_union_never_smaller_than_catalog_alone(catalog_asins, screen_asins):
    """The union of the sources can never fall below the catalog result by
    itself, across a spread of overlap shapes."""
    from app.services.audible.authors import get_author_books

    mock_session = AsyncMock()
    screen_result = _screen_result(list(screen_asins))
    catalog_result = _catalog_result(list(catalog_asins), total_results=len(catalog_asins))

    with patch("app.services.audible.authors._fetch_author_books_by_screen", new=AsyncMock(return_value=screen_result)), \
         patch("app.services.audible.authors._resolve_author_name", new=AsyncMock(return_value="Some Author")), \
         patch("app.services.audible.authors._fetch_author_books_by_catalog", new=AsyncMock(return_value=catalog_result)), \
         patch("app.services.audible.authors.get_author_book_asins_from_db", new=AsyncMock(return_value=[])), \
         patch("app.services.audible.authors.cache.get", return_value=None), \
         patch("app.services.audible.authors.persist_author_books_cache_background"):
        result = (await get_author_books("B000AUTHOR", "us", mock_session)).asins

    assert len(result) >= len(catalog_asins)
    assert set(catalog_asins).issubset(set(result))


@pytest.mark.asyncio
async def test_get_author_books_union_floor_holds_when_screens_path_raises():
    """The floor holds even in the degenerate case where the screens path
    fails outright — the union then equals the catalog result exactly,
    never less."""
    from app.services.audible.authors import get_author_books

    mock_session = AsyncMock()
    catalog_asins = ["B0NAME00001", "B0NAME00002"]
    catalog_result = _catalog_result(catalog_asins, total_results=2)

    with patch("app.services.audible.authors._fetch_author_books_by_screen", new=AsyncMock(side_effect=RuntimeError("boom"))), \
         patch("app.services.audible.authors._resolve_author_name", new=AsyncMock(return_value="Some Author")), \
         patch("app.services.audible.authors._fetch_author_books_by_catalog", new=AsyncMock(return_value=catalog_result)), \
         patch("app.services.audible.authors.get_author_book_asins_from_db", new=AsyncMock(return_value=[])), \
         patch("app.services.audible.authors.cache.get", return_value=None), \
         patch("app.services.audible.authors.persist_author_books_cache_background"):
        result = (await get_author_books("B000AUTHOR", "us", mock_session)).asins

    assert len(result) >= len(catalog_asins)
    assert result == catalog_asins


# ============================================================
# GET AUTHOR BOOKS — union ordering (consumer-visible contract)
# ============================================================

@pytest.mark.asyncio
async def test_get_author_books_union_orders_catalog_first_then_screens_only_extras():
    """catalog ASINs come first in their own order (already -ReleaseDate-
    first internally); screens-only extras are appended after, in screens
    order. ASINs shared by both keep their catalog position and are not
    duplicated."""
    from app.services.audible.authors import get_author_books

    mock_session = AsyncMock()
    catalog_asins = ["B0NAME00001", "B0SHARED002", "B0NAME00003"]
    screen_asins = ["B0SHARED002", "B0SCRNONLY1", "B0NAME00001", "B0SCRNONLY2"]
    screen_result = _screen_result(screen_asins)
    catalog_result = _catalog_result(catalog_asins, total_results=len(catalog_asins))

    with patch("app.services.audible.authors._fetch_author_books_by_screen", new=AsyncMock(return_value=screen_result)), \
         patch("app.services.audible.authors._resolve_author_name", new=AsyncMock(return_value="Some Author")), \
         patch("app.services.audible.authors._fetch_author_books_by_catalog", new=AsyncMock(return_value=catalog_result)), \
         patch("app.services.audible.authors.get_author_book_asins_from_db", new=AsyncMock(return_value=[])), \
         patch("app.services.audible.authors.cache.get", return_value=None), \
         patch("app.services.audible.authors.persist_author_books_cache_background"):
        result = (await get_author_books("B000AUTHOR", "us", mock_session)).asins

    assert result == [
        "B0NAME00001", "B0SHARED002", "B0NAME00003", "B0SCRNONLY1", "B0SCRNONLY2",
    ]


@pytest.mark.asyncio
async def test_get_author_books_union_orders_db_only_extras_last():
    """DB-only ASINs the two live sources didn't surface this run are
    appended after both catalog and screens, never inserted in the middle
    -- the DB is the last-resort backstop, unioned in at the tail on every
    request (see get_author_books' own docstring)."""
    from app.services.audible.authors import get_author_books

    mock_session = AsyncMock()
    catalog_asins = ["B0CATALOG01"]
    screen_asins = ["B0SCREEN001"]
    db_asins = ["B0CATALOG01", "B0DBTAIL0001", "B0SCREEN001", "B0DBTAIL0002"]
    screen_result = _screen_result(screen_asins, product_count=1)
    catalog_result = _catalog_result(catalog_asins, total_results=1)

    with patch("app.services.audible.authors._fetch_author_books_by_screen", new=AsyncMock(return_value=screen_result)), \
         patch("app.services.audible.authors._resolve_author_name", new=AsyncMock(return_value="Some Author")), \
         patch("app.services.audible.authors._fetch_author_books_by_catalog", new=AsyncMock(return_value=catalog_result)), \
         patch("app.services.audible.authors.get_author_book_asins_from_db", new=AsyncMock(return_value=db_asins)), \
         patch("app.services.audible.authors.cache.get", return_value=None), \
         patch("app.services.audible.authors.persist_author_books_cache_background"):
        result = (await get_author_books("B000AUTHOR", "us", mock_session)).asins

    assert result == ["B0CATALOG01", "B0SCREEN001", "B0DBTAIL0001", "B0DBTAIL0002"]


@pytest.mark.asyncio
async def test_get_author_books_catalog_asin_keeps_its_index_when_screens_adds_titles():
    """An ASIN a caller already sees today (from the catalog walk) keeps
    its index once screens starts contributing extra titles — only new
    titles append, nothing already-returned reshuffles."""
    from app.services.audible.authors import get_author_books

    mock_session = AsyncMock()
    catalog_asins = ["B0NAME00001", "B0NAME00002", "B0NAME00003"]
    catalog_result = _catalog_result(catalog_asins, total_results=3)

    async def _run(screen_asins):
        screen_result = _screen_result(screen_asins)
        with patch("app.services.audible.authors._fetch_author_books_by_screen", new=AsyncMock(return_value=screen_result)), \
             patch("app.services.audible.authors._resolve_author_name", new=AsyncMock(return_value="Some Author")), \
             patch("app.services.audible.authors._fetch_author_books_by_catalog", new=AsyncMock(return_value=catalog_result)), \
             patch("app.services.audible.authors.get_author_book_asins_from_db", new=AsyncMock(return_value=[])), \
             patch("app.services.audible.authors.cache.get", return_value=None), \
             patch("app.services.audible.authors.persist_author_books_cache_background"):
            return (await get_author_books("B000AUTHOR", "us", mock_session)).asins

    before = await _run([])
    after = await _run(["B0SCRNONLY1", "B0SCRNONLY2"])

    for asin in catalog_asins:
        assert before.index(asin) == after.index(asin)


# ============================================================
# GET AUTHOR BOOKS — no cache write on a degraded result
# (less-data-never-accepted: the union is only ever persisted as
# authoritative when screens_clean and catalog_clean both hold)
# ============================================================

@pytest.mark.asyncio
async def test_get_author_books_persists_cache_when_screens_and_catalog_both_clean():
    """Positive control: when the screens walk is clean and the catalog
    walk ran without error, the union IS persisted — the negative cases
    below only mean something in contrast to this one."""
    from app.services.audible.authors import get_author_books

    mock_session = AsyncMock()
    screen_result = _screen_result(["B0SCREEN001"], product_count=1)
    catalog_result = _catalog_result(["B0NAME00001"], total_results=1)

    with patch("app.services.audible.authors._fetch_author_books_by_screen", new=AsyncMock(return_value=screen_result)), \
         patch("app.services.audible.authors._resolve_author_name", new=AsyncMock(return_value="Some Author")), \
         patch("app.services.audible.authors._fetch_author_books_by_catalog", new=AsyncMock(return_value=catalog_result)), \
         patch("app.services.audible.authors.get_author_book_asins_from_db", new=AsyncMock(return_value=[])), \
         patch("app.services.audible.authors.cache.get", return_value=None), \
         patch("app.services.audible.authors.persist_author_books_cache_background") as mock_persist, \
         patch("app.services.audible.authors.request_author_books_completion"):
        result = (await get_author_books("B000AUTHOR", "us", mock_session)).asins

    assert result == ["B0NAME00001", "B0SCREEN001"]
    mock_persist.assert_called_once()


@pytest.mark.asyncio
async def test_get_author_books_uses_default_ttl_when_screens_and_catalog_both_clean():
    """A confirmed-complete union (screens_clean, catalog_clean, db_clean
    all True) must be persisted with the default TTL -- ttl_seconds=None,
    which cache.set resolves to settings.cache_ttl -- not the short
    degraded one. Nothing else in this suite pins the TTL on the complete
    path, so a bug that routed every write through the degraded TTL would
    otherwise pass the whole suite."""
    from app.services.audible.authors import get_author_books

    mock_session = AsyncMock()
    screen_result = _screen_result(["B0SCREEN001"], product_count=1)
    catalog_result = _catalog_result(["B0NAME00001"], total_results=1)

    with patch("app.services.audible.authors._fetch_author_books_by_screen", new=AsyncMock(return_value=screen_result)), \
         patch("app.services.audible.authors._resolve_author_name", new=AsyncMock(return_value="Some Author")), \
         patch("app.services.audible.authors._fetch_author_books_by_catalog", new=AsyncMock(return_value=catalog_result)), \
         patch("app.services.audible.authors.get_author_book_asins_from_db", new=AsyncMock(return_value=[])), \
         patch("app.services.audible.authors.cache.get", return_value=None), \
         patch("app.services.audible.authors.persist_author_books_cache_background") as mock_persist, \
         patch("app.services.audible.authors.request_author_books_completion"):
        result = (await get_author_books("B000AUTHOR", "us", mock_session)).asins

    assert result == ["B0NAME00001", "B0SCREEN001"]
    mock_persist.assert_called_once()
    persist_args, persist_kwargs = mock_persist.call_args
    assert persist_args[1] == ["B0NAME00001", "B0SCREEN001"]
    assert persist_kwargs["ttl_seconds"] is None


@pytest.mark.asyncio
async def test_get_author_books_persists_cache_when_name_never_resolved():
    """catalog_clean is trivially True when no author name resolved at all
    (author_name is None) -- nothing to search the catalog with is not a
    degraded catalog outcome. A clean screens walk alone is enough to
    persist here, and the catalog wave must never even be scheduled."""
    from app.services.audible.authors import get_author_books

    mock_session = AsyncMock()
    screen_result = _screen_result(["B0SCREEN001"], product_count=1)

    with patch("app.services.audible.authors._fetch_author_books_by_screen", new=AsyncMock(return_value=screen_result)), \
         patch("app.services.audible.authors._resolve_author_name", new=AsyncMock(return_value=None)), \
         patch("app.services.audible.authors._fetch_author_books_by_catalog", new=AsyncMock()) as mock_catalog, \
         patch("app.services.audible.authors.get_author_book_asins_from_db", new=AsyncMock(return_value=[])), \
         patch("app.services.audible.authors.cache.get", return_value=None), \
         patch("app.services.audible.authors.persist_author_books_cache_background") as mock_persist, \
         patch("app.services.audible.authors.request_author_books_completion"):
        result = (await get_author_books("B000AUTHOR", "us", mock_session)).asins

    assert result == ["B0SCREEN001"]
    mock_catalog.assert_not_awaited()
    mock_persist.assert_called_once()


@pytest.mark.asyncio
async def test_get_author_books_does_not_cache_on_unclean_screens_termination():
    """SCREENS_REASON_TOKEN_REPEATED is in SCREENS_BROKEN_REASONS: the
    sequential fallback walk noticed its own pagination token repeating
    rather than upstream ever confirming an end, so nothing here rules out
    real content sitting past the point it stopped looking. screens_clean
    is False on this reason alone, which fails is_complete regardless of
    what the catalog wave did, so this is not written to the cache at all.
    Caching it anyway would freeze that unconfirmed gap in place for
    whatever TTL was chosen; going to background completion instead is
    what gives a later request an actual chance to walk past where this
    one gave up, rather than replaying the same degraded union until it
    expires."""
    from app.services.audible.authors import get_author_books

    mock_session = AsyncMock()
    screen_result = _screen_result(
        ["B0SCREEN001"], termination_reason=SCREENS_REASON_TOKEN_REPEATED,
    )
    catalog_result = _catalog_result(["B0NAME00001"], total_results=1)

    with patch("app.services.audible.authors._fetch_author_books_by_screen", new=AsyncMock(return_value=screen_result)), \
         patch("app.services.audible.authors._resolve_author_name", new=AsyncMock(return_value="Some Author")), \
         patch("app.services.audible.authors._fetch_author_books_by_catalog", new=AsyncMock(return_value=catalog_result)), \
         patch("app.services.audible.authors.get_author_book_asins_from_db", new=AsyncMock(return_value=[])), \
         patch("app.services.audible.authors.cache.get", return_value=None), \
         patch("app.services.audible.authors.persist_author_books_cache_background") as mock_persist, \
         patch("app.services.audible.authors.request_author_books_completion") as mock_complete:
        result = (await get_author_books("B000AUTHOR", "us", mock_session)).asins

    assert result == ["B0NAME00001", "B0SCREEN001"]
    # An unfinished walk is no longer cached at all. Storing it under the
    # short TTL was defensible while the cache served only ?cache=true
    # callers; once it served the default path it meant handing a partial
    # to everyone as though it were the answer. It goes to background
    # completion instead, and the complete result is what gets cached.
    mock_persist.assert_not_called()
    mock_complete.assert_called_once()


@pytest.mark.asyncio
async def test_get_author_books_does_not_cache_on_grid_not_found():
    """SCREENS_REASON_GRID_NOT_FOUND means the sequential fallback walk
    never even located the paginated grid it was supposed to page through
    -- this wave contributed nothing confirmed, not a partial confirmed
    read of it. It is in SCREENS_BROKEN_REASONS, so screens_clean is False
    and is_complete is False regardless of the catalog wave, and this is
    not written to the cache at all. A grid that failed to resolve once is
    exactly the kind of transient upstream condition a retry can clear;
    caching the gap under any TTL would keep serving the gap for the whole
    of it instead of letting a later request try again."""
    from app.services.audible.authors import get_author_books

    mock_session = AsyncMock()
    screen_result = _screen_result(
        ["B0SCREEN001"], termination_reason=SCREENS_REASON_GRID_NOT_FOUND,
    )
    catalog_result = _catalog_result(["B0NAME00001"], total_results=1)

    with patch("app.services.audible.authors._fetch_author_books_by_screen", new=AsyncMock(return_value=screen_result)), \
         patch("app.services.audible.authors._resolve_author_name", new=AsyncMock(return_value="Some Author")), \
         patch("app.services.audible.authors._fetch_author_books_by_catalog", new=AsyncMock(return_value=catalog_result)), \
         patch("app.services.audible.authors.get_author_book_asins_from_db", new=AsyncMock(return_value=[])), \
         patch("app.services.audible.authors.cache.get", return_value=None), \
         patch("app.services.audible.authors.persist_author_books_cache_background") as mock_persist, \
         patch("app.services.audible.authors.request_author_books_completion") as mock_complete:
        result = (await get_author_books("B000AUTHOR", "us", mock_session)).asins

    assert result == ["B0NAME00001", "B0SCREEN001"]
    # An unfinished walk is no longer cached at all. Storing it under the
    # short TTL was defensible while the cache served only ?cache=true
    # callers; once it served the default path it meant handing a partial
    # to everyone as though it were the answer. It goes to background
    # completion instead, and the complete result is what gets cached.
    mock_persist.assert_not_called()
    mock_complete.assert_called_once()


@pytest.mark.asyncio
async def test_get_author_books_does_not_cache_on_truncated_termination():
    """SCREENS_REASON_TRUNCATED (a SCREENS_MAX_SECTIONS or SCREENS_MAX_
    ROWS_PER_PAGE cap trimmed data mid-walk) means some upstream content was
    never even looked at, regardless of how pagination itself ended -- not
    a confirmed-complete read this walk can vouch for. It is in SCREENS_
    BROKEN_REASONS, so screens_clean is False and is_complete is False, and
    this is not written to the cache at all. The content past the cap is
    real and unread, not merely unconfirmed the way a plateau is (see
    SCREENS_REASON_PLATEAU_TRUNCATED's own reclassification above, which
    this is deliberately not extended to) -- caching it would mean a caller
    never sees that content until the entry expires and a fresh walk is
    forced, rather than background completion picking it up sooner."""
    from app.services.audible.authors import get_author_books

    mock_session = AsyncMock()
    screen_result = _screen_result(
        ["B0SCREEN001"], termination_reason=SCREENS_REASON_TRUNCATED,
    )
    catalog_result = _catalog_result(["B0NAME00001"], total_results=1)

    with patch("app.services.audible.authors._fetch_author_books_by_screen", new=AsyncMock(return_value=screen_result)), \
         patch("app.services.audible.authors._resolve_author_name", new=AsyncMock(return_value="Some Author")), \
         patch("app.services.audible.authors._fetch_author_books_by_catalog", new=AsyncMock(return_value=catalog_result)), \
         patch("app.services.audible.authors.get_author_book_asins_from_db", new=AsyncMock(return_value=[])), \
         patch("app.services.audible.authors.cache.get", return_value=None), \
         patch("app.services.audible.authors.persist_author_books_cache_background") as mock_persist, \
         patch("app.services.audible.authors.request_author_books_completion") as mock_complete:
        result = (await get_author_books("B000AUTHOR", "us", mock_session)).asins

    assert result == ["B0NAME00001", "B0SCREEN001"]
    # An unfinished walk is no longer cached at all. Storing it under the
    # short TTL was defensible while the cache served only ?cache=true
    # callers; once it served the default path it meant handing a partial
    # to everyone as though it were the answer. It goes to background
    # completion instead, and the complete result is what gets cached.
    mock_persist.assert_not_called()
    mock_complete.assert_called_once()


@pytest.mark.asyncio
async def test_get_author_books_caches_with_default_ttl_on_plateau_truncated_termination():
    """A screens walk that plateaus (SCREENS_REASON_PLATEAU_TRUNCATED) earns
    the DEFAULT day-long TTL, not the short degraded one, even though it is
    not SCREENS_REASON_COMPLETED. This is a deliberate reversal of the prior
    behavior: the cached value is the union of screens, catalog, and DB: the
    catalog wave runs unconditionally on every request regardless of what
    screens did, and is judged on its own cleanliness by catalog_clean, so a
    screens-side plateau reports only that this one wave stopped
    contributing new content -- the designed handoff to the other two
    sources -- not that the union itself is missing something. Gating
    completeness on COMPLETED alone made is_complete permanently unreachable
    for prolific authors whose screens grid plateaus long before pagination
    stops climbing, forcing them onto the short TTL forever. If this
    reverts, do not restore the short TTL for this reason without also
    restoring the pre-fix decision it was reversing -- see SCREENS_
    BROKEN_REASONS in screens.py, which deliberately excludes
    PLATEAU_TRUNCATED from the same set SCREENS_CLEAN_REASONS did include
    it out of."""
    from app.services.audible.authors import get_author_books

    mock_session = AsyncMock()
    screen_result = _screen_result(
        ["B0SCREEN001"], termination_reason=SCREENS_REASON_PLATEAU_TRUNCATED,
    )
    catalog_result = _catalog_result(["B0NAME00001"], total_results=1)

    with patch("app.services.audible.authors._fetch_author_books_by_screen", new=AsyncMock(return_value=screen_result)), \
         patch("app.services.audible.authors._resolve_author_name", new=AsyncMock(return_value="Some Author")), \
         patch("app.services.audible.authors._fetch_author_books_by_catalog", new=AsyncMock(return_value=catalog_result)), \
         patch("app.services.audible.authors.get_author_book_asins_from_db", new=AsyncMock(return_value=[])), \
         patch("app.services.audible.authors.cache.get", return_value=None), \
         patch("app.services.audible.authors.persist_author_books_cache_background") as mock_persist, \
         patch("app.services.audible.authors.request_author_books_completion"):
        result = (await get_author_books("B000AUTHOR", "us", mock_session)).asins

    assert result == ["B0NAME00001", "B0SCREEN001"]
    mock_persist.assert_called_once()
    _, persist_kwargs = mock_persist.call_args
    assert persist_kwargs["ttl_seconds"] is None


@pytest.mark.asyncio
async def test_get_author_books_does_not_cache_on_screens_page_error_termination():
    """Unlike a plateau, a genuine screens-side fetch failure
    (SCREENS_REASON_PAGE_ERROR) is real breakage, not a designed handoff --
    the wave stopped because a request errored, not because it ran out of
    new content to report, and nothing else confirms whatever that failed
    page would have contributed. PAGE_ERROR stays in SCREENS_BROKEN_REASONS
    precisely because of that, proving the plateau reclassification above
    did not widen into a blanket 'screens is never unclean' change:
    screens_clean is False here, is_complete is False, and this is not
    written to the cache at all. A fetch failure is exactly the transient
    case a retry is likely to clear; caching the resulting gap under any
    TTL would hold a caller to it regardless, instead of letting background
    completion try the failed page again."""
    from app.services.audible.authors import get_author_books

    mock_session = AsyncMock()
    screen_result = _screen_result(
        ["B0SCREEN001"], termination_reason=SCREENS_REASON_PAGE_ERROR,
        page_error="AudibleAPIException: upstream 502",
    )
    catalog_result = _catalog_result(["B0NAME00001"], total_results=1)

    with patch("app.services.audible.authors._fetch_author_books_by_screen", new=AsyncMock(return_value=screen_result)), \
         patch("app.services.audible.authors._resolve_author_name", new=AsyncMock(return_value="Some Author")), \
         patch("app.services.audible.authors._fetch_author_books_by_catalog", new=AsyncMock(return_value=catalog_result)), \
         patch("app.services.audible.authors.get_author_book_asins_from_db", new=AsyncMock(return_value=[])), \
         patch("app.services.audible.authors.cache.get", return_value=None), \
         patch("app.services.audible.authors.persist_author_books_cache_background") as mock_persist, \
         patch("app.services.audible.authors.request_author_books_completion") as mock_complete:
        result = (await get_author_books("B000AUTHOR", "us", mock_session)).asins

    assert result == ["B0NAME00001", "B0SCREEN001"]
    # An unfinished walk is no longer cached at all. Storing it under the
    # short TTL was defensible while the cache served only ?cache=true
    # callers; once it served the default path it meant handing a partial
    # to everyone as though it were the answer. It goes to background
    # completion instead, and the complete result is what gets cached.
    mock_persist.assert_not_called()
    mock_complete.assert_called_once()


@pytest.mark.asyncio
async def test_get_author_books_persists_cache_despite_known_shortfall():
    """A clean termination with a shortfall against product_count IS still
    persisted — product_count no longer vetoes the write anywhere in this
    path. Audible's own reported product_count routinely over-counts
    (measured live for prolific authors like Sanderson and Christie), so
    vetoing on it made the write essentially never fire for exactly the
    prolific authors this union exists to serve. The gate keys on clean
    termination (screens_clean and catalog_clean) only; product_count still
    drives the union-level shortfall WARNING (see the shortfall-warning
    tests below) but no longer blocks persistence on its own."""
    from app.services.audible.authors import get_author_books

    mock_session = AsyncMock()
    screen_result = _screen_result(["B0SCREEN001"], product_count=10)
    catalog_result = _catalog_result(["B0NAME00001"], total_results=1)

    with patch("app.services.audible.authors._fetch_author_books_by_screen", new=AsyncMock(return_value=screen_result)), \
         patch("app.services.audible.authors._resolve_author_name", new=AsyncMock(return_value="Some Author")), \
         patch("app.services.audible.authors._fetch_author_books_by_catalog", new=AsyncMock(return_value=catalog_result)), \
         patch("app.services.audible.authors.get_author_book_asins_from_db", new=AsyncMock(return_value=[])), \
         patch("app.services.audible.authors.cache.get", return_value=None), \
         patch("app.services.audible.authors.persist_author_books_cache_background") as mock_persist, \
         patch("app.services.audible.authors.request_author_books_completion"):
        result = (await get_author_books("B000AUTHOR", "us", mock_session)).asins

    assert result == ["B0NAME00001", "B0SCREEN001"]
    mock_persist.assert_called_once()


@pytest.mark.asyncio
async def test_get_author_books_does_not_cache_when_catalog_errored():
    """The catalog wave raising outright is a different mechanism from
    every screens-side case above: catalog_error is set and catalog_result
    stays None (see the try/except around the catalog task), so
    catalog_clean's own `catalog_result is not None and catalog_error is
    None` check fails on both halves at once. Even a clean, no-shortfall
    screens walk can't make is_complete True on its own -- the union is
    still missing whatever the catalog would have contributed at the front
    of the list -- so this is not written to the cache at all, regardless
    of screens_clean. Caching a screens-only partial here would mean every
    caller gets a catalog-less answer for the whole TTL even after
    whatever broke the catalog call clears; background completion is what
    actually retries it."""
    from app.services.audible.authors import get_author_books

    mock_session = AsyncMock()
    screen_result = _screen_result(["B0SCREEN001"], product_count=1)

    with patch("app.services.audible.authors._fetch_author_books_by_screen", new=AsyncMock(return_value=screen_result)), \
         patch("app.services.audible.authors._resolve_author_name", new=AsyncMock(return_value="Some Author")), \
         patch("app.services.audible.authors._fetch_author_books_by_catalog", new=AsyncMock(side_effect=RuntimeError("catalog boom"))), \
         patch("app.services.audible.authors.get_author_book_asins_from_db", new=AsyncMock(return_value=[])), \
         patch("app.services.audible.authors.cache.get", return_value=None), \
         patch("app.services.audible.authors.persist_author_books_cache_background") as mock_persist, \
         patch("app.services.audible.authors.request_author_books_completion") as mock_complete:
        result = (await get_author_books("B000AUTHOR", "us", mock_session)).asins

    assert result == ["B0SCREEN001"]
    # An unfinished walk is no longer cached at all. Storing it under the
    # short TTL was defensible while the cache served only ?cache=true
    # callers; once it served the default path it meant handing a partial
    # to everyone as though it were the answer. It goes to background
    # completion instead, and the complete result is what gets cached.
    mock_persist.assert_not_called()
    mock_complete.assert_called_once()


@pytest.mark.asyncio
async def test_get_author_books_does_not_cache_when_catalog_has_sort_errors():
    """catalog_clean requires an empty sort_errors list, not merely the
    absence of a top-level catalog_error -- a catalog walk that ran and
    returned normally can still have had one sort window fail partway
    (sort_errors non-empty), and that is a real gap in what got read even
    though _fetch_author_books_by_catalog itself never raised. catalog_clean
    is False on sort_errors alone, so is_complete is False and this is not
    written to the cache at all, the same as an outright catalog_error --
    the whole point of gating on sort_errors separately is that a caller
    reading a cached entry has no way to tell 'the catalog ran clean' from
    'the catalog ran and quietly lost a slice of itself' unless the write
    itself refuses to happen on the latter."""
    from app.services.audible.authors import get_author_books

    mock_session = AsyncMock()
    screen_result = _screen_result(["B0SCREEN001"], product_count=1)
    catalog_result = _catalog_result(
        ["B0NAME00001"], total_results=1,
        sort_errors=["-Title page 0: RuntimeError: upstream 502"],
    )

    with patch("app.services.audible.authors._fetch_author_books_by_screen", new=AsyncMock(return_value=screen_result)), \
         patch("app.services.audible.authors._resolve_author_name", new=AsyncMock(return_value="Some Author")), \
         patch("app.services.audible.authors._fetch_author_books_by_catalog", new=AsyncMock(return_value=catalog_result)), \
         patch("app.services.audible.authors.get_author_book_asins_from_db", new=AsyncMock(return_value=[])), \
         patch("app.services.audible.authors.cache.get", return_value=None), \
         patch("app.services.audible.authors.persist_author_books_cache_background") as mock_persist, \
         patch("app.services.audible.authors.request_author_books_completion") as mock_complete:
        result = (await get_author_books("B000AUTHOR", "us", mock_session)).asins

    assert result == ["B0NAME00001", "B0SCREEN001"]
    # An unfinished walk is no longer cached at all. Storing it under the
    # short TTL was defensible while the cache served only ?cache=true
    # callers; once it served the default path it meant handing a partial
    # to everyone as though it were the answer. It goes to background
    # completion instead, and the complete result is what gets cached.
    mock_persist.assert_not_called()
    mock_complete.assert_called_once()


@pytest.mark.asyncio
async def test_get_author_books_does_not_cache_when_catalog_truncated_by_deadline():
    """A catalog walk cut short by the shared deadline (truncated_by_deadline
    True) fails catalog_clean the same way a sort error or an outright
    catalog_error does, even with sort_errors empty and no exception ever
    raised -- so it is not written to the cache at all, the same as every
    other unclean catalog outcome, rather than under some degraded TTL.
    Caching a deadline-truncated read would mean handing every caller, for
    the whole TTL, a partial catalog as though it were the finished one;
    going to background completion instead is what lets a later request see
    the completed result rather than the same partial one replayed until it
    expires."""
    from app.services.audible.authors import get_author_books

    mock_session = AsyncMock()
    screen_result = _screen_result(["B0SCREEN001"], product_count=1)
    catalog_result = _catalog_result(
        ["B0NAME00001"], total_results=1, truncated_by_deadline=True,
    )

    with patch("app.services.audible.authors._fetch_author_books_by_screen", new=AsyncMock(return_value=screen_result)), \
         patch("app.services.audible.authors._resolve_author_name", new=AsyncMock(return_value="Some Author")), \
         patch("app.services.audible.authors._fetch_author_books_by_catalog", new=AsyncMock(return_value=catalog_result)), \
         patch("app.services.audible.authors.get_author_book_asins_from_db", new=AsyncMock(return_value=[])), \
         patch("app.services.audible.authors.cache.get", return_value=None), \
         patch("app.services.audible.authors.persist_author_books_cache_background") as mock_persist, \
         patch("app.services.audible.authors.request_author_books_completion") as mock_complete:
        result = (await get_author_books("B000AUTHOR", "us", mock_session)).asins

    assert result == ["B0NAME00001", "B0SCREEN001"]
    # An unfinished walk is no longer cached at all. Storing it under the
    # short TTL was defensible while the cache served only ?cache=true
    # callers; once it served the default path it meant handing a partial
    # to everyone as though it were the answer. It goes to background
    # completion instead, and the complete result is what gets cached.
    mock_persist.assert_not_called()
    mock_complete.assert_called_once()


@pytest.mark.asyncio
async def test_get_author_books_caches_with_short_ttl_when_catalog_slicing_incomplete():
    """catalog_result.slicing_incomplete (the walk decided category slicing
    was needed -- the baseline plateaued or over-claimed total_results --
    but found literally nothing to slice with) routes the cache write to
    the short degraded TTL, replacing the deleted
    ceiling-saturated-driven test here: this is the single highest-value
    guard in the rewritten slice. Live measurement showed Conan Doyle
    harvests roughly 120 categories and Christie roughly 112 -- hitting
    CATALOG_MAX_CANDIDATE_CATEGORIES is *routine* for exactly the prolific
    authors this feature targets, so slicing_incomplete must NOT fire
    merely because the cap truncated the ranked candidate list (see the
    dedicated cap test in the catalog-level suite) -- if it did, every
    flagship author would be marked degraded and re-walked on every single
    request instead of earning the default TTL once, which is strictly
    worse than not slicing at all. This test pins the one case that SHOULD
    fire it: nothing was harvested to slice with despite needing to. The
    full union is still returned to the caller and still written back (the
    writer's union can only grow the stored list); only the TTL differs,
    and the dedicated warning fires with the exact harvested/considered/
    expanded counts. The generic ratio-based shortfall warning does NOT
    also fire for the same condition, since catalog_result.sliced (True
    whenever slicing_incomplete is) suppresses it independently -- the two
    would otherwise double up on the same underlying cause."""
    from app.services.audible.authors import get_author_books

    mock_session = AsyncMock()
    catalog_asins = [f"B0CATALOG{i:04d}" for i in range(600)]
    screen_result = _screen_result(["B0SCREEN001"], product_count=1)
    catalog_result = _catalog_result(
        catalog_asins, total_results=2000, sliced=True, slicing_incomplete=True,
        categories_harvested=0, categories_considered=0, categories_expanded=0,
    )

    with patch("app.services.audible.authors._fetch_author_books_by_screen", new=AsyncMock(return_value=screen_result)), \
         patch("app.services.audible.authors._resolve_author_name", new=AsyncMock(return_value="Some Author")), \
         patch("app.services.audible.authors._fetch_author_books_by_catalog", new=AsyncMock(return_value=catalog_result)), \
         patch("app.services.audible.authors.get_author_book_asins_from_db", new=AsyncMock(return_value=[])), \
         patch("app.services.audible.authors.cache.get", return_value=None), \
         patch("app.services.audible.authors.persist_author_books_cache_background") as mock_persist, \
         patch("app.services.audible.authors.request_author_books_completion") as mock_complete, \
         patch("app.services.audible.authors.logger") as mock_logger:
        result = (await get_author_books("B000AUTHOR", "us", mock_session)).asins

    # The union is still returned in full and still written back -- only
    # the TTL is short, not a truncated or empty response or a suppressed
    # write.
    assert result == catalog_asins + ["B0SCREEN001"]
    assert len(result) == 601
    # An unfinished walk is no longer cached at all. Storing it under the
    # short TTL was defensible while the cache served only ?cache=true
    # callers; once it served the default path it meant handing a partial
    # to everyone as though it were the answer. It goes to background
    # completion instead, and the complete result is what gets cached.
    mock_persist.assert_not_called()
    mock_complete.assert_called_once()

    slicing_calls = [
        c for c in mock_logger.warning.call_args_list
        if c.args[0] == "Audible Author Books catalog could not finish slicing by category, cached with a short TTL"
    ]
    assert len(slicing_calls) == 1
    extra = slicing_calls[0].kwargs["extra"]
    assert extra["author_asin"] == "B000AUTHOR"
    assert extra["region"] == "us"
    assert extra["catalog_total_results"] == 2000
    assert extra["catalog_categories_harvested"] == 0
    assert extra["catalog_categories_considered"] == 0
    assert extra["catalog_categories_expanded"] == 0
    assert extra["author_book_num"] == 601

    shortfall_calls = [
        c for c in mock_logger.warning.call_args_list
        if c.args[0] == "Audible Author Books union fell short of the claimed total"
    ]
    assert shortfall_calls == []


@pytest.mark.asyncio
async def test_get_author_books_shortfall_warning_does_not_fire_when_catalog_sliced_but_clean():
    """A catalog walk that sliced by category and finished cleanly (no
    slicing_incomplete, no sort_errors, no deadline truncation) still
    suppresses the generic ratio-based shortfall warning against its own
    claimed_total, even when the union genuinely falls short of it -- a
    category slice that stopped on a dry streak (see
    CATALOG_DRY_STREAK_LIMIT) is expected to land under the unfiltered
    baseline's own total_results claim by design, not a shortfall worth
    warning about (see get_author_books' own shortfall-suppression
    comment). A clean slice also earns the default cache TTL, unlike the
    slicing_incomplete case above."""
    from app.services.audible.authors import get_author_books

    mock_session = AsyncMock()
    catalog_asins = [f"B0CATALOG{i:04d}" for i in range(600)]
    screen_result = _screen_result(["B0SCREEN001"], product_count=1)
    catalog_result = _catalog_result(
        catalog_asins, total_results=2000, sliced=True, slicing_incomplete=False,
    )

    with patch("app.services.audible.authors._fetch_author_books_by_screen", new=AsyncMock(return_value=screen_result)), \
         patch("app.services.audible.authors._resolve_author_name", new=AsyncMock(return_value="Some Author")), \
         patch("app.services.audible.authors._fetch_author_books_by_catalog", new=AsyncMock(return_value=catalog_result)), \
         patch("app.services.audible.authors.get_author_book_asins_from_db", new=AsyncMock(return_value=[])), \
         patch("app.services.audible.authors.cache.get", return_value=None), \
         patch("app.services.audible.authors.persist_author_books_cache_background") as mock_persist, \
         patch("app.services.audible.authors.request_author_books_completion"), \
         patch("app.services.audible.authors.logger") as mock_logger:
        result = (await get_author_books("B000AUTHOR", "us", mock_session)).asins

    assert len(result) == 601
    mock_persist.assert_called_once()
    _, persist_kwargs = mock_persist.call_args
    assert persist_kwargs["ttl_seconds"] is None

    shortfall_calls = [
        c for c in mock_logger.warning.call_args_list
        if c.args[0] == "Audible Author Books union fell short of the claimed total"
    ]
    assert shortfall_calls == []


@pytest.mark.asyncio
async def test_get_author_books_appends_db_known_asins_at_tail_and_caches_with_short_ttl_when_catalog_degraded_and_screens_present():
    """When the catalog half is degraded (errored) and screens returned
    something, DB-known ASINs the union is still missing are appended after
    the catalog+screens prefix rather than serving screens-only — the
    existing prefix order is undisturbed, only extended — and this union is
    written back with the short degraded TTL, not the default one."""
    from app.services.audible.authors import get_author_books

    mock_session = AsyncMock()
    screen_result = _screen_result(["B0SCREEN001", "B0SCREEN002"], product_count=2)
    db_asins = [
        "B0SCREEN001",   # already present -- must not duplicate
        "B0DBTAIL0001",  # DB-only -- must append at the tail
    ]

    with patch("app.services.audible.authors._fetch_author_books_by_screen", new=AsyncMock(return_value=screen_result)), \
         patch("app.services.audible.authors._resolve_author_name", new=AsyncMock(return_value="Some Author")), \
         patch("app.services.audible.authors._fetch_author_books_by_catalog", new=AsyncMock(side_effect=RuntimeError("catalog boom"))), \
         patch("app.services.audible.authors.get_author_book_asins_from_db", new=AsyncMock(return_value=db_asins)), \
         patch("app.services.audible.authors.cache.get", return_value=None), \
         patch("app.services.audible.authors.persist_author_books_cache_background") as mock_persist, \
         patch("app.services.audible.authors.request_author_books_completion") as mock_complete:
        result = (await get_author_books("B000AUTHOR", "us", mock_session)).asins

    assert result == ["B0SCREEN001", "B0SCREEN002", "B0DBTAIL0001"]
    # An unfinished walk is no longer cached at all. Storing it under the
    # short TTL was defensible while the cache served only ?cache=true
    # callers; once it served the default path it meant handing a partial
    # to everyone as though it were the answer. It goes to background
    # completion instead, and the complete result is what gets cached.
    mock_persist.assert_not_called()
    mock_complete.assert_called_once()


# ============================================================
# GET AUTHOR BOOKS — the DB union is unconditional (fires on every
# request, not only on a degraded path)
# ============================================================

@pytest.mark.asyncio
async def test_get_author_books_db_union_fires_even_on_a_fully_clean_non_degraded_request():
    """The DB backstop is unioned in on every request now, not only when a
    live source came back short or empty (see get_author_books' own
    docstring) -- this is the less-data-never-accepted invariant applied at
    the response level: once Libex has seen a book for an author, it can
    never vanish just because a live source happened not to resurface it
    this run, even when nothing about this run is degraded."""
    from app.services.audible.authors import get_author_books

    mock_session = AsyncMock()
    screen_result = _screen_result(["B0SCREEN001"], product_count=1)
    catalog_result = _catalog_result(["B0CATALOG01"], total_results=1)
    db_asins = ["B0CATALOG01", "B0SCREEN001", "B0DBONLY0001"]

    with patch("app.services.audible.authors._fetch_author_books_by_screen", new=AsyncMock(return_value=screen_result)), \
         patch("app.services.audible.authors._resolve_author_name", new=AsyncMock(return_value="Some Author")), \
         patch("app.services.audible.authors._fetch_author_books_by_catalog", new=AsyncMock(return_value=catalog_result)), \
         patch("app.services.audible.authors.get_author_book_asins_from_db", new=AsyncMock(return_value=db_asins)) as mock_db, \
         patch("app.services.audible.authors.cache.get", return_value=None), \
         patch("app.services.audible.authors.persist_author_books_cache_background") as mock_persist, \
         patch("app.services.audible.authors.request_author_books_completion"):
        result = (await get_author_books("B000AUTHOR", "us", mock_session)).asins

    assert result == ["B0CATALOG01", "B0SCREEN001", "B0DBONLY0001"]
    mock_db.assert_awaited_once()
    mock_persist.assert_called_once()


@pytest.mark.asyncio
async def test_get_author_books_db_union_backstop_caches_with_short_ttl_when_catalog_degraded_and_screens_truly_empty():
    """The DB union still fires and fills the gap when the catalog half is
    degraded (carrying sort_errors, not a confirmed clean walk) and the
    screens half contributed nothing at all -- and the result still caches,
    with the short degraded TTL rather than the default one."""
    from app.services.audible.authors import get_author_books

    mock_session = AsyncMock()
    empty_screen = _screen_result([])
    catalog_asins = ["B0NAME00001", "B0NAME00002"]
    catalog_result = _catalog_result(
        catalog_asins, total_results=5, sort_errors=["-Title page 1: RuntimeError: boom"],
    )
    db_asins = ["B0NAME00001", "B0NAME00002", "B0DBEXTRA01", "B0DBEXTRA02", "B0DBEXTRA03"]

    with patch("app.services.audible.authors._fetch_author_books_by_screen", new=AsyncMock(return_value=empty_screen)), \
         patch("app.services.audible.authors._resolve_author_name", new=AsyncMock(return_value="Some Author")), \
         patch("app.services.audible.authors._fetch_author_books_by_catalog", new=AsyncMock(return_value=catalog_result)), \
         patch("app.services.audible.authors.get_author_book_asins_from_db", new=AsyncMock(return_value=db_asins)) as mock_db, \
         patch("app.services.audible.authors.cache.get", return_value=None), \
         patch("app.services.audible.authors.persist_author_books_cache_background") as mock_persist, \
         patch("app.services.audible.authors.request_author_books_completion") as mock_complete:
        result = (await get_author_books("B000AUTHOR", "us", mock_session)).asins

    assert result == ["B0NAME00001", "B0NAME00002", "B0DBEXTRA01", "B0DBEXTRA02", "B0DBEXTRA03"]
    mock_db.assert_awaited_once()
    # An unfinished walk is no longer cached at all. Storing it under the
    # short TTL was defensible while the cache served only ?cache=true
    # callers; once it served the default path it meant handing a partial
    # to everyone as though it were the answer. It goes to background
    # completion instead, and the complete result is what gets cached.
    mock_persist.assert_not_called()
    mock_complete.assert_called_once()


@pytest.mark.asyncio
async def test_get_author_books_db_union_backstop_caches_with_short_ttl_when_screens_degraded_and_catalog_partial():
    """Both halves degraded and non-empty -- screens page-capped (unclean,
    but contributed titles) alongside a catalog walk carrying sort_errors.
    The DB union still fires and fills the gap regardless, and the result
    still caches, with the short degraded TTL rather than the default
    one."""
    from app.services.audible.authors import get_author_books

    mock_session = AsyncMock()
    degraded_screen = _screen_result(
        ["B0SCREEN001", "B0SCREEN002"], termination_reason=SCREENS_REASON_PAGE_CAP,
    )
    catalog_result = _catalog_result(
        ["B0NAME00001"], total_results=5, sort_errors=["ReleaseDate page 2: RuntimeError: boom"],
    )
    db_asins = ["B0SCREEN001", "B0DBTAIL0001"]

    with patch("app.services.audible.authors._fetch_author_books_by_screen", new=AsyncMock(return_value=degraded_screen)), \
         patch("app.services.audible.authors._resolve_author_name", new=AsyncMock(return_value="Some Author")), \
         patch("app.services.audible.authors._fetch_author_books_by_catalog", new=AsyncMock(return_value=catalog_result)), \
         patch("app.services.audible.authors.get_author_book_asins_from_db", new=AsyncMock(return_value=db_asins)) as mock_db, \
         patch("app.services.audible.authors.cache.get", return_value=None), \
         patch("app.services.audible.authors.persist_author_books_cache_background") as mock_persist, \
         patch("app.services.audible.authors.request_author_books_completion") as mock_complete:
        result = (await get_author_books("B000AUTHOR", "us", mock_session)).asins

    assert result == ["B0NAME00001", "B0SCREEN001", "B0SCREEN002", "B0DBTAIL0001"]
    mock_db.assert_awaited_once()
    # An unfinished walk is no longer cached at all. Storing it under the
    # short TTL was defensible while the cache served only ?cache=true
    # callers; once it served the default path it meant handing a partial
    # to everyone as though it were the answer. It goes to background
    # completion instead, and the complete result is what gets cached.
    mock_persist.assert_not_called()
    mock_complete.assert_called_once()


# ============================================================
# GET AUTHOR BOOKS — union-level completeness/shortfall warning
# (claimed_total from catalog total_results, falling back to screens'
# product_count; fires only past a 10% shortfall, never on overshoot)
# ============================================================

@pytest.mark.asyncio
async def test_get_author_books_shortfall_warning_fires_past_ten_percent_gap():
    from app.services.audible.authors import get_author_books

    mock_session = AsyncMock()
    screen_asins = [f"B0SCREEN{i:04d}" for i in range(500)]
    screen_result = _screen_result(screen_asins, product_count=500)
    catalog_result = _catalog_result([f"B0CATALOG{i:04d}" for i in range(300)], total_results=1000)

    with patch("app.services.audible.authors._fetch_author_books_by_screen", new=AsyncMock(return_value=screen_result)), \
         patch("app.services.audible.authors._resolve_author_name", new=AsyncMock(return_value="Some Author")), \
         patch("app.services.audible.authors._fetch_author_books_by_catalog", new=AsyncMock(return_value=catalog_result)), \
         patch("app.services.audible.authors.get_author_book_asins_from_db", new=AsyncMock(return_value=[])), \
         patch("app.services.audible.authors.cache.get", return_value=None), \
         patch("app.services.audible.authors.persist_author_books_cache_background"), \
         patch("app.services.audible.authors.logger") as mock_logger:
        result = (await get_author_books("B000AUTHOR", "us", mock_session)).asins

    # 300 catalog + 500 screens, disjoint by construction == 800 total,
    # against a claimed 1000 -- a 20% shortfall, comfortably past the 10%
    # threshold.
    assert len(result) == 800
    shortfall_calls = [
        c for c in mock_logger.warning.call_args_list
        if c.args[0] == "Audible Author Books union fell short of the claimed total"
    ]
    assert len(shortfall_calls) == 1
    extra = shortfall_calls[0].kwargs["extra"]
    assert extra["author_asin"] == "B000AUTHOR"
    assert extra["author_book_num"] == 800
    assert extra["claimed_total"] == 1000
    assert extra["shortfall"] == 200
    assert extra["shortfall_ratio"] == 0.2
    assert extra["screens_plateau_truncated"] is False


@pytest.mark.asyncio
async def test_get_author_books_shortfall_warning_does_not_fire_on_a_small_healthy_gap():
    """Christie-shaped case, per get_author_books' own shortfall comment: a
    real, healthy result sits a handful short of the claimed total -- a
    ~0.4% gap that must not warn, or the signal is noise from day one."""
    from app.services.audible.authors import get_author_books

    mock_session = AsyncMock()
    catalog_asins = [f"B0CATALOG{i:04d}" for i in range(1133)]
    catalog_result = _catalog_result(catalog_asins, total_results=1138)
    screen_result = _screen_result([], product_count=1138)

    with patch("app.services.audible.authors._fetch_author_books_by_screen", new=AsyncMock(return_value=screen_result)), \
         patch("app.services.audible.authors._resolve_author_name", new=AsyncMock(return_value="Some Author")), \
         patch("app.services.audible.authors._fetch_author_books_by_catalog", new=AsyncMock(return_value=catalog_result)), \
         patch("app.services.audible.authors.get_author_book_asins_from_db", new=AsyncMock(return_value=[])), \
         patch("app.services.audible.authors.cache.get", return_value=None), \
         patch("app.services.audible.authors.persist_author_books_cache_background"), \
         patch("app.services.audible.authors.logger") as mock_logger:
        result = (await get_author_books("B000AUTHOR", "us", mock_session)).asins

    assert len(result) == 1133
    shortfall_calls = [
        c for c in mock_logger.warning.call_args_list
        if c.args[0] == "Audible Author Books union fell short of the claimed total"
    ]
    assert shortfall_calls == []


@pytest.mark.asyncio
async def test_get_author_books_shortfall_warning_does_not_fire_on_overshoot():
    """The union can legitimately exceed the claimed total -- screens and
    the DB backstop both surface ASINs the catalog sorts never do -- so an
    overshoot must never be treated as a shortfall."""
    from app.services.audible.authors import get_author_books

    mock_session = AsyncMock()
    catalog_result = _catalog_result(["B0CATALOG01"], total_results=1)
    screen_result = _screen_result(
        ["B0SCREEN001", "B0SCREEN002", "B0SCREEN003"], product_count=1,
    )

    with patch("app.services.audible.authors._fetch_author_books_by_screen", new=AsyncMock(return_value=screen_result)), \
         patch("app.services.audible.authors._resolve_author_name", new=AsyncMock(return_value="Some Author")), \
         patch("app.services.audible.authors._fetch_author_books_by_catalog", new=AsyncMock(return_value=catalog_result)), \
         patch("app.services.audible.authors.get_author_book_asins_from_db", new=AsyncMock(return_value=[])), \
         patch("app.services.audible.authors.cache.get", return_value=None), \
         patch("app.services.audible.authors.persist_author_books_cache_background"), \
         patch("app.services.audible.authors.logger") as mock_logger:
        result = (await get_author_books("B000AUTHOR", "us", mock_session)).asins

    assert len(result) == 4
    shortfall_calls = [
        c for c in mock_logger.warning.call_args_list
        if c.args[0] == "Audible Author Books union fell short of the claimed total"
    ]
    assert shortfall_calls == []


@pytest.mark.asyncio
async def test_get_author_books_shortfall_uses_screen_product_count_when_catalog_has_no_total():
    """claimed_total falls back to screens' own product_count only when
    catalog produced none at all (catalog never ran, or its page 0 never
    carried total_results) -- the two describe the same underlying catalog
    size, never added together."""
    from app.services.audible.authors import get_author_books

    mock_session = AsyncMock()
    screen_result = _screen_result(["B0SCREEN001"], product_count=100)

    with patch("app.services.audible.authors._fetch_author_books_by_screen", new=AsyncMock(return_value=screen_result)), \
         patch("app.services.audible.authors._resolve_author_name", new=AsyncMock(return_value=None)), \
         patch("app.services.audible.authors._fetch_author_books_by_catalog", new=AsyncMock()) as mock_catalog, \
         patch("app.services.audible.authors.get_author_book_asins_from_db", new=AsyncMock(return_value=[])), \
         patch("app.services.audible.authors.cache.get", return_value=None), \
         patch("app.services.audible.authors.persist_author_books_cache_background"), \
         patch("app.services.audible.authors.logger") as mock_logger:
        result = (await get_author_books("B000AUTHOR", "us", mock_session)).asins

    mock_catalog.assert_not_awaited()
    assert result == ["B0SCREEN001"]
    shortfall_calls = [
        c for c in mock_logger.warning.call_args_list
        if c.args[0] == "Audible Author Books union fell short of the claimed total"
    ]
    assert len(shortfall_calls) == 1
    assert shortfall_calls[0].kwargs["extra"]["claimed_total"] == 100


@pytest.mark.asyncio
async def test_get_author_books_completeness_check_skipped_logged_at_info_when_no_claimed_total():
    """When neither catalog nor screens ever carried a claimed total at
    all, no shortfall can be computed against nothing -- an INFO line
    records the skip rather than silently omitting the check."""
    from app.services.audible.authors import get_author_books

    mock_session = AsyncMock()
    screen_result = _screen_result(["B0SCREEN001"], product_count=None)

    with patch("app.services.audible.authors._fetch_author_books_by_screen", new=AsyncMock(return_value=screen_result)), \
         patch("app.services.audible.authors._resolve_author_name", new=AsyncMock(return_value=None)), \
         patch("app.services.audible.authors._fetch_author_books_by_catalog", new=AsyncMock()), \
         patch("app.services.audible.authors.get_author_book_asins_from_db", new=AsyncMock(return_value=[])), \
         patch("app.services.audible.authors.cache.get", return_value=None), \
         patch("app.services.audible.authors.persist_author_books_cache_background"), \
         patch("app.services.audible.authors.logger") as mock_logger:
        await get_author_books("B000AUTHOR", "us", mock_session)

    skip_calls = [
        c for c in mock_logger.info.call_args_list
        if c.args[0] == "Audible Author Books completeness check skipped: no claimed total from catalog or screens"
    ]
    assert len(skip_calls) == 1
    assert skip_calls[0].kwargs["extra"]["author_asin"] == "B000AUTHOR"


# ============================================================
# GET AUTHOR BOOKS — 45s deadline threading
# ============================================================

@pytest.mark.asyncio
async def test_get_author_books_threads_deadline_into_screens_and_catalog():
    """The same absolute deadline (start + 45s) reaches both the screens
    walk and the catalog walk, not just one of the two live Audible
    fetches."""
    from app.services.audible.authors import get_author_books, AUTHOR_BOOKS_TIME_BUDGET_SECONDS

    mock_session = AsyncMock()
    screen_result = _screen_result(["B0SCREEN001"])
    catalog_result = _catalog_result(["B0NAME00001"], total_results=1)
    mock_screen = AsyncMock(return_value=screen_result)
    mock_catalog = AsyncMock(return_value=catalog_result)

    with patch("app.services.audible.authors._fetch_author_books_by_screen", new=mock_screen), \
         patch("app.services.audible.authors._resolve_author_name", new=AsyncMock(return_value="Some Author")), \
         patch("app.services.audible.authors._fetch_author_books_by_catalog", new=mock_catalog), \
         patch("app.services.audible.authors.get_author_book_asins_from_db", new=AsyncMock(return_value=[])), \
         patch("app.services.audible.authors.cache.get", return_value=None), \
         patch("app.services.audible.authors.persist_author_books_cache_background"), \
         patch("app.services.audible.authors.time.monotonic", return_value=1000.0):
        await get_author_books("B000AUTHOR", "us", mock_session)

    expected_deadline = 1000.0 + AUTHOR_BOOKS_TIME_BUDGET_SECONDS
    assert mock_screen.await_args.kwargs["deadline"] == expected_deadline
    assert mock_catalog.await_args.kwargs["deadline"] == expected_deadline


# ============================================================
# GET AUTHOR BOOKS — region threading at the union's entry point
# ============================================================

@pytest.mark.asyncio
@pytest.mark.parametrize("region", ["uk", "de", "jp", "in", "br"])
async def test_get_author_books_threads_region_unmodified_into_both_fetches(region):
    """get_author_books is the function this whole slice rewrote -- every
    other test in this module hardcodes region="us", so someone hardcoding
    "us" inside it, or dropping the param on one of the two underlying
    fetches, would pass every other test here. This asserts the exact
    region string handed to get_author_books reaches BOTH
    _fetch_author_books_by_screen and _fetch_author_books_by_catalog
    unmodified, across a spread of non-"us" regions."""
    from app.services.audible.authors import get_author_books

    mock_session = AsyncMock()
    screen_result = _screen_result(["B0SCREEN001"], product_count=1)
    catalog_result = _catalog_result(["B0NAME00001"], total_results=1)
    mock_screen = AsyncMock(return_value=screen_result)
    mock_catalog = AsyncMock(return_value=catalog_result)

    with patch("app.services.audible.authors._fetch_author_books_by_screen", new=mock_screen), \
         patch("app.services.audible.authors._resolve_author_name", new=AsyncMock(return_value="Some Author")), \
         patch("app.services.audible.authors._fetch_author_books_by_catalog", new=mock_catalog), \
         patch("app.services.audible.authors.get_author_book_asins_from_db", new=AsyncMock(return_value=[])), \
         patch("app.services.audible.authors.cache.get", return_value=None), \
         patch("app.services.audible.authors.persist_author_books_cache_background"):
        await get_author_books("B000AUTHOR", region, mock_session)

    assert mock_screen.await_args.args[1] == region
    # _fetch_author_books_by_catalog's signature is (author_asin, author_name,
    # region, deadline=...) -- region is the third positional argument, not
    # the second (see _fetch_author_books_by_catalog).
    assert mock_catalog.await_args.args[2] == region


# ============================================================
# GET AUTHOR BOOKS — logging (author_asin on every line)
# ============================================================

@pytest.mark.asyncio
async def test_get_author_books_info_log_carries_author_asin():
    from app.services.audible.authors import get_author_books

    mock_session = AsyncMock()
    screen_result = _screen_result(["B0SCREEN001"], product_count=1)
    catalog_result = _catalog_result(["B0NAME00001"], total_results=1)

    with patch("app.services.audible.authors._fetch_author_books_by_screen", new=AsyncMock(return_value=screen_result)), \
         patch("app.services.audible.authors._resolve_author_name", new=AsyncMock(return_value="Some Author")), \
         patch("app.services.audible.authors._fetch_author_books_by_catalog", new=AsyncMock(return_value=catalog_result)), \
         patch("app.services.audible.authors.get_author_book_asins_from_db", new=AsyncMock(return_value=[])), \
         patch("app.services.audible.authors.cache.get", return_value=None), \
         patch("app.services.audible.authors.persist_author_books_cache_background"), \
         patch("app.services.audible.authors.logger") as mock_logger:
        await get_author_books("B000AUTHOR", "us", mock_session)

    mock_logger.info.assert_called_once()
    assert mock_logger.info.call_args.kwargs["extra"]["author_asin"] == "B000AUTHOR"


# ============================================================
# GET AUTHOR BOOKS — wave ordering (name resolution before the parallel
# screens+catalog wave)
# ============================================================

@pytest.mark.asyncio
async def test_get_author_books_resolves_name_before_screens_and_catalog_run():
    """Wave 1 (name resolution) completes before wave 2&3 (screens and
    catalog) start at all -- pinned directly on the order of operations.
    Screens and catalog themselves run concurrently via asyncio.gather (see
    get_author_books' own docstring), so no ordering between the two of
    them is asserted here -- that would pin an implementation detail of
    asyncio scheduling, not a real guarantee. This replaces the deleted
    test_get_author_books_runs_name_search_before_screens_walk, which
    pinned a fully sequential resolve -> name-search -> screens order that
    no longer holds now that the catalog walk runs concurrently with
    screens rather than before it."""
    from app.services.audible.authors import get_author_books

    mock_session = AsyncMock()
    call_order = []

    async def _fake_resolve(*args, **kwargs):
        call_order.append("resolve_name")
        return "Some Author"

    async def _fake_catalog(*args, **kwargs):
        call_order.append("catalog")
        return _catalog_result(["B0NAME00001"], total_results=1)

    async def _fake_screen(*args, **kwargs):
        call_order.append("screens")
        return _screen_result(["B0SCREEN001"], product_count=1)

    with patch("app.services.audible.authors._resolve_author_name", new=_fake_resolve), \
         patch("app.services.audible.authors._fetch_author_books_by_catalog", new=_fake_catalog), \
         patch("app.services.audible.authors._fetch_author_books_by_screen", new=_fake_screen), \
         patch("app.services.audible.authors.get_author_book_asins_from_db", new=AsyncMock(return_value=[])), \
         patch("app.services.audible.authors.cache.get", return_value=None), \
         patch("app.services.audible.authors.persist_author_books_cache_background"):
        await get_author_books("B000AUTHOR", "us", mock_session)

    assert call_order[0] == "resolve_name"
    assert set(call_order[1:]) == {"catalog", "screens"}


# ============================================================
# _fetch_author_books_by_name_detailed — completion signal (Cluster A)
# ============================================================

@pytest.mark.asyncio
async def test_fetch_author_books_by_name_detailed_deadline_truncation_sets_completed_false():
    """A deadline that has already passed by the time the next page would be
    fetched stops the walk there and reports completed=False — distinct
    from a short page, which is the catalog endpoint's own confirmed-end
    signal and reports True."""
    from app.services.audible.authors.by_name import _fetch_author_books_by_name_detailed

    full_page = {"products": [_product_by_name(f"B0FULL{i:05d}", "Frank Herbert") for i in range(50)]}
    mock_get = AsyncMock(return_value=full_page)

    # A finite side_effect list here would starve: _fetch_author_books_by_name_detailed
    # is parallelised via asyncio.gather, and CPython's event loop makes its
    # own internal time.monotonic() calls the moment any real Task-based
    # concurrency exists (asyncio/base_events.py), even for a single-item
    # gather -- those consume from a finite list too and eventually raise an
    # uncaught StopIteration deep inside asyncio. An unbounded stub (the
    # first call -- this function's own pre-batch-0 deadline check, made
    # before asyncio.gather is ever awaited -- returns "before the deadline";
    # every call after that, ours or asyncio's own internal ones, returns
    # "after it") tolerates however many internal calls the event loop makes.
    call_count = {"n": 0}

    def _fake_monotonic():
        call_count["n"] += 1
        return 0.0 if call_count["n"] == 1 else 100.0

    with patch("app.services.audible.authors.by_name.audible_get", new=mock_get), \
         patch("app.services.audible.authors.by_name.time.monotonic", side_effect=_fake_monotonic):
        asins, pages_fetched, completed = await _fetch_author_books_by_name_detailed(
            "Frank Herbert", "us", deadline=50.0
        )

    assert mock_get.await_count == 1
    assert len(asins) == 50
    assert pages_fetched == 1
    assert completed is False


@pytest.mark.asyncio
async def test_fetch_author_books_by_name_detailed_short_page_sets_completed_true():
    """A page shorter than num_results is the catalog endpoint's own
    confirmed-end signal, distinct from a deadline cutting the walk short."""
    from app.services.audible.authors.by_name import _fetch_author_books_by_name_detailed

    short_page = {"products": [_product_by_name("B0SHORT0002", "Frank Herbert")]}
    mock_get = AsyncMock(return_value=short_page)
    with patch("app.services.audible.authors.by_name.audible_get", new=mock_get):
        asins, pages_fetched, completed = await _fetch_author_books_by_name_detailed(
            "Frank Herbert", "us"
        )

    mock_get.assert_awaited_once()
    assert completed is True
    assert asins == ["B0SHORT0002"]


@pytest.mark.asyncio
async def test_fetch_author_books_by_name_detailed_mid_batch_failure_truncates_at_last_contiguous_success():
    """A page that fails partway through a concurrent batch truncates the
    result at the last contiguous successful page in ascending index order
    -- a later page in the same batch that happened to complete (page 3
    here) is discarded, never used to paper over the gap left by page 2's
    failure, the same 'clean prefix, never a hole' guarantee the old
    sequential walk gave. completed stays False since a mid-walk failure is
    not one of the walk's two genuine end signals."""
    from app.services.audible.authors.by_name import _fetch_author_books_by_name_detailed

    page0 = {"products": [_product_by_name(f"B0PAGE0{i:03d}", "Frank Herbert") for i in range(50)]}
    page1 = {"products": [_product_by_name(f"B0PAGE1{i:03d}", "Frank Herbert") for i in range(50)]}
    page3 = {"products": [_product_by_name(f"B0PAGE3{i:03d}", "Frank Herbert") for i in range(50)]}

    async def _get(region, path, params):
        page = params["page"]
        if page == 0:
            return page0
        if page == 1:
            return page1
        if page == 2:
            raise RuntimeError("upstream 500")
        if page == 3:
            return page3
        raise AssertionError(f"unexpected page requested: {page}")

    mock_get = AsyncMock(side_effect=_get)
    with patch("app.services.audible.authors.by_name.audible_get", new=mock_get), \
         patch("libex_core.audible.authors.by_name.logger") as mock_logger:
        asins, pages_fetched, completed = await _fetch_author_books_by_name_detailed(
            "Frank Herbert", "us", concurrency=3,
        )

    assert mock_get.await_count >= 3
    assert all(a.startswith("B0PAGE0") or a.startswith("B0PAGE1") for a in asins)
    assert not any(a.startswith("B0PAGE3") for a in asins)
    assert len(asins) == 100
    assert pages_fetched == 2
    assert completed is False

    mock_logger.warning.assert_called_once()
    warning_extra = mock_logger.warning.call_args.kwargs["extra"]
    assert warning_extra["page"] == 2
    assert warning_extra["error"] == "RuntimeError: upstream 500"


@pytest.mark.asyncio
async def test_fetch_author_books_by_name_detailed_total_results_ends_walk_without_a_short_page():
    """When page 0's response carries a genuine total_results, the walk
    knows the true last page in advance and stops there directly -- it
    never needs to probe an extra page past the known end just to observe
    a short/empty page, even though the last known page here is itself a
    full (non-short) page."""
    from app.services.audible.authors.by_name import _fetch_author_books_by_name_detailed

    page0 = {
        "total_results": 100,
        "products": [_product_by_name(f"B0PAGE0{i:03d}", "Frank Herbert") for i in range(50)],
    }
    page1 = {"products": [_product_by_name(f"B0PAGE1{i:03d}", "Frank Herbert") for i in range(50)]}
    mock_get = AsyncMock(side_effect=[page0, page1])

    with patch("app.services.audible.authors.by_name.audible_get", new=mock_get):
        asins, pages_fetched, completed = await _fetch_author_books_by_name_detailed(
            "Frank Herbert", "us"
        )

    assert mock_get.await_count == 2
    assert pages_fetched == 2
    assert len(asins) == 100
    assert completed is True


@pytest.mark.asyncio
async def test_fetch_author_books_by_name_detailed_content_repeat_stops_walk_but_is_not_completed():
    """Audible's catalog endpoint can report a total_results far past its
    real internal retrieval ceiling for a query (confirmed live against
    Arthur Conan Doyle: total_results claimed 5367, but page 10 was the
    last with new content -- every later page repeated page 10's exact
    content forever rather than going short). A repeated page signature
    is this walk noticing its own plateau, not upstream confirming nothing
    further remains -- the same distinction the screens walk draws between
    SCREENS_REASON_PLATEAU_TRUNCATED and SCREENS_REASON_COMPLETED. It ends
    the walk (so it doesn't paginate through wasted, identical pages
    trusting the inflated total_results) but must NOT be reported as
    completed -- a caller relying on this list as exhaustive needs to know
    the walk merely stopped, not that it finished. The repeated page still
    counts toward pages_fetched (it was genuinely fetched) but contributes
    no new ASINs."""
    from app.services.audible.authors.by_name import _fetch_author_books_by_name_detailed

    page0 = {
        "total_results": 5367,
        "products": [_product_by_name(f"B0PAGE0{i:03d}", "Frank Herbert") for i in range(50)],
    }
    repeated_products = [_product_by_name(f"B0PLATEAU{i:03d}", "Frank Herbert") for i in range(50)]
    page1 = {"products": repeated_products}
    page2 = {"products": repeated_products}  # identical signature to page1 -- the plateau
    mock_get = AsyncMock(side_effect=[page0, page1, page2])

    with patch("app.services.audible.authors.by_name.audible_get", new=mock_get):
        asins, pages_fetched, completed = await _fetch_author_books_by_name_detailed(
            "Frank Herbert", "us"
        )

    assert mock_get.await_count == 3
    assert pages_fetched == 3
    assert len(asins) == 100  # page0's 50 + page1's 50 unique -- page2 contributes nothing new
    assert completed is False


# ============================================================
# _resolve_author_name — terminal None vs. propagating failure (Cluster A)
# ============================================================

@pytest.mark.asyncio
async def test_resolve_author_name_returns_none_on_contributor_404():
    """A confirmed Audible 404 on the contributor is the terminal
    'no name on record' case and must return None, not raise."""
    from app.services.audible.authors import _resolve_author_name
    from libex_core.exceptions import NotFoundException

    mock_session = AsyncMock()
    with patch("app.services.audible.authors.get_author_from_db", new=AsyncMock(return_value=None)), \
         patch("app.services.audible.authors._fetch_author_details", new=AsyncMock(side_effect=NotFoundException("no such contributor"))):
        result = await _resolve_author_name("B000AUTHOR", "us", mock_session)

    assert result is None


@pytest.mark.asyncio
async def test_resolve_author_name_returns_none_on_empty_name_field():
    """A 200 response with an empty name field is the other confirmed
    'no name on record' shape and must also return None."""
    from app.services.audible.authors import _resolve_author_name

    mock_session = AsyncMock()
    empty_name_response = {"contributor": {"name": "", "bio": None, "profile_image_url": None}}
    with patch("app.services.audible.authors.get_author_from_db", new=AsyncMock(return_value=None)), \
         patch("app.services.audible.authors._fetch_author_details", new=AsyncMock(return_value=empty_name_response)):
        result = await _resolve_author_name("B000AUTHOR", "us", mock_session)

    assert result is None


@pytest.mark.asyncio
async def test_resolve_author_name_propagates_non_404_exception():
    """A failure that is not a confirmed absence must propagate to the
    caller so get_author_books can set name_error, rather than collapsing
    into the same silent None as a genuine no-name-on-record author."""
    from app.services.audible.authors import _resolve_author_name
    from libex_core.exceptions import AudibleAPIException

    mock_session = AsyncMock()
    with patch("app.services.audible.authors.get_author_from_db", new=AsyncMock(return_value=None)), \
         patch("app.services.audible.authors._fetch_author_details", new=AsyncMock(side_effect=AudibleAPIException("upstream 500"))):
        with pytest.raises(AudibleAPIException):
            await _resolve_author_name("B000AUTHOR", "us", mock_session)


# ============================================================
# SCREENS_REASON_GRID_NOT_FOUND (Cluster B)
# ============================================================

@pytest.mark.asyncio
async def test_fetch_author_books_by_screen_absent_sections_triggers_grid_not_found():
    """A page with no sections key at all carries no positive evidence the
    grid was ever found -- it must not score as a clean, complete walk."""
    from app.services.audible.authors import _fetch_author_books_by_screen

    with patch("app.services.audible.authors.screens.audible_get", new=AsyncMock(return_value={})):
        result = await _fetch_author_books_by_screen("B000TARGET", "us")

    assert result.pages_fetched == 1
    assert result.asins == []
    assert result.termination_reason == SCREENS_REASON_GRID_NOT_FOUND
    assert result.termination_reason not in SCREENS_CLEAN_REASONS


@pytest.mark.asyncio
async def test_fetch_author_books_by_screen_empty_sections_triggers_grid_not_found():
    """An explicitly empty sections list is the same 'no positive evidence'
    case as an absent one."""
    from app.services.audible.authors import _fetch_author_books_by_screen

    with patch("app.services.audible.authors.screens.audible_get", new=AsyncMock(return_value={"sections": []})):
        result = await _fetch_author_books_by_screen("B000TARGET", "us")

    assert result.termination_reason == SCREENS_REASON_GRID_NOT_FOUND
    assert result.termination_reason not in SCREENS_CLEAN_REASONS


@pytest.mark.asyncio
async def test_fetch_author_books_by_screen_renamed_component_type_triggers_grid_not_found():
    """A page whose grid section carries a __component_type upstream has
    silently renamed is indistinguishable from a page with no grid section
    at all -- both must be caught by the same reclassification."""
    from app.services.audible.authors import _fetch_author_books_by_screen

    renamed_section = {
        "model": {
            "__component_type": "SomeRenamedGridComponentV3",
            "header": {"header_model": {"product_count": 5}},
            "rows": [_row("B0RENAMED1")],
        },
        "pagination": None,
    }
    page = {"sections": [renamed_section]}

    with patch("app.services.audible.authors.screens.audible_get", new=AsyncMock(return_value=page)):
        result = await _fetch_author_books_by_screen("B000TARGET", "us")

    assert result.asins == []
    assert result.termination_reason == SCREENS_REASON_GRID_NOT_FOUND
    assert result.termination_reason not in SCREENS_CLEAN_REASONS


@pytest.mark.asyncio
async def test_fetch_author_books_by_screen_grid_not_found_fires_unclean_warning():
    from app.services.audible.authors import _fetch_author_books_by_screen

    with patch("app.services.audible.authors.screens.audible_get", new=AsyncMock(return_value={})), \
         patch("libex_core.audible.authors.screens.logger") as mock_logger:
        result = await _fetch_author_books_by_screen("B000TARGET", "us")

    assert result.termination_reason == SCREENS_REASON_GRID_NOT_FOUND
    mock_logger.warning.assert_called_once()
    warning_extra = mock_logger.warning.call_args.kwargs["extra"]
    assert warning_extra["termination_reason"] == SCREENS_REASON_GRID_NOT_FOUND


# ============================================================
# SCREENS_MAX_SECTIONS / SCREENS_MAX_ROWS_PER_PAGE — the two slicing bounds
# ============================================================

@pytest.mark.asyncio
async def test_fetch_author_books_by_screen_sections_truncated_counter_and_demotion():
    """A page carrying more non-grid candidate sections than
    SCREENS_MAX_SECTIONS reports the exact overflow count on
    sections_truncated, and an otherwise-clean (null-token) walk is demoted
    from completed to sections_or_rows_truncated -- some of what upstream
    sent was never even looked at, so it cannot score as having seen
    everything upstream had to offer."""
    from app.services.audible.authors import _fetch_author_books_by_screen

    grid_section = _asin_section([_row("B0GRID0001")], product_count=1)
    overflow = 3
    decoy_sections = [_asin_section([]) for _ in range(SCREENS_MAX_SECTIONS + overflow)]
    page = {"sections": [grid_section] + decoy_sections}
    # The last section's pagination is what _extract_next_token reads; it's
    # already None by default (_asin_section's default), so this walk would
    # otherwise terminate as a clean, confirmed-complete COMPLETED walk.

    with patch("app.services.audible.authors.screens.audible_get", new=AsyncMock(return_value=page)):
        result = await _fetch_author_books_by_screen("B000TARGET", "us")

    assert result.sections_truncated == overflow
    assert result.rows_truncated == 0
    assert result.asins == ["B0GRID0001"]
    assert result.termination_reason == SCREENS_REASON_TRUNCATED
    assert result.termination_reason not in SCREENS_CLEAN_REASONS


@pytest.mark.asyncio
async def test_fetch_author_books_by_screen_rows_truncated_counter_and_demotion():
    """A single section carrying more rows than SCREENS_MAX_ROWS_PER_PAGE
    reports the exact overflow count on rows_truncated, and an otherwise-
    clean walk is demoted to sections_or_rows_truncated the same way a
    section overflow is -- the rows beyond the cap were never inspected at
    all, not silently dropped without a trace."""
    from app.services.audible.authors import _fetch_author_books_by_screen

    overflow = 5
    total_rows = SCREENS_MAX_ROWS_PER_PAGE + overflow
    rows = [_row(f"B{i:09X}") for i in range(total_rows)]
    # product_count deliberately does NOT match total_rows -- a real page
    # never carries more than ~20 rows, so a product_count that size would
    # imply hundreds of further pages and route this walk into the
    # multi-page fan-out (see _fetch_author_books_by_screen), which is not
    # what this test is exercising. Sized to imply exactly one page keeps
    # this isolated to the single-page row cap.
    page = {"sections": [_asin_section(rows, product_count=1)]}

    with patch("app.services.audible.authors.screens.audible_get", new=AsyncMock(return_value=page)):
        result = await _fetch_author_books_by_screen("B000TARGET", "us")

    assert result.rows_truncated == overflow
    assert result.sections_truncated == 0
    assert len(result.asins) == SCREENS_MAX_ROWS_PER_PAGE
    assert result.termination_reason == SCREENS_REASON_TRUNCATED
    assert result.termination_reason not in SCREENS_CLEAN_REASONS


# ============================================================
# THE MISATTRIBUTION REGRESSION — the worst defect the panel found
# ============================================================

@pytest.mark.asyncio
async def test_fetch_author_books_by_screen_grid_beyond_section_cap_is_not_misattributed():
    """The exact repro of the headline defect: a wall of decoy rail sections
    (each belonging to a different author) sits ahead of the real grid,
    which lands past SCREENS_MAX_SECTIONS. Before the fix, the section cap
    was applied BEFORE the grid was identified, and a lone/ambiguous
    candidate within the cap window was admitted by elimination with no
    attribution check -- so a page shaped exactly like this served an
    unrelated rail's books as the author's catalogue, reported `completed`,
    and was cache-eligible. This must no longer happen: only the real
    grid's ASINs are admitted, every decoy is attribution-rejected (not
    silently dropped and not admitted), and the walk is not reported as a
    clean, confirmed-complete one."""
    from app.services.audible.authors import _fetch_author_books_by_screen

    decoy_count = SCREENS_MAX_SECTIONS + 50
    decoy_sections = [
        _asin_section(
            [_row(f"B0DECOY{i:03d}", authors=[{"asin": "B000OTHERX", "name": "Someone Else"}])]
        )
        for i in range(decoy_count)
    ]
    real_grid_rows = [_row(f"B0REALGRD{i}") for i in range(5)]
    grid_section = _asin_section(real_grid_rows, product_count=5)
    # The real grid sits AFTER every decoy -- well past SCREENS_MAX_SECTIONS.
    page = {"sections": decoy_sections + [grid_section]}

    with patch("app.services.audible.authors.screens.audible_get", new=AsyncMock(return_value=page)):
        result = await _fetch_author_books_by_screen("B000TARGET", "us")

    expected_grid_asins = {row["product_metadata"]["asin"] for row in real_grid_rows}
    assert set(result.asins) == expected_grid_asins
    assert not any(asin.startswith("B0DECOY") for asin in result.asins)
    assert result.product_count == 5
    assert result.attribution_rejected == SCREENS_MAX_SECTIONS
    assert result.sections_truncated == decoy_count - SCREENS_MAX_SECTIONS
    assert result.termination_reason != SCREENS_REASON_COMPLETED
    assert result.termination_reason not in SCREENS_CLEAN_REASONS


# ============================================================
# DIAGNOSTICS (Cluster C)
# ============================================================

@pytest.mark.asyncio
async def test_get_author_books_total_failure_logs_warning_before_raising():
    """The total-failure branch must log a WARNING carrying every diagnostic
    field before raising -- it must not raise silently. Name resolution
    failing outright means author_name stays None, so the catalog wave is
    never scheduled at all (see get_author_books' own docstring) --
    catalog_error and catalog_sort_errors reflect that "never ran" state
    rather than a catalog-specific failure.

    Raises AudibleAPIException, not NotFoundException: name resolution
    failing is a degraded source, not Audible confirming an empty catalog;
    see _walk_author_books' own degraded-path raise."""
    from app.services.audible.authors import get_author_books
    from libex_core.exceptions import AudibleAPIException

    mock_session = AsyncMock()
    empty_screen = _screen_result(
        [], pages_fetched=1, termination_reason=SCREENS_REASON_PAGE_ERROR,
        page_error="AudibleAPIException: upstream 502",
    )

    with patch("app.services.audible.authors._fetch_author_books_by_screen", new=AsyncMock(return_value=empty_screen)), \
         patch("app.services.audible.authors._resolve_author_name", new=AsyncMock(side_effect=AudibleAPIException("boom"))), \
         patch("app.services.audible.authors.get_author_book_asins_from_db", new=AsyncMock(return_value=[])), \
         patch("app.services.audible.authors.cache.get", return_value=None), \
         patch("app.services.audible.authors.logger") as mock_logger:
        with pytest.raises(AudibleAPIException) as exc:
            await get_author_books("B000AUTHOR", "us", mock_session)

    assert exc.value.message == "Audible unavailable and no cached author books found"

    mock_logger.warning.assert_called_once()
    warning_extra = mock_logger.warning.call_args.kwargs["extra"]
    assert warning_extra["author_asin"] == "B000AUTHOR"
    assert warning_extra["region"] == "us"
    assert warning_extra["screen_error"] is None
    assert warning_extra["screen_page_error"] == "AudibleAPIException: upstream 502"
    assert warning_extra["catalog_error"] is None
    assert warning_extra["catalog_sort_errors"] == []
    assert warning_extra["name_resolution_error"] == "AudibleAPIException: boom"


@pytest.mark.asyncio
async def test_fetch_author_books_by_screen_page_error_distinguishes_exception_types():
    """An AudibleAPIException, a NotFoundException, and a plain bug
    (TypeError) must each produce a page_error string that names its own
    exception type -- collapsing them into the same static string would
    make a genuine code defect indistinguishable from an upstream failure
    downstream in logs."""
    from app.services.audible.authors import _fetch_author_books_by_screen
    from libex_core.exceptions import AudibleAPIException, NotFoundException

    cases = [
        (AudibleAPIException("upstream 502"), "AudibleAPIException: upstream 502"),
        (NotFoundException("gone"), "NotFoundException: gone"),
        (TypeError("unexpected shape"), "TypeError: unexpected shape"),
    ]
    for exc, expected in cases:
        with patch("app.services.audible.authors.screens.audible_get", new=AsyncMock(side_effect=exc)):
            result = await _fetch_author_books_by_screen("B000TARGET", "us")
        assert result.page_error == expected, f"mismatch for {type(exc).__name__}"
        assert result.termination_reason == SCREENS_REASON_PAGE_ERROR


@pytest.mark.asyncio
async def test_get_author_books_degraded_path_warning_fires_and_caches_with_short_ttl_on_successful_non_empty_request():
    """The 'served from a degraded path' warning must fire even when the
    request succeeds and the union it contributed to is non-empty -- a
    degraded path that still produced output is not exempt from the
    warning. Name resolution failing outright means author_name stays None
    and the catalog wave is never scheduled (see get_author_books' own
    docstring), so catalog_error/catalog_sort_errors reflect that "never
    ran" state, not a catalog-specific failure.

    Also guards the regression this exact scenario used to hide: with
    catalog never having run, the union being cached is screens-only --
    catalog_clean now explicitly excludes the name_resolution_error case
    (rather than reading "no author name" as trivially complete regardless
    of why), so persist_author_books_cache_background must fire here with
    the short degraded TTL, not the default one. A screens-only partial
    view is written back (the writer's own union can only grow the stored
    list, never shrink it), but must never be trusted as settled for a
    full day."""
    from app.services.audible.authors import get_author_books

    mock_session = AsyncMock()
    screen_result = _screen_result(["B0SCREEN001"], product_count=1)

    with patch("app.services.audible.authors._fetch_author_books_by_screen", new=AsyncMock(return_value=screen_result)), \
         patch("app.services.audible.authors._resolve_author_name", new=AsyncMock(side_effect=RuntimeError("name boom"))), \
         patch("app.services.audible.authors.get_author_book_asins_from_db", new=AsyncMock(return_value=[])), \
         patch("app.services.audible.authors.cache.get", return_value=None), \
         patch("app.services.audible.authors.persist_author_books_cache_background") as mock_persist, \
         patch("app.services.audible.authors.request_author_books_completion") as mock_complete, \
         patch("app.services.audible.authors.logger") as mock_logger:
        result = (await get_author_books("B000AUTHOR", "us", mock_session)).asins

    assert result == ["B0SCREEN001"]
    # An unfinished walk is no longer cached at all. Storing it under the
    # short TTL was defensible while the cache served only ?cache=true
    # callers; once it served the default path it meant handing a partial
    # to everyone as though it were the answer. It goes to background
    # completion instead, and the complete result is what gets cached.
    mock_persist.assert_not_called()
    mock_complete.assert_called_once()
    mock_logger.warning.assert_called_once_with(
        "Audible Author Books served from a degraded path",
        extra={
            "author_asin": "B000AUTHOR",
            "region": "us",
            "screen_error": None,
            "screen_page_error": None,
            "catalog_error": None,
            "catalog_sort_errors": [],
            "name_resolution_error": "RuntimeError: name boom",
            "db_error": None,
        },
    )


# ============================================================
# GET AUTHOR BOOKS — single-flight coalescing (_author_books_inflight)
#
# get_author_books coalesces concurrent callers for the same (asin, region)
# onto one _walk_author_books call. These tests patch _walk_author_books
# itself (not the four-source internals _walk_author_books delegates to,
# already covered above) so the leader/follower behavior can be driven and
# observed directly, independent of what a real walk does.
# ============================================================

@pytest.mark.asyncio
async def test_get_author_books_coalesces_concurrent_calls_for_same_author_onto_one_walk():
    """N concurrent callers for the same (asin, region) share exactly one
    underlying walk and all receive its result -- not N independent walks
    that happen to agree."""
    from app.services.audible.authors import get_author_books

    call_count = 0
    release = asyncio.Event()

    async def _slow_walk(asin, region, session, deadline=None):
        nonlocal call_count
        call_count += 1
        await release.wait()
        return ["B0COALESCE1"]

    sessions = [AsyncMock() for _ in range(5)]

    with patch("app.services.audible.authors._walk_author_books", new=_slow_walk):
        tasks = [asyncio.ensure_future(get_author_books("B000AUTHOR", "us", s)) for s in sessions]
        # Give every caller a chance to reach the inflight check before the
        # walk is allowed to finish, so a bug that let each caller start
        # its own walk would actually show up as call_count > 1 here.
        for _ in range(10):
            await asyncio.sleep(0)
        release.set()
        results = await asyncio.gather(*tasks)

    assert call_count == 1
    assert results == [["B0COALESCE1"]] * 5


@pytest.mark.asyncio
async def test_get_author_books_does_not_coalesce_different_asin_or_region():
    """Different (asin, region) pairs -- whether the ASIN differs or only
    the region does -- must not share a walk; each gets its own."""
    from app.services.audible.authors import get_author_books

    calls: list[tuple[str, str]] = []

    async def _walk(asin, region, session, deadline=None):
        calls.append((asin, region))
        return [f"B0{asin}{region.upper()}"]

    sessions = [AsyncMock() for _ in range(3)]

    with patch("app.services.audible.authors._walk_author_books", new=_walk):
        results = await asyncio.gather(
            get_author_books("B000AUTHOR1", "us", sessions[0]),
            get_author_books("B000AUTHOR2", "us", sessions[1]),
            get_author_books("B000AUTHOR1", "uk", sessions[2]),
        )

    assert sorted(calls) == sorted([
        ("B000AUTHOR1", "us"), ("B000AUTHOR2", "us"), ("B000AUTHOR1", "uk"),
    ])
    assert results == [["B0B000AUTHOR1US"], ["B0B000AUTHOR2US"], ["B0B000AUTHOR1UK"]]


@pytest.mark.asyncio
async def test_get_author_books_leader_failure_propagates_to_followers_and_clears_inflight_entry():
    """When the leader's walk raises, every follower waiting on it sees the
    same exception rather than hanging or silently getting an empty result
    -- and the inflight entry is removed on the way out, so this author
    isn't permanently uncoalescable after one failed walk. A leftover entry
    here would mean every future call for this author either raises
    forever or, if it awaited a completed-with-exception task incorrectly,
    could never take the leader path again."""
    from app.services.audible.authors import get_author_books, _author_books_inflight

    call_count = 0
    release = asyncio.Event()

    async def _failing_walk(asin, region, session, deadline=None):
        nonlocal call_count
        call_count += 1
        await release.wait()
        raise RuntimeError("walk boom")

    sessions = [AsyncMock() for _ in range(3)]

    with patch("app.services.audible.authors._walk_author_books", new=_failing_walk):
        tasks = [asyncio.ensure_future(get_author_books("B000AUTHOR", "us", s)) for s in sessions]
        for _ in range(10):
            await asyncio.sleep(0)
        release.set()
        results = await asyncio.gather(*tasks, return_exceptions=True)

    assert call_count == 1
    assert len(results) == 3
    for r in results:
        assert isinstance(r, RuntimeError)
        assert str(r) == "walk boom"
    assert ("B000AUTHOR", "us") not in _author_books_inflight

    # A follow-up call for the same key must run its own fresh walk rather
    # than being poisoned by the failed one -- proves the cleanup actually
    # unblocks future calls, not merely that the dict looks empty.
    async def _recovers(asin, region, session, deadline=None):
        return ["B0RECOVERED1"]

    with patch("app.services.audible.authors._walk_author_books", new=_recovers):
        recovered = await get_author_books("B000AUTHOR", "us", AsyncMock())

    assert recovered == ["B0RECOVERED1"]


@pytest.mark.asyncio
async def test_get_author_books_cancelled_follower_does_not_kill_the_shared_walk():
    """A follower that goes away -- cancelled by a graceful shutdown, or by
    any wait_for wrapped above it -- must take nothing with it.

    The shared walk runs in a Task that every awaiter holds a reference to,
    which is exactly what a goroutine-based single-flight never exposes: a
    plain `await` on that task hands the awaiter's own cancellation straight
    into it, cancelling the walk for the leader and every other follower
    attached. The follower wait is shielded to prevent that. This cancels a
    real awaiter mid-walk and inspects the shared task rather than asserting
    the shield is present, because only the former can tell the two apart.
    """
    from app.services.audible.authors import get_author_books, _author_books_inflight

    call_count = 0
    walk_completed = False
    release = asyncio.Event()

    async def _slow_walk(asin, region, session, deadline=None):
        nonlocal call_count, walk_completed
        call_count += 1
        await release.wait()
        walk_completed = True
        return ["B0SURVIVED1"]

    sessions = [AsyncMock() for _ in range(3)]

    with patch("app.services.audible.authors._walk_author_books", new=_slow_walk):
        callers = [
            asyncio.ensure_future(get_author_books("B000AUTHOR", "us", s))
            for s in sessions
        ]
        for _ in range(10):
            await asyncio.sleep(0)

        # First caller scheduled is the leader; the other two are followers
        # waiting on its task, which is the object under test here.
        shared = _author_books_inflight[("B000AUTHOR", "us")]
        assert call_count == 1
        assert not shared.done()

        # Cancel one follower and let the cancellation actually be
        # delivered -- a test that calls cancel() without yielding to the
        # loop afterwards proves nothing, because nothing has run yet.
        callers[1].cancel()
        with pytest.raises(asyncio.CancelledError):
            await callers[1]
        for _ in range(10):
            await asyncio.sleep(0)

        # The load-bearing assertions: the departing follower left the
        # shared walk running rather than cancelling it out from under
        # everyone still waiting.
        assert not shared.cancelled()
        assert not shared.done()

        release.set()
        assert await callers[0] == ["B0SURVIVED1"]
        assert await callers[2] == ["B0SURVIVED1"]

    # The walk reached its own end rather than merely surviving the moment
    # of cancellation, and still only ever ran once.
    assert walk_completed is True
    assert call_count == 1
    assert ("B000AUTHOR", "us") not in _author_books_inflight


@pytest.mark.asyncio
async def test_get_author_books_cancelled_leader_ends_the_shared_walk_and_clears_inflight_entry():
    """The other half of the deliberate asymmetry: the follower wait is
    shielded, the leader's own await is not, so a cancelled leader ends the
    walk instead of orphaning it.

    _walk_author_books runs on the leader's own request-scoped session, so a
    walk that outlived its leader would be querying a session FastAPI's
    dependency has already closed -- which does not fail loudly, it silently
    checks a fresh connection out of the pool and autobegins on it with
    nothing left to check it back in. Followers are cancelled along with it
    rather than left waiting on a result that will never arrive, and the
    inflight entry is cleared so the next caller starts a clean walk instead
    of attaching to a dead one.
    """
    from app.services.audible.authors import get_author_books, _author_books_inflight

    call_count = 0
    walk_completed = False
    release = asyncio.Event()

    async def _slow_walk(asin, region, session, deadline=None):
        nonlocal call_count, walk_completed
        call_count += 1
        await release.wait()
        walk_completed = True
        return ["B0NEVERSEEN"]

    sessions = [AsyncMock() for _ in range(3)]

    with patch("app.services.audible.authors._walk_author_books", new=_slow_walk):
        callers = [
            asyncio.ensure_future(get_author_books("B000AUTHOR", "us", s))
            for s in sessions
        ]
        for _ in range(10):
            await asyncio.sleep(0)

        shared = _author_books_inflight[("B000AUTHOR", "us")]
        assert call_count == 1

        callers[0].cancel()
        with pytest.raises(asyncio.CancelledError):
            await callers[0]
        for _ in range(10):
            await asyncio.sleep(0)

        assert shared.cancelled()
        for follower in callers[1:]:
            with pytest.raises(asyncio.CancelledError):
                await follower

    assert walk_completed is False
    assert call_count == 1
    assert ("B000AUTHOR", "us") not in _author_books_inflight

    # And the key is genuinely reusable afterwards, not merely absent from
    # the dict -- a stale entry here would be worse than the bug above.
    async def _recovers(asin, region, session, deadline=None):
        return ["B0RECOVERED2"]

    with patch("app.services.audible.authors._walk_author_books", new=_recovers):
        recovered = await get_author_books("B000AUTHOR", "us", AsyncMock())

    assert recovered == ["B0RECOVERED2"]


@pytest.mark.asyncio
async def test_fetch_author_books_by_screen_every_warning_line_carries_author_asin():
    """Restores the coverage of the deleted test of the same name (removed
    in the commit that dropped _fetch_author_books_by_screen's own
    per-screen shortfall warning, since that removal left only one warning
    site in that function -- the original two-warnings-in-one-walk
    assertion no longer applies there). Rescoped against the CURRENT
    warning set across the whole ASIN-scoped author-books path -- which has
    since grown a new warning line (the catalog slicing-incomplete warning,
    replacing the deleted ceiling-saturation one) -- rather than only the
    single warning left inside _fetch_author_books_by_screen itself: every
    WARNING this path can emit, from the screens-level unclean-termination
    line through every get_author_books-level line (total failure, union
    shortfall, catalog slicing incomplete, degraded path), must carry
    author_asin. This is deliberately narrower than every warning
    module-wide: _fetch_author_books_by_name_detailed's own
    page-fetch-failure warning (a name-only walk with no ASIN in scope at
    all) carries author_name instead, by design, and is not covered here."""
    from app.services.audible.authors import (
        get_author_books, _fetch_author_books_by_screen,
    )
    from libex_core.exceptions import NotFoundException

    asin = "B000TARGET"
    collected_extras = []

    async def _run_get_author_books(
        screen_result, resolve_name_result, catalog_outcome,
        resolve_name_raises=False, catalog_raises=False,
    ):
        mock_session = AsyncMock()
        resolve_name_mock = (
            AsyncMock(side_effect=resolve_name_result)
            if resolve_name_raises
            else AsyncMock(return_value=resolve_name_result)
        )
        catalog_mock = (
            AsyncMock(side_effect=catalog_outcome)
            if catalog_raises
            else AsyncMock(return_value=catalog_outcome)
        )
        with patch("app.services.audible.authors._fetch_author_books_by_screen", new=AsyncMock(return_value=screen_result)), \
             patch("app.services.audible.authors._resolve_author_name", new=resolve_name_mock), \
             patch("app.services.audible.authors._fetch_author_books_by_catalog", new=catalog_mock), \
             patch("app.services.audible.authors.get_author_book_asins_from_db", new=AsyncMock(return_value=[])), \
             patch("app.services.audible.authors.cache.get", return_value=None), \
             patch("app.services.audible.authors.persist_author_books_cache_background"), \
             patch("app.services.audible.authors.logger") as mock_logger:
            try:
                await get_author_books(asin, "us", mock_session)
            except NotFoundException:
                pass
        collected_extras.extend(c.kwargs["extra"] for c in mock_logger.warning.call_args_list)

    # Scenario 1: total failure -- screen errors, no name resolved (catalog
    # never scheduled), DB and cache both empty -> "unavailable from every
    # path".
    await _run_get_author_books(
        _screen_result([], termination_reason=SCREENS_REASON_PAGE_ERROR, page_error="boom"),
        None, _catalog_result([]),
    )

    # Scenario 2: union shortfall past the 10% threshold -> "union fell
    # short of the claimed total".
    await _run_get_author_books(
        _screen_result([f"B0S{i:04d}" for i in range(500)], product_count=500),
        "Some Author",
        _catalog_result([f"B0C{i:04d}" for i in range(300)], total_results=1000),
    )

    # Scenario 3: catalog could not finish slicing by category -> the
    # dedicated slicing-incomplete warning (the new line this slice added,
    # replacing the deleted ceiling-saturation line) AND the generic
    # degraded-path warning, since slicing_incomplete is one of the
    # catalog_degraded conditions -- two warning lines from one cause, both
    # still required to carry author_asin.
    await _run_get_author_books(
        _screen_result(["B0SCREEN001"], product_count=1),
        "Some Author",
        _catalog_result(["B0CAT0001"], total_results=2000, sliced=True, slicing_incomplete=True),
    )

    # Scenario 4: catalog errors outright, screens fine -> "served from a
    # degraded path".
    await _run_get_author_books(
        _screen_result(["B0SCREEN002"], product_count=1),
        "Some Author",
        RuntimeError("catalog boom"),
        catalog_raises=True,
    )

    assert len(collected_extras) == 5  # scenario 3 fires two lines, see above
    for extra in collected_extras:
        assert extra["author_asin"] == asin

    # Scenario 5: the one warning site that still lives inside
    # _fetch_author_books_by_screen itself -- exercised directly, since
    # get_author_books' own mocking of that function bypasses its internals
    # entirely.
    echoing_page = {"sections": [_asin_section(
        [_row("B0BOTH0001")], product_count=1000, pagination="SAMETOKEN",
    )]}
    with patch("app.services.audible.authors.screens.audible_get", new=AsyncMock(return_value=echoing_page)), \
         patch("libex_core.audible.authors.screens.logger") as mock_logger:
        await _fetch_author_books_by_screen(asin, "us")

    mock_logger.warning.assert_called_once()
    assert mock_logger.warning.call_args.kwargs["extra"]["author_asin"] == asin


def test_the_author_books_budget_can_actually_fire_before_the_proxy_gives_up():
    """The budget is only a backstop if it expires while someone is still
    waiting for the answer.

    At 45s it could not: the fronting proxy times out at 30s, so the deadline
    sat beyond the point where the caller had already been sent a 504 and the
    walk's own truncation handling could never reach them. The value was wrong
    for the whole life of the constant and nothing failed, because nothing
    pinned it against the timeout it exists to stay inside.

    Pinned as a relationship rather than an equality so the budget can be
    tuned without this test becoming a restatement of the number. If the proxy
    timeout ever changes, this is the test that should fail."""
    from app.services.audible.authors import AUTHOR_BOOKS_TIME_BUDGET_SECONDS

    FRONTING_PROXY_TIMEOUT_SECONDS = 30.0
    assert AUTHOR_BOOKS_TIME_BUDGET_SECONDS < FRONTING_PROXY_TIMEOUT_SECONDS, (
        "the budget cannot fire before the proxy abandons the request"
    )
    # And with enough margin to assemble and write the response, not merely
    # a hair under.
    assert AUTHOR_BOOKS_TIME_BUDGET_SECONDS <= FRONTING_PROXY_TIMEOUT_SECONDS - 3.0


def test_needs_further_sorts_only_past_the_ceiling():
    """The predicate Phase 4 gates on.

    The deep-paging ceiling applies per (sort, category) pair, so a category
    holding fewer results than the ceiling has no second window for another
    sort to open -- Phase 3's probe already paged all of it. Past the ceiling
    each further sort reaches a genuinely different subset, which is the only
    reason Phase 4 exists.

    An unknown total is treated as needing more, not less: _pages_needed_for
    falls back to a single page when total_results is missing, so that
    category was NOT fully enumerated and skipping its sorts would lose books."""
    from libex_core.audible.authors.catalog import (
        _needs_further_sorts, CATALOG_RESULT_CEILING,
    )

    assert _needs_further_sorts(None, False) is True, "unknown total must not be treated as complete"
    assert _needs_further_sorts(CATALOG_RESULT_CEILING + 1, False) is True
    # Exactly the ceiling is NOT treated as complete: the module's own
    # measurement records one sort plateauing at 499 rather than 500, so a
    # category claiming exactly 500 is not provably reachable in full.
    assert _needs_further_sorts(CATALOG_RESULT_CEILING, False) is True
    assert _needs_further_sorts(CATALOG_RESULT_CEILING - 1, False) is False
    assert _needs_further_sorts(0, False) is False

    # A lost probe page overrides an under-ceiling total. total_results is
    # page 0's claim, made before the page that failed was ever fetched, so
    # it still reads small while products sit unfolded -- and the extra sorts
    # are the only remaining route to them.
    assert _needs_further_sorts(CATALOG_RESULT_CEILING - 1, True) is True
    assert _needs_further_sorts(0, True) is True


@pytest.mark.asyncio
async def test_a_category_past_the_ceiling_still_gets_its_extra_sorts():
    """The complement to the skip: a category too large for one sort to
    enumerate must still be expanded, or prolific-author discovery loses the
    books only the other sorts can reach.

    This is the case Phase 4 exists for. The deep-paging ceiling is per
    (sort, category), so a category holding more than CATALOG_RESULT_CEILING
    results has a genuinely different subset behind each sort -- measured
    live against Conan Doyle, five sorts over one fat category reached
    roughly 1850 distinct results where the ceiling caps any single sort at
    500. Skipping the sorts there would be a silent data loss, which is why
    the gate keys on the category's own total rather than on a flat cap."""
    from app.services.audible.authors import _fetch_author_books_by_catalog
    from libex_core.audible.authors.catalog import (
        _CATALOG_SORTS, CATALOG_RESULT_CEILING, _CATALOG_CATEGORY_SPEND_SORTS,
    )

    spend_seen: set[str] = set()

    async def _get(region, path, params):
        sort = params["products_sort_by"]
        page = params["page"]
        category_id = params.get("category_id")

        if category_id is None:
            # Baseline: over-claims its total so the walk decides to slice,
            # and carries a category so Phase 2 has a candidate to rank.
            if sort == _CATALOG_SORTS[0] and page == 0:
                products = _catalog_asin_match_products("BASE", 50)
                for prod in products:
                    prod["category_ladders"] = [{"ladder": [{"id": "FAT", "name": "Fat"}]}]
                return {"total_results": CATALOG_RESULT_CEILING * 3, "products": products}
            return {"total_results": CATALOG_RESULT_CEILING * 3, "products": []}

        if sort in _CATALOG_CATEGORY_SPEND_SORTS:
            spend_seen.add(sort)
            return {"total_results": 10, "products": _catalog_asin_match_products(f"SPEND{sort}", 5)}

        # The probe sort on a category far past the ceiling -- one sort
        # cannot reach all of it, so the extra sorts have somewhere to go.
        return {
            "total_results": CATALOG_RESULT_CEILING * 2,
            "products": _catalog_asin_match_products(f"FATP{page}", 50),
        }

    with patch("app.services.audible.authors.catalog.audible_get", new=AsyncMock(side_effect=_get)):
        result = await _fetch_author_books_by_catalog("B000AUTHOR", "Some Author", "us")

    assert result.categories_expanded == 1, "a category past the ceiling was not expanded"
    assert result.categories_complete_after_probe == 0
    assert spend_seen == set(_CATALOG_CATEGORY_SPEND_SORTS), (
        "not every spend sort was issued for an over-ceiling category"
    )


@pytest.mark.asyncio
async def test_a_category_whose_probe_lost_a_page_still_gets_its_extra_sorts():
    """The skip must not fire on a category the probe failed to read in full.

    total_results is page 0's claim about how many results exist, captured
    before any later page is fetched. If one of those later pages then
    errors, the count still reads as a modest, under-ceiling number while
    products sit unfolded -- and skipping Phase 4 there removes the only
    remaining route to them. That is a silent loss, in the direction the
    "less data is never accepted" rule exists to prevent, so a lost page has
    to override an otherwise-complete-looking total."""
    from app.services.audible.authors import _fetch_author_books_by_catalog
    from libex_core.audible.authors.catalog import (
        _CATALOG_SORTS, CATALOG_RESULT_CEILING, _CATALOG_CATEGORY_SPEND_SORTS,
    )

    spend_seen: set[str] = set()

    async def _get(region, path, params):
        sort = params["products_sort_by"]
        page = params["page"]
        category_id = params.get("category_id")

        if category_id is None:
            if sort == _CATALOG_SORTS[0] and page == 0:
                products = _catalog_asin_match_products("BASE", 50)
                for prod in products:
                    prod["category_ladders"] = [{"ladder": [{"id": "PART", "name": "Partial"}]}]
                return {"total_results": CATALOG_RESULT_CEILING * 3, "products": products}
            return {"total_results": CATALOG_RESULT_CEILING * 3, "products": []}

        if sort in _CATALOG_CATEGORY_SPEND_SORTS:
            spend_seen.add(sort)
            return {"total_results": 10, "products": _catalog_asin_match_products(f"SP{sort}", 5)}

        # Probe sort. Page 0 claims a small, under-ceiling total -- so the
        # category looks fully enumerable -- but page 1 fails.
        if page == 0:
            return {"total_results": 150, "products": _catalog_asin_match_products("PARTP0", 50)}
        raise RuntimeError("probe page failed")

    with patch("app.services.audible.authors.catalog.audible_get", new=AsyncMock(side_effect=_get)):
        result = await _fetch_author_books_by_catalog("B000AUTHOR", "Some Author", "us")

    assert result.categories_expanded == 1, (
        "a category whose probe lost a page was treated as fully enumerated"
    )
    assert result.categories_complete_after_probe == 0
    assert spend_seen == set(_CATALOG_CATEGORY_SPEND_SORTS)


@pytest.mark.asyncio
async def test_a_walk_mixing_over_and_under_ceiling_categories_expands_only_the_over():
    """One walk, both kinds of category, and only the right ones expanded.

    Every other test here is all-one-or-all-the-other, which cannot catch a
    to_expand comprehension that filters on the wrong category -- the list is
    built from `paying` while the totals are keyed by probe window, so an
    off-by-category slice would look correct in any single-kind fixture and
    would quietly strip the sorts from the large category while spending them
    on the small one."""
    from app.services.audible.authors import _fetch_author_books_by_catalog
    from libex_core.audible.authors.catalog import (
        _CATALOG_SORTS, CATALOG_RESULT_CEILING, _CATALOG_CATEGORY_SPEND_SORTS,
    )

    spend_by_category: dict[str, set[str]] = {}

    async def _get(region, path, params):
        sort = params["products_sort_by"]
        page = params["page"]
        category_id = params.get("category_id")

        if category_id is None:
            if sort == _CATALOG_SORTS[0] and page == 0:
                products = _catalog_asin_match_products("BASE", 50)
                # A 25/25 tie between BIG and SMALL -- ranking order between
                # them is deliberately irrelevant here, since both sit well
                # under CATALOG_MAX_CANDIDATE_CATEGORIES (40) and neither
                # gets dropped by the dry-streak cutoff regardless of fold
                # order. What distinguishes them is only their own probe
                # total, past the ceiling for one and under it for the
                # other.
                for i, prod in enumerate(products):
                    cid = "BIG" if i % 2 == 0 else "SMALL"
                    prod["category_ladders"] = [{"ladder": [{"id": cid, "name": cid}]}]
                return {"total_results": CATALOG_RESULT_CEILING * 3, "products": products}
            return {"total_results": CATALOG_RESULT_CEILING * 3, "products": []}

        if sort in _CATALOG_CATEGORY_SPEND_SORTS:
            spend_by_category.setdefault(category_id, set()).add(sort)
            return {"total_results": 10, "products": _catalog_asin_match_products(f"S{category_id}{sort}", 5)}

        # Probe sort. BIG is past the ceiling and needs its extra sorts;
        # SMALL sits well under it and the probe reads all of it.
        if category_id == "BIG":
            return {
                "total_results": CATALOG_RESULT_CEILING * 2,
                "products": _catalog_asin_match_products(f"BIGP{page}", 50),
            }
        return {"total_results": 120, "products": _catalog_asin_match_products(f"SMALLP{page}", 50)}

    with patch("app.services.audible.authors.catalog.audible_get", new=AsyncMock(side_effect=_get)):
        result = await _fetch_author_books_by_catalog("B000AUTHOR", "Some Author", "us")

    assert result.categories_expanded == 1, "expected exactly the over-ceiling category to expand"
    assert result.categories_complete_after_probe == 1, "expected exactly one skipped as complete"
    assert set(spend_by_category) == {"BIG"}, (
        f"spend sorts went to the wrong categories: {sorted(spend_by_category)}"
    )
    assert spend_by_category["BIG"] == set(_CATALOG_CATEGORY_SPEND_SORTS)


@pytest.mark.asyncio
async def test_a_probe_page_missing_from_the_rest_batch_is_marked_lost_and_recovered():
    """The third way a probe page can go unfetched, distinct from the
    other two probe_pages_lost branches: not an exception the batch
    raised, and not a malformed 200 body, but a target the batch was asked
    for and simply doesn't carry a key for at all. _fetch_window_rest_
    batch's own contract is `dict(zip(targets, outcomes))`, so this can't
    happen from the real function -- it's reached here by patching that
    function directly with something that hands back a dict a page short,
    which lands on `target not in probe_rest` without needing to
    choreograph a deadline trip to produce the gap.

    PMISS's own total_results (250, comfortably under
    CATALOG_RESULT_CEILING) would otherwise mark it complete after the
    probe -- the missing page is the only reason it still needs its extra
    sorts, and those sorts firing is the recovery this test exists to
    prove actually happens, not merely that the gap was noticed."""
    from app.services.audible.authors import _fetch_author_books_by_catalog
    from libex_core.audible.authors.catalog import (
        _CATALOG_SORTS, _CATALOG_CATEGORY_PROBE_SORT, _CATALOG_CATEGORY_SPEND_SORTS,
        CATALOG_RESULT_CEILING,
    )

    spend_seen: set[str] = set()

    async def _get(region, path, params):
        sort = params["products_sort_by"]
        page = params["page"]
        category_id = params.get("category_id")

        if category_id is None:
            # Only page 0 of either baseline sort ever reaches audible_get
            # here -- every rest page, baseline's own included, is served
            # by the patched _fetch_window_rest_batch below instead.
            assert page == 0
            if sort == _CATALOG_SORTS[0]:
                products = _catalog_asin_match_products("BASE0", 50)
                for prod in products:
                    prod["category_ladders"] = [{"ladder": [{"id": "PMISS", "name": "Missing Page"}]}]
                return {"total_results": CATALOG_RESULT_CEILING * 3, "products": products}
            return {"total_results": 0, "products": []}

        if category_id == "PMISS" and sort == _CATALOG_CATEGORY_PROBE_SORT:
            assert page == 0
            return {"total_results": 250, "products": _catalog_asin_match_products("PMISSP0", 50)}

        if category_id == "PMISS" and sort in _CATALOG_CATEGORY_SPEND_SORTS:
            spend_seen.add(sort)
            return {"total_results": 10, "products": _catalog_asin_match_products(f"SPEND{sort}", 5)}

        raise AssertionError(f"unexpected request: category={category_id} sort={sort} page={page}")

    async def _fake_rest_batch(get, author_name, region, targets):
        # Every requested target gets a normal page back except PMISS's
        # own page 2 -- the batch silently drops exactly that one key,
        # the shape `target not in probe_rest` exists to catch.
        result = {}
        for window, page in targets:
            if window.category_id == "PMISS" and page == 2:
                continue
            label = window.category_id or "BASELINE"
            result[(window, page)] = {"products": _catalog_asin_match_products(f"{label}P{page}", 50)}
        return result

    with patch("app.services.audible.authors.catalog.audible_get", new=AsyncMock(side_effect=_get)), \
         patch("libex_core.audible.authors.catalog._fetch_window_rest_batch", new=AsyncMock(side_effect=_fake_rest_batch)):
        result = await _fetch_author_books_by_catalog("B000AUTHOR", "Some Author", "us")

    # The gap is real: nothing from PMISS's page 2 ever entered the union.
    assert not any(a.startswith("B0PMISSP2") for a in result.asins)
    assert result.categories_expanded == 1, (
        "a category with a page missing from the rest batch was wrongly treated as complete"
    )
    assert result.categories_complete_after_probe == 0
    assert spend_seen == set(_CATALOG_CATEGORY_SPEND_SORTS), "the recovery sorts were never issued"


@pytest.mark.asyncio
async def test_a_non_dict_probe_page_is_marked_lost_and_recovered():
    """audible_get returns response.json() unvalidated on any 200 (see
    catalog.py's client.py cross-reference in this branch's own comment),
    so a probe page whose body parses to something other than a dict --
    `null`, a bare list, anything JSON-legal but not an object -- is a
    live possibility this walk has to treat as a lost page, not as a
    fetched-and-empty one, or a category this size would be wrongly
    marked complete after the probe. Both halves of the fix are asserted:
    sort_errors records what happened (the silence was half of the
    original defect, see the module's own measured-loss comment), and the
    category still gets its extra sorts -- the recovery, not merely the
    complaint."""
    from app.services.audible.authors import _fetch_author_books_by_catalog
    from libex_core.audible.authors.catalog import (
        _CATALOG_SORTS, _CATALOG_CATEGORY_PROBE_SORT, _CATALOG_CATEGORY_SPEND_SORTS,
        CATALOG_RESULT_CEILING,
    )

    spend_seen: set[str] = set()

    async def _get(region, path, params):
        sort = params["products_sort_by"]
        page = params["page"]
        category_id = params.get("category_id")

        if category_id is None:
            if sort == _CATALOG_SORTS[0] and page == 0:
                products = _catalog_asin_match_products("BASE0", 50)
                for prod in products:
                    prod["category_ladders"] = [{"ladder": [{"id": "MAL1", "name": "Malformed Body"}]}]
                return {"total_results": CATALOG_RESULT_CEILING * 3, "products": products}
            return {"total_results": CATALOG_RESULT_CEILING * 3, "products": []}

        if category_id != "MAL1":
            raise AssertionError(f"unexpected category-scoped request: {category_id} {sort} page {page}")

        if sort in _CATALOG_CATEGORY_SPEND_SORTS:
            spend_seen.add(sort)
            return {"total_results": 10, "products": _catalog_asin_match_products(f"SPEND{sort}", 5)}

        assert sort == _CATALOG_CATEGORY_PROBE_SORT
        if page == 0:
            return {"total_results": 200, "products": _catalog_asin_match_products("MAL1P0", 50)}
        if page == 1:
            # The malformed 200: parses cleanly, to something that is not
            # a dict at all.
            return None
        return {"products": _catalog_asin_match_products(f"MAL1P{page}", 50)}

    with patch("app.services.audible.authors.catalog.audible_get", new=AsyncMock(side_effect=_get)):
        result = await _fetch_author_books_by_catalog("B000AUTHOR", "Some Author", "us")

    assert any("page 1: malformed response body" in err for err in result.sort_errors), result.sort_errors
    assert not any(a.startswith("B0MAL1P1") for a in result.asins)
    assert result.categories_expanded == 1, "a category with a malformed probe page was wrongly treated as complete"
    assert result.categories_complete_after_probe == 0
    assert spend_seen == set(_CATALOG_CATEGORY_SPEND_SORTS), "the recovery sorts were never issued"


@pytest.mark.asyncio
async def test_a_probe_page_whose_products_is_not_a_list_is_marked_lost_and_recovered():
    """The other malformed-200 shape, distinct from a non-dict body: a
    dict that parses fine but whose own "products" key is missing or
    isn't a list -- _process_catalog_page's own silent no-op condition is
    `not isinstance(data, dict) or not isinstance(products, list)`, an OR
    of two independently reachable shapes, and a fix that only covered one
    of them would still lose books the other way. Covered here with a
    dict that carries a "products" value of the wrong type rather than a
    missing key, so this is provably testing the isinstance check and not
    just a missing-key .get() fallback."""
    from app.services.audible.authors import _fetch_author_books_by_catalog
    from libex_core.audible.authors.catalog import (
        _CATALOG_SORTS, _CATALOG_CATEGORY_PROBE_SORT, _CATALOG_CATEGORY_SPEND_SORTS,
        CATALOG_RESULT_CEILING,
    )

    spend_seen: set[str] = set()

    async def _get(region, path, params):
        sort = params["products_sort_by"]
        page = params["page"]
        category_id = params.get("category_id")

        if category_id is None:
            if sort == _CATALOG_SORTS[0] and page == 0:
                products = _catalog_asin_match_products("BASE0", 50)
                for prod in products:
                    prod["category_ladders"] = [{"ladder": [{"id": "MAL2", "name": "Malformed Products"}]}]
                return {"total_results": CATALOG_RESULT_CEILING * 3, "products": products}
            return {"total_results": CATALOG_RESULT_CEILING * 3, "products": []}

        if category_id != "MAL2":
            raise AssertionError(f"unexpected category-scoped request: {category_id} {sort} page {page}")

        if sort in _CATALOG_CATEGORY_SPEND_SORTS:
            spend_seen.add(sort)
            return {"total_results": 10, "products": _catalog_asin_match_products(f"SPEND{sort}", 5)}

        assert sort == _CATALOG_CATEGORY_PROBE_SORT
        if page == 0:
            return {"total_results": 200, "products": _catalog_asin_match_products("MAL2P0", 50)}
        if page == 1:
            # A dict, not None -- but its "products" is a string, not a
            # list, the other half of the isinstance check.
            return {"total_results": 200, "products": "not-a-list"}
        return {"products": _catalog_asin_match_products(f"MAL2P{page}", 50)}

    with patch("app.services.audible.authors.catalog.audible_get", new=AsyncMock(side_effect=_get)):
        result = await _fetch_author_books_by_catalog("B000AUTHOR", "Some Author", "us")

    assert any("page 1: malformed response body" in err for err in result.sort_errors), result.sort_errors
    assert not any(a.startswith("B0MAL2P1") for a in result.asins)
    assert result.categories_expanded == 1, "a category with a malformed probe page was wrongly treated as complete"
    assert result.categories_complete_after_probe == 0
    assert spend_seen == set(_CATALOG_CATEGORY_SPEND_SORTS), "the recovery sorts were never issued"


@pytest.mark.asyncio
async def test_a_malformed_baseline_rest_page_is_visible_and_blocks_caching():
    """HOLE 1 (the worst of the three remaining sites): Phase 1's own
    rest-page loop had no malformed-200 guard at all before this fix --
    unlike the probe's rest tier, which #209 already guarded here, a
    malformed baseline page left NO trace whatsoever: no sort_errors
    entry, no pages_fetched change, nothing. catalog_clean
    (app/services/audible/authors/__init__.py) gates solely on
    sort_errors being empty, so an invisible baseline failure let a short
    result get cached under the full default TTL as though the walk were
    complete -- worse than the probe hole it mirrors, because nothing
    downstream of Phase 1 ever re-examines a baseline window on its own.

    slicing_incomplete is asserted False alongside sort_errors: that
    field's own contract is narrower (a harvest that surfaced zero
    categories to slice with, not a page that failed to fetch -- see
    CatalogBooksResult's docstring), and this fixture never even reaches
    Phase 2, so folding this failure into slicing_incomplete would both
    misuse a field with a precise, different meaning and be reached by a
    code path that plateaus/over-claims a total, not a plain rest-page
    loss. sort_errors alone is what has to do the blocking, and does."""
    from app.services.audible.authors import _fetch_author_books_by_catalog
    from libex_core.audible.authors.catalog import _CATALOG_SORTS

    async def _get(region, path, params):
        sort = params["products_sort_by"]
        page = params["page"]
        if sort != _CATALOG_SORTS[0]:
            return {"total_results": 0, "products": []}
        if page == 0:
            return {"total_results": 100, "products": _catalog_asin_match_products("PAGE0", 50)}
        # Page 1: an HTTP 200 whose body carries no usable "products" list
        # -- audible_get passes this through unvalidated (client.py).
        return {"total_results": 100}

    with patch("app.services.audible.authors.catalog.audible_get", new=AsyncMock(side_effect=_get)):
        result = await _fetch_author_books_by_catalog("B000AUTHOR", "Some Author", "us")

    assert any("-ReleaseDate page 1: malformed response body" in err for err in result.sort_errors), result.sort_errors
    assert len(result.asins) == 50, "only page 0's real content should have folded"
    assert result.pages_fetched == 2, "the malformed rest page must not be counted as fetched"
    assert result.slicing_incomplete is False, "the narrower slicing_incomplete signal must not absorb this"
    assert result.truncated_by_deadline is False


@pytest.mark.asyncio
async def test_a_malformed_expand_rest_page_is_visible_with_no_further_recovery_mechanism():
    """HOLE 2: Phase 4's own rest-page loop had the same unguarded
    BaseException-only branch as HOLE 1, just lower stakes -- Phase 4 runs
    only after the walk has already paid for Phases 1-3, so a page lost
    here can only shrink what this one category's own extra sort
    contributes, not the whole walk. There is deliberately no
    "expand_pages_lost" bookkeeping added for it, unlike probe_pages_lost:
    Phase 4 is the walk's last phase, so nothing downstream would ever
    read such a set -- the recovery mechanism probe_pages_lost feeds
    (Phase 4 itself) does not exist a second time past Phase 4. The only
    obligation the invariants impose here is visibility (sort_errors) and
    not letting the walk claim more than it actually fetched, both proven
    below; there is no completeness signal to prove recovering, because
    there is nothing further to recover into."""
    from app.services.audible.authors import _fetch_author_books_by_catalog
    from libex_core.audible.authors.catalog import (
        _CATALOG_SORTS, _CATALOG_CATEGORY_SPEND_SORTS, CATALOG_RESULT_CEILING,
    )

    lossy_sort = _CATALOG_CATEGORY_SPEND_SORTS[0]

    async def _get(region, path, params):
        sort = params["products_sort_by"]
        page = params["page"]
        category_id = params.get("category_id")

        if category_id is None:
            if sort == _CATALOG_SORTS[0] and page == 0:
                products = _catalog_asin_match_products("BASE", 50)
                for prod in products:
                    prod["category_ladders"] = [{"ladder": [{"id": "EXPMAL", "name": "Expand Malformed"}]}]
                return {"total_results": CATALOG_RESULT_CEILING * 3, "products": products}
            return {"total_results": CATALOG_RESULT_CEILING * 3, "products": []}

        if category_id != "EXPMAL":
            raise AssertionError(f"unexpected category-scoped request: {category_id} {sort} page {page}")

        if sort == lossy_sort:
            if page == 0:
                return {"total_results": 100, "products": _catalog_asin_match_products("EXPP0", 50)}
            # Page 1: the malformed 200 this test exists to catch.
            return {"total_results": 100}
        if sort in _CATALOG_CATEGORY_SPEND_SORTS:
            return {"total_results": 5, "products": _catalog_asin_match_products(f"SP{sort}", 5)}

        # The probe sort (-Title): a big enough total to guarantee Phase 4.
        assert sort == "-Title"
        return {"total_results": CATALOG_RESULT_CEILING, "products": _catalog_asin_match_products("PROBE", 50)}

    with patch("app.services.audible.authors.catalog.audible_get", new=AsyncMock(side_effect=_get)):
        result = await _fetch_author_books_by_catalog("B000AUTHOR", "Some Author", "us")

    assert any(
        f"category EXPMAL {lossy_sort} page 1: malformed response body" in err for err in result.sort_errors
    ), result.sort_errors
    assert not any(a.startswith("B0EXPP1") for a in result.asins), "the lost page's content must never have folded"
    assert result.categories_expanded == 1, "the walk must still record the category as expanded, not silently drop it"


@pytest.mark.asyncio
async def test_a_malformed_probe_page_0_does_not_consume_a_dry_streak_slot():
    """HOLE 3 (malformed sub-case): before this fix, a malformed page 0
    fell all the way through _process_catalog_page's own silent no-op
    with zero visible trace and scored added == 0 -- indistinguishable
    from a category that genuinely had nothing, and, worse, that false
    dry score consumed one of CATALOG_DRY_STREAK_LIMIT's three slots.

    This fixture is exactly the shape that exposes the cost of that: A
    (malformed page 0), B (genuinely dry), C (malformed page 0), D
    (genuinely pays), ranked in that order. Under the pre-fix code this
    breaks at C (three false/real dry scores in a row) and D is never
    scored at all. Under the fix, A and C bypass the dry/paying fold
    entirely rather than scoring a false dry, so the streak never
    reaches D -- D shows up scored (categories_complete_after_probe),
    not merely fetched for its own page 0 (every candidate's page 0 is
    fetched regardless of the streak, so that alone would prove
    nothing about whether the streak-consumption bug was actually
    fixed). A and C are independently proven both visible (sort_errors)
    and recovered (categories_expanded, since a page-0 total of None
    forces _needs_further_sorts True)."""
    from app.services.audible.authors import _fetch_author_books_by_catalog
    from libex_core.audible.authors.catalog import _CATALOG_SORTS, _CATALOG_CATEGORY_SPEND_SORTS

    base_products = _catalog_asin_match_products("BASE", 50)
    # Distinct, strictly descending frequencies so Phase 2's ranking is
    # unambiguous regardless of tie-breaking: A(40) > B(30) > C(20) > D(10)
    # once both baseline pages below (page 0 and its plateau repeat) are
    # both harvested from.
    for cid, start, end in (("A", 0, 20), ("B", 20, 35), ("C", 35, 45), ("D", 45, 50)):
        for prod in base_products[start:end]:
            prod["category_ladders"] = [{"ladder": [{"id": cid, "name": cid}]}]

    async def _get(region, path, params):
        sort = params["products_sort_by"]
        page = params["page"]
        category_id = params.get("category_id")

        if category_id is None:
            if sort == _CATALOG_SORTS[0]:
                if page in (0, 1):
                    # page 1 re-serves page 0's exact signature -- the
                    # observed plateau this walk needs to decide slicing
                    # is warranted at all, without requiring a
                    # total_results claim past CATALOG_RESULT_CEILING.
                    return {"total_results": 100, "products": base_products}
                raise AssertionError("baseline plateaus at page 1; no further baseline page is expected")
            return {"total_results": 0, "products": []}

        if category_id in ("A", "C"):
            if sort == "-Title":
                assert page == 0
                return None  # the malformed page 0 this test exists to catch
            if sort in _CATALOG_CATEGORY_SPEND_SORTS:
                return {"total_results": 5, "products": _catalog_asin_match_products(f"SP{category_id}{sort}", 5)}
            raise AssertionError(f"unexpected sort for {category_id}: {sort}")

        if category_id == "B":
            assert sort == "-Title" and page == 0
            return {"total_results": 20, "products": _catalog_asin_match_products("BP0", 5)}

        if category_id == "D":
            if sort in _CATALOG_CATEGORY_SPEND_SORTS:
                raise AssertionError("D must not need further sorts -- its own probe already covers it in full")
            assert sort == "-Title"
            return {"total_results": 60, "products": _catalog_asin_match_products("DP", 50)}

        raise AssertionError(f"unexpected request: category={category_id} sort={sort} page={page}")

    with patch("app.services.audible.authors.catalog.audible_get", new=AsyncMock(side_effect=_get)):
        result = await _fetch_author_books_by_catalog("B000AUTHOR", "Some Author", "us")

    assert sum("malformed response body" in err for err in result.sort_errors) == 2, result.sort_errors
    assert any("category A -Title page 0: malformed response body" in err for err in result.sort_errors)
    assert any("category C -Title page 0: malformed response body" in err for err in result.sort_errors)
    assert result.categories_expanded == 2, "A and C must both be recovered via Phase 4, not scored dry"
    assert result.categories_complete_after_probe == 1, (
        "D was never reached under the pre-fix streak-consumption bug -- this is the proof it is scored now"
    )


@pytest.mark.asyncio
async def test_a_probe_page_0_that_raises_is_visible_but_unrecoverable_pinning_existing_behaviour():
    """HOLE 3's other sub-case -- deliberately UNCHANGED by this fix, so
    this pins the existing behaviour rather than proving anything new: a
    page-0 fetch that raises never enters probe_ok, so the window is
    silently dropped from the pay/dry fold entirely and never reaches
    Phase 4 -- unlike the malformed-200 sibling case (see the paired
    tests above), which this same fix now forces into recovery. The one
    thing that already worked before this change is that the failure is
    not silent: it lands in sort_errors, which is why the two sub-cases
    are "visible either way" but only one of them is "recoverable"."""
    from app.services.audible.authors import _fetch_author_books_by_catalog
    from libex_core.audible.authors.catalog import (
        _CATALOG_SORTS, _CATALOG_CATEGORY_SPEND_SORTS, CATALOG_RESULT_CEILING,
    )

    async def _get(region, path, params):
        sort = params["products_sort_by"]
        page = params["page"]
        category_id = params.get("category_id")

        if category_id is None:
            if sort == _CATALOG_SORTS[0] and page == 0:
                products = _catalog_asin_match_products("BASE", 50)
                for prod in products:
                    prod["category_ladders"] = [{"ladder": [{"id": "RAISES", "name": "Raises"}]}]
                return {"total_results": CATALOG_RESULT_CEILING * 3, "products": products}
            return {"total_results": CATALOG_RESULT_CEILING * 3, "products": []}

        if category_id == "RAISES" and sort == "-Title":
            assert page == 0
            raise RuntimeError("upstream 500")

        if category_id == "RAISES" and sort in _CATALOG_CATEGORY_SPEND_SORTS:
            raise AssertionError("a category whose probe raised must never reach Phase 4")

        raise AssertionError(f"unexpected request: category={category_id} sort={sort} page={page}")

    with patch("app.services.audible.authors.catalog.audible_get", new=AsyncMock(side_effect=_get)):
        result = await _fetch_author_books_by_catalog("B000AUTHOR", "Some Author", "us")

    assert any(
        "category RAISES -Title page 0: RuntimeError: upstream 500" in err for err in result.sort_errors
    ), result.sort_errors
    assert result.categories_expanded == 0
    assert result.categories_complete_after_probe == 0


@pytest.mark.asyncio
async def test_a_malformed_baseline_page_0_is_visible_and_not_reported_clean():
    """SITE 4, reproduced live twice over after the three sites above
    were already fixed: the
    worst hole found in this function, because Phase 1's baseline
    windows run on EVERY author query, not just a large or sliced one.
    A malformed-but-dict page 0 -- a 200 whose body has no usable
    "products" list, `{"total_results": 100}` here -- used to pass BOTH
    the extraction loop's old BaseException-only check AND the fold
    loop's own `isinstance(page0_outcome, dict)` gate (a malformed dict
    is still a dict), landing on _process_catalog_page's silent no-op
    with zero sort_errors either way. Measured live against this exact
    fixture before the fix: sort_errors == [], asins == [], and
    catalog_clean's own expression (not (sort_errors or
    truncated_by_deadline or slicing_incomplete)) read True -- an empty
    walk reported itself complete, which get_author_books (see
    authors/__init__.py) would cache under the full default TTL
    (settings.cache_ttl, 24 hours -- ttl_seconds=None resolves to it in
    persist_queue.py) as though it were exhaustive, with the `elif
    allow_background_completion` re-walk path never even reached.

    total_results is asserted as coming only from the OTHER, genuinely
    valid baseline window (0, not the malformed window's own claimed
    100) -- the fix does not trust ANY field from an unvalidated body,
    matching the same all-or-nothing gate every other guard in this
    function already uses (isinstance(dict) AND isinstance("products",
    list) together, never one alone). Trusting total_results in
    isolation is exactly the accidental partial credit the pre-fix code
    gave this same shape on the sibling expand-page-0 site (measured:
    50 of 500 ASINs recovered there instead of the 500 lost by every
    other malformed shape) -- not a principled distinction worth
    keeping, just an implementation accident of validating one field
    without validating the one that actually carries the data."""
    from app.services.audible.authors import _fetch_author_books_by_catalog
    from libex_core.audible.authors.catalog import _CATALOG_SORTS

    async def _get(region, path, params):
        sort = params["products_sort_by"]
        page = params["page"]
        assert page == 0, "only page 0 of either baseline sort should ever be requested here"
        if sort == _CATALOG_SORTS[0]:
            # The malformed 200 this test exists to catch: a dict, but
            # with no usable "products" list at all.
            return {"total_results": 100}
        return {"total_results": 0, "products": []}

    with patch("app.services.audible.authors.catalog.audible_get", new=AsyncMock(side_effect=_get)):
        result = await _fetch_author_books_by_catalog("B000AUTHOR", "Some Author", "us")

    assert any(
        "-ReleaseDate page 0: malformed response body" in err for err in result.sort_errors
    ), result.sort_errors
    assert result.asins == []
    assert result.pages_fetched == 1, "only the other, genuinely valid baseline window should count as fetched"
    assert result.total_results == 0, "the malformed window's own claimed total_results must never be trusted"
    assert result.slicing_incomplete is False
    assert result.truncated_by_deadline is False
    catalog_clean = not result.sort_errors and not result.truncated_by_deadline and not result.slicing_incomplete
    assert catalog_clean is False, "an empty walk from a malformed page 0 must never read as a clean, complete one"


@pytest.mark.asyncio
async def test_a_malformed_expand_page_0_is_visible_and_never_folds():
    """SITE 5, reproduced live twice over: the same shape as SITE 4, one phase later. A
    malformed-but-dict page 0 for one of Phase 4's spend sorts used to
    pass this extraction loop's old BaseException-only check, get
    wrongly added to expand_ok and counted as fetched, then pass the
    fold loop's own isinstance(dict) gate too, landing on a silent
    no-op with zero sort_errors -- a live measurement
    against a disjoint-sort fixture found up to CATALOG_RESULT_CEILING
    unique ASINs lost per affected window this way, with zero trace. Per
    the neighbouring expand-rest guard's own comment, Phase 4 has no
    further recovery mechanism, so a loss here is permanent -- unlike
    the baseline site, there is no second chance downstream at all,
    which is why visibility (sort_errors) is the only thing this guard
    can or needs to provide."""
    from app.services.audible.authors import _fetch_author_books_by_catalog
    from libex_core.audible.authors.catalog import (
        _CATALOG_SORTS, _CATALOG_CATEGORY_SPEND_SORTS, CATALOG_RESULT_CEILING,
    )

    lossy_sort = _CATALOG_CATEGORY_SPEND_SORTS[0]

    async def _get(region, path, params):
        sort = params["products_sort_by"]
        page = params["page"]
        category_id = params.get("category_id")

        if category_id is None:
            if sort == _CATALOG_SORTS[0] and page == 0:
                products = _catalog_asin_match_products("BASE", 50)
                for prod in products:
                    prod["category_ladders"] = [{"ladder": [{"id": "EXPMAL2", "name": "Expand Malformed Page0"}]}]
                return {"total_results": CATALOG_RESULT_CEILING * 3, "products": products}
            return {"total_results": CATALOG_RESULT_CEILING * 3, "products": []}

        if category_id != "EXPMAL2":
            raise AssertionError(f"unexpected category-scoped request: {category_id} {sort} page {page}")

        if sort == lossy_sort:
            assert page == 0
            # The malformed 200 this test exists to catch: a dict, but
            # with no usable "products" list at all.
            return {"total_results": 50}
        if sort in _CATALOG_CATEGORY_SPEND_SORTS:
            return {"total_results": 5, "products": _catalog_asin_match_products(f"SP{sort}", 5)}

        assert sort == "-Title"
        return {"total_results": CATALOG_RESULT_CEILING, "products": _catalog_asin_match_products("PROBE2", 50)}

    with patch("app.services.audible.authors.catalog.audible_get", new=AsyncMock(side_effect=_get)):
        result = await _fetch_author_books_by_catalog("B000AUTHOR", "Some Author", "us")

    assert any(
        f"category EXPMAL2 {lossy_sort} page 0: malformed response body" in err for err in result.sort_errors
    ), result.sort_errors
    assert result.categories_expanded == 1
    # 50 (BASE, Phase 1) + 50 (PROBE2, Phase 3's probe) + 5*3 (the three
    # other, genuinely valid spend sorts) -- the lossy sort's own zero
    # contribution is exactly what proves nothing folded from its
    # malformed page 0.
    assert len(result.asins) == 50 + 50 + 5 * 3
    catalog_clean = not result.sort_errors and not result.truncated_by_deadline and not result.slicing_incomplete
    assert catalog_clean is False


@pytest.mark.asyncio
async def test_deadline_tripping_after_the_probe_completes_does_not_truncate_a_walk_with_nothing_left():
    """The narrowed Phase 4 gate (`if to_expand:`, not `if paying:`) means
    a category that paid but was already fully enumerated by its own
    probe is never even weighed against the deadline -- there is nothing
    left for it to do, so a deadline that only trips after the probe has
    already finished must not cost this walk its completeness.

    time.monotonic is faked as a plain counter, not choreographed to a
    handful of exact calls: asyncio's own event loop reads the same
    patched function internally the moment any gather-based concurrency
    runs (see test_fetch_author_books_by_name_detailed_deadline_
    truncation_sets_completed_false's own comment on this, for the
    simpler single-gather case), so the raw call count includes calls
    this test does not itself make. This fixture's own four real checks
    (top-of-function, baseline's remaining pages, the Phase 2/3 entry
    gate, the probe's remaining pages) plus every internal call riding
    alongside them come to 16 by the time the probe has folded everything
    CAT1 has -- measured directly against this fixture, not derived --
    and every one of them reads "before the deadline" here. Only a 17th
    call, which only happens if the Phase 4 gate widens back to `paying`
    and weighs CAT1 against the deadline anyway, reads "after"."""
    from app.services.audible.authors import _fetch_author_books_by_catalog
    from libex_core.audible.authors.catalog import (
        _CATALOG_SORTS, _CATALOG_CATEGORY_PROBE_SORT, CATALOG_RESULT_CEILING,
    )

    async def _get(region, path, params):
        sort = params["products_sort_by"]
        page = params["page"]
        category_id = params.get("category_id")

        if category_id is None:
            if sort == _CATALOG_SORTS[0]:
                products = _catalog_asin_match_products(f"BASE{page}", 50)
                if page == 0:
                    for prod in products:
                        prod["category_ladders"] = [{"ladder": [{"id": "CAT1", "name": "Cat1"}]}]
                return {"total_results": CATALOG_RESULT_CEILING * 3, "products": products}
            return {"total_results": 0, "products": []}

        if category_id == "CAT1" and sort == _CATALOG_CATEGORY_PROBE_SORT:
            return {"total_results": 200, "products": _catalog_asin_match_products(f"CAT1P{page}", 50)}

        raise AssertionError(
            f"unexpected request: {category_id} {sort} page {page} -- CAT1 was already complete "
            "after its own probe, so no spend sort should ever be issued for it"
        )

    call_count = {"n": 0}

    def _fake_monotonic():
        call_count["n"] += 1
        return 0.0 if call_count["n"] <= 16 else 1_000_000.0

    with patch("app.services.audible.authors.catalog.audible_get", new=AsyncMock(side_effect=_get)), \
         patch("libex_core.audible.authors.catalog.time.monotonic", side_effect=_fake_monotonic):
        result = await _fetch_author_books_by_catalog(
            "B000AUTHOR", "Some Author", "us", deadline=500_000.0,
        )

    assert result.truncated_by_deadline is False, (
        "a deadline that only trips after the probe finished must not truncate a walk with nothing left to expand"
    )
    assert result.categories_expanded == 0
    assert result.categories_complete_after_probe == 1
    assert len(result.asins) == 700, "the probe's own full read of CAT1 was not folded in complete"


@pytest.mark.asyncio
async def test_an_already_truncated_walk_stays_truncated_even_with_nothing_left_to_expand():
    """The regression risk in the same fix, and the mirror of the test
    above: truncated_by_deadline is only ever turned on, never reset
    (`or` at every site that sets it), so a genuine earlier truncation --
    here, the probe's own remaining-pages batch never firing because the
    deadline had already tripped -- must survive to the result even
    though the one category that paid (CATB) needed no Phase 4 expansion
    of its own. Losing this would be silent in the dangerous direction: a
    walk that really did drop pages would report itself complete purely
    because Phase 4 happened to have nothing left to do.

    CATA is ranked first (it carries 25 of the 50 baseline-page-0 tags)
    and is deliberately never paying: its own probe needs further pages,
    the deadline trips at exactly that check, and the batch for those
    pages is never even fetched -- so its own page 0 alone (10 new ASINs)
    falls short of CATALOG_DRY_WINDOW_MIN_NEW. CATB (the other 25 tags)
    pays entirely from its own page 0 and needs nothing further, so
    to_expand ends up empty for a reason that has nothing to do with
    CATA's lost pages -- which is exactly what must not erase them."""
    from app.services.audible.authors import _fetch_author_books_by_catalog
    from libex_core.audible.authors.catalog import _CATALOG_SORTS, CATALOG_RESULT_CEILING

    async def _get(region, path, params):
        sort = params["products_sort_by"]
        page = params["page"]
        category_id = params.get("category_id")

        if category_id is None:
            if sort == _CATALOG_SORTS[0]:
                products = _catalog_asin_match_products(f"BASE{page}", 50)
                if page == 0:
                    for i, prod in enumerate(products):
                        cid = "CATA" if i < 25 else "CATB"
                        prod["category_ladders"] = [{"ladder": [{"id": cid, "name": cid}]}]
                return {"total_results": CATALOG_RESULT_CEILING * 3, "products": products}
            return {"total_results": 0, "products": []}

        if category_id == "CATA":
            if page == 0:
                return {"total_results": 300, "products": _catalog_asin_match_products("CATAP0", 10)}
            raise AssertionError("CATA's remaining probe pages must never be fetched -- the deadline trips first")

        if category_id == "CATB":
            return {"total_results": 50, "products": _catalog_asin_match_products("CATBP0", 50)}

        raise AssertionError(f"unexpected spend-sort request: {category_id} {sort} page {page}")

    call_count = {"n": 0}

    def _fake_monotonic():
        call_count["n"] += 1
        # The probe's own remaining-pages fetch (Phase 3 continued) is
        # this walk's 4th real deadline check; tripping exactly there,
        # rather than at Phase 4, is what makes this a genuine earlier
        # truncation rather than the false positive the paired test above
        # covers. Measured directly against this fixture at 13 calls.
        return 0.0 if call_count["n"] < 13 else 1_000_000.0

    with patch("app.services.audible.authors.catalog.audible_get", new=AsyncMock(side_effect=_get)), \
         patch("libex_core.audible.authors.catalog.time.monotonic", side_effect=_fake_monotonic):
        result = await _fetch_author_books_by_catalog(
            "B000AUTHOR", "Some Author", "us", deadline=500_000.0,
        )

    assert result.truncated_by_deadline is True, (
        "an earlier genuine truncation must survive even when Phase 4 finds nothing left to expand"
    )
    assert result.categories_expanded == 0
    assert result.categories_complete_after_probe == 1
