"""
normalize_series' authors, narrators, genres and rating: null when the payload
did not carry the key, a list (possibly empty) when it did, and the raw keys
left whole in audibleExtras. Plus the shared rating parser's null guard, for
books and series alike.
"""

# Third party
import pytest

# Core
from libex_core.audible._product_fields import _parse_rating
from libex_core.audible.books import normalize_product
from libex_core.audible.series import (
    SERIES_RESPONSE_GROUPS,
    fetch_series,
    normalize_series,
)

ASIN = "B0SERIES01"
_RATING = {"num_reviews": 4, "overall_distribution": {"average_rating": 4.5, "num_ratings": 9}}


def test_the_series_groups_ask_for_the_profile_keys():
    for group in ("contributors", "category_ladders", "rating"):
        assert group in SERIES_RESPONSE_GROUPS


def test_a_payload_without_the_keys_is_unknown_not_empty():
    series = normalize_series({"asin": ASIN, "title": "S"}, "us")
    for key in ("authors", "narrators", "genres", "rating", "numRatings", "numReviews"):
        assert series[key] is None


def test_a_payload_with_empty_lists_is_empty_not_unknown():
    series = normalize_series(
        {"asin": ASIN, "title": "S", "authors": [], "narrators": [], "category_ladders": []}, "us"
    )
    assert series["authors"] == [] and series["narrators"] == [] and series["genres"] == []


def test_each_key_fills_only_its_own_field():
    only_authors = normalize_series({"asin": ASIN, "authors": [{"name": "A"}]}, "de")
    assert only_authors["authors"][0]["region"] == "de"
    assert only_authors["authors"][0]["regions"] == ["de"]
    assert only_authors["narrators"] is None and only_authors["genres"] is None
    only_narrators = normalize_series({"asin": ASIN, "narrators": [{"name": "N"}]}, "us")
    assert only_narrators["narrators"] == [{"name": "N", "updatedAt": None}]
    assert only_narrators["authors"] is None


def test_rating_scalars_are_read_from_their_depths():
    series = normalize_series({"asin": ASIN, "rating": _RATING}, "us")
    assert (series["rating"], series["numRatings"], series["numReviews"]) == (4.5, 9, 4)


def test_a_nameless_contributor_leaves_the_field_but_not_the_extras():
    raw = {"asin": ASIN, "authors": [{"name": "A"}, {"asin": "B000000001"}]}
    series = normalize_series(raw, "us")
    assert [a["name"] for a in series["authors"]] == ["A"]
    assert series["audibleExtras"]["authors"] == raw["authors"]


def test_the_raw_profile_keys_reach_the_extras_whole():
    raw = {
        "asin": ASIN, "authors": [{"name": "A"}], "narrators": [{"name": "N"}],
        "category_ladders": [{"ladder": [{"id": "1", "name": "G"}]}], "rating": _RATING,
        "publisher_name": "Placeholder",
    }
    extras = normalize_series(raw, "us")["audibleExtras"]
    for key in ("authors", "narrators", "category_ladders", "rating", "publisher_name"):
        assert extras[key] == raw[key]


def test_relationships_are_not_carried_in_the_extras():
    raw = {"asin": ASIN, "title": "S", "relationships": [{"asin": "B0BOOK0001"}]}
    assert "audibleExtras" not in normalize_series(raw, "us")
    kept = normalize_series({**raw, "language": "english"}, "us")
    assert kept["audibleExtras"] == {"language": "english"}


@pytest.mark.parametrize("rating", [None, "4.5", []])
def test_a_rating_that_is_not_an_object_raises_for_books_and_series(rating):
    # The raise is the less-data guard: the caller falls back to what it holds.
    with pytest.raises(TypeError):
        normalize_series({"asin": ASIN, "rating": rating}, "us")
    with pytest.raises(TypeError):
        normalize_product({"asin": ASIN, "rating": rating}, "us")


def test_a_null_distribution_raises_and_an_absent_one_is_none():
    with pytest.raises(TypeError):
        _parse_rating({"rating": {"overall_distribution": None, "num_reviews": 3}})
    assert _parse_rating({"rating": {"num_reviews": 3}}) == {
        "rating": None, "numRatings": None, "numReviews": 3,
    }


async def test_with_relationships_adds_the_group_to_the_one_request():
    seen = []

    async def get(region, path, params):
        seen.append((region, params["response_groups"]))
        return {"response_groups": ["a", "b"], "product": {"asin": ASIN}}

    await fetch_series(get, ASIN, "uk")
    await fetch_series(get, ASIN, "uk", with_relationships=True)
    assert seen[0] == ("uk", SERIES_RESPONSE_GROUPS)
    assert seen[1] == ("uk", SERIES_RESPONSE_GROUPS + ", relationships")
