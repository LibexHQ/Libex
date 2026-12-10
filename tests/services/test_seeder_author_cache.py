"""
The seeder's stale-profile refresh must ask Audible, never the response
cache: a cache hit persists nothing, so it would neither refresh the profile
nor stamp it, and the author would be re-asked on every expansion.
"""

# Standard library
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch

# Third party
import pytest

# Services
from app.services import seeder


@pytest.mark.asyncio
async def test_stale_profile_refresh_bypasses_cache():
    stale = datetime.now(timezone.utc) - timedelta(days=seeder.AUTHOR_PROFILE_STALE_DAYS + 1)
    factory = MagicMock()
    factory.return_value.__aenter__ = AsyncMock(return_value=MagicMock())
    factory.return_value.__aexit__ = AsyncMock(return_value=False)
    with patch.object(seeder, "SessionFactory", factory), \
         patch.object(seeder, "get_author", new=AsyncMock(return_value={})) as ga:
        await seeder._refresh_author_profile("B001IGFHW6", "us", stale, 0)
    ga.assert_awaited_once()
    assert ga.await_args.kwargs["use_cache"] is False


@pytest.mark.asyncio
async def test_fresh_profile_is_not_refetched():
    fresh = datetime.now(timezone.utc)
    with patch.object(seeder, "get_author", new=AsyncMock()) as ga:
        await seeder._refresh_author_profile("B001IGFHW6", "us", fresh, 0)
    ga.assert_not_awaited()
