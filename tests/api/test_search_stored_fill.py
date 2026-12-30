"""
Which routes call the stored-fill search, the ABS fields that disclose a fill,
and the status table with the setting on and off.
"""

# Standard library
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

# Third party
import pytest
from httpx import AsyncClient, ASGITransport

# Local
from app.main import app
from app.services.audible import search as search_service
from libex_core.cli._args import REGIONS
from libex_core.models import AbsBookResponse, to_abs_book
from tests.api.test_search import MOCK_BOOK

FILL = "app.api.routes.search.router.search_with_stored_fill"


@pytest.fixture
async def client():
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c


def _setting(on: bool):
    return patch.object(search_service, "get_settings", return_value=SimpleNamespace(search_stored_fill_enabled=on))


# ============================================================
# The two routes call the fill, with their region and limits
# ============================================================

@pytest.mark.asyncio
@pytest.mark.parametrize("region", REGIONS)
async def test_search_hands_every_region_to_the_fill(client, region):
    with patch(FILL, new_callable=AsyncMock, return_value=[MOCK_BOOK]) as mock:
        response = await client.get(f"/search?title=Dune&region={region}&limit=7&page=2")
    assert response.status_code == 200
    args = mock.await_args.args
    assert args[0] == region
    assert args[5] == 7 and args[9] == 2
    assert "unpaged_cap" not in mock.await_args.kwargs


@pytest.mark.asyncio
@pytest.mark.parametrize("region", REGIONS)
async def test_abs_search_hands_every_region_and_the_cap_to_the_fill(client, region):
    with patch(FILL, new_callable=AsyncMock, return_value=[MOCK_BOOK]) as mock:
        response = await client.get(f"/{region}/search?title=Dune")
    assert response.status_code == 200
    assert mock.await_args.args[0] == region
    assert mock.await_args.args[5] == 5
    assert mock.await_args.kwargs["unpaged_cap"] == 9


@pytest.mark.asyncio
async def test_abs_search_bad_region_never_reaches_the_fill(client):
    with patch(FILL, new_callable=AsyncMock) as mock:
        response = await client.get("/xx/search?title=Dune")
    assert response.status_code == 404
    mock.assert_not_awaited()


# ============================================================
# Every other search path stays on plain search()
# ============================================================

@pytest.mark.asyncio
async def test_narrator_books_never_calls_the_fill(client):
    with patch(FILL, new_callable=AsyncMock) as fill, \
            patch("app.api.routes.narrators.router.search", new_callable=AsyncMock, return_value=[MOCK_BOOK]) as plain:
        response = await client.get("/narrator/books?name=Someone")
    assert response.status_code == 200
    plain.assert_awaited_once()
    fill.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["/quick-search?keywords=a", "/us/quick-search/search?keywords=a"])
async def test_quick_search_routes_never_call_the_fill(client, path):
    with patch(FILL, new_callable=AsyncMock) as fill, \
            patch("app.api.routes.search.router.quick_search", new_callable=AsyncMock, return_value=[MOCK_BOOK]):
        response = await client.get(path)
    assert response.status_code == 200
    fill.assert_not_awaited()


@pytest.mark.asyncio
async def test_plain_search_reads_no_store_with_the_setting_on():
    fill_query = MagicMock(side_effect=AssertionError("search() must not fill"))
    with _setting(True), patch.object(search_service._fill, "fill_query", fill_query), \
            patch.object(search_service, "fetch_search_products", AsyncMock(return_value=[])):
        assert await search_service.search("us", MagicMock(), title="Dune") == []
    fill_query.assert_not_called()


@pytest.mark.asyncio
async def test_quick_search_compound_fallback_stays_on_plain_search_with_the_setting_on():
    fill = AsyncMock(side_effect=AssertionError("the fallback must not fill"))
    plain = AsyncMock(return_value=[MOCK_BOOK])
    with _setting(True), patch.object(search_service, "search_with_stored_fill", fill), \
            patch.object(search_service, "search", plain), \
            patch.object(search_service, "fetch_suggestion_asins", AsyncMock(return_value=[])):
        books = await search_service.quick_search("Author - Title", "us", MagicMock())
    assert books == [MOCK_BOOK]
    plain.assert_awaited_once()
    fill.assert_not_awaited()


# ============================================================
# Status table: the route answers what the service hands it
# ============================================================

@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["/search?title=Dune", "/us/search?title=Dune"])
@pytest.mark.parametrize("on", [False, True])
@pytest.mark.parametrize("rows, status", [([MOCK_BOOK], 200), ([], 404)])
async def test_status_through_the_real_entry_point_with_the_setting_either_way(client, path, on, rows, status):
    """Through search_with_stored_fill itself, with the fill not applying (so what it
    hands back is search()'s answer): rows are 200 and none is 404, on or off."""
    plain = AsyncMock(return_value=rows)
    with _setting(on), patch.object(search_service, "search", plain), \
            patch.object(search_service._fill, "fill_query", return_value=(None, "ineligible")):
        response = await client.get(path)
    assert response.status_code == status
    if status == 404:
        assert response.json()["error"] == "No books found"
    plain.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["/search?title=Dune", "/us/search?title=Dune"])
async def test_a_fill_that_returns_stored_rows_for_an_empty_audible_answer_is_a_200(client, path):
    with patch(FILL, new_callable=AsyncMock, return_value=[{**MOCK_BOOK, "productState": "Delisted"}]):
        response = await client.get(path)
    assert response.status_code == 200
    body = response.json()
    rows = body if isinstance(body, list) else body["matches"]
    assert rows[0]["productState"] == "Delisted"


@pytest.mark.asyncio
async def test_setting_off_the_fill_entry_is_plain_search_whatever_the_route():
    plain = AsyncMock(return_value=[MOCK_BOOK])
    fill_query = MagicMock(side_effect=AssertionError("off must not fill"))
    with _setting(False), patch.object(search_service, "search", plain), \
            patch.object(search_service._fill, "fill_query", fill_query):
        books = await search_service.search_with_stored_fill("us", MagicMock(), "Dune", unpaged_cap=9)
    assert books == [MOCK_BOOK]
    fill_query.assert_not_called()


# ============================================================
# ABS fields
# ============================================================

def test_abs_book_defaults_match_book_response():
    book = AbsBookResponse(asin="B000000001")
    assert book.isAvailable is False
    assert book.productState is None


def test_to_abs_book_carries_the_state_marker_and_availability():
    got = to_abs_book({**MOCK_BOOK, "isAvailable": True, "productState": "Delisted"})
    assert got.isAvailable is True
    assert got.productState == "Delisted"


def test_to_abs_book_without_them_keeps_the_defaults():
    plain = {k: v for k, v in MOCK_BOOK.items() if k != "isAvailable"}
    got = to_abs_book(plain)
    assert got.isAvailable is False and got.productState is None


def test_abs_existing_fields_keep_their_order_and_the_new_ones_come_last():
    names = list(AbsBookResponse.model_fields)
    assert names[:15] == [
        "asin", "title", "subtitle", "description", "cover", "publisher", "publishedYear", "isbn",
        "language", "duration", "author", "narrator", "tags", "genres", "series",
    ]
    assert names[15:] == ["isAvailable", "productState"]


@pytest.mark.asyncio
async def test_abs_route_output_carries_productstate(client):
    with patch(FILL, new_callable=AsyncMock, return_value=[{**MOCK_BOOK, "productState": "Delisted"}]):
        body = (await client.get("/us/search?title=Dune")).json()
    assert body["matches"][0]["productState"] == "Delisted"
    assert body["matches"][0]["isAvailable"] is True
