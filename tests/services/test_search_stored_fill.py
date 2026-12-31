"""
The hosted search entry point that adds stored books to a catalog search.

Off, or skipped, it is search() and nothing else: no session, no stored read.
On, Audible's own books are persisted and a stored book never is. Audible
failing is an outage whatever the store holds, and what failed is logged by
class, never by text.
"""

# Standard library
import asyncio
import logging
from unittest.mock import AsyncMock, MagicMock, patch

# Third party
import pytest

# Local
from libex_core.exceptions import AudibleAPIException, NotFoundException
from libex_core.lookup import _fill
from libex_core.storage.read.search import FILL_STATEMENT_TIMEOUT_MS, FillScan
from app.services.audible import search as hosted

ALL_REGIONS = ["us", "uk", "ca", "au", "de", "fr", "it", "es", "jp", "in", "br"]
SECRET = "Zorbleflux"


@pytest.fixture
def on():
    with patch.object(hosted, "get_settings", return_value=MagicMock(search_stored_fill_enabled=True)):
        yield


@pytest.fixture
def slots():
    with patch.object(hosted, "_fill_slots", asyncio.Semaphore(hosted.STORED_FILL_CONCURRENCY)) as s:
        yield s


@pytest.fixture
def persist():
    with patch.object(hosted, "persist_books_background") as p:
        yield p


@pytest.fixture
def factory():
    with patch.object(hosted, "AsyncSessionFactory") as f:
        yield f


def _page(*slot_pairs):
    return _fill.FilledPage([_fill.Slot(kind, record) for kind, record in slot_pairs], 1)


async def _normalized(products, region):
    return [{"asin": p["asin"], "isAvailable": None} for p in products]


# ============================================================
# OFF AND SKIPPED: EXACTLY search()
# ============================================================

@pytest.mark.asyncio
async def test_off_is_search_with_no_session_and_no_stored_fill_work(factory):
    sentinel = [{"asin": "B0OFF00000"}]
    session = MagicMock()
    with (
        patch.object(hosted, "get_settings", return_value=MagicMock(search_stored_fill_enabled=False)),
        patch.object(hosted, "search", new=AsyncMock(return_value=sentinel)) as plain,
        patch.object(_fill, "fill_query") as eligibility,
        patch.object(_fill, "fill_page") as fill,
    ):
        out = await hosted.search_with_stored_fill("de", session, title="Dune", limit=7, page=2)

    assert out is sentinel
    plain.assert_awaited_once_with("de", session, "Dune", None, None, 7, None, None, None, 2)
    factory.assert_not_called()
    eligibility.assert_not_called()
    fill.assert_not_called()
    assert session.mock_calls == []


@pytest.mark.asyncio
async def test_off_returns_what_search_returns_for_the_same_audible_answer(persist):
    with (
        patch.object(hosted, "get_settings", return_value=MagicMock(search_stored_fill_enabled=False)),
        patch.object(hosted, "audible_get", new=AsyncMock(return_value={"products": []})),
    ):
        assert await hosted.search_with_stored_fill("us", MagicMock(), title="Dune") == \
            await hosted.search("us", MagicMock(), title="Dune") == []


@pytest.mark.asyncio
async def test_a_search_that_does_not_qualify_is_search_and_says_why(on, factory, caplog):
    sentinel = [{"asin": "B0INEL0000"}]
    with (
        patch.object(hosted, "search", new=AsyncMock(return_value=sentinel)),
        patch.object(_fill, "fill_page") as fill,
        caplog.at_level(logging.INFO),
    ):
        out = await hosted.search_with_stored_fill("us", MagicMock(), title="Dune", publisher="Tor")

    assert out is sentinel
    fill.assert_not_called()
    factory.assert_not_called()
    skipped = [r for r in caplog.records if r.getMessage() == "Search stored fill skipped"]
    assert [r.reason for r in skipped] == ["ineligible"]


@pytest.mark.asyncio
async def test_a_full_worker_serves_audible_alone_without_waiting_and_says_busy(on, slots, factory, caplog):
    for _ in range(hosted.STORED_FILL_CONCURRENCY):
        await slots.acquire()
    sentinel = [{"asin": "B0BUSY0000"}]
    with (
        patch.object(hosted, "search", new=AsyncMock(return_value=sentinel)),
        patch.object(_fill, "fill_page") as fill,
        caplog.at_level(logging.INFO),
    ):
        out = await asyncio.wait_for(hosted.search_with_stored_fill("us", MagicMock(), title="Dune"), 1)

    assert out is sentinel
    fill.assert_not_called()
    factory.assert_not_called()
    assert [r.reason for r in caplog.records if r.getMessage() == "Search stored fill skipped"] == ["busy"]


@pytest.mark.asyncio
async def test_the_last_free_place_runs_the_fill_and_every_place_is_given_back(on, slots, persist):
    for _ in range(hosted.STORED_FILL_CONCURRENCY - 1):
        await slots.acquire()
    with (
        patch.object(_fill, "stored_reads", return_value=(None, None)),
        patch.object(_fill, "fill_page", new=AsyncMock(return_value=_page())) as fill,
    ):
        assert await hosted.search_with_stored_fill("us", MagicMock(), title="Dune") == []
    fill.assert_awaited_once()
    assert not slots.locked()
    assert slots._value == 1

    with (
        patch.object(_fill, "stored_reads", return_value=(None, None)),
        patch.object(_fill, "fill_page", new=AsyncMock(side_effect=RuntimeError("x"))),
        pytest.raises(AudibleAPIException),
    ):
        await hosted.search_with_stored_fill("us", MagicMock(), title="Dune")
    assert slots._value == 1


# ============================================================
# ON: PERSIST AND CACHE ISOLATION, THE BOUNDARY
# ============================================================

@pytest.mark.asyncio
async def test_only_audibles_books_are_persisted_and_a_stored_book_is_served_as_stored(on, slots, persist, factory):
    stored = {"asin": "B0STORED00", "isAvailable": False, "productState": "NOT_AVAILABLE_FOR_PURCHASE"}
    raw = [{"asin": "B0AUD00001", "x": 1}, {"asin": "B0AUD00002", "x": 2}]
    answer = _page((_fill.AUDIBLE, raw[0]), (_fill.FILL, stored), (_fill.AUDIBLE, raw[1]))
    with (
        patch.object(_fill, "stored_reads", return_value=(None, None)),
        patch.object(_fill, "fill_page", new=AsyncMock(return_value=answer)),
        patch.object(hosted, "filter_products", side_effect=lambda rows: rows),
        patch.object(hosted, "_normalize_search_products", new=_normalized),
    ):
        out = await hosted.search_with_stored_fill("jp", MagicMock(), title="Dune")

    assert [b["asin"] for b in out] == ["B0AUD00001", "B0STORED00", "B0AUD00002"]
    assert out[1] is stored
    persist.assert_called_once()
    persisted, region = persist.call_args.args
    assert [b["asin"] for b in persisted] == ["B0AUD00001", "B0AUD00002"]
    assert region == "jp"
    assert stored not in persisted
    # The writer was handed the flags unsettled; the caller gets them settled.
    assert all(b["isAvailable"] is None for b in persisted)
    assert all(isinstance(out[i]["isAvailable"], bool) for i in (0, 2))


@pytest.mark.asyncio
async def test_a_book_audible_could_not_normalize_is_left_out_not_persisted(on, slots, persist):
    answer = _page((_fill.AUDIBLE, {"asin": "B0BAD00000"}), (_fill.AUDIBLE, {"asin": "B0GOOD0000"}))

    async def one_bad(products, region):
        return [None, {"asin": "B0GOOD0000", "isAvailable": True}]

    with (
        patch.object(_fill, "stored_reads", return_value=(None, None)),
        patch.object(_fill, "fill_page", new=AsyncMock(return_value=answer)),
        patch.object(hosted, "filter_products", side_effect=lambda rows: rows),
        patch.object(hosted, "_normalize_search_products", new=one_bad),
    ):
        out = await hosted.search_with_stored_fill("us", MagicMock(), title="Dune")

    assert [b["asin"] for b in out] == ["B0GOOD0000"]
    assert [b["asin"] for b in persist.call_args.args[0]] == ["B0GOOD0000"]


@pytest.mark.asyncio
async def test_the_fill_runs_on_its_own_sessions_within_the_hosted_budget(on, slots, persist, factory):
    request_session = MagicMock()
    with (
        patch.object(_fill, "stored_reads", return_value=("read", "hydrate")) as reads,
        patch.object(_fill, "fill_page", new=AsyncMock(return_value=_page())) as fill,
    ):
        await hosted.search_with_stored_fill("us", request_session, title="Dune")

    store = reads.call_args.args[0]
    assert isinstance(store, hosted._FillSessions)
    assert store.session() is factory.return_value
    assert request_session.mock_calls == []
    kwargs = fill.call_args.kwargs
    assert kwargs["timeout"] == hosted.STORED_FILL_TIMEOUT_SECONDS == 1.0
    assert (kwargs["read_candidates"], kwargs["hydrate"]) == ("read", "hydrate")


def test_the_postgres_statement_limit_sits_below_the_hosted_fill_budget():
    assert FILL_STATEMENT_TIMEOUT_MS / 1000 < hosted.STORED_FILL_TIMEOUT_SECONDS


@pytest.mark.asyncio
@pytest.mark.parametrize("region", ALL_REGIONS)
async def test_every_region_reaches_audible_and_the_reads(on, slots, persist, region):
    get = AsyncMock(return_value={"products": [], "total_results": 0})
    scan = AsyncMock(return_value=FillScan([], "broad"))
    with (
        patch.object(_fill, "stored_reads", return_value=(scan, None)) as reads,
        patch.object(hosted, "audible_get", new=get),
    ):
        assert await hosted.search_with_stored_fill(region, MagicMock(), title="Dune") == []

    assert get.await_args.args[0] == region
    assert reads.call_args.args[2] == region


@pytest.mark.asyncio
async def test_a_page_past_audibles_end_is_empty_not_an_outage(on, slots, persist):
    scan = AsyncMock(return_value=FillScan([], "broad"))
    with (
        patch.object(_fill, "stored_reads", return_value=(scan, None)),
        patch.object(hosted, "audible_get", new=AsyncMock(side_effect=NotFoundException("gone"))),
    ):
        assert await hosted.search_with_stored_fill("us", MagicMock(), title="Dune", page=3) == []
    persist.assert_not_called()


@pytest.mark.asyncio
async def test_an_audible_outage_is_503_and_the_store_never_answers_for_it(on, slots, persist):
    scan = AsyncMock(return_value=FillScan([], "broad"))
    outage = AudibleAPIException("Audible API returned 503", upstream_status=503)
    with (
        patch.object(_fill, "stored_reads", return_value=(scan, None)),
        patch.object(hosted, "audible_get", new=AsyncMock(side_effect=outage)),
        pytest.raises(AudibleAPIException) as raised,
    ):
        await hosted.search_with_stored_fill("us", MagicMock(), title="Dune")

    assert raised.value.upstream_status == 503
    persist.assert_not_called()


@pytest.mark.asyncio
async def test_a_failure_is_logged_by_class_never_by_text(on, slots, persist, caplog):
    with (
        patch.object(_fill, "stored_reads", return_value=(None, None)),
        patch.object(_fill, "fill_page", new=AsyncMock(side_effect=RuntimeError(SECRET))),
        caplog.at_level(logging.DEBUG),
        pytest.raises(AudibleAPIException) as raised,
    ):
        await hosted.search_with_stored_fill("us", MagicMock(), title=SECRET)

    assert raised.value.message == "Audible search failed"
    failed = [r for r in caplog.records if r.getMessage() == "Search failed"]
    assert [r.error_type for r in failed] == ["RuntimeError"]
    assert SECRET not in " ".join(str(r.__dict__) for r in caplog.records)


@pytest.mark.asyncio
async def test_a_cancelled_search_is_cancelled_not_turned_into_an_outage(on, slots, persist):
    with (
        patch.object(_fill, "stored_reads", return_value=(None, None)),
        patch.object(_fill, "fill_page", new=AsyncMock(side_effect=asyncio.CancelledError)),
        pytest.raises(asyncio.CancelledError),
    ):
        await hosted.search_with_stored_fill("us", MagicMock(), title="Dune")
    assert not slots.locked()
    assert slots._value == hosted.STORED_FILL_CONCURRENCY


@pytest.mark.asyncio
async def test_a_limit_outside_what_audible_takes_is_the_callers_error_not_an_outage(on, slots):
    with pytest.raises(ValueError):
        await hosted.search_with_stored_fill("us", MagicMock(), title="Dune", limit=51)


# ============================================================
# CALL SITES: ONLY THE FILL ENTRY POINT FILLS
# ============================================================

@pytest.mark.asyncio
async def test_search_and_the_quick_search_fallback_never_fill_even_when_on(on, slots, factory):
    with (
        patch.object(hosted, "audible_get", new=AsyncMock(return_value={"products": []})),
        patch.object(hosted, "fetch_suggestion_asins", new=AsyncMock(return_value=[])),
        patch.object(hosted, "search_books_from_db", new=AsyncMock(return_value=[])),
        patch.object(_fill, "fill_query") as eligibility,
        patch.object(_fill, "fill_page") as fill,
    ):
        assert await hosted.search("us", MagicMock(), title="Dune") == []
        assert await hosted.quick_search("Herbert - Dune", "us", MagicMock()) == []

    eligibility.assert_not_called()
    fill.assert_not_called()
    factory.assert_not_called()


@pytest.mark.asyncio
async def test_a_running_fill_holds_one_of_the_workers_places(on, slots, persist):
    held = []

    async def answer(*args, **kwargs):
        held.append(slots._value)
        return _page()

    with (
        patch.object(_fill, "stored_reads", return_value=(None, None)),
        patch.object(_fill, "fill_page", new=answer),
    ):
        await hosted.search_with_stored_fill("us", MagicMock(), title="Dune")

    assert held == [hosted.STORED_FILL_CONCURRENCY - 1]
    assert slots._value == hosted.STORED_FILL_CONCURRENCY


@pytest.mark.asyncio
async def test_the_unpaged_cap_reaches_fill_page_and_defaults_to_none(on, slots, persist):
    with (
        patch.object(_fill, "stored_reads", return_value=(None, None)),
        patch.object(_fill, "fill_page", new=AsyncMock(return_value=_page())) as fill,
    ):
        await hosted.search_with_stored_fill("us", MagicMock(), title="Dune", limit=5, unpaged_cap=9)
        assert fill.call_args.kwargs["unpaged_cap"] == 9
        await hosted.search_with_stored_fill("us", MagicMock(), title="Dune")
        assert fill.call_args.kwargs["unpaged_cap"] is None


@pytest.mark.asyncio
async def test_page_limit_and_region_reach_fill_normalize_and_persist(on, slots, persist):
    answer = _page((_fill.AUDIBLE, {"asin": "B0AUD00001"}))
    normalize = AsyncMock(side_effect=_normalized)
    with (
        patch.object(_fill, "stored_reads", return_value=(None, None)) as reads,
        patch.object(_fill, "fill_page", new=AsyncMock(return_value=answer)) as fill,
        patch.object(hosted, "filter_products", side_effect=lambda rows: rows),
        patch.object(hosted, "_normalize_search_products", new=normalize),
    ):
        await hosted.search_with_stored_fill("fr", MagicMock(), title="Dune", limit=7, page=3)

    kwargs = fill.call_args.kwargs
    assert (kwargs["region"], kwargs["page"], kwargs["limit"]) == ("fr", 3, 7)
    assert reads.call_args.args[2] == "fr"
    assert normalize.call_args.args[1] == "fr"
    assert persist.call_args.args[1] == "fr"


@pytest.mark.asyncio
async def test_a_row_the_real_filter_rejects_is_neither_normalized_nor_persisted(on, slots, persist):
    kept = {"asin": "B0KEPT0000", "title": "Dune"}
    rejected = {"asin": "B0DROP0000"}
    assert hosted.filter_products([kept, rejected]) == [kept]
    answer = _page((_fill.AUDIBLE, kept), (_fill.AUDIBLE, rejected))
    normalize = AsyncMock(side_effect=_normalized)
    with (
        patch.object(_fill, "stored_reads", return_value=(None, None)),
        patch.object(_fill, "fill_page", new=AsyncMock(return_value=answer)),
        patch.object(hosted, "_normalize_search_products", new=normalize),
    ):
        out = await hosted.search_with_stored_fill("us", MagicMock(), title="Dune")

    assert [b["asin"] for b in out] == ["B0KEPT0000"]
    assert normalize.call_args.args[0] == [kept]
    assert [b["asin"] for b in persist.call_args.args[0]] == ["B0KEPT0000"]


@pytest.mark.asyncio
async def test_a_qualifying_search_with_a_free_place_logs_no_skip(on, slots, persist, caplog):
    with (
        patch.object(_fill, "stored_reads", return_value=(None, None)),
        patch.object(_fill, "fill_page", new=AsyncMock(return_value=_page())),
        caplog.at_level(logging.INFO),
    ):
        await hosted.search_with_stored_fill("us", MagicMock(), title="Dune")
    assert [r for r in caplog.records if r.getMessage() == "Search stored fill skipped"] == []


@pytest.mark.asyncio
async def test_a_page_beyond_the_first_of_an_unpaged_search_is_the_callers_error(on, slots, factory):
    with (
        patch.object(_fill, "fill_page") as fill,
        pytest.raises(ValueError),
    ):
        await hosted.search_with_stored_fill("us", MagicMock(), title="Dune", page=1, unpaged_cap=9)
    fill.assert_not_called()
    factory.assert_not_called()
