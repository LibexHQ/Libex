"""
The seeder's profile work: one call per series that serves both the book list
and the series profile, and an author profile fetched per region only when
its last confirmed fetch is missing or over 30 days old.
"""

# Standard library
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch

# Third party
import pytest

# Core
from libex_core.exceptions import AudibleAPIException

# Services
from app.services import seeder

_GET = "app.services.audible.audible_get"
_NOW = datetime.now(timezone.utc)


class _CM:
    def __init__(self, session):
        self._session = session

    async def __aenter__(self):
        return self._session

    async def __aexit__(self, *exc):
        return False


def _session(rows):
    result = MagicMock()
    result.fetchall.return_value = rows
    session = AsyncMock()
    session.execute = AsyncMock(return_value=result)
    return session


def _answer(asin="B0SERIES01"):
    return {"response_groups": ["relationships", "rating"], "product": {
        "asin": asin, "title": "A Series", "authors": [{"name": "An Author"}],
        "relationships": [{"asin": "B0BOOK0001", "relationship_type": "product"}],
    }}


async def _run_series(get, written="B0SERIES01"):
    upsert = AsyncMock(return_value=written)
    stamp = AsyncMock()
    with patch(_GET, new=get), \
         patch.object(seeder, "SessionFactory", return_value=_CM(_session([("B0SERIES01",)]))), \
         patch.object(seeder, "_get_missing_asins", new=AsyncMock(return_value=[])), \
         patch.object(seeder, "upsert_series_profile", new=upsert), \
         patch.object(seeder, "_stamp_series", new=stamp):
        stats = await seeder._expand_series("jp", delay=0)
    return stats, get, upsert, stamp


@pytest.mark.asyncio
async def test_a_series_costs_one_call_and_persists_its_profile_from_it():
    stats, get, upsert, stamp = await _run_series(AsyncMock(return_value=_answer()))
    assert get.await_count == 1
    region, _, params = get.await_args.args
    assert region == "jp"
    assert "relationships" in params["response_groups"] and "rating" in params["response_groups"]
    profile = upsert.await_args.args[1]
    assert profile["region"] == "jp" and profile["authors"][0]["name"] == "An Author"
    assert "relationships" not in profile.get("audibleExtras", {})
    assert upsert.await_args.kwargs == {"confirm": True}
    stamp.assert_awaited_once_with("B0SERIES01", "jp")
    assert stats["series_processed"] == 1


@pytest.mark.asyncio
async def test_a_series_whose_profile_did_not_write_is_not_stamped():
    stats, _, _, stamp = await _run_series(AsyncMock(return_value=_answer()), written=None)
    stamp.assert_not_awaited()
    assert stats["series_processed"] == 0


@pytest.mark.asyncio
async def test_an_outage_writes_no_profile_and_stamps_nothing():
    stats, _, upsert, stamp = await _run_series(AsyncMock(side_effect=AudibleAPIException("down")))
    upsert.assert_not_awaited()
    stamp.assert_not_awaited()
    assert stats["errors"] == 1


# Section: author profiles

@pytest.mark.parametrize("checked, fetched", [
    (None, True),
    (_NOW - timedelta(days=31), True),
    (_NOW - timedelta(days=29), False),
])
@pytest.mark.asyncio
async def test_an_author_profile_is_fetched_only_when_null_or_over_30_days(checked, fetched):
    get_author = AsyncMock()
    with patch.object(seeder, "get_author", new=get_author), \
         patch.object(seeder, "SessionFactory", return_value=_CM(AsyncMock())):
        await seeder._refresh_author_profile("B00AUTHOR1", "de", checked, 0)
    assert get_author.await_count == (1 if fetched else 0)
    if fetched:
        assert get_author.await_args.args[:2] == ("B00AUTHOR1", "de")


@pytest.mark.asyncio
async def test_a_failed_profile_fetch_does_not_fail_the_author():
    with patch.object(seeder, "get_author", new=AsyncMock(side_effect=AudibleAPIException("down"))), \
         patch.object(seeder, "SessionFactory", return_value=_CM(AsyncMock())):
        await seeder._refresh_author_profile("B00AUTHOR1", "us", None, 0)


@pytest.mark.asyncio
async def test_expand_authors_hands_each_authors_own_check_time_and_region():
    refresh = AsyncMock()
    rows = [(1, "B00AUTHOR1", "A", None), (2, "B00AUTHOR2", "B", _NOW)]
    with patch.object(seeder, "SessionFactory", return_value=_CM(_session(rows))), \
         patch.object(seeder, "_refresh_author_profile", new=refresh), \
         patch.object(seeder, "fetch_author_books_by_name", new=AsyncMock(return_value=([], 0))), \
         patch.object(seeder, "_stamp_author", new=AsyncMock()):
        await seeder._expand_authors("br", delay=0)
    assert [c.args for c in refresh.await_args_list] == [
        ("B00AUTHOR1", "br", None, 0), ("B00AUTHOR2", "br", _NOW, 0),
    ]


@pytest.mark.asyncio
async def test_a_db_fallback_answer_stamps_nothing():
    # get_author's DB fallback persists nothing; the stamp rides only on the
    # background persist of an Audible answer.
    from app.services.audible.authors import profile

    persist = MagicMock()
    with patch.object(profile, "_fetch_author_details", new=AsyncMock(side_effect=AudibleAPIException("down"))), \
         patch.object(profile, "get_author_from_db", new=AsyncMock(return_value={"asin": "B00AUTHOR1"})), \
         patch.object(profile, "persist_author_background", new=persist):
        out = await profile.get_author("B00AUTHOR1", "us", AsyncMock())
    assert out == {"asin": "B00AUTHOR1"}
    persist.assert_not_called()
