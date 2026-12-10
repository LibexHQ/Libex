"""
goodreadsRatings, sampleUrl and isPreviewEnabled out of the book normalizer:
served as Audible sent them, null when Audible said nothing, and a value the
field cannot carry served as null with the raw key kept in audibleExtras so
nothing Audible sent is lost.
"""

# Third party
import pytest

# Local
from libex_core.audible.books import (
    BOOK_RESPONSE_GROUPS,
    _REPRODUCED_KEYS,
    explicit_null_fields,
    normalize_product,
)

ASIN = "B0GRSAMPLE"
GOODREADS = {"count": "395,108 ratings", "rating": "4.0 on", "rating_num": 4.0}
KEYS = ("goodreads_ratings", "sample_url", "is_preview_enabled")
FIELDS = {"goodreads_ratings": "goodreadsRatings", "sample_url": "sampleUrl",
          "is_preview_enabled": "isPreviewEnabled"}


def _product(**extra):
    return {"asin": ASIN, "title": "A Book", **extra}


def test_the_groups_ask_for_goodreads_and_sample_but_not_reviews():
    groups = {g.strip() for g in BOOK_RESPONSE_GROUPS.split(",")}
    assert {"goodreads_ratings", "sample"} <= groups
    assert "reviews" not in groups


def test_present_values_are_served_as_sent_and_leave_the_blob():
    book = normalize_product(_product(
        goodreads_ratings=GOODREADS, sample_url="https://x/s.mp3", is_preview_enabled=True,
    ), "us")
    assert book["goodreadsRatings"] == GOODREADS
    assert book["sampleUrl"] == "https://x/s.mp3"
    assert book["isPreviewEnabled"] is True
    assert not set(KEYS) & set(book["audibleExtras"] or {})
    assert "extrasWithheld" not in book


def test_absent_keys_are_null_not_a_default():
    book = normalize_product(_product(), "de")
    assert (book["goodreadsRatings"], book["sampleUrl"], book["isPreviewEnabled"]) == (None, None, None)


def test_us_carries_goodreads_and_a_region_without_it_serves_null():
    us = normalize_product(_product(goodreads_ratings=GOODREADS, sample_url="u"), "us")
    uk = normalize_product(_product(sample_url="u"), "uk")
    assert us["goodreadsRatings"] == GOODREADS
    assert uk["goodreadsRatings"] is None and uk["sampleUrl"] == "u"


def test_a_sample_url_is_kept_when_preview_is_disabled():
    book = normalize_product(_product(sample_url="https://x/s.mp3", is_preview_enabled=False), "us")
    assert book["sampleUrl"] == "https://x/s.mp3"
    assert book["isPreviewEnabled"] is False


def test_extra_goodreads_keys_are_kept():
    value = {**GOODREADS, "new_key": 1}
    assert normalize_product(_product(goodreads_ratings=value), "us")["goodreadsRatings"] == value


@pytest.mark.parametrize("key,bad", [
    ("goodreads_ratings", "4.0"),
    ("goodreads_ratings", ["x"]),
    ("goodreads_ratings", {"count": 5}),
    ("goodreads_ratings", {"rating": ["4"]}),
    ("goodreads_ratings", {"rating_num": "4.0"}),
    ("goodreads_ratings", {"rating_num": True}),
    ("sample_url", 12),
    ("sample_url", {"url": "x"}),
    ("is_preview_enabled", "true"),
    ("is_preview_enabled", 1),
])
def test_a_malformed_value_is_null_and_rides_in_the_blob_as_sent(key, bad):
    book = normalize_product(_product(**{key: bad}), "us")
    assert book[FIELDS[key]] is None
    assert book["audibleExtras"][key] == bad


def test_a_well_formed_value_beside_a_malformed_one_is_unaffected():
    book = normalize_product(_product(goodreads_ratings="bad", sample_url="u"), "us")
    assert book["sampleUrl"] == "u"
    assert "sample_url" not in book["audibleExtras"]


def test_explicit_nulls_are_reported_for_the_scalars_and_serve_null():
    raw = _product(sample_url=None, is_preview_enabled=None, goodreads_ratings=None)
    assert explicit_null_fields(raw) == ("sampleUrl", "isPreviewEnabled")
    book = normalize_product(raw, "us")
    assert (book["goodreadsRatings"], book["sampleUrl"], book["isPreviewEnabled"]) == (None, None, None)
    assert explicit_null_fields(_product()) == ()


def test_the_keys_are_reproduced_keys():
    assert set(KEYS) <= _REPRODUCED_KEYS
