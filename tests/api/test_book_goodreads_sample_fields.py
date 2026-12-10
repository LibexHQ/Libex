"""
The goodreadsRatings, sampleUrl and isPreviewEnabled book fields.

Every book route builds its body through BookResponse, so the model and a
couple of routes cover the lot. A dict that lacks the keys (a stored row or
cache entry from before they existed) must still validate, with null.
"""

# Standard library
from unittest.mock import AsyncMock, patch

# Third party
import pytest

# Local
from libex_core.models import AbsBookResponse, BookResponse, to_abs_book
from tests.api.test_books import MOCK_BOOK

NEW_BOOK_KEYS = ("goodreadsRatings", "sampleUrl", "isPreviewEnabled")
RATINGS = {"count": "395,108 ratings", "rating": "4.0 on", "rating_num": 4.0}
WITH_FIELDS = {
    **MOCK_BOOK,
    "goodreadsRatings": RATINGS,
    "sampleUrl": "https://example.test/sample.mp3",
    "isPreviewEnabled": False,
}


def test_model_round_trips_the_fields_and_defaults_them_to_null():
    dumped = BookResponse(**WITH_FIELDS).model_dump()
    assert dumped["goodreadsRatings"] == RATINGS
    assert dumped["sampleUrl"] == "https://example.test/sample.mp3"
    assert dumped["isPreviewEnabled"] is False
    bare = BookResponse(**MOCK_BOOK).model_dump()
    assert all(bare[k] is None for k in NEW_BOOK_KEYS)


def test_goodreads_ratings_keeps_a_key_audible_adds_and_rejects_a_wrong_type():
    kept = BookResponse(**{**MOCK_BOOK, "goodreadsRatings": {**RATINGS, "new_key": 7}})
    assert kept.model_dump()["goodreadsRatings"]["new_key"] == 7
    with pytest.raises(ValueError):
        BookResponse(**{**MOCK_BOOK, "goodreadsRatings": {"rating_num": "not a number"}})


@pytest.mark.asyncio
@pytest.mark.parametrize("path,target", [
    ("/book/B08G9PRS1K", "app.api.routes.books.router.get_book_by_asin"),
    ("/db/book/B08G9PRS1K", "app.api.routes.db.router.get_book_from_db"),
])
async def test_routes_serve_the_fields_and_null_when_the_dict_lacks_them(async_client, path, target):
    with patch(target, new_callable=AsyncMock) as mock:
        mock.return_value = WITH_FIELDS
        served = (await async_client.get(path)).json()
        mock.return_value = MOCK_BOOK
        bare = (await async_client.get(path)).json()
    assert served["goodreadsRatings"] == RATINGS
    assert served["sampleUrl"] == "https://example.test/sample.mp3"
    assert served["isPreviewEnabled"] is False
    assert all(bare[k] is None for k in NEW_BOOK_KEYS)


def test_abs_responses_do_not_gain_the_fields():
    assert not set(NEW_BOOK_KEYS) & set(AbsBookResponse.model_fields)
    assert not set(NEW_BOOK_KEYS) & set(to_abs_book(WITH_FIELDS).model_dump())
