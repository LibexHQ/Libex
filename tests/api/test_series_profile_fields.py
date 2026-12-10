"""
The series profile fields (authors, narrators, genres, rating, numRatings,
numReviews) through every route that builds a series body: present when the
record carries them, null (never []) when it does not.
"""

# Standard library
from unittest.mock import AsyncMock, MagicMock, patch

# Third party
import pytest
from httpx import AsyncClient, ASGITransport

# Local
from app.db.session import get_session
from app.main import app

PROFILE_KEYS = ("authors", "narrators", "genres", "rating", "numRatings", "numReviews")
BASE = {"asin": "B0SERIES1X", "name": "A Series", "region": "us"}
PROFILE = {
    "authors": [{"name": "An Author", "asin": None}],
    "narrators": [{"name": "A Narrator"}],
    "genres": [],
    "rating": 0.0,
    "numRatings": 0,
    "numReviews": 0,
}


@pytest.fixture
async def client():
    app.dependency_overrides[get_session] = lambda: MagicMock()
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
            yield c
    finally:
        app.dependency_overrides.pop(get_session, None)


def _routes():
    return [
        ("/series/B0SERIES1X", "app.api.routes.series.router.get_series", False),
        ("/series/search?name=a", "app.api.routes.series.router.search_series", True),
        ("/db/series/B0SERIES1X", "app.api.routes.db.router.get_series_from_db", False),
        ("/db/search/series?name=ab", "app.api.routes.db.search.search_series_ranked_from_db", True),
    ]


@pytest.mark.parametrize("url,target,is_list", _routes())
async def test_profile_fields_round_trip_and_default_to_null(client, url, target, is_list):
    for record, expected in (
        ({**BASE, **PROFILE}, {**PROFILE, "authors": [{"id": None, "asin": None, "name": "An Author",
                                                      "region": None, "regions": [], "image": None,
                                                      "updatedAt": None}],
                               "narrators": [{"name": "A Narrator", "updatedAt": None}]}),
        (dict(BASE), {k: None for k in PROFILE_KEYS}),
    ):
        value = [record] if is_list else record
        with patch(target, AsyncMock(return_value=value)):
            response = await client.get(url)
        assert response.status_code == 200, response.text
        body = response.json()
        body = body[0] if is_list else body
        assert {k: body[k] for k in PROFILE_KEYS} == expected
