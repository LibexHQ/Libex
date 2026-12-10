"""
Books service unit tests.
Tests normalization and helper functions without hitting Audible.
"""

# Standard library
import asyncio
import json
import time
from unittest.mock import AsyncMock, patch

# Third party
import pytest

# Local
from app.services.audible.books import get_books_by_asins
from libex_core.audible.books import (
    _best_image,
    _parse_series,
    _parse_plans,
    _parse_release_date,
    filter_products as _filter_products,
    normalize_product as _normalize_product,
    settle_flags as _settle_flags,
)
from libex_core.audible._product_fields import (
    _parse_authors,
    _parse_genres,
    _parse_narrators,
)
from app.services.cache.manager import book_key
from app.core.response_headers import (
    REASON_HYDRATION_DEADLINE,
    REASON_HYDRATION_FAILED,
    REASON_HYDRATION_NOT_FOUND,
    ResponseFacts,
    SOURCE_AUDIBLE,
    SOURCE_CACHE,
    SOURCE_DB,
)
from libex_core.exceptions import AudibleAPIException


# ============================================================
# IMAGE TESTS
# ============================================================

def test_best_image_returns_highest_resolution():
    """Returns URL for highest resolution image."""
    images = {"500": "http://example.com/500.jpg", "2400": "http://example.com/2400.jpg"}
    result = _best_image(images)
    assert result == "http://example.com/2400.jpg"


def test_best_image_strips_size_suffix():
    images = {"500": "http://example.com/image._SX500_.jpg"}
    result = _best_image(images)
    assert result is not None
    assert "._" not in result


def test_best_image_returns_none_for_empty():
    """Returns None for empty image dict."""
    assert _best_image({}) is None


def test_best_image_returns_none_for_none():
    """Returns None for None input."""
    assert _best_image(None) is None


# ============================================================
# RELEASE DATE TESTS
# ============================================================

def test_parse_release_date_converts_to_iso():
    """Converts Audible date string to ISO 8601 format in the shape AudiMeta's .toISO() produces."""
    result = _parse_release_date("2021-03-02")
    assert result == "2021-03-02T00:00:00+00:00"


def test_parse_release_date_returns_none_for_none():
    """Returns None for None input."""
    assert _parse_release_date(None) is None


def test_parse_release_date_returns_none_for_empty():
    """Returns None for empty string."""
    assert _parse_release_date("") is None


def test_parse_release_date_includes_timezone():
    """Converted date includes UTC timezone offset."""
    result = _parse_release_date("2021-03-02")
    assert result is not None
    assert "+00:00" in result


def test_parse_release_date_fallback_on_bad_format():
    """Returns raw string if format is unrecognized."""
    result = _parse_release_date("not-a-date")
    assert result == "not-a-date"


# ============================================================
# AUTHOR PARSING TESTS
# ============================================================

def test_parse_authors_returns_list():
    """Returns list of author dicts."""
    product = {"authors": [{"name": "Frank Herbert", "asin": "B000APF21M"}]}
    result = _parse_authors(product, "us")
    assert isinstance(result, list)
    assert len(result) == 1


def test_parse_authors_includes_name():
    """Author dict includes name."""
    product = {"authors": [{"name": "Frank Herbert", "asin": "B000APF21M"}]}
    result = _parse_authors(product, "us")
    assert result[0]["name"] == "Frank Herbert"


def test_parse_authors_includes_region():
    """Author dict includes region."""
    product = {"authors": [{"name": "Frank Herbert", "asin": "B000APF21M"}]}
    result = _parse_authors(product, "uk")
    assert result[0]["region"] == "uk"


def test_parse_authors_includes_regions_list():
    """Author dict includes regions list in the AudiMeta MinimalAuthorDto shape."""
    product = {"authors": [{"name": "Frank Herbert", "asin": "B000APF21M"}]}
    result = _parse_authors(product, "us")
    assert result[0]["regions"] == ["us"]


def test_parse_authors_strips_tabs():
    """Author name has tabs stripped."""
    product = {"authors": [{"name": "\tFrank Herbert\t", "asin": "B000APF21M"}]}
    result = _parse_authors(product, "us")
    assert result[0]["name"] == "Frank Herbert"


def test_parse_authors_rejects_long_asin():
    """Author ASIN longer than 12 chars is set to None."""
    product = {"authors": [{"name": "Author", "asin": "TOOLONGASIN123"}]}
    result = _parse_authors(product, "us")
    assert result[0]["asin"] is None


# Every payload below is a shape Audible was measured returning live on
# 2026-09-06 -- see _parse_authors' docstring for the products each came
# from, and for why the shape check reports without changing the write.
# All of them are still stored in authors.asin verbatim.

MALFORMED_ASINS = [
    "Trinka Enell",   # the contributor's own name in the identifier slot
    "Übersetzer",     # a role, not an identifier
    "v",              # a single stray character
    "25A7anha",       # tail of a twice percent-encoded surname
    "B0D3XLNM68v",    # a real ASIN with a stray character appended
]


@pytest.mark.parametrize("junk_asin", MALFORMED_ASINS)
def test_parse_authors_flags_an_asin_that_is_not_asin_shaped(junk_asin):
    """A value that is not ASIN-shaped is recognised and warned about."""
    product = {"asin": "B0DKQBH3CR", "authors": [{"name": "Author", "asin": junk_asin}]}
    with patch("libex_core.audible._product_fields.logger") as mock_logger:
        _parse_authors(product, "us")

    messages = [c.args[0] for c in mock_logger.warning.call_args_list]
    assert messages == ["Audible sent a malformed author ASIN"]


@pytest.mark.parametrize("junk_asin", MALFORMED_ASINS)
def test_parse_authors_stores_a_flagged_asin_unchanged(junk_asin):
    """
    Flagging changes nothing about what is written.

    Nulling a value already stored on an author row would resolve the next
    ingest to a second row for the same person, and author_book never drops
    the first link, so the book would carry both for good. The check earns
    its place by counting the population, not by acting on it.
    """
    product = {"asin": "B0DKQBH3CR", "authors": [{"name": "Author", "asin": junk_asin}]}
    result = _parse_authors(product, "us")
    assert result[0]["asin"] == junk_asin


def test_parse_authors_logs_the_malformed_asin():
    """The offending value is recorded with what it arrived attached to."""
    product = {"asin": "B0DKQBH3CR", "authors": [
        {"name": "Trinka Enell", "asin": "Trinka Enell"},
    ]}
    with patch("libex_core.audible._product_fields.logger") as mock_logger:
        _parse_authors(product, "us")

    calls = [
        c for c in mock_logger.warning.call_args_list
        if c.args[0] == "Audible sent a malformed author ASIN"
    ]
    assert len(calls) == 1
    extra = calls[0].kwargs["extra"]
    assert extra["malformed_author_asin"] == "Trinka Enell"
    assert extra["author_name"] == "Trinka Enell"
    assert extra["asin"] == "B0DKQBH3CR"
    assert extra["region"] == "us"


def test_parse_authors_logs_nothing_for_an_author_with_no_asin():
    """An absent asin is ordinary catalogue data, not a malformed value."""
    product = {"asin": "B0DKQBH3CR", "authors": [{"name": "Heinrich Heine"}]}
    with patch("libex_core.audible._product_fields.logger") as mock_logger:
        result = _parse_authors(product, "us")

    assert result[0]["asin"] is None
    assert mock_logger.warning.call_args_list == []


def test_parse_authors_leaves_a_lowercased_asin_alone():
    """
    A lowercased real ASIN passes the shape check and is written as it came.

    Uppercasing it would land it on a different author row than the one it
    is already stored on, which is the duplicate this pass exists to avoid.
    """
    product = {"asin": "B00PLR8OQO", "authors": [
        {"name": "Johann Wolfgang von Goethe", "asin": "B001kioieu"},
    ]}
    with patch("libex_core.audible._product_fields.logger") as mock_logger:
        result = _parse_authors(product, "de")

    assert result[0]["asin"] == "B001kioieu"
    assert mock_logger.warning.call_args_list == []


def test_parse_authors_keeps_a_well_formed_asin_untouched():
    """The common case is unchanged by the shape check."""
    product = {"asin": "B0TEST0001", "authors": [{"name": "Frank Herbert", "asin": "B000APF21M"}]}
    with patch("libex_core.audible._product_fields.logger") as mock_logger:
        result = _parse_authors(product, "us")

    assert result[0]["asin"] == "B000APF21M"
    assert mock_logger.warning.call_args_list == []


def test_parse_authors_keeps_an_isbn_keyed_asin():
    """An all-digit identifier is ASIN-shaped and is not a malformed value."""
    product = {"asin": "0008433844", "authors": [{"name": "J. R. R. Tolkien", "asin": "0008433844"}]}
    with patch("libex_core.audible._product_fields.logger") as mock_logger:
        result = _parse_authors(product, "uk")

    assert result[0]["asin"] == "0008433844"
    assert mock_logger.warning.call_args_list == []


def test_parse_authors_logs_the_over_long_asin_it_still_nulls():
    """The >12-character ceiling predates the check and keeps nulling."""
    product = {"asin": "B0TEST0001", "authors": [{"name": "Author", "asin": "TOOLONGASIN123"}]}
    with patch("libex_core.audible._product_fields.logger") as mock_logger:
        result = _parse_authors(product, "us")

    assert result[0]["asin"] is None
    extra = mock_logger.warning.call_args_list[0].kwargs["extra"]
    assert extra["malformed_author_asin"] == "TOOLONGASIN123"


@pytest.mark.parametrize("region", [
    "us", "uk", "ca", "au", "de", "fr", "it", "es", "jp", "in", "br",
])
def test_parse_authors_flags_malformed_asins_in_every_region(region):
    """The shape check is region-independent, and region still threads through."""
    product = {"asin": "B0TEST0001", "authors": [
        {"name": "Vitor Peçanha", "asin": "25A7anha"},
        {"name": "Frank Herbert", "asin": "b000apf21m"},
    ]}
    with patch("libex_core.audible._product_fields.logger") as mock_logger:
        result = _parse_authors(product, region)

    assert result[0]["asin"] == "25A7anha"
    assert result[1]["asin"] == "b000apf21m"
    assert [a["region"] for a in result] == [region, region]
    assert [a["regions"] for a in result] == [[region], [region]]

    calls = [
        c for c in mock_logger.warning.call_args_list
        if c.args[0] == "Audible sent a malformed author ASIN"
    ]
    assert len(calls) == 1
    assert calls[0].kwargs["extra"]["region"] == region


def test_parse_authors_returns_empty_for_no_authors():
    """Returns empty list when no authors."""
    assert _parse_authors({}, "us") == []


def test_parse_authors_includes_id_field():
    """Author dict includes id field in the AudiMeta MinimalAuthorDto shape."""
    product = {"authors": [{"name": "Frank Herbert", "asin": "B000APF21M"}]}
    result = _parse_authors(product, "us")
    assert "id" in result[0]


# ============================================================
# NARRATOR TESTS
# ============================================================

def test_parse_narrators_returns_dicts():
    """Returns list of narrator dicts with name and updatedAt."""
    product = {"narrators": [{"name": "Scott Brick"}, {"name": "Kate Reading"}]}
    result = _parse_narrators(product)
    assert len(result) == 2
    assert result[0]["name"] == "Scott Brick"
    assert "updatedAt" in result[0]


def test_parse_narrators_returns_empty_for_none():
    """Returns empty list when no narrators."""
    assert _parse_narrators({}) == []


@pytest.mark.parametrize("name", ["", "   ", "\t\n ", None])
def test_parse_narrators_drops_nameless_entry(name):
    """An empty, whitespace-only or null name is dropped, never published as ''."""
    assert _parse_narrators({"narrators": [{"name": name}]}) == []


def test_parse_narrators_drops_entry_with_missing_name_key():
    assert _parse_narrators({"narrators": [{"asin": "B000000000"}]}) == []


def test_parse_narrators_strips_surrounding_whitespace():
    result = _parse_narrators({"narrators": [{"name": "  Scott Brick \t"}]})
    assert result == [{"name": "Scott Brick", "updatedAt": None}]


def test_parse_narrators_mixed_list_keeps_named_in_order():
    product = {"narrators": [
        {"name": " Kate Reading "}, {"name": "   "}, {"name": None},
        {"name": ""}, {"name": "Scott Brick"},
    ]}
    names = [n["name"] for n in _parse_narrators(product)]
    assert names == ["Kate Reading", "Scott Brick"]


# ============================================================
# SERIES TESTS
# ============================================================

def test_parse_series_extracts_series():
    """Extracts series from relationships."""
    product = {
        "relationships": [
            {"relationship_type": "series", "asin": "B00SERIES1", "title": "Dune", "sequence": "1"}
        ]
    }
    result = _parse_series(product, "us")
    assert len(result) == 1
    assert result[0]["asin"] == "B00SERIES1"


def test_parse_series_uses_name_field():
    """Series dict uses name field in the AudiMeta MinimalSeriesDto shape."""
    product = {
        "relationships": [
            {"relationship_type": "series", "asin": "B00SERIES1", "title": "Dune", "sequence": "1"}
        ]
    }
    result = _parse_series(product, "us")
    assert "name" in result[0]
    assert result[0]["name"] == "Dune"


def test_parse_series_ignores_non_series():
    """Ignores relationships that are not series."""
    product = {
        "relationships": [
            {"relationship_type": "episode", "asin": "B000000EP1", "title": "Episode 1"}
        ]
    }
    result = _parse_series(product, "us")
    assert result == []


def test_parse_series_returns_empty_for_no_relationships():
    """Returns empty list when no relationships."""
    assert _parse_series({}, "us") == []


_NON_TEXT = [3, 2.5, True, ["a"], {"a": 1}]


@pytest.mark.parametrize("field,published", [
    ("asin", "asin"), ("title", "name"), ("sequence", "position"),
])
@pytest.mark.parametrize("bad", _NON_TEXT)
def test_parse_series_non_text_scalar_publishes_null(field, published, bad):
    """A series asin, title or sequence that is not text reads as null."""
    entry = {"relationship_type": "series", "asin": "B00SERIES1", "title": "Dune", "sequence": "1"}
    entry[field] = bad
    result = _parse_series({"relationships": [entry]}, "us")
    assert len(result) == 1
    assert result[0][published] is None
    intact = {"asin": "B00SERIES1", "name": "Dune", "position": "1"}
    intact.pop(published)
    assert {k: result[0][k] for k in intact} == intact


@pytest.mark.parametrize("bad", _NON_TEXT)
def test_series_non_text_sequence_validates_and_raw_stays_in_extras(bad):
    """The series entry validates, and the value as sent stays in audibleExtras."""
    from libex_core.models import SeriesRefResponse
    entry = {"relationship_type": "series", "asin": "B00SERIES1", "title": "Dune", "sequence": bad}
    product = {"asin": "B0SERTEST01", "title": "T", "relationships": [entry]}
    book = _normalize_product(product, "us")
    SeriesRefResponse.model_validate(book["series"][0])
    assert book["series"][0]["position"] is None
    assert book["audibleExtras"]["relationships"][0]["sequence"] == bad


def test_parse_series_text_scalars_unchanged():
    """Text, including empty and numeric-looking text, publishes as sent."""
    entry = {"relationship_type": "series", "asin": "B00SERIES1", "title": "", "sequence": "1.5"}
    result = _parse_series({"relationships": [entry]}, "us")
    assert result[0]["name"] == ""
    assert result[0]["position"] == "1.5"


@pytest.mark.parametrize("bad", _NON_TEXT)
def test_parse_genres_non_text_id_publishes_null_asin(bad):
    """A genre rung id that is not text reads as no asin; the rung is kept."""
    product = {"category_ladders": [{"ladder": [{"id": bad, "name": "Fantasy"}]}]}
    result = _parse_genres(product)
    assert result == [{
        "asin": None, "name": "Fantasy", "type": "Genres",
        "betterType": "genre", "updatedAt": None,
    }]


# ============================================================
# GENRE TESTS
# ============================================================

def test_parse_genres_extracts_dicts():
    """Extracts genre dicts from category ladders."""
    product = {
        "category_ladders": [
            {"ladder": [{"name": "Science Fiction"}, {"name": "Space Opera"}]}
        ]
    }
    result = _parse_genres(product)
    names = [g["name"] for g in result]
    assert "Science Fiction" in names


def test_parse_genres_includes_type():
    """Genre dict includes type field."""
    product = {
        "category_ladders": [
            {"ladder": [{"name": "Fiction"}]}
        ]
    }
    result = _parse_genres(product)
    assert "type" in result[0]
    assert result[0]["type"] == "Genres"


def test_parse_genres_includes_better_type():
    """Genre dict includes betterType field in the AudiMeta GenreDto shape."""
    product = {
        "category_ladders": [
            {"ladder": [{"name": "Fiction"}]}
        ]
    }
    result = _parse_genres(product)
    assert "betterType" in result[0]


def test_parse_genres_tags_for_nested():
    """Second rung in ladder gets Tags type."""
    product = {
        "category_ladders": [
            {"ladder": [{"name": "Fiction"}, {"name": "Thriller"}]}
        ]
    }
    result = _parse_genres(product)
    assert result[0]["type"] == "Genres"
    assert result[1]["type"] == "Tags"


def test_parse_genres_deduplicates():
    """Does not return duplicate genre names."""
    product = {
        "category_ladders": [
            {"ladder": [{"name": "Fiction"}]},
            {"ladder": [{"name": "Fiction"}]},
        ]
    }
    result = _parse_genres(product)
    names = [g["name"] for g in result]
    assert names.count("Fiction") == 1


# ============================================================
# NULL AND MALFORMED ENTRIES
# ============================================================

_CONTAINERS = ["authors", "narrators", "relationships", "category_ladders", "plans"]


_BAD_CONTAINERS = [
    (key, value)
    for key in _CONTAINERS
    for value in (None, "text", 7, 0, {"name": "x"})
    if not (key == "plans" and value is None)
]


@pytest.mark.parametrize("key,value", _BAD_CONTAINERS)
def test_a_container_that_is_not_a_list_still_fails_the_book(key, value):
    """A null or non-list container raises as it always did. Serving the book
    would put the null into audibleExtras, which a shallow union then writes
    over the arrays already stored."""
    with pytest.raises((TypeError, AttributeError)):
        _normalize_product({"asin": "B000000001", key: value}, "us")


def test_a_null_plans_key_still_reads_as_silence():
    assert _normalize_product({"asin": "B000000001", "plans": None}, "us")["plans"] is None


@pytest.mark.parametrize("key", _CONTAINERS)
@pytest.mark.parametrize("value", ["", {}, []])
def test_an_empty_container_reads_as_empty(key, value):
    book = _normalize_product({"asin": "B000000001", key: value}, "us")
    assert book["audibleExtras"][key] == value


def test_a_missing_container_reads_as_empty():
    book = _normalize_product({"asin": "B000000001"}, "us")
    assert book["authors"] == [] and book["narrators"] == []
    assert book["series"] == [] and book["genres"] == []


@pytest.mark.parametrize("name", [None, 5, True, ["a"], {"k": 1}])
def test_parse_authors_drops_an_entry_whose_name_is_not_a_string(name):
    product = {"authors": [{"name": name, "asin": "B000000001"}, {"name": "Real Author"}]}
    assert [a["name"] for a in _parse_authors(product, "us")] == ["Real Author"]


@pytest.mark.parametrize("entry", [None, "Bare Name", 5, ["a"]])
def test_parse_authors_skips_an_entry_that_is_not_an_object(entry):
    product = {"authors": [entry, {"name": "Real Author"}]}
    assert [a["name"] for a in _parse_authors(product, "us")] == ["Real Author"]


@pytest.mark.parametrize("asin", [5, True, ["a"], {"k": 1}])
def test_parse_authors_reads_a_non_string_asin_as_no_asin(asin):
    result = _parse_authors({"authors": [{"name": "Real Author", "asin": asin}]}, "us")
    assert result[0]["asin"] is None
    assert result[0]["name"] == "Real Author"


@pytest.mark.parametrize("entry", [None, "Bare Name", 5, ["a"]])
def test_parse_narrators_skips_an_entry_that_is_not_an_object(entry):
    product = {"narrators": [entry, {"name": "Scott Brick"}]}
    assert [n["name"] for n in _parse_narrators(product)] == ["Scott Brick"]


@pytest.mark.parametrize("name", [5, True, ["a"], {"k": 1}])
def test_parse_narrators_drops_a_name_that_is_not_a_string(name):
    product = {"narrators": [{"name": name}, {"name": "Scott Brick"}]}
    assert [n["name"] for n in _parse_narrators(product)] == ["Scott Brick"]


def test_a_dropped_narrator_entry_still_reaches_the_extras_as_sent():
    narrators = [None, {"name": 5}, {"name": "Scott Brick"}]
    book = _normalize_product({"asin": "B000000001", "narrators": narrators}, "us")
    assert book["audibleExtras"]["narrators"] == narrators


@pytest.mark.parametrize("name", ["  ", "\t\n ", "", None, 5, ["a"]])
def test_parse_genres_drops_a_name_with_nothing_in_it(name):
    product = {"category_ladders": [{"ladder": [{"name": name}, {"name": "Fiction"}]}]}
    result = _parse_genres(product)
    assert [g["name"] for g in result] == ["Fiction"]


def test_parse_genres_publishes_a_padded_name_as_sent():
    """Only whether to keep a name is decided on the stripped value."""
    result = _parse_genres({"category_ladders": [{"ladder": [{"name": " Fiction "}]}]})
    assert result[0]["name"] == " Fiction "


def test_parse_genres_a_dropped_rung_still_counts_toward_position():
    product = {"category_ladders": [{"ladder": [{"name": "  "}, {"name": "Thriller"}]}]}
    assert _parse_genres(product)[0]["type"] == "Tags"


@pytest.mark.parametrize("ladders", [
    [None, "x", 5, {"ladder": None}, {"ladder": "x"}, {"ladder": [None, "x", 5]}, {}],
])
def test_parse_genres_survives_malformed_ladders_and_rungs(ladders):
    good = {"ladder": [{"name": "Fiction", "id": "g1"}]}
    result = _parse_genres({"category_ladders": [*ladders, good]})
    assert [g["name"] for g in result] == ["Fiction"]


@pytest.mark.parametrize("entry", [None, "x", 5, ["a"]])
def test_parse_series_skips_an_entry_that_is_not_an_object(entry):
    series = {"relationship_type": "series", "asin": "B0SERIES01", "title": "S", "sequence": "1"}
    assert [s["asin"] for s in _parse_series({"relationships": [entry, series]}, "us")] == ["B0SERIES01"]


def test_a_relationship_type_that_is_not_hashable_does_not_fail_the_book():
    relationships = [{"relationship_type": ["series"]}, {"relationship_type": {"k": 1}}]
    book = _normalize_product({"asin": "B000000001", "relationships": relationships}, "us")
    assert book["audibleExtras"]["relationships"] == relationships
    assert book["series"] == []


@pytest.mark.parametrize("entry", [None, "x", 5, ["a"]])
def test_parse_plans_skips_an_entry_that_is_not_an_object(entry):
    assert _parse_plans({"plans": [entry, {"plan_name": "Plus"}]}) == ["Plus"]


@pytest.mark.parametrize("name", [5, True, ["a"], {"k": 1}])
def test_parse_plans_skips_a_plan_name_that_is_not_a_string(name):
    assert _parse_plans({"plans": [{"plan_name": name}, {"plan_name": "Plus"}]}) == ["Plus"]


@pytest.mark.parametrize("plans", [[None, 5], [{"plan_name": 5}]])
def test_parse_plans_reads_nothing_readable_as_silence(plans):
    assert _parse_plans({"plans": plans}) is None


def test_parse_plans_keeps_an_explicit_empty_list():
    assert _parse_plans({"plans": []}) == []


# ============================================================
# FILTER TESTS
# ============================================================

def test_filter_products_removes_unreleased():
    """Removes products with unreleased placeholder date."""
    products = [
        {"title": "Real Book", "publication_datetime": "2021-01-01T00:00:00Z"},
        {"title": "Future Book", "publication_datetime": "2200-01-01T00:00:00Z"},
    ]
    result = _filter_products(products)
    assert len(result) == 1
    assert result[0]["title"] == "Real Book"


def test_filter_products_removes_untitled():
    """Removes products without a title."""
    products = [
        {"title": "Real Book", "publication_datetime": "2021-01-01T00:00:00Z"},
        {"title": None, "publication_datetime": "2021-01-01T00:00:00Z"},
    ]
    result = _filter_products(products)
    assert len(result) == 1


def test_filter_products_returns_empty_for_empty_input():
    """Returns empty list for empty input."""
    assert _filter_products([]) == []


def test_filter_products_drops_the_hollow_not_found_stub_before_it_reaches_normalization():
    """The stub Audible returns for an ASIN that doesn't resolve in the
    queried region carries no title and no `plans` key at all -- this is the
    only real shape that can trip _parse_plans' silence branch, and it never
    reaches _normalize_product because it has no title either."""
    hollow_stub = {"asin": "B0NOTFOUN1", "product_state": "NOT_AVAILABLE_FOR_PURCHASE"}
    assert _filter_products([hollow_stub]) == []


# ============================================================
# NORMALIZE TESTS
# ============================================================

def test_normalize_product_returns_required_fields():
    """Normalized product contains all required fields in the AudiMeta BookDto shape."""
    product = {
        "asin": "B08G9PRS1K",
        "title": "Dune",
        "authors": [{"name": "Frank Herbert", "asin": "B000APF21M"}],
        "narrators": [{"name": "Scott Brick"}],
        "relationships": [],
        "product_images": {"500": "http://example.com/500.jpg"},
        "category_ladders": [],
        "rating": {"overall_distribution": {"average_rating": 4.8}},
    }
    result = _normalize_product(product, "us")
    required = [
        "asin", "title", "authors", "narrators", "series", "region",
        "imageUrl", "lengthMinutes", "releaseDate", "hasPdf", "whisperSync",
        "regions", "link", "isListenable", "isBuyable",
    ]
    for field in required:
        assert field in result, f"Missing field: {field}"


def test_normalize_product_sets_region():
    """Normalized product has correct region."""
    product = {
        "asin": "B08G9PRS1K", "title": "Dune", "authors": [], "narrators": [],
        "relationships": [], "product_images": {}, "category_ladders": [], "rating": {}
    }
    result = _normalize_product(product, "uk")
    assert result["region"] == "uk"


def test_normalize_product_sets_regions_list():
    """Normalized product includes regions list."""
    product = {
        "asin": "B08G9PRS1K", "title": "Dune", "authors": [], "narrators": [],
        "relationships": [], "product_images": {}, "category_ladders": [], "rating": {}
    }
    result = _normalize_product(product, "us")
    assert result["regions"] == ["us"]


def test_normalize_product_sets_link():
    """Normalized product includes Audible link."""
    product = {
        "asin": "B08G9PRS1K", "title": "Dune", "authors": [], "narrators": [],
        "relationships": [], "product_images": {}, "category_ladders": [], "rating": {}
    }
    result = _normalize_product(product, "us")
    assert "audible.com" in result["link"]
    assert "B08G9PRS1K" in result["link"]


def test_normalize_product_release_date_is_iso():
    """Normalized product releaseDate is in ISO 8601 format."""
    product = {
        "asin": "B08G9PRS1K", "title": "Dune", "authors": [], "narrators": [],
        "relationships": [], "product_images": {}, "category_ladders": [], "rating": {},
        "release_date": "2021-03-02",
    }
    result = _normalize_product(product, "us")
    assert result["releaseDate"] == "2021-03-02T00:00:00+00:00"


def test_normalize_product_episode_fields_none_for_non_podcast():
    """episodeNumber and episodeType are None for non-podcast content."""
    product = {
        "asin": "B08G9PRS1K", "title": "Dune", "authors": [], "narrators": [],
        "relationships": [], "product_images": {}, "category_ladders": [], "rating": {},
        "content_type": "Book",
        "episode_number": 5,
        "episode_type": "full",
    }
    result = _normalize_product(product, "us")
    assert result["episodeNumber"] is None
    assert result["episodeType"] is None


def test_normalize_product_episode_fields_set_for_podcast():
    """episodeNumber and episodeType are set for podcast content."""
    product = {
        "asin": "B08G9PRS1K", "title": "Podcast Ep", "authors": [], "narrators": [],
        "relationships": [], "product_images": {}, "category_ladders": [], "rating": {},
        "content_type": "Podcast",
        "episode_number": 5,
        "episode_type": "full",
    }
    result = _normalize_product(product, "us")
    assert result["episodeNumber"] == "5"
    assert result["episodeType"] == "full"


# ============================================================
# TRI-STATE FLAGS -- explicit / hasPdf / whisperSync
# ============================================================
# These three read Audible's raw key with no default at all, so a response
# that omits the key normalizes to None rather than to a fabricated False --
# which is what lets the writer's merge tell "Audible said nothing" apart
# from "Audible said false" and leave a stored True alone. _settle_flags is
# what puts a concrete boolean back before anything but persistence ever
# sees the dict.

_FLAG_CASES = [
    ("explicit", "is_adult_product"),
    ("hasPdf", "is_pdf_url_available"),
    ("whisperSync", "read_along_support"),
]


@pytest.mark.parametrize("field, raw_key", _FLAG_CASES)
def test_normalize_product_flag_is_none_when_audible_omits_the_key(field, raw_key):
    """A missing key must normalize to None, not to a fabricated False --
    None is what tells the writer Audible said nothing at all, so a stored
    True can survive rather than being overwritten."""
    product = {
        "asin": "B08G9PRS1K", "title": "Dune", "authors": [], "narrators": [],
        "relationships": [], "product_images": {}, "category_ladders": [], "rating": {},
    }
    result = _normalize_product(product, "us")
    assert result[field] is None


@pytest.mark.parametrize("field, raw_key", _FLAG_CASES)
def test_normalize_product_flag_reads_an_explicit_false(field, raw_key):
    """The complement: Audible actually answering False must still come
    through as False rather than being folded into the same bucket as
    silence -- a fix that refused every False would pass the test above and
    still be wrong."""
    product = {
        "asin": "B08G9PRS1K", "title": "Dune", "authors": [], "narrators": [],
        "relationships": [], "product_images": {}, "category_ladders": [], "rating": {},
        raw_key: False,
    }
    result = _normalize_product(product, "us")
    assert result[field] is False


@pytest.mark.parametrize("field, raw_key", _FLAG_CASES)
def test_normalize_product_flag_reads_an_explicit_true(field, raw_key):
    """And the ordinary case, so the two tests above cannot pass by the field
    having been dropped from the result entirely."""
    product = {
        "asin": "B08G9PRS1K", "title": "Dune", "authors": [], "narrators": [],
        "relationships": [], "product_images": {}, "category_ladders": [], "rating": {},
        raw_key: True,
    }
    result = _normalize_product(product, "us")
    assert result[field] is True


def test_normalize_product_whisper_sync_is_none_for_a_podcast_missing_read_along_support():
    """The real-world shape this guards: whisperSync is the one of the three
    flags with actual observed exposure to this bug, and podcasts are the
    population that showed it -- this uses a podcast shape rather than a
    synthetic omission because that is where the bug was actually seen."""
    podcast = {
        "asin": "B0PODCAST1", "title": "A Podcast", "authors": [], "narrators": [],
        "relationships": [], "product_images": {}, "category_ladders": [], "rating": {},
        "content_type": "Podcast",
    }
    result = _normalize_product(podcast, "us")
    assert result["whisperSync"] is None


@pytest.mark.parametrize("field", ["explicit", "hasPdf", "whisperSync"])
def test_settle_flags_defaults_a_missing_flag_to_false(field):
    """_settle_flags is the last stop before a dict leaves the service layer
    for anything but persistence, and Libex's published shape for exactly
    these three fields is a plain bool (`?? false`) -- a None reaching a
    caller would break that shape, which is additive-only because callers
    cannot be warned of a change, not merely be an odd value."""
    settled = _settle_flags({field: None})
    assert settled[field] is False


@pytest.mark.parametrize(
    "field, value",
    [(f, v) for f in ("explicit", "hasPdf", "whisperSync") for v in (True, False)],
)
def test_settle_flags_leaves_an_asserted_flag_alone(field, value):
    """The guard only fills silence -- an already-settled True or False must
    not be disturbed."""
    settled = _settle_flags({field: value})
    assert settled[field] is value


# ============================================================
# DB FALLBACK TESTS
# ============================================================

@pytest.mark.asyncio
async def test_get_books_falls_back_to_db_when_audible_fails():
    """Falls back to DB when Audible is unavailable."""
    from app.services.audible.books import get_books_by_asins

    mock_session = AsyncMock()

    with patch("app.services.audible.books.audible_get", side_effect=Exception("Audible down")), \
         patch("app.services.audible.books.get_books_from_db", new_callable=AsyncMock, return_value=[{"asin": "B08G9PRS1K", "title": "Dune"}]), \
         patch("app.services.audible.books.cache.get", return_value=None):
        result = await get_books_by_asins(["B08G9PRS1K"], "us", mock_session)
        assert len(result) == 1
        assert result[0]["asin"] == "B08G9PRS1K"


@pytest.mark.asyncio
async def test_get_books_falls_back_to_cache_when_db_empty():
    """Falls back to cache when Audible is down and DB has no results.

    The outage fallback reads the cache in one batched lookup keyed by
    cache key, so the stand-in returns {book_key: value} rather than a
    bare value -- a miss is the key's absence from that dict."""
    from app.services.audible.books import get_books_by_asins

    mock_session = AsyncMock()
    cached_book = {"asin": "B08G9PRS1K", "title": "Dune (cached)"}

    with patch("app.services.audible.books.audible_get", side_effect=Exception("Audible down")), \
         patch("app.services.audible.books.get_books_from_db", new_callable=AsyncMock, return_value=[]), \
         patch("app.services.audible.books.cache.get_many",
               return_value={book_key("B08G9PRS1K", "us"): cached_book}):
        result = await get_books_by_asins(["B08G9PRS1K"], "us", mock_session)
        assert len(result) == 1
        assert result[0]["title"] == "Dune (cached)"


@pytest.mark.asyncio
async def test_get_books_outage_cache_fallback_reads_all_misses_in_one_lookup():
    """The outage fallback reads the cache for every miss in ONE batched
    lookup, and keeps the hits in requested order while dropping the ASINs
    that were not cached.

    The single-ASIN fallback test above cannot see the batching -- one ASIN
    is one lookup either way. This one is the guard for it, and the path is
    worth guarding precisely because of when it runs: Audible is down and
    the DB has nothing, so a per-ASIN loop would fire one query per ASIN
    against a database already carrying the whole outage's traffic. The
    bulk book route's 1000-ASIN cap is not the ceiling on that count: this
    fallback runs on any Audible failure whatever use_cache was, and the
    author routes reach it with a whole unbounded catalogue -- thousands
    of ASINs."""
    from app.services.audible.books import get_books_by_asins

    mock_session = AsyncMock()
    asins = ["B08G9PRS1K", "B0MISSING1", "B0CACHED03"]
    hits = {
        book_key("B08G9PRS1K", "us"): {"asin": "B08G9PRS1K", "title": "Dune (cached)"},
        book_key("B0CACHED03", "us"): {"asin": "B0CACHED03", "title": "Elantris (cached)"},
    }

    async def _get_many(session, keys):
        return {key: hits[key] for key in keys if key in hits}

    with patch("app.services.audible.books.audible_get", side_effect=Exception("Audible down")), \
         patch("app.services.audible.books.get_books_from_db", new_callable=AsyncMock, return_value=[]), \
         patch("app.services.audible.books.cache.get_many",
               new=AsyncMock(side_effect=_get_many)) as mock_cache_get_many:
        result = await get_books_by_asins(asins, "us", mock_session)

    assert mock_cache_get_many.await_count == 1
    assert mock_cache_get_many.await_args.args[1] == [book_key(a, "us") for a in asins]
    assert [b["asin"] for b in result] == ["B08G9PRS1K", "B0CACHED03"]
    assert [b["title"] for b in result] == ["Dune (cached)", "Elantris (cached)"]


@pytest.mark.asyncio
async def test_get_books_by_asins_raises_audible_api_exception_when_nothing_backstops_it():
    """When Audible is down and neither the DB nor the cache has anything
    for any of the requested ASINs, that is silence, not Audible answering
    that these books do not exist -- the caller must see AudibleAPIException,
    not a bare empty list or NotFoundException."""
    from app.services.audible.books import get_books_by_asins
    from libex_core.exceptions import AudibleAPIException

    mock_session = AsyncMock()

    with patch("app.services.audible.books.audible_get", side_effect=RuntimeError("Audible down")), \
         patch("app.services.audible.books.get_books_from_db", new_callable=AsyncMock, return_value=[]), \
         patch("app.services.audible.books.cache.get_many", new=AsyncMock(return_value={})), \
         patch("app.services.audible.books.cache.get", return_value=None):
        with pytest.raises(AudibleAPIException) as exc:
            await get_books_by_asins(["B08G9PRS1K"], "us", mock_session)

    assert exc.value.message == "Audible unavailable and no cached data found"
    assert exc.value.upstream_status is None


@pytest.mark.asyncio
async def test_get_books_writes_to_db_on_success():
    """Writes book data to DB after successful Audible fetch."""
    from app.services.audible.books import get_books_by_asins

    mock_session = AsyncMock()
    mock_product = {
        "asin": "B08G9PRS1K", "title": "Dune", "authors": [], "narrators": [],
        "relationships": [], "product_images": {}, "category_ladders": [],
        "rating": {"overall_distribution": {"average_rating": 4.8}},
        "publication_datetime": "2021-01-01T00:00:00Z",
    }

    with patch("app.services.audible.books.audible_get", return_value={"product": mock_product}), \
         patch("app.services.audible.books.persist_books_background") as mock_persist, \
         patch("app.services.audible.books.cache.get", return_value=None):
        await get_books_by_asins(["B08G9PRS1K"], "us", mock_session)
        mock_persist.assert_called_once()


# ============================================================
# CACHE-FIRST READ TESTS (use_cache=True, Audible healthy)
# ============================================================
# The DB-fallback tests above only exercise the except block's cache
# read, when Audible itself is down -- they say nothing about the
# use_cache=True short-circuit branches (the ones the ASIN author routes
# now reach for the first time on this branch, see router.py's use_cache
# wiring). These pin that a cache hit short-circuits Audible entirely
# (audible_get is never called) and that the value handed back is not
# merely "a dict" but the SAME normalized shape a live fetch itself
# would have produced -- the cached value used here is captured from an
# actual live fetch through the real normalization path, then round-
# tripped through the cache-hit branch and compared for exact equality,
# rather than asserting on a hand-built stand-in dict that could drift
# from what normalization genuinely emits.

@pytest.mark.asyncio
async def test_get_books_by_asins_single_asin_cache_hit_matches_live_fetch_shape_and_skips_audible():
    """use_cache=True with exactly one ASIN takes the single-ASIN cache
    branch (book.py's own first use_cache check). A hit there must return
    precisely what a live fetch of the same ASIN would have normalized to,
    and must never touch Audible at all -- asserted on the audible_get mock
    directly (not on a side_effect exception) so a bug that reaches Audible
    but still stumbles onto the right answer via the unrelated except-block
    DB/cache fallback (which also reads the cache) cannot pass this by
    accident; that fallback is starved here by leaving get_books_from_db
    unmocked against a bare AsyncMock session, which raises rather than
    quietly returning an empty list the way it would with a real DB."""
    from app.services.audible.books import get_books_by_asins

    asin = "B08G9PRS1K"

    with patch("app.services.audible.books.audible_get", return_value={"product": _hydration_product(asin)}), \
         patch("app.services.audible.books.persist_books_background"), \
         patch("app.services.audible.books.cache.get", return_value=None):
        live_result = await get_books_by_asins([asin], "us", AsyncMock())
    assert len(live_result) == 1
    live_dto = live_result[0]

    with patch("app.services.audible.books.audible_get", new_callable=AsyncMock) as mock_audible_get, \
         patch("app.services.audible.books.cache.get", new=AsyncMock(return_value=live_dto)) as mock_cache_get:
        cached_result = await get_books_by_asins([asin], "us", AsyncMock(), use_cache=True)

    mock_audible_get.assert_not_called()
    mock_cache_get.assert_awaited_once()
    assert cached_result == [live_dto]


@pytest.mark.asyncio
async def test_get_books_by_asins_all_cache_hits_matches_live_fetch_shape_and_skips_audible():
    """use_cache=True with more than one ASIN takes the batch cache branch
    -- when every requested ASIN is a hit, fetch_asins ends up empty and
    the function returns straight from the cache list without ever
    reaching the chunk fan-out / Audible at all. Same live-fetch-shape
    parity check and same not-called (rather than side_effect-raises)
    discriminator as the single-ASIN sibling above, across two ASINs.

    The await_count == 1 assertion below is load-bearing, not incidental
    bookkeeping: the branch looks up the whole ASIN list in ONE batched
    cache call, and that count is the only thing in the suite that fails
    if it reverts to a per-ASIN lookup. Two ASINs would then be two awaits
    and 1000 ASINs 1000 of them -- the N+1 this branch exists to remove,
    restored silently with every other assertion here still green. The
    count is the behaviour under test."""
    from app.services.audible.books import get_books_by_asins

    asins = ["B08G9PRS1K", "B0CACHED02"]

    async def _get(region, path, params):
        requested = params["asins"].split(",")
        return {"products": [_hydration_product(a) for a in requested]}

    with patch("app.services.audible.books.audible_get", new=AsyncMock(side_effect=_get)), \
         patch("app.services.audible.books.persist_books_background"), \
         patch("app.services.audible.books.cache.get", return_value=None):
        live_result = await get_books_by_asins(asins, "us", AsyncMock())
    assert len(live_result) == 2
    live_by_asin = {b["asin"]: b for b in live_result}

    # The batch getter returns only the keys that hit, keyed by cache key,
    # so the stand-in is built the same way the real one answers.
    hits = {book_key(asin, "us"): dto for asin, dto in live_by_asin.items()}

    async def _cache_get_many(session, keys):
        return {key: hits[key] for key in keys if key in hits}

    with patch("app.services.audible.books.audible_get", new_callable=AsyncMock) as mock_audible_get, \
         patch("app.services.audible.books.cache.get_many",
               new=AsyncMock(side_effect=_cache_get_many)) as mock_cache_get_many:
        cached_result = await get_books_by_asins(asins, "us", AsyncMock(), use_cache=True)

    mock_audible_get.assert_not_called()
    assert mock_cache_get_many.await_count == 1
    assert mock_cache_get_many.await_args.args[1] == [book_key(a, "us") for a in asins]
    assert {b["asin"] for b in cached_result} == set(asins)
    assert cached_result == [live_by_asin[a] for a in asins]


# ============================================================
# CACHE HITS CARRY THE UNSETTLED DICT -- THE SIBLINGS ABOVE MISS THIS
# ============================================================
# The two parity tests above seed the cache mock with live_dto / live_by_asin
# -- the value get_books_by_asins itself already returned, which has been
# through _settle_flags_list and so never carries a None for explicit/hasPdf/
# whisperSync. That is not what a real cache entry looks like: persist_queue.py
# caches the same dict write_books persists, which is _normalize_product's
# output taken before settling, so a book whose Audible response omitted
# read_along_support sits in the cache with whisperSync: None. Nothing above
# proves that a cache hit carrying that None still comes out of
# get_books_by_asins as False -- only that a hit already carrying False stays
# False, which the wrapper's settle step would pass trivially either way.

def _unsettled_cached_book(asin: str) -> dict:
    """What persist_queue.py actually writes to the cache for a thin
    response: the normalizer's own output, flags and all, before
    _settle_flags ever runs. Built through the real normalizer rather than
    hand-assembled, so this fails the same way a normalizer regression that
    stopped emitting None would."""
    book = _normalize_product({"asin": asin, "title": f"Book {asin}"}, "us")
    assert book["explicit"] is None and book["hasPdf"] is None and book["whisperSync"] is None
    return book


@pytest.mark.asyncio
async def test_single_asin_cache_hit_settles_a_null_flag_before_it_reaches_the_caller():
    """The single-ASIN cache branch (use_cache=True, one ASIN) reads straight
    from cache.get with no fetch in between -- if this hit's None reached the
    caller unsettled, a field AudiMeta types as a plain bool would carry null
    instead of false."""
    from app.services.audible.books import get_books_by_asins

    asin = "B0FLAGCAC1"
    unsettled = _unsettled_cached_book(asin)

    with patch("app.services.audible.books.audible_get", new_callable=AsyncMock) as mock_audible_get, \
         patch("app.services.audible.books.cache.get", new=AsyncMock(return_value=unsettled)):
        result = await get_books_by_asins([asin], "us", AsyncMock(), use_cache=True)

    mock_audible_get.assert_not_called()
    assert len(result) == 1
    assert (result[0]["explicit"], result[0]["hasPdf"], result[0]["whisperSync"]) == (False, False, False)


@pytest.mark.asyncio
async def test_batch_cache_hits_settle_null_flags_before_they_reach_the_caller():
    """Same guarantee as the single-ASIN sibling above, for the batch cache
    branch (use_cache=True, more than one ASIN, every ASIN a hit) -- each
    element cache.get_many hands back is independently unsettled and must be
    independently settled on the way out."""
    from app.services.audible.books import get_books_by_asins

    asins = ["B0FLAGCAC2", "B0FLAGCAC3"]
    hits = {book_key(a, "us"): _unsettled_cached_book(a) for a in asins}

    async def _cache_get_many(session, keys):
        return {key: hits[key] for key in keys if key in hits}

    with patch("app.services.audible.books.audible_get", new_callable=AsyncMock) as mock_audible_get, \
         patch("app.services.audible.books.cache.get_many", new=AsyncMock(side_effect=_cache_get_many)):
        result = await get_books_by_asins(asins, "us", AsyncMock(), use_cache=True)

    mock_audible_get.assert_not_called()
    assert len(result) == 2
    for book in result:
        assert (book["explicit"], book["hasPdf"], book["whisperSync"]) == (False, False, False)


# ============================================================
# PARALLEL HYDRATION TESTS (get_books_by_asins chunk fan-out)
# ============================================================

def _hydration_product(asin):
    """Minimal product shape that survives _normalize_product/_filter_products
    unscathed -- a real title and a non-placeholder publication_datetime."""
    return {
        "asin": asin, "title": f"Book {asin}", "authors": [], "narrators": [],
        "relationships": [], "product_images": {}, "category_ladders": [],
        "rating": {}, "publication_datetime": "2021-01-01T00:00:00Z",
    }


@pytest.mark.asyncio
async def test_get_books_by_asins_preserves_chunk_order_regardless_of_completion_order():
    """asyncio.gather preserves input order regardless of which chunk's
    request finishes first -- chunk 1 (50 ASINs) is made to resolve slower
    than chunk 2 (5 ASINs), but the returned book list must still be in the
    original requested-ASIN order, not completion order."""
    from app.services.audible.books import get_books_by_asins

    mock_session = AsyncMock()
    chunk1_asins = [f"B0CHUNK1{i:02d}" for i in range(50)]
    chunk2_asins = [f"B0CHNK2{i:03d}" for i in range(5)]
    all_asins = chunk1_asins + chunk2_asins

    async def _get(region, path, params):
        asins = params["asins"].split(",")
        if asins == chunk1_asins:
            await asyncio.sleep(0.03)  # slower chunk, still must end up first
        return {"products": [_hydration_product(a) for a in asins]}

    with patch("app.services.audible.books.audible_get", new=AsyncMock(side_effect=_get)), \
         patch("app.services.audible.books.persist_books_background"), \
         patch("app.services.audible.books.cache.get", return_value=None):
        result = await get_books_by_asins(all_asins, "us", mock_session)

    assert [b["asin"] for b in result] == all_asins


@pytest.mark.asyncio
async def test_get_books_by_asins_not_found_chunk_does_not_discard_other_chunks():
    """A 404 on one chunk marks only that chunk's ASINs not-found and must
    not discard results already fetched from other chunks -- the old
    sequential code discarded every already-fetched chunk on any failure."""
    from app.services.audible.books import get_books_by_asins
    from libex_core.exceptions import NotFoundException

    mock_session = AsyncMock()
    good_asins = [f"B0GOOD{i:04d}" for i in range(50)]
    missing_asin = "B0MISSING1"  # 51st ASIN -> its own single-ASIN chunk
    all_asins = good_asins + [missing_asin]

    async def _get(region, path, params):
        if "asins" in params:
            asins = params["asins"].split(",")
            return {"products": [_hydration_product(a) for a in asins]}
        raise NotFoundException()  # the single-ASIN chunk's 404

    with patch("app.services.audible.books.audible_get", new=AsyncMock(side_effect=_get)), \
         patch("app.services.audible.books.get_books_from_db", new_callable=AsyncMock) as mock_backstop, \
         patch("app.services.audible.books.persist_books_background"), \
         patch("app.services.audible.books.cache.get", return_value=None):
        result = await get_books_by_asins(all_asins, "us", mock_session)

    assert len(result) == 50
    assert {b["asin"] for b in result} == set(good_asins)
    # A confirmed 404 must never fall through to the DB backstop -- that
    # backstop is scoped to transient_failed_asins alone (see
    # get_books_by_asins' own comment at the DB-backstop read): a 404 is a
    # confirmed absence, not a retry signal, and papering over it with
    # whatever stale data the DB happens to hold would be exactly the kind
    # of silent, wrong content the data contract forbids. Asserting the mock
    # was never called (rather than just checking missing_asin isn't in the
    # result) is deliberate: with get_books_from_db left unmocked, a real
    # call here still returns [] against a bare AsyncMock session, so the
    # weaker assertion would pass whether or not the backstop had actually
    # fired for this confirmed-404 ASIN -- exactly the kind of gap that let
    # this branch's own not_found/transient split ship with nothing to
    # prove it holds.
    mock_backstop.assert_not_called()


@pytest.mark.asyncio
async def test_get_books_by_asins_not_found_and_transient_together_backstop_scoped_to_transient_only():
    """Both buckets populated in the same request -- a 404'd single-ASIN
    chunk and a separately-failing 50-ASIN transient chunk -- alongside a
    third, successful 50-ASIN batch (forcing all_products non-empty so the
    run actually reaches the DB-backstop branch at all). The sibling test
    above reaches that same branch too, but its transient_failed_asins list
    is empty, so the backstop guard `if transient_failed_asins:` skips the
    DB call outright -- it proves confirmed-404 ASINs are excluded from a
    backstop that never ran, not that the backstop itself is scoped
    correctly once a real DB call happens. Only this test forces that call
    to actually fire alongside a confirmed 404 in the same request. The DB
    genuinely has rows for every ASIN in both failed buckets; only the
    transient ones may be resurrected -- the 404'd one, a confirmed
    absence, must never appear even though the same DB call would have
    handed it back if the scoping were wrong."""
    from app.services.audible.books import get_books_by_asins
    from libex_core.exceptions import NotFoundException

    mock_session = AsyncMock()
    good_asins = [f"B0GOOD{i:04d}" for i in range(50)]
    bad_asins = [f"B0BAD{i:05d}" for i in range(50)]  # whole-chunk transient failure
    missing_asin = "B0MISSING1"  # its own single-ASIN chunk -> 404
    all_asins = good_asins + bad_asins + [missing_asin]
    stale_missing_book = {"asin": missing_asin, "title": "Stale, no longer on Audible"}
    stale_bad_books = [{"asin": a, "title": "From DB backstop"} for a in bad_asins]

    async def _get(region, path, params):
        if "asins" in params:
            asins = params["asins"].split(",")
            if asins == good_asins:
                return {"products": [_hydration_product(a) for a in asins]}
            raise RuntimeError("Audible 500")  # the bad_asins batch chunk
        raise NotFoundException()  # missing_asin's own single-ASIN chunk

    async def _db_backstop(session, asins, region):
        assert missing_asin not in asins, "not_found_asins leaked into the DB-backstop call"
        return [b for b in stale_bad_books + [stale_missing_book] if b["asin"] in asins]

    with patch("app.services.audible.books.audible_get", new=AsyncMock(side_effect=_get)), \
         patch("app.services.audible.books.get_books_from_db", new=AsyncMock(side_effect=_db_backstop)) as mock_backstop, \
         patch("app.services.audible.books.persist_books_background"), \
         patch("app.services.audible.books.cache.get", return_value=None):
        result = await get_books_by_asins(all_asins, "us", mock_session)

    mock_backstop.assert_awaited_once_with(mock_session, bad_asins, region="us")
    assert set(bad_asins) <= {b["asin"] for b in result}
    assert stale_missing_book not in result
    assert missing_asin not in {b["asin"] for b in result}


@pytest.mark.asyncio
async def test_get_books_by_asins_transient_chunk_failure_is_skipped_not_fatal():
    """A non-404 exception on one chunk is logged and skipped from the
    Audible-hydration list; the other chunk's results still come back rather
    than the whole request failing. The DB backstop scoped to exactly the
    transiently-failed ASINs is unioned into the return value rather than
    silently dropped -- the defect this test previously had
    LOCKED IN: without mocking get_books_from_db, the call went through to
    the real function against a bare AsyncMock session and gave no signal
    either way on whether the backstop fired."""
    from app.services.audible.books import get_books_by_asins

    mock_session = AsyncMock()
    good_asins = [f"B0GOOD{i:04d}" for i in range(50)]
    bad_asin = "B0BADCHUNK"  # single-ASIN chunk that fails transiently
    all_asins = good_asins + [bad_asin]
    db_backstop_book = {"asin": bad_asin, "title": "From DB backstop"}

    async def _get(region, path, params):
        if "asins" in params:
            asins = params["asins"].split(",")
            return {"products": [_hydration_product(a) for a in asins]}
        raise RuntimeError("Audible 500")

    with patch("app.services.audible.books.audible_get", new=AsyncMock(side_effect=_get)), \
         patch("app.services.audible.books.persist_books_background"), \
         patch("app.services.audible.books.get_books_from_db", new_callable=AsyncMock, return_value=[db_backstop_book]) as mock_backstop, \
         patch("app.services.audible.books.cache.get", return_value=None):
        result = await get_books_by_asins(all_asins, "us", mock_session)

    mock_backstop.assert_awaited_once_with(mock_session, [bad_asin], region="us")
    assert {b["asin"] for b in result} == set(good_asins) | {bad_asin}
    assert db_backstop_book in result


@pytest.mark.asyncio
async def test_get_books_by_asins_reraises_when_only_transient_failures_and_nothing_came_back():
    """When every chunk fails transiently (no 404s) and nothing at all came
    back, the first transient exception re-raises to preserve the
    DB-then-cache fallback in the except block below -- this must not
    silently collapse to an empty-list return instead of falling back."""
    from app.services.audible.books import get_books_by_asins

    mock_session = AsyncMock()
    asins = [f"B0BAD{i:05d}" for i in range(60)]  # 2 chunks, both fail transiently
    db_book = {"asin": asins[0], "title": "From DB"}

    with patch("app.services.audible.books.audible_get", new=AsyncMock(side_effect=RuntimeError("Audible 500"))), \
         patch("app.services.audible.books.get_books_from_db", new=AsyncMock(return_value=[db_book])), \
         patch("app.services.audible.books.cache.get", return_value=None):
        result = await get_books_by_asins(asins, "us", mock_session)

    assert result == [db_book]
    mock_session.rollback.assert_awaited()


@pytest.mark.asyncio
async def test_get_books_by_asins_partial_shortfall_warning_fires_on_not_found_alone():
    """The 'Partial hydration shortfall' warning fires when the not-found
    bucket alone is non-empty, with zero transient failures."""
    from app.services.audible.books import get_books_by_asins
    from libex_core.exceptions import NotFoundException

    mock_session = AsyncMock()
    good_asins = [f"B0GOOD{i:04d}" for i in range(50)]
    missing_asin = "B0MISSING1"
    all_asins = good_asins + [missing_asin]

    async def _get(region, path, params):
        if "asins" in params:
            asins = params["asins"].split(",")
            return {"products": [_hydration_product(a) for a in asins]}
        raise NotFoundException()

    with patch("app.services.audible.books.audible_get", new=AsyncMock(side_effect=_get)), \
         patch("app.services.audible.books.persist_books_background"), \
         patch("app.services.audible.books.cache.get", return_value=None), \
         patch("app.services.audible.books.logger") as mock_logger:
        await get_books_by_asins(all_asins, "us", mock_session)

    shortfall_calls = [
        c for c in mock_logger.warning.call_args_list if c.args[0] == "Partial hydration shortfall"
    ]
    assert len(shortfall_calls) == 1
    extra = shortfall_calls[0].kwargs["extra"]
    assert extra["not_found_asins"] == 1
    assert extra["failed_asins"] == 0


@pytest.mark.asyncio
async def test_get_books_by_asins_partial_shortfall_warning_fires_on_transient_alone():
    """The 'Partial hydration shortfall' warning fires when the transient-
    failure bucket alone is non-empty, with zero not-found ASINs, and the
    DB backstop scoped to that same transient-failure bucket is still
    unioned into the result. Same unmocked-get_books_from_db gap as its
    sibling above: without the mock this gave no real signal on the fix."""
    from app.services.audible.books import get_books_by_asins

    mock_session = AsyncMock()
    good_asins = [f"B0GOOD{i:04d}" for i in range(50)]
    bad_asin = "B0BADCHUNK"
    all_asins = good_asins + [bad_asin]
    db_backstop_book = {"asin": bad_asin, "title": "From DB backstop"}

    async def _get(region, path, params):
        if "asins" in params:
            asins = params["asins"].split(",")
            return {"products": [_hydration_product(a) for a in asins]}
        raise RuntimeError("Audible 500")

    with patch("app.services.audible.books.audible_get", new=AsyncMock(side_effect=_get)), \
         patch("app.services.audible.books.persist_books_background"), \
         patch("app.services.audible.books.get_books_from_db", new_callable=AsyncMock, return_value=[db_backstop_book]), \
         patch("app.services.audible.books.cache.get", return_value=None), \
         patch("app.services.audible.books.logger") as mock_logger:
        result = await get_books_by_asins(all_asins, "us", mock_session)

    shortfall_calls = [
        c for c in mock_logger.warning.call_args_list if c.args[0] == "Partial hydration shortfall"
    ]
    assert len(shortfall_calls) == 1
    extra = shortfall_calls[0].kwargs["extra"]
    assert extra["not_found_asins"] == 0
    assert extra["failed_asins"] == 1
    assert db_backstop_book in result


# ============================================================
# RESPONSE FACTS -- SOURCE ATTRIBUTION (get_books_by_asins)
# ============================================================
# get_books_by_asins is the one function in the module where a single
# response can genuinely mix cache, fresh Audible, and DB-backstop elements
# (see its own docstring), so it is the one call site worth pinning per-key,
# not just per-call. Every test below asserts the invariant
# sum(facts.source_counts.values()) == len(facts.source_by_key) alongside
# the per-key values themselves -- that invariant only holds while every
# call site uses record_source_keys (never the aggregate-only record_source)
# for this function's own returns, so it would catch a call site silently
# reverting to the aggregate form as surely as a wrong count would.
#
# Two of these need more than the obvious mock shape to actually exercise
# what they claim to:
#
# - The two outage-fallback tests below reach the except block with a
#   non-empty pre-fetch cached_results segment. audible_get failing alone
#   does not get there: the except block's own re-raise inside the try is
#   conditioned on `not cached_results`, so with cached_results already
#   populated the run falls through to the in-try DB backstop read instead
#   and never reaches the outage branch at all. What reaches it here is the
#   in-try DB-backstop read itself failing -- get_books_from_db mocked to
#   raise on its first call, then answer normally on its second (the outage
#   branch's own, separate call to the same function).
# - The combined-cache-segments test additionally needs a call-count-aware
#   cache.get_many stand-in. A single fixed return value answers both the
#   pre-fetch batch lookup and the outage fallback's own lookup identically;
#   if that fixed value already included the fallback-only ASIN, the
#   pre-fetch lookup would swallow it, empty fetch_asins, and take the
#   all-cache-hits early return before Audible or the outage path is ever
#   reached. The two real call sites are answered differently here so each
#   only sees the hit it is actually meant to see.

@pytest.mark.asyncio
async def test_get_books_by_asins_facts_records_single_asin_cache_hit():
    """use_cache=True with exactly one ASIN takes the single-ASIN cache
    branch (the first use_cache check in the function) and must credit
    facts with exactly that one ASIN's source, keyed to it -- not merely an
    aggregate count."""
    from app.services.audible.books import get_books_by_asins

    asin = "B08G9PRS1K"
    cached_book = {"asin": asin, "title": "Dune (cached)"}
    facts = ResponseFacts()

    with patch("app.services.audible.books.cache.get", new=AsyncMock(return_value=cached_book)):
        result = await get_books_by_asins(
            [asin], "us", AsyncMock(), use_cache=True, facts=facts
        )

    assert result == [cached_book]
    assert facts.source_counts == {"audible": 0, "cache": 1, "db": 0}
    assert facts.source_by_key == {asin: SOURCE_CACHE}
    assert facts.is_complete
    assert sum(facts.source_counts.values()) == len(facts.source_by_key)


@pytest.mark.asyncio
async def test_get_books_by_asins_facts_records_all_cache_hits_early_return():
    """use_cache=True with more than one ASIN, every one a hit, takes the
    batch cache branch's early return (fetch_asins ends up empty) and must
    credit facts with every ASIN keyed to cache, not just the aggregate
    count of two."""
    from app.services.audible.books import get_books_by_asins

    asins = ["B08G9PRS1K", "B0CACHED02"]
    hits = {book_key(a, "us"): {"asin": a, "title": f"{a} cached"} for a in asins}
    facts = ResponseFacts()

    async def _get_many(session, keys):
        return {key: hits[key] for key in keys if key in hits}

    with patch("app.services.audible.books.cache.get_many", new=AsyncMock(side_effect=_get_many)):
        result = await get_books_by_asins(
            asins, "us", AsyncMock(), use_cache=True, facts=facts
        )

    assert {b["asin"] for b in result} == set(asins)
    assert facts.source_counts == {"audible": 0, "cache": 2, "db": 0}
    assert facts.source_by_key == {a: SOURCE_CACHE for a in asins}
    assert facts.is_complete
    assert sum(facts.source_counts.values()) == len(facts.source_by_key)


@pytest.mark.asyncio
async def test_get_books_by_asins_facts_records_mixed_cache_and_audible_sources():
    """use_cache=True with one cache hit and one miss: the miss is fetched
    live from Audible in the same call, so the returned list -- and facts --
    genuinely mix two sources in one response, each attributed to the right
    key rather than the pair collapsing to "mixed" with no per-element
    truth behind it."""
    from app.services.audible.books import get_books_by_asins

    cached_asin = "B0CACHED01"
    fetched_asin = "B0FETCHED1"
    cached_book = {"asin": cached_asin, "title": "Cached"}
    facts = ResponseFacts()

    async def _get_many(session, keys):
        return {book_key(cached_asin, "us"): cached_book}

    async def _get(region, path, params):
        return {"product": _hydration_product(fetched_asin)}

    with patch("app.services.audible.books.cache.get_many", new=AsyncMock(side_effect=_get_many)), \
         patch("app.services.audible.books.audible_get", new=AsyncMock(side_effect=_get)), \
         patch("app.services.audible.books.persist_books_background"):
        result = await get_books_by_asins(
            [cached_asin, fetched_asin], "us", AsyncMock(), use_cache=True, facts=facts
        )

    assert {b["asin"] for b in result} == {cached_asin, fetched_asin}
    assert facts.source_counts == {"audible": 1, "cache": 1, "db": 0}
    assert facts.source_by_key == {cached_asin: SOURCE_CACHE, fetched_asin: SOURCE_AUDIBLE}
    assert facts.is_complete
    assert sum(facts.source_counts.values()) == len(facts.source_by_key)


@pytest.mark.asyncio
async def test_get_books_by_asins_facts_records_db_backstop_after_transient_failure():
    """One chunk succeeds live, a separate chunk fails transiently and the
    in-try DB backstop only partially recovers it -- facts must credit the
    live chunk to Audible, the one recovered ASIN to DB, leave the
    unrecovered one out of source_by_key entirely (nothing to attribute),
    and mark the response incomplete for the shortfall the backstop itself
    could not cover."""
    from app.services.audible.books import get_books_by_asins

    good_asins = [f"B0GOOD{i:04d}" for i in range(50)]
    bad_asins = ["B0BAD00001", "B0BAD00002"]
    recovered_book = {"asin": bad_asins[0], "title": "From DB backstop"}
    facts = ResponseFacts()

    async def _get(region, path, params):
        asins = params["asins"].split(",")
        if asins == good_asins:
            return {"products": [_hydration_product(a) for a in asins]}
        raise RuntimeError("Audible 500")

    async def _db_backstop(session, asins, region):
        assert set(asins) == set(bad_asins)
        return [recovered_book]

    with patch("app.services.audible.books.audible_get", new=AsyncMock(side_effect=_get)), \
         patch("app.services.audible.books.get_books_from_db", new=AsyncMock(side_effect=_db_backstop)), \
         patch("app.services.audible.books.persist_books_background"), \
         patch("app.services.audible.books.cache.get", return_value=None):
        result = await get_books_by_asins(
            good_asins + bad_asins, "us", AsyncMock(), facts=facts
        )

    assert {b["asin"] for b in result} == set(good_asins) | {bad_asins[0]}
    assert facts.source_counts == {"audible": 50, "cache": 0, "db": 1}
    assert facts.source_by_key[bad_asins[0]] == SOURCE_DB
    assert all(facts.source_by_key[a] == SOURCE_AUDIBLE for a in good_asins)
    assert bad_asins[1] not in facts.source_by_key
    assert not facts.is_complete
    assert facts.incomplete_reasons == {REASON_HYDRATION_FAILED}
    assert sum(facts.source_counts.values()) == len(facts.source_by_key)


@pytest.mark.asyncio
async def test_get_books_by_asins_facts_records_hydration_not_found_for_a_hollow_stub():
    """Audible's batch endpoint never 404s for an ASIN it doesn't recognize
    -- it answers 200 with a titleless stub that _filter_products drops
    (see that function and its own unit test above). One real product and
    one hollow stub in the same batch response: the real one must hydrate
    normally, and the stub's ASIN -- present in the request, absent from
    what came back after filtering -- must record REASON_HYDRATION_NOT_FOUND,
    the same as a chunk that raised NotFoundException outright, not a
    REASON_HYDRATION_FAILED transient-retry reason it never actually hit."""
    from app.services.audible.books import get_books_by_asins

    found_asin = "B0FOUND001"
    stub_asin = "B0NOTFOUN1"

    async def _get(region, path, params):
        asins = params["asins"].split(",")
        assert set(asins) == {found_asin, stub_asin}
        return {"products": [
            _hydration_product(found_asin),
            {"asin": stub_asin, "product_state": "NOT_AVAILABLE_FOR_PURCHASE"},
        ]}

    facts = ResponseFacts()

    with patch("app.services.audible.books.audible_get", new=AsyncMock(side_effect=_get)), \
         patch("app.services.audible.books.get_books_from_db", new=AsyncMock(return_value=[])), \
         patch("app.services.audible.books.persist_books_background"), \
         patch("app.services.audible.books.cache.get_many", new=AsyncMock(return_value={})):
        result = await get_books_by_asins(
            [found_asin, stub_asin], "us", AsyncMock(), use_cache=True, facts=facts
        )

    assert {b["asin"] for b in result} == {found_asin}
    assert facts.source_by_key == {found_asin: SOURCE_AUDIBLE}
    assert not facts.is_complete
    assert facts.incomplete_reasons == {REASON_HYDRATION_NOT_FOUND}
    assert sum(facts.source_counts.values()) == len(facts.source_by_key)


@pytest.mark.asyncio
async def test_get_books_by_asins_one_malformed_asin_does_not_cost_its_chunk_mates():
    """One 11-char identifier among 50. The core fetch rejects a whole chunk
    for one non-ASIN, which this function would read as a transient failure
    and answer from the DB backstop -- the 49 valid books would lose their
    fresh hydration and the response would carry REASON_HYDRATION_FAILED. The
    malformed one is screened out first: it alone is a not-found (what
    Audible's hollow stub produced on main), and the 49 are hydrated fresh
    from Audible in a single request that never contained it."""
    from app.services.audible.books import get_books_by_asins

    valid = [f"B0MIXED{i:03d}" for i in range(49)]
    bad = "B0MIXEDBAD1"
    assert len(bad) == 11
    requested = valid[:10] + [bad] + valid[10:]
    assert len(requested) == 50

    sent = []

    async def _get(region, path, params):
        sent.append(params["asins"].split(","))
        return {"products": [_hydration_product(a) for a in sent[-1]]}

    facts = ResponseFacts()
    db_backstop = AsyncMock(return_value=[])

    with patch("app.services.audible.books.audible_get", new=AsyncMock(side_effect=_get)), \
         patch("app.services.audible.books.get_books_from_db", new=db_backstop), \
         patch("app.services.audible.books.persist_books_background"), \
         patch("app.services.audible.books.cache.get_many", new=AsyncMock(return_value={})):
        result = await get_books_by_asins(
            requested, "us", AsyncMock(), use_cache=True, facts=facts
        )

    assert sent == [valid]
    assert [b["asin"] for b in result] == valid
    db_backstop.assert_not_awaited()
    assert facts.source_by_key == {a: SOURCE_AUDIBLE for a in valid}
    assert facts.incomplete_reasons == {REASON_HYDRATION_NOT_FOUND}
    assert REASON_HYDRATION_FAILED not in facts.incomplete_reasons


@pytest.mark.asyncio
async def test_get_books_by_asins_all_malformed_is_not_found_never_the_outage_path():
    """Nothing in the request is an ASIN: no request is made, nothing is
    raised, and the whole list reads as not-found -- the answer main gave
    when Audible returned stubs for all of them -- not as an Audible outage."""
    from app.services.audible.books import get_books_by_asins

    facts = ResponseFacts()
    audible = AsyncMock()
    db_backstop = AsyncMock(return_value=[])

    with patch("app.services.audible.books.audible_get", new=audible), \
         patch("app.services.audible.books.get_books_from_db", new=db_backstop), \
         patch("app.services.audible.books.persist_books_background"), \
         patch("app.services.audible.books.cache.get_many", new=AsyncMock(return_value={})):
        result = await get_books_by_asins(
            ["B0ELEVENCHR", "B0SHORT", "not-an-asin!"], "us", AsyncMock(),
            use_cache=True, facts=facts,
        )

    assert result == []
    audible.assert_not_awaited()
    assert facts.incomplete_reasons == {REASON_HYDRATION_NOT_FOUND}


@pytest.mark.asyncio
async def test_get_books_by_asins_hydrates_a_lowercase_valid_asin():
    """A well-formed ASIN in lowercase is valid (is_valid_asin has always
    accepted either case) and Audible answers with the uppercase record. It
    must come back hydrated, not be reported as a stub because the requested
    spelling differs from the one Audible returned."""
    from app.services.audible.books import get_books_by_asins

    facts = ResponseFacts()

    async def _get(region, path, params):
        # One ASIN is asked for on its own product path and answered with a
        # single product, not a batch.
        assert path.endswith("B0LOWER001")
        return {"product": _hydration_product("B0LOWER001")}

    with patch("app.services.audible.books.audible_get", new=AsyncMock(side_effect=_get)), \
         patch("app.services.audible.books.get_books_from_db", new=AsyncMock(return_value=[])), \
         patch("app.services.audible.books.persist_books_background"), \
         patch("app.services.audible.books.cache.get", new=AsyncMock(return_value=None)), \
         patch("app.services.audible.books.cache.get_many", new=AsyncMock(return_value={})):
        result = await get_books_by_asins(
            ["b0lower001"], "us", AsyncMock(), use_cache=True, facts=facts
        )

    assert [b["asin"] for b in result] == ["B0LOWER001"]
    assert facts.incomplete_reasons == set()
    assert facts.is_complete


@pytest.mark.asyncio
async def test_get_books_by_asins_facts_records_outage_db_fallback():
    """Audible down, a pre-fetch cache hit already in hand, and the in-try
    DB backstop read itself failing -- the only way to reach the
    except-block DB fallback with a non-empty cached_results segment (see
    the section note above). facts must credit the pre-fetch hit to cache
    and the outage-fallback DB row to DB. X-Libex-Complete now asserts
    element coverage, not "did some internal retry occur along the way" --
    and the outage-fallback DB read here recovers the one ASIN it was asked
    for, so despite the outage this response is fully covered and must be
    complete, not incomplete."""
    from app.services.audible.books import get_books_by_asins

    cached_asin = "B0CACHED01"
    failed_asin = "B0FAILED01"
    cached_book = {"asin": cached_asin, "title": "Cached"}
    outage_book = {"asin": failed_asin, "title": "From DB, post-outage"}
    facts = ResponseFacts()

    async def _get_many(session, keys):
        return {book_key(cached_asin, "us"): cached_book}

    backstop_calls = []

    async def _db_backstop(session, asins, region):
        backstop_calls.append(list(asins))
        if len(backstop_calls) == 1:
            raise RuntimeError("DB backstop read failed")
        return [outage_book]

    with patch("app.services.audible.books.cache.get_many", new=AsyncMock(side_effect=_get_many)), \
         patch("app.services.audible.books.audible_get", new=AsyncMock(side_effect=RuntimeError("Audible down"))), \
         patch("app.services.audible.books.get_books_from_db", new=AsyncMock(side_effect=_db_backstop)):
        result = await get_books_by_asins(
            [cached_asin, failed_asin], "us", AsyncMock(), use_cache=True, facts=facts
        )

    assert len(backstop_calls) == 2
    assert result == [cached_book, outage_book]
    assert facts.source_counts == {"audible": 0, "cache": 1, "db": 1}
    assert facts.source_by_key == {cached_asin: SOURCE_CACHE, failed_asin: SOURCE_DB}
    assert facts.is_complete
    assert facts.incomplete_reasons == set()
    assert sum(facts.source_counts.values()) == len(facts.source_by_key)


@pytest.mark.asyncio
async def test_get_books_by_asins_facts_records_outage_db_fallback_short_coverage():
    """The sibling above's short-coverage counterpart. A pre-fetch cache hit
    is still needed to reach the except-block DB fallback at all (see the
    section note -- without it, the empty-cached_results re-raise fires
    before the in-try backstop is even attempted); what's new here is that
    the outage-fallback DB read only recovers one of its own two ASINs.
    facts must credit the pre-fetch hit to cache, the recovered ASIN to DB,
    and mark the response incomplete for the one still genuinely missing --
    coverage, not "an internal retry happened", is what decides this now."""
    from app.services.audible.books import get_books_by_asins

    cached_asin = "B0CACHED02"
    recovered_asin = "B0RECOVER1"
    unrecovered_asin = "B0MISSING1"
    cached_book = {"asin": cached_asin, "title": "Cached"}
    recovered_book = {"asin": recovered_asin, "title": "From DB, post-outage"}
    facts = ResponseFacts()

    async def _get_many(session, keys):
        return {book_key(cached_asin, "us"): cached_book}

    backstop_calls = []

    async def _db_backstop(session, asins, region):
        backstop_calls.append(list(asins))
        if len(backstop_calls) == 1:
            raise RuntimeError("DB backstop read failed")
        return [recovered_book]

    with patch("app.services.audible.books.cache.get_many", new=AsyncMock(side_effect=_get_many)), \
         patch("app.services.audible.books.audible_get", new=AsyncMock(side_effect=RuntimeError("Audible down"))), \
         patch("app.services.audible.books.get_books_from_db", new=AsyncMock(side_effect=_db_backstop)):
        result = await get_books_by_asins(
            [cached_asin, recovered_asin, unrecovered_asin], "us", AsyncMock(), use_cache=True, facts=facts
        )

    assert len(backstop_calls) == 2
    assert result == [cached_book, recovered_book]
    assert facts.source_counts == {"audible": 0, "cache": 1, "db": 1}
    assert facts.source_by_key == {cached_asin: SOURCE_CACHE, recovered_asin: SOURCE_DB}
    assert not facts.is_complete
    assert facts.incomplete_reasons == {REASON_HYDRATION_FAILED}
    assert sum(facts.source_counts.values()) == len(facts.source_by_key)


@pytest.mark.asyncio
async def test_get_books_by_asins_facts_records_outage_cache_fallback_combining_segments():
    """Audible down, the in-try DB backstop read failing (reaching the
    outage branch the same way the DB-fallback sibling above does), and the
    outage branch's own DB read this time coming back empty -- falling
    through to the outage cache fallback. The pre-fetch cache hit and the
    fallback-only cache hit are two different ASINs answered by two
    different calls to cache.get_many (see the section note above); facts
    must combine both into a single cache attribution, one entry per key.
    The cache fallback here recovers the one ASIN it owed an answer for, so
    the response is fully covered and must be complete."""
    from app.services.audible.books import get_books_by_asins

    prefetch_asin = "B0PREFETCH"
    fallback_asin = "B0FALLBACK"
    prefetch_book = {"asin": prefetch_asin, "title": "Cache, pre-fetch"}
    fallback_book = {"asin": fallback_asin, "title": "Cache, outage fallback"}
    facts = ResponseFacts()

    get_many_calls = []

    async def _get_many(session, keys):
        get_many_calls.append(list(keys))
        if len(get_many_calls) == 1:
            return {book_key(prefetch_asin, "us"): prefetch_book}
        return {book_key(fallback_asin, "us"): fallback_book}

    db_backstop_calls = []

    async def _db_backstop(session, asins, region):
        db_backstop_calls.append(list(asins))
        if len(db_backstop_calls) == 1:
            raise RuntimeError("DB backstop read failed")
        return []

    with patch("app.services.audible.books.cache.get_many", new=AsyncMock(side_effect=_get_many)), \
         patch("app.services.audible.books.audible_get", new=AsyncMock(side_effect=RuntimeError("Audible down"))), \
         patch("app.services.audible.books.get_books_from_db", new=AsyncMock(side_effect=_db_backstop)):
        result = await get_books_by_asins(
            [prefetch_asin, fallback_asin], "us", AsyncMock(), use_cache=True, facts=facts
        )

    assert len(get_many_calls) == 2
    assert len(db_backstop_calls) == 2
    assert result == [prefetch_book, fallback_book]
    assert facts.source_counts == {"audible": 0, "cache": 2, "db": 0}
    assert facts.source_by_key == {prefetch_asin: SOURCE_CACHE, fallback_asin: SOURCE_CACHE}
    assert facts.is_complete
    assert facts.incomplete_reasons == set()
    assert sum(facts.source_counts.values()) == len(facts.source_by_key)


@pytest.mark.asyncio
async def test_get_books_by_asins_facts_records_outage_cache_fallback_short_coverage():
    """The combining-segments sibling's short-coverage counterpart: the
    outage cache fallback recovers only one of the two ASINs it was asked
    to answer for after the DB fallback came back empty for both. facts
    must combine the recovered segments into one cache attribution and mark
    the response incomplete for the ASIN neither the DB nor the cache
    fallback ever produced."""
    from app.services.audible.books import get_books_by_asins

    prefetch_asin = "B0PREFETCH"
    recovered_asin = "B0RECOVER1"
    unrecovered_asin = "B0MISSING1"
    prefetch_book = {"asin": prefetch_asin, "title": "Cache, pre-fetch"}
    recovered_book = {"asin": recovered_asin, "title": "Cache, outage fallback"}
    facts = ResponseFacts()

    get_many_calls = []

    async def _get_many(session, keys):
        get_many_calls.append(list(keys))
        if len(get_many_calls) == 1:
            return {book_key(prefetch_asin, "us"): prefetch_book}
        return {book_key(recovered_asin, "us"): recovered_book}

    db_backstop_calls = []

    async def _db_backstop(session, asins, region):
        db_backstop_calls.append(list(asins))
        if len(db_backstop_calls) == 1:
            raise RuntimeError("DB backstop read failed")
        return []

    with patch("app.services.audible.books.cache.get_many", new=AsyncMock(side_effect=_get_many)), \
         patch("app.services.audible.books.audible_get", new=AsyncMock(side_effect=RuntimeError("Audible down"))), \
         patch("app.services.audible.books.get_books_from_db", new=AsyncMock(side_effect=_db_backstop)):
        result = await get_books_by_asins(
            [prefetch_asin, recovered_asin, unrecovered_asin], "us", AsyncMock(), use_cache=True, facts=facts
        )

    assert len(get_many_calls) == 2
    assert len(db_backstop_calls) == 2
    assert result == [prefetch_book, recovered_book]
    assert facts.source_counts == {"audible": 0, "cache": 2, "db": 0}
    assert facts.source_by_key == {prefetch_asin: SOURCE_CACHE, recovered_asin: SOURCE_CACHE}
    assert not facts.is_complete
    assert facts.incomplete_reasons == {REASON_HYDRATION_FAILED}
    assert sum(facts.source_counts.values()) == len(facts.source_by_key)


@pytest.mark.asyncio
async def test_get_books_by_asins_facts_full_backstop_recovery_of_a_deadline_chunk_stays_complete():
    """A chunk abandoned at the deadline is not itself recorded as an
    incomplete reason (see the comment at the `results.append` site for
    the cancelled-task branch in books.py) -- only the residue the DB
    backstop can't cover is. When the backstop fully recovers every ASIN
    from the abandoned chunk, the response must be complete despite the
    deadline having fired partway through."""
    import app.services.audible.books as books_mod

    fast_asins = [f"B0FAST{i:04d}" for i in range(50)]
    slow_asins = [f"B0SLOW{i:04d}" for i in range(50)]
    stored = [{"asin": a, "title": "from the db", "region": "us"} for a in slow_asins]

    async def _one_fast_one_hanging(asins, region):
        if asins[0].startswith("B0FAST"):
            return [{"asin": a, "title": "live", "region": region} for a in asins]
        await asyncio.sleep(30)
        return []

    session = AsyncMock()
    session.rollback = AsyncMock()
    facts = ResponseFacts()

    with patch.object(books_mod, "_fetch_chunk", new=AsyncMock(side_effect=_one_fast_one_hanging)), \
         patch.object(books_mod, "get_books_from_db", new=AsyncMock(return_value=stored)), \
         patch("app.services.audible.books.cache.get_many", new=AsyncMock(return_value={})):
        books = await books_mod.get_books_by_asins(
            fast_asins + slow_asins, "us", session, deadline=time.monotonic() + 0.25, facts=facts
        )

    assert {b["asin"] for b in books} == set(fast_asins) | set(slow_asins)
    assert facts.is_complete
    assert facts.incomplete_reasons == set()


@pytest.mark.asyncio
async def test_get_books_by_asins_facts_partial_backstop_recovery_of_a_deadline_chunk_is_hydration_deadline_not_failed():
    """The backstop only partially covering an abandoned chunk's ASINs must
    record REASON_HYDRATION_DEADLINE, not REASON_HYDRATION_FAILED -- the two
    loss classes are checked independently (see `_has_uncovered` and its two
    call sites in the in-try DB backstop) precisely so a deadline residue
    doesn't masquerade as a generic hydration failure it never actually
    hit."""
    import app.services.audible.books as books_mod

    fast_asins = [f"B0FAST{i:04d}" for i in range(50)]
    slow_asins = [f"B0SLOW{i:04d}" for i in range(50)]
    partially_stored = [{"asin": a, "title": "from the db", "region": "us"} for a in slow_asins[:40]]

    async def _one_fast_one_hanging(asins, region):
        if asins[0].startswith("B0FAST"):
            return [{"asin": a, "title": "live", "region": region} for a in asins]
        await asyncio.sleep(30)
        return []

    session = AsyncMock()
    session.rollback = AsyncMock()
    facts = ResponseFacts()

    with patch.object(books_mod, "_fetch_chunk", new=AsyncMock(side_effect=_one_fast_one_hanging)), \
         patch.object(books_mod, "get_books_from_db", new=AsyncMock(return_value=partially_stored)), \
         patch("app.services.audible.books.cache.get_many", new=AsyncMock(return_value={})):
        books = await books_mod.get_books_by_asins(
            fast_asins + slow_asins, "us", session, deadline=time.monotonic() + 0.25, facts=facts
        )

    assert len(books) == 90
    assert not facts.is_complete
    assert facts.incomplete_reasons == {REASON_HYDRATION_DEADLINE}


@pytest.mark.asyncio
async def test_get_chapters_falls_back_to_db():
    """Chapters falls back to DB when Audible is unavailable."""
    from app.services.audible.books import get_chapters

    mock_session = AsyncMock()
    cached_chapters = {"chapters": [], "runtimeLengthMs": 0}

    with patch("app.services.audible.books.audible_get", side_effect=Exception("Audible down")), \
         patch("app.services.audible.books.get_track_from_db", new_callable=AsyncMock, return_value=cached_chapters), \
         patch("app.services.audible.books.cache.get", return_value=None):
        result = await get_chapters("B08G9PRS1K", "us", mock_session)
        assert result == cached_chapters


@pytest.mark.asyncio
async def test_get_chapters_raises_audible_api_exception_when_nothing_backstops_it():
    """Neither a stored copy nor a cached one exists when Audible is down --
    that is silence, not Audible confirming this book has no chapters, so
    the caller must see AudibleAPIException, not NotFoundException."""
    from app.services.audible.books import get_chapters
    from libex_core.exceptions import AudibleAPIException

    mock_session = AsyncMock()

    with patch("app.services.audible.books.audible_get", side_effect=RuntimeError("Audible down")), \
         patch("app.services.audible.books.get_track_from_db", new_callable=AsyncMock, return_value=None), \
         patch("app.services.audible.books.cache.get", new=AsyncMock(return_value=None)):
        with pytest.raises(AudibleAPIException) as exc:
            await get_chapters("B08G9PRS1K", "us", mock_session)

    assert exc.value.message == "Audible unavailable and no cached chapter data found"
    assert exc.value.upstream_status is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "raised,expected_upstream_status",
    [
        pytest.param("audible_api", 503, id="audible_api_exception_carries_its_status"),
        pytest.param("plain", None, id="plain_exception_has_no_status"),
    ],
)
async def test_get_chapters_logs_warning_before_raising(raised, expected_upstream_status):
    """The no-backstop outage path must log a WARNING carrying every
    diagnostic field before raising, and upstream_status must reflect the
    raised exception's own value when it is an AudibleAPIException, or None
    for any other exception type."""
    from app.services.audible.books import get_chapters
    from libex_core.exceptions import AudibleAPIException

    exc = (
        AudibleAPIException("upstream 503", upstream_status=503)
        if raised == "audible_api"
        else RuntimeError("Audible down")
    )
    mock_session = AsyncMock()

    with patch("app.services.audible.books.audible_get", side_effect=exc), \
         patch("app.services.audible.books.get_track_from_db", new_callable=AsyncMock, return_value=None), \
         patch("app.services.audible.books.cache.get", new=AsyncMock(return_value=None)), \
         patch("app.services.audible.books.logger") as mock_logger:
        with pytest.raises(AudibleAPIException):
            await get_chapters("B08G9PRS1K", "us", mock_session)

    mock_logger.warning.assert_called_once_with(
        "Audible unavailable and no cached chapter data found",
        extra={
            "asin": "B08G9PRS1K",
            "region": "us",
            "error": str(exc),
            "upstream_status": expected_upstream_status,
        },
    )

# ============================================================
# FETCH AND STORE CHAPTERS TESTS
# ============================================================

def _session_with_book(present: bool):
    """An AsyncMock session whose book-row lookup finds (or misses) the row."""
    from unittest.mock import MagicMock

    session = AsyncMock()
    found = MagicMock()
    found.first.return_value = ("B08G9PRS1K",) if present else None
    session.execute.return_value = found
    return session


@pytest.mark.asyncio
async def test_fetch_and_store_chapters_skips_when_book_absent_in_region():
    """No (asin, region) book row: no Audible call, no write, no stamp, 'none'."""
    from app.services.audible.books import fetch_and_store_chapters

    mock_session = _session_with_book(False)

    with patch("app.services.audible.books.audible_get") as mock_get, \
         patch("app.services.audible.books.write_track", new_callable=AsyncMock, return_value=0) as mock_write:
        result = await fetch_and_store_chapters("B08G9PRS1K", "uk", mock_session)

    assert result == "none"
    mock_get.assert_not_called()
    mock_write.assert_not_called()
    mock_session.commit.assert_not_awaited()


@pytest.mark.asyncio
async def test_fetch_and_store_chapters_stores_and_marks():
    """On success: stores the track, marks the book checked, returns 'stored'."""
    from app.services.audible.books import fetch_and_store_chapters

    mock_session = _session_with_book(True)
    data = {"content_metadata": {"chapter_info": {"chapters": []}}}

    with patch("app.services.audible.books.audible_get", return_value=data), \
         patch("app.services.audible.books.write_track", new_callable=AsyncMock, return_value=0) as mock_write:
        result = await fetch_and_store_chapters("B08G9PRS1K", "us", mock_session)

    assert result == "stored"
    mock_write.assert_called_once()
    # marked checked (the update + commit happened)
    mock_session.execute.assert_awaited()
    mock_session.commit.assert_awaited()


@pytest.mark.asyncio
async def test_fetch_and_store_chapters_none_when_no_chapter_info():
    """Resolved but no chapter_info: marks checked, stores nothing, returns 'none'."""
    from app.services.audible.books import fetch_and_store_chapters

    mock_session = _session_with_book(True)
    data = {"content_metadata": {}}

    with patch("app.services.audible.books.audible_get", return_value=data), \
         patch("app.services.audible.books.write_track", new_callable=AsyncMock, return_value=0) as mock_write:
        result = await fetch_and_store_chapters("B08G9PRS1K", "us", mock_session)

    assert result == "none"
    mock_write.assert_not_called()
    mock_session.commit.assert_awaited()  # still marked checked


@pytest.mark.asyncio
async def test_fetch_and_store_chapters_not_found_marks_checked():
    """A 404 (NotFoundException) is terminal: marks checked, returns 'not_found'."""
    from app.services.audible.books import fetch_and_store_chapters
    from libex_core.exceptions import NotFoundException

    mock_session = _session_with_book(True)

    with patch("app.services.audible.books.audible_get", side_effect=NotFoundException()), \
         patch("app.services.audible.books.write_track", new_callable=AsyncMock, return_value=0) as mock_write:
        result = await fetch_and_store_chapters("0008278482", "us", mock_session)

    assert result == "not_found"
    mock_write.assert_not_called()
    mock_session.commit.assert_awaited()  # marked so it isn't retried


@pytest.mark.asyncio
async def test_fetch_and_store_chapters_error_does_not_mark():
    """A transient error does NOT mark checked (so it retries) and returns 'error'."""
    from app.services.audible.books import fetch_and_store_chapters

    mock_session = _session_with_book(True)

    with patch("app.services.audible.books.audible_get", side_effect=Exception("Audible 500")), \
         patch("app.services.audible.books.write_track", new_callable=AsyncMock, return_value=0) as mock_write:
        result = await fetch_and_store_chapters("B08G9PRS1K", "us", mock_session)

    assert result == "error"
    mock_write.assert_not_called()
    mock_session.commit.assert_not_awaited()  # NOT marked


@pytest.mark.asyncio
async def test_fetch_and_store_chapters_write_failure_leaves_book_unstamped():
    """A failed chapter write returns 'error' and never stamps the book checked,
    so a later pass retries it instead of retiring it with no chapters."""
    from app.services.audible.books import fetch_and_store_chapters

    mock_session = _session_with_book(True)
    data = {"content_metadata": {"chapter_info": {"chapters": []}}}

    with patch("app.services.audible.books.audible_get", return_value=data), \
         patch("app.services.audible.books.write_track", new_callable=AsyncMock, side_effect=Exception("DB write failed")), \
         patch("app.services.audible.books._mark_chapters_checked", new_callable=AsyncMock) as mark:
        result = await fetch_and_store_chapters("B08G9PRS1K", "us", mock_session)

    assert result == "error"
    mark.assert_not_awaited()
    mock_session.commit.assert_not_awaited()
    mock_session.rollback.assert_awaited()


@pytest.mark.asyncio
async def test_fetch_and_store_chapters_book_gone_is_none_and_unstamped():
    """write_track returning None (no book row for the region) stamps nothing."""
    from app.services.audible.books import fetch_and_store_chapters

    mock_session = _session_with_book(True)
    data = {"content_metadata": {"chapter_info": {"chapters": []}}}

    with patch("app.services.audible.books.audible_get", return_value=data), \
         patch("app.services.audible.books.write_track", new_callable=AsyncMock, return_value=None), \
         patch("app.services.audible.books._mark_chapters_checked", new_callable=AsyncMock) as mark:
        result = await fetch_and_store_chapters("B08G9PRS1K", "us", mock_session)

    assert result == "none"
    mark.assert_not_awaited()


def test_the_unreadable_plans_warning_fires_on_a_freshly_booted_process():
    """The first "plans present but unreadable" warning must not be lost on a
    process younger than the log window.

    time.monotonic() counts from boot, so a 0.0 "never reported" sentinel
    makes the window check true for the first minute of a process's life and
    swallows the first report. This warning is the only thing that catches an
    upstream rename before the plans column quietly empties across the
    corpus, and six worker processes all start fresh on every deploy -- so
    the minute it was silent for is exactly the minute after a deploy.

    Driven against a fresh-boot clock rather than the ambient one, because
    the ambient one hides it: any machine with more than a minute of uptime
    passes regardless of which sentinel is used."""
    import libex_core.audible.books as books_mod

    with patch.object(books_mod, "_unreadable_plans_last_logged", None), \
         patch.object(books_mod, "_unreadable_plans_count", 0), \
         patch.object(books_mod.time, "monotonic", return_value=12.0), \
         patch.object(books_mod, "logger") as mock_logger:
        books_mod._log_unreadable_plans("B08G9PRS1K")

    mock_logger.warning.assert_called_once()
    assert "unreadable" in mock_logger.warning.call_args.args[0].lower()


def test_the_unreadable_plans_warning_still_windows_after_the_first():
    """The window must still close, or the fix trades a swallowed first
    report for a per-book flood."""
    import libex_core.audible.books as books_mod

    with patch.object(books_mod, "_unreadable_plans_last_logged", 12.0), \
         patch.object(books_mod, "_unreadable_plans_count", 0), \
         patch.object(books_mod.time, "monotonic", return_value=12.0), \
         patch.object(books_mod, "logger") as mock_logger:
        books_mod._log_unreadable_plans("B08G9PRS1K")

    mock_logger.warning.assert_not_called()


@pytest.mark.asyncio
async def test_hydration_stops_at_the_deadline_and_keeps_what_landed():
    """Hydration is bounded by the request's own budget, and an abandoned
    chunk does not discard the chunks that already came back.

    Before this, the deadline reached discovery and nothing else: the walk
    stopped at its budget and then handed an unbounded fan-out to a caller
    the proxy was already timing out on, so the worst case was the discovery
    budget PLUS however long the books took. asyncio.wait rather than
    wait_for is what keeps the landed chunks -- wait_for cancels the whole
    gather and throws them away."""
    import app.services.audible.books as books_mod

    async def _one_fast_one_hanging(asins, region):
        if asins[0].startswith("B0FAST"):
            return [{"asin": a, "title": "t", "region": region} for a in asins]
        await asyncio.sleep(30)
        return []

    session = AsyncMock()
    session.rollback = AsyncMock()
    # Distinct ASINs: the fetch dedupes, and chunking is at 50, so this is
    # exactly one fast chunk followed by one that never returns.
    asins = [f"B0FAST{i:04d}" for i in range(50)] + [f"B0SLOW{i:04d}" for i in range(50)]

    with patch.object(books_mod, "_fetch_chunk", new=AsyncMock(side_effect=_one_fast_one_hanging)), \
         patch.object(books_mod, "get_books_from_db", new=AsyncMock(return_value=[])), \
         patch("app.services.audible.books.cache.get_many", new=AsyncMock(return_value={})):
        books = await books_mod.get_books_by_asins(
            asins, "us", session, deadline=time.monotonic() + 0.25
        )

    # The fast chunk survived; the hanging one was abandoned rather than
    # taking the whole response down with it.
    assert len(books) == 50
    assert all(b["asin"].startswith("B0FAST") for b in books)


@pytest.mark.asyncio
async def test_hydration_without_a_deadline_still_waits_for_every_chunk():
    """The bound is opt-in. Every caller that passes no deadline -- the seeder,
    the refresh, every non-author route -- must behave exactly as it did
    before the parameter existed."""
    import app.services.audible.books as books_mod

    async def _slow_but_finite(asins, region):
        await asyncio.sleep(0.05)
        return [{"asin": a, "title": "t", "region": region} for a in asins]

    session = AsyncMock()
    session.rollback = AsyncMock()

    with patch.object(books_mod, "_fetch_chunk", new=AsyncMock(side_effect=_slow_but_finite)), \
         patch.object(books_mod, "get_books_from_db", new=AsyncMock(return_value=[])), \
         patch("app.services.audible.books.cache.get_many", new=AsyncMock(return_value={})):
        books = await books_mod.get_books_by_asins(
            [f"B0AAA{i:05d}" for i in range(50)], "us", session
        )

    assert len(books) == 50


@pytest.mark.asyncio
async def test_cancelling_the_request_cancels_the_chunks_still_in_flight():
    """An outer cancellation must take the fan-out with it.

    asyncio.gather cancels its children when the coroutine awaiting it is
    cancelled; asyncio.wait does NOT, and swapping one for the other silently
    dropped that guarantee. Without the try/finally, a graceful shutdown --
    or anything that later wraps these routes in wait_for -- unwinds out of
    the wait and leaves every in-flight chunk running detached, each holding
    an Audible pool permit and an httpx connection, with any exception it
    raises never retrieved.

    Discovery has a test for exactly this on its own leader await; hydration
    did not, which is how the regression got in."""
    import app.services.audible.books as books_mod

    started = asyncio.Event()
    chunk_tasks: list[asyncio.Task] = []

    async def _hangs(asins, region):
        started.set()
        await asyncio.sleep(30)
        return []

    session = AsyncMock()
    session.rollback = AsyncMock()

    real_ensure_future = asyncio.ensure_future

    def _track(coro):
        task = real_ensure_future(coro)
        chunk_tasks.append(task)
        return task

    with patch.object(books_mod, "_fetch_chunk", new=AsyncMock(side_effect=_hangs)), \
         patch.object(books_mod.asyncio, "ensure_future", new=_track), \
         patch.object(books_mod, "get_books_from_db", new=AsyncMock(return_value=[])), \
         patch("app.services.audible.books.cache.get_many", new=AsyncMock(return_value={})):
        outer = asyncio.ensure_future(
            books_mod.get_books_by_asins([f"B0AAA{i:05d}" for i in range(50)], "us", session)
        )
        await started.wait()
        outer.cancel()
        with pytest.raises(asyncio.CancelledError):
            await outer

    assert chunk_tasks, "the fan-out never started, so this asserts nothing"
    # Let the cancellations settle, then confirm nothing is left running.
    await asyncio.gather(*chunk_tasks, return_exceptions=True)
    assert all(t.done() for t in chunk_tasks), "a chunk survived the request being cancelled"


@pytest.mark.asyncio
async def test_an_abandoned_chunk_falls_through_to_the_stored_copy():
    """A chunk cut off by the deadline must still answer from the database.

    This is HydrationDeadlineExceeded's entire reason for being an Exception
    rather than a CancelledError: it has to land in the branch that routes a
    failed chunk to the DB backstop, so the books are served from what Libex
    already stored instead of being dropped. Routing it away from the backstop
    passes both other hydration tests, which is how the gap was found."""
    import app.services.audible.books as books_mod

    stored = [{"asin": f"B0SLOW{i:04d}", "title": "from the db", "region": "us"}
              for i in range(50)]

    async def _one_fast_one_hanging(asins, region):
        if asins[0].startswith("B0FAST"):
            return [{"asin": a, "title": "live", "region": region} for a in asins]
        await asyncio.sleep(30)
        return []

    session = AsyncMock()
    session.rollback = AsyncMock()
    asins = [f"B0FAST{i:04d}" for i in range(50)] + [f"B0SLOW{i:04d}" for i in range(50)]

    with patch.object(books_mod, "_fetch_chunk", new=AsyncMock(side_effect=_one_fast_one_hanging)), \
         patch.object(books_mod, "get_books_from_db", new=AsyncMock(return_value=stored)) as mock_db, \
         patch("app.services.audible.books.cache.get_many", new=AsyncMock(return_value={})):
        books = await books_mod.get_books_by_asins(
            asins, "us", session, deadline=time.monotonic() + 0.25
        )

    # The abandoned chunk's ASINs were handed to the backstop...
    mock_db.assert_awaited()
    backstop_asins = mock_db.await_args.args[1] if len(mock_db.await_args.args) > 1 else []
    assert any(a.startswith("B0SLOW") for a in backstop_asins), (
        "the abandoned chunk's ASINs never reached the DB backstop"
    )
    # ...and their stored copies are in the response alongside the live ones.
    returned = {b["asin"] for b in books}
    assert any(a.startswith("B0FAST") for a in returned), "lost the chunk that landed"
    assert any(a.startswith("B0SLOW") for a in returned), "lost the stored fallback"


# ============================================================
# PERSIST OUTCOME -- persist_outcome OUT-PARAMETER
# ============================================================
# get_books_by_asins' persist_outcome mirrors the facts idiom above: a list
# a caller can pass in to learn something this call decided internally, with
# None costing every existing caller nothing. What it reports is whether the
# background persist queue admitted or shed the books this call just fetched
# from Audible -- see app.services.db.persist_queue.PersistOutcome. The seeder
# is the caller that actually gates on it (see tests/services/test_seeder_
# shed_awareness.py); these tests pin the plumbing in this module alone.
#
# The shed case below forces app.services.db.persist_queue's real backlog
# state full rather than mocking persist_books_background's return value, so
# the assertion is against the real admission decision, not a stand-in for
# it. That is safe to do without touching Postgres or the network: a shed
# batch returns out of _spawn before any task is created (see PersistOutcome
# and _spawn's own docstrings), so nothing here ever reaches _BackgroundSession.
# The admitted case, by contrast, does mock persist_books_background -- an
# admitted call schedules a real background write, and this module's own
# tests never let that write actually run against a real engine.

@pytest.mark.asyncio
async def test_get_books_by_asins_persist_outcome_records_a_real_forced_shed():
    """Forces app.services.db.persist_queue's actual backlog to capacity --
    the same technique tests/services/test_persist_queue.py uses to force
    shedding deterministically, rather than waiting on 5000 real books --
    and asserts persist_outcome is populated with the queue's own, genuine
    SHED decision. persist_books_background is not mocked: this is the one
    test in this module that lets the real admission check run."""
    import app.services.db.persist_queue as pq
    from app.services.audible.books import get_books_by_asins
    from app.services.db.persist_queue import PersistOutcome

    asin = "B0SHED0001"
    session = AsyncMock()
    session.rollback = AsyncMock()
    outcome: list[PersistOutcome] = []

    original_queued = pq._queued_books
    pq._queued_books = pq._PERSIST_BACKLOG_MAX_BOOKS
    try:
        with patch(
            "app.services.audible.books.audible_get",
            new=AsyncMock(return_value={"product": _hydration_product(asin)}),
        ):
            result = await get_books_by_asins(
                [asin], "us", session, persist_outcome=outcome
            )
    finally:
        pq._queued_books = original_queued
        pq._inflight.clear()

    assert result[0]["asin"] == asin
    assert outcome == [PersistOutcome.SHED]
    # A shed batch never reaches _spawn's task-creation branch.
    assert pq._inflight == set()


@pytest.mark.asyncio
async def test_get_books_by_asins_persist_outcome_records_admitted():
    """The normal, non-degraded case: persist_books_background reports
    ADMITTED and the out-parameter carries that value through unchanged.
    Mocked rather than exercised against the real queue -- an admitted call
    schedules a real background write, which this module's tests never let
    run against a real engine."""
    from app.services.audible.books import get_books_by_asins
    from app.services.db.persist_queue import PersistOutcome

    asin = "B0ADMIT001"
    session = AsyncMock()
    session.rollback = AsyncMock()
    outcome: list[PersistOutcome] = []

    with patch(
        "app.services.audible.books.audible_get",
        new=AsyncMock(return_value={"product": _hydration_product(asin)}),
    ), patch(
        "app.services.audible.books.persist_books_background",
        return_value=PersistOutcome.ADMITTED,
    ) as mock_persist:
        result = await get_books_by_asins(
            [asin], "us", session, persist_outcome=outcome
        )

    assert result[0]["asin"] == asin
    mock_persist.assert_called_once()
    assert outcome == [PersistOutcome.ADMITTED]


@pytest.mark.asyncio
async def test_get_books_by_asins_persist_outcome_defaults_to_none_harmlessly():
    """Every existing caller that doesn't pass persist_outcome at all --
    every book route -- must be unaffected: the call still fetches, still
    persists, and raises nothing for not asking."""
    from app.services.audible.books import get_books_by_asins
    from app.services.db.persist_queue import PersistOutcome

    asin = "B0NOARG001"
    session = AsyncMock()
    session.rollback = AsyncMock()

    with patch(
        "app.services.audible.books.audible_get",
        new=AsyncMock(return_value={"product": _hydration_product(asin)}),
    ), patch(
        "app.services.audible.books.persist_books_background",
        return_value=PersistOutcome.ADMITTED,
    ) as mock_persist:
        result = await get_books_by_asins([asin], "us", session)

    assert result[0]["asin"] == asin
    mock_persist.assert_called_once()


# ============================================================
# PLACEHOLDER RECORDS -- placeholder_asins OUT-PARAMETER
# ============================================================
# A titled record carrying UNRELEASED_PLACEHOLDER is Audible describing a
# stand-in, which is a different fact from a hollow titleless stub (no such
# ASIN). Both are absent from the result; only the placeholder is reported
# through placeholder_asins, and only when a chunk actually answered.

def _placeholder_product(asin):
    from libex_core.audible.books import UNRELEASED_PLACEHOLDER

    return {**_hydration_product(asin), "publication_datetime": UNRELEASED_PLACEHOLDER}


def _hollow_stub(asin):
    return {"asin": asin, "product_state": "NOT_AVAILABLE_FOR_PURCHASE"}


def test_is_placeholder_record_needs_a_title_and_the_sentinel_date():
    from libex_core.audible.books import UNRELEASED_PLACEHOLDER, is_placeholder_record as _is_placeholder_record

    assert _is_placeholder_record({"title": "T", "publication_datetime": UNRELEASED_PLACEHOLDER})
    assert not _is_placeholder_record({"publication_datetime": UNRELEASED_PLACEHOLDER})
    assert not _is_placeholder_record({"title": "", "publication_datetime": UNRELEASED_PLACEHOLDER})
    assert not _is_placeholder_record({"title": "T", "publication_datetime": "2021-01-01T00:00:00Z"})
    assert not _is_placeholder_record({"title": "T"})


def test_filter_products_output_is_the_titled_non_placeholder_records_only():
    products = [
        _hydration_product("B0REAL0001"),
        _placeholder_product("B0PLACE001"),
        _hollow_stub("B0STUB0001"),
        {"asin": "B0TITLELES", "publication_datetime": "2200-01-01T00:00:00Z"},
        _hydration_product("B0REAL0002"),
    ]
    assert [p["asin"] for p in _filter_products(products)] == ["B0REAL0001", "B0REAL0002"]


@pytest.mark.asyncio
async def test_batch_chunk_splits_real_placeholder_and_stub():
    from app.services.audible.books import get_books_by_asins

    real, placeholder, stub = "B0REAL0001", "B0PLACE001", "B0STUB0001"
    facts = ResponseFacts()
    placeholders: list[str] = []

    async def _get(region, path, params):
        return {"products": [
            _hydration_product(real), _placeholder_product(placeholder), _hollow_stub(stub),
        ]}

    with patch("app.services.audible.books.audible_get", new=AsyncMock(side_effect=_get)), \
         patch("app.services.audible.books.persist_books_background") as mock_persist:
        result = await get_books_by_asins(
            [real, placeholder, stub], "us", AsyncMock(),
            facts=facts, placeholder_asins=placeholders,
        )

    assert [b["asin"] for b in result] == [real]
    assert placeholders == [placeholder]
    assert stub not in placeholders
    assert not facts.is_complete
    assert facts.incomplete_reasons == {REASON_HYDRATION_NOT_FOUND}
    persisted = [b["asin"] for b in mock_persist.call_args[0][0]]
    assert persisted == [real]


@pytest.mark.asyncio
async def test_single_asin_placeholder_is_reported_and_not_returned():
    from app.services.audible.books import get_books_by_asins

    asin = "B0PLACE001"
    facts = ResponseFacts()
    placeholders: list[str] = []

    with patch(
        "app.services.audible.books.audible_get",
        new=AsyncMock(return_value={"product": _placeholder_product(asin)}),
    ), patch("app.services.audible.books.persist_books_background") as mock_persist:
        result = await get_books_by_asins(
            [asin], "us", AsyncMock(), facts=facts, placeholder_asins=placeholders
        )

    assert result == []
    assert placeholders == [asin]
    assert facts.incomplete_reasons == {REASON_HYDRATION_NOT_FOUND}
    mock_persist.assert_not_called()


@pytest.mark.asyncio
async def test_titleless_record_with_the_sentinel_date_is_a_stub_not_a_placeholder():
    from app.services.audible.books import get_books_by_asins

    real, titleless = "B0REAL0001", "B0TITLELES"
    placeholders: list[str] = []

    async def _get(region, path, params):
        return {"products": [
            _hydration_product(real),
            {"asin": titleless, "publication_datetime": "2200-01-01T00:00:00Z"},
        ]}

    with patch("app.services.audible.books.audible_get", new=AsyncMock(side_effect=_get)), \
         patch("app.services.audible.books.persist_books_background"):
        result = await get_books_by_asins(
            [real, titleless], "us", AsyncMock(), placeholder_asins=placeholders
        )

    assert [b["asin"] for b in result] == [real]
    assert placeholders == []


@pytest.mark.asyncio
async def test_placeholder_is_never_cached_and_is_reclassified_on_every_call():
    from app.services.audible.books import get_books_by_asins

    cached_asin, placeholder = "B0CACHED01", "B0PLACE001"
    cached_book = {"asin": cached_asin, "title": "Cached"}
    audible = AsyncMock(return_value={"product": _placeholder_product(placeholder)})

    async def _get_many(session, keys):
        return {book_key(cached_asin, "us"): cached_book}

    outs: list[list[str]] = []
    with patch("app.services.audible.books.cache.get_many", new=AsyncMock(side_effect=_get_many)), \
         patch("app.services.audible.books.audible_get", new=audible), \
         patch("app.services.audible.books.persist_books_background") as mock_persist:
        for _ in range(2):
            out: list[str] = []
            result = await get_books_by_asins(
                [cached_asin, placeholder], "us", AsyncMock(),
                use_cache=True, placeholder_asins=out,
            )
            outs.append(out)
            assert result == [cached_book]

    assert outs == [[placeholder], [placeholder]]
    assert audible.await_count == 2
    mock_persist.assert_not_called()


@pytest.mark.asyncio
async def test_placeholder_in_a_failed_chunk_is_not_reported_and_goes_to_the_db_backstop():
    from app.services.audible.books import get_books_by_asins

    good_asins = [f"B0GOOD{i:04d}" for i in range(50)]
    bad_chunk = ["B0PLACE001", "B0OTHER001"]
    placeholders: list[str] = []

    async def _get(region, path, params):
        asins = params["asins"].split(",")
        if asins == good_asins:
            return {"products": [_hydration_product(a) for a in asins]}
        raise RuntimeError("Audible 500")

    backstop = AsyncMock(return_value=[])
    with patch("app.services.audible.books.audible_get", new=AsyncMock(side_effect=_get)), \
         patch("app.services.audible.books.get_books_from_db", new=backstop), \
         patch("app.services.audible.books.persist_books_background"):
        await get_books_by_asins(
            good_asins + bad_chunk, "us", AsyncMock(), placeholder_asins=placeholders
        )

    assert placeholders == []
    assert set(backstop.call_args[0][1]) == set(bad_chunk)


@pytest.mark.asyncio
async def test_all_placeholder_request_returns_empty_with_the_out_param_populated():
    from app.services.audible.books import get_books_by_asins

    asins = ["B0PLACE001", "B0PLACE002"]
    placeholders: list[str] = []

    async def _get(region, path, params):
        return {"products": [_placeholder_product(a) for a in asins]}

    with patch("app.services.audible.books.audible_get", new=AsyncMock(side_effect=_get)), \
         patch("app.services.audible.books.persist_books_background") as mock_persist:
        result = await get_books_by_asins(
            asins, "us", AsyncMock(), placeholder_asins=placeholders
        )

    assert result == []
    assert placeholders == asins
    mock_persist.assert_not_called()


@pytest.mark.asyncio
async def test_placeholder_for_an_unrequested_asin_is_not_listed():
    from app.services.audible.books import get_books_by_asins

    real, other = "B0REAL0001", "B0REAL0002"
    placeholders: list[str] = []

    async def _get(region, path, params):
        return {"products": [
            _hydration_product(real), _hydration_product(other),
            _placeholder_product("B0UNASKED1"),
        ]}

    with patch("app.services.audible.books.audible_get", new=AsyncMock(side_effect=_get)), \
         patch("app.services.audible.books.persist_books_background"):
        await get_books_by_asins(
            [real, other], "us", AsyncMock(), placeholder_asins=placeholders
        )

    assert placeholders == []


@pytest.mark.asyncio
async def test_a_duplicated_placeholder_in_one_response_is_listed_once():
    from app.services.audible.books import get_books_by_asins

    real, placeholder = "B0REAL0001", "B0PLACE001"
    placeholders: list[str] = []

    async def _get(region, path, params):
        return {"products": [
            _hydration_product(real),
            _placeholder_product(placeholder), _placeholder_product(placeholder),
        ]}

    with patch("app.services.audible.books.audible_get", new=AsyncMock(side_effect=_get)), \
         patch("app.services.audible.books.persist_books_background"):
        await get_books_by_asins(
            [real, placeholder], "us", AsyncMock(), placeholder_asins=placeholders
        )

    assert placeholders == [placeholder]


@pytest.mark.asyncio
async def test_results_are_identical_with_and_without_the_out_param():
    from app.services.audible.books import get_books_by_asins

    asins = ["B0REAL0001", "B0PLACE001", "B0STUB0001"]

    async def _get(region, path, params):
        return {"products": [
            _hydration_product(asins[0]), _placeholder_product(asins[1]), _hollow_stub(asins[2]),
        ]}

    results = []
    for out in (None, []):
        with patch("app.services.audible.books.audible_get", new=AsyncMock(side_effect=_get)), \
             patch("app.services.audible.books.persist_books_background"):
            results.append(
                await get_books_by_asins(asins, "us", AsyncMock(), placeholder_asins=out)
            )

    assert results[0] == results[1]
    assert [b["asin"] for b in results[0]] == [asins[0]]


# ============================================================
# NOT-FETCHED ASINS -- not_fetched_asins OUT-PARAMETER
# ============================================================
# What an Audible failure left with nothing: never fetched, no stored or
# cached copy in the result, and not already confirmed absent or placeholder
# by a chunk Audible did answer. Filled on the partial path (failed chunks
# minus the DB backstop) and on both full-outage fallbacks; the final raise
# leaves it empty because the caller gets an error rather than a result.

NF_GOOD = [f"B0GOOD{i:04d}" for i in range(50)]


def _chunk_router(answers):
    """audible_get stand-in: a batch whose first ASIN is a key of `answers`
    gets that value (a products list); any other batch fails."""
    async def _get(region, path, params):
        asins = params["asins"].split(",")
        if asins[0] in answers:
            return {"products": answers[asins[0]]}
        raise RuntimeError("Audible 500")

    return AsyncMock(side_effect=_get)


@pytest.mark.asyncio
async def test_partial_failure_lists_the_failed_chunk_asins_the_backstop_did_not_cover():
    failed = ["B0FAIL0001", "B0FAIL0002", "B0FAIL0003"]
    out: list[str] = []
    audible = _chunk_router({NF_GOOD[0]: [_hydration_product(a) for a in NF_GOOD]})

    with patch("app.services.audible.books.audible_get", new=audible), \
         patch("app.services.audible.books.get_books_from_db",
               new=AsyncMock(return_value=[{"asin": failed[0], "title": "Stored"}])), \
         patch("app.services.audible.books.persist_books_background"):
        result = await get_books_by_asins(
            NF_GOOD + failed, "us", AsyncMock(), not_fetched_asins=out
        )

    assert [b["asin"] for b in result][-1] == failed[0]
    assert out == [failed[1], failed[2]]


@pytest.mark.asyncio
async def test_partial_failure_fully_covered_by_the_backstop_lists_nothing():
    failed = ["B0FAIL0001", "B0FAIL0002"]
    out: list[str] = []
    audible = _chunk_router({NF_GOOD[0]: [_hydration_product(a) for a in NF_GOOD]})

    with patch("app.services.audible.books.audible_get", new=audible), \
         patch("app.services.audible.books.get_books_from_db",
               new=AsyncMock(return_value=[{"asin": a, "title": "Stored"} for a in failed])), \
         patch("app.services.audible.books.persist_books_background"):
        await get_books_by_asins(NF_GOOD + failed, "us", AsyncMock(), not_fetched_asins=out)

    assert out == []


@pytest.mark.asyncio
async def test_partial_failure_never_lists_a_confirmed_stub_or_placeholder():
    stub, placeholder = "B0STUB0001", "B0PLACE001"
    answered = NF_GOOD[:48] + [stub, placeholder]
    failed = ["B0FAIL0001"]
    out: list[str] = []
    placeholders: list[str] = []
    products = [_hydration_product(a) for a in NF_GOOD[:48]] + [
        _hollow_stub(stub), _placeholder_product(placeholder),
    ]
    audible = _chunk_router({answered[0]: products})

    with patch("app.services.audible.books.audible_get", new=audible), \
         patch("app.services.audible.books.get_books_from_db", new=AsyncMock(return_value=[])), \
         patch("app.services.audible.books.persist_books_background"):
        await get_books_by_asins(
            answered + failed, "us", AsyncMock(),
            placeholder_asins=placeholders, not_fetched_asins=out,
        )

    assert out == failed
    assert placeholders == [placeholder]


@pytest.mark.asyncio
async def test_full_outage_db_fallback_lists_the_requested_asins_the_db_lacked():
    asins = ["B0ASIN0001", "B0ASIN0002", "B0ASIN0003"]
    out: list[str] = []

    with patch("app.services.audible.books.audible_get", new=AsyncMock(side_effect=RuntimeError("down"))), \
         patch("app.services.audible.books.get_books_from_db",
               new=AsyncMock(return_value=[{"asin": asins[1], "title": "Stored"}])):
        result = await get_books_by_asins(asins, "us", AsyncMock(), not_fetched_asins=out)

    assert [b["asin"] for b in result] == [asins[1]]
    assert out == [asins[0], asins[2]]


@pytest.mark.asyncio
async def test_full_outage_cache_fallback_lists_the_requested_asins_the_cache_lacked():
    asins = ["B0ASIN0001", "B0ASIN0002", "B0ASIN0003"]
    out: list[str] = []
    cached = {"asin": asins[2], "title": "Cached"}

    with patch("app.services.audible.books.audible_get", new=AsyncMock(side_effect=RuntimeError("down"))), \
         patch("app.services.audible.books.get_books_from_db", new=AsyncMock(return_value=[])), \
         patch("app.services.audible.books.cache.get_many",
               new=AsyncMock(return_value={book_key(asins[2], "us"): cached})):
        result = await get_books_by_asins(asins, "us", AsyncMock(), not_fetched_asins=out)

    assert result == [cached]
    assert out == [asins[0], asins[1]]


@pytest.mark.asyncio
async def test_full_outage_fallback_excludes_confirmed_not_found_placeholders_and_non_asins():
    """A chunk Audible answered with nothing servable, plus a failed chunk:
    the request falls to the DB fallback, and what the answered chunk
    confirmed (a stub, a placeholder) and the non-ASIN screened out before
    fetch are accounted for -- only the failed chunk's uncovered ASIN is
    not fetched."""
    stubs = [f"B0STUB{i:04d}" for i in range(49)]
    placeholder = "B0PLACE001"
    answered = stubs + [placeholder]
    failed, stored = "B0FAIL0001", "B0FAIL0002"
    non_asin = "not-an-asin"
    out: list[str] = []
    placeholders: list[str] = []
    audible = _chunk_router({
        answered[0]: [_hollow_stub(a) for a in stubs] + [_placeholder_product(placeholder)],
    })

    with patch("app.services.audible.books.audible_get", new=audible), \
         patch("app.services.audible.books.get_books_from_db",
               new=AsyncMock(return_value=[{"asin": stored, "title": "Stored"}])):
        result = await get_books_by_asins(
            answered + [failed, stored, non_asin], "us", AsyncMock(),
            placeholder_asins=placeholders, not_fetched_asins=out,
        )

    assert [b["asin"] for b in result] == [stored]
    assert out == [failed]
    assert placeholders == [placeholder]


@pytest.mark.asyncio
async def test_full_outage_cache_fallback_excludes_confirmed_not_found_and_placeholders():
    stubs = [f"B0STUB{i:04d}" for i in range(49)]
    placeholder = "B0PLACE001"
    answered = stubs + [placeholder]
    failed, cached_asin = "B0FAIL0001", "B0FAIL0002"
    cached = {"asin": cached_asin, "title": "Cached"}
    out: list[str] = []
    audible = _chunk_router({
        answered[0]: [_hollow_stub(a) for a in stubs] + [_placeholder_product(placeholder)],
    })

    with patch("app.services.audible.books.audible_get", new=audible), \
         patch("app.services.audible.books.get_books_from_db", new=AsyncMock(return_value=[])), \
         patch("app.services.audible.books.cache.get_many",
               new=AsyncMock(return_value={book_key(cached_asin, "us"): cached})):
        result = await get_books_by_asins(
            answered + [failed, cached_asin], "us", AsyncMock(), not_fetched_asins=out
        )

    assert result == [cached]
    assert out == [failed]


@pytest.mark.asyncio
async def test_full_outage_with_nothing_stored_or_cached_raises_and_leaves_the_list_empty():
    out: list[str] = []

    with patch("app.services.audible.books.audible_get", new=AsyncMock(side_effect=RuntimeError("down"))), \
         patch("app.services.audible.books.get_books_from_db", new=AsyncMock(return_value=[])), \
         patch("app.services.audible.books.cache.get_many", new=AsyncMock(return_value={})):
        with pytest.raises(AudibleAPIException):
            await get_books_by_asins(
                ["B0ASIN0001", "B0ASIN0002"], "us", AsyncMock(), not_fetched_asins=out
            )

    assert out == []


@pytest.mark.asyncio
async def test_healthy_fetch_leaves_not_fetched_empty_and_results_match_without_it():
    asins = ["B0REAL0001", "B0STUB0001"]

    async def _get(region, path, params):
        return {"products": [_hydration_product(asins[0]), _hollow_stub(asins[1])]}

    results = []
    outs: list[list[str]] = []
    for out in (None, []):
        with patch("app.services.audible.books.audible_get", new=AsyncMock(side_effect=_get)), \
             patch("app.services.audible.books.persist_books_background"):
            results.append(await get_books_by_asins(asins, "us", AsyncMock(), not_fetched_asins=out))
        outs.append(out)

    assert results[0] == results[1]
    assert outs[1] == []


# ============================================================
# CHAPTERS: a value that is not an ASIN is a terminal not-found, as it was
# when Audible answered for it -- never an outage, never retried
# ============================================================

@pytest.mark.asyncio
@pytest.mark.parametrize("bad", ["B0ELEVENCHR", "B0SHORT", "not-an-asin!"])
async def test_get_chapters_malformed_asin_is_not_found_before_any_request(bad):
    from app.services.audible.books import get_chapters
    from libex_core.exceptions import AudibleAPIException, NotFoundException

    audible = AsyncMock()
    db = AsyncMock(return_value=None)

    with patch("app.services.audible.books.audible_get", new=audible), \
         patch("app.services.audible.books.get_track_from_db", new=db), \
         patch("app.services.audible.books.cache.get", new=AsyncMock(return_value=None)):
        with pytest.raises(NotFoundException) as exc:
            await get_chapters(bad, "us", AsyncMock())

    assert not isinstance(exc.value, AudibleAPIException)
    audible.assert_not_awaited()
    db.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("bad", ["B0ELEVENCHR", "B0SHORT", "not-an-asin!"])
async def test_fetch_and_store_chapters_malformed_asin_is_marked_checked_as_not_found(bad):
    """The core refuses a non-ASIN with ValueError. Audible used to answer
    such an id with a 404, which is "not_found" and is marked so the seeder
    does not retry it on every pass; "error" would leave it unmarked."""
    from app.services.audible.books import fetch_and_store_chapters

    audible = AsyncMock()
    mark = AsyncMock()

    with patch("app.services.audible.books.audible_get", new=audible), \
         patch("app.services.audible.books._mark_chapters_checked", new=mark):
        outcome = await fetch_and_store_chapters(bad, "us", AsyncMock())

    assert outcome == "not_found"
    audible.assert_not_awaited()
    mark.assert_awaited_once()
    assert mark.await_args.args[1] == bad


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "exc",
    [json.JSONDecodeError("Expecting value", "<html>", 0), ValueError("bad body")],
)
async def test_fetch_and_store_chapters_bad_body_is_error_and_not_marked(exc):
    """A malformed body on a 200 raises ValueError (JSONDecodeError is a
    subclass). That is transient, not a 404: "error", and not marked checked
    so a later pass retries it."""
    from app.services.audible.books import fetch_and_store_chapters

    mark = AsyncMock()

    with patch("app.services.audible.books.audible_get", side_effect=exc), \
         patch("app.services.audible.books._mark_chapters_checked", new=mark):
        outcome = await fetch_and_store_chapters("B08G9PRS1K", "us", AsyncMock())

    assert outcome == "error"
    mark.assert_not_awaited()


# ============================================================
# REGION-SCOPED FALLBACKS AND WRITES
# ============================================================

@pytest.mark.asyncio
async def test_outage_fallback_reads_the_requests_region_never_the_first_stored():
    """A uk request must reach the stored-book reader with region='uk', so a
    row only the us marketplace stored cannot answer it."""
    import app.services.audible.books as books_mod

    session = AsyncMock()
    session.rollback = AsyncMock()
    reader = AsyncMock(return_value=[])

    with patch.object(books_mod, "_fetch_chunk", new=AsyncMock(side_effect=RuntimeError("down"))), \
         patch.object(books_mod, "get_books_from_db", new=reader), \
         patch("app.services.audible.books.cache.get_many", new=AsyncMock(return_value={})):
        with pytest.raises(Exception):
            await books_mod.get_books_by_asins(["B08G9PRS1K"], "uk", session)

    assert reader.await_args_list
    for call in reader.await_args_list:
        assert call.kwargs.get("region") == "uk"


@pytest.mark.asyncio
async def test_outage_fallback_cache_keys_carry_the_requests_region():
    import app.services.audible.books as books_mod
    from app.services.cache.manager import book_key

    session = AsyncMock()
    session.rollback = AsyncMock()
    cache_read = AsyncMock(return_value={})

    with patch.object(books_mod, "_fetch_chunk", new=AsyncMock(side_effect=RuntimeError("down"))), \
         patch.object(books_mod, "get_books_from_db", new=AsyncMock(return_value=[])), \
         patch("app.services.audible.books.cache.get_many", new=cache_read):
        with pytest.raises(Exception):
            await books_mod.get_books_by_asins(["B08G9PRS1K"], "uk", session)

    keys = [k for call in cache_read.await_args_list for k in call.args[1]]
    assert keys and set(keys) == {book_key("B08G9PRS1K", "uk")}


@pytest.mark.asyncio
async def test_chapters_fallback_reads_the_requests_region():
    from app.services.audible.books import get_chapters

    reader = AsyncMock(return_value={"chapters": [], "runtimeLengthMs": 0})
    with patch("app.services.audible.books.audible_get", side_effect=Exception("down")), \
         patch("app.services.audible.books.get_track_from_db", new=reader):
        await get_chapters("B08G9PRS1K", "uk", AsyncMock())

    reader.assert_awaited_once()
    assert reader.await_args.kwargs == {"region": "uk"}


@pytest.mark.asyncio
async def test_fetch_and_store_chapters_writes_and_stamps_for_the_requests_region():
    from sqlalchemy.dialects import postgresql

    from app.services.audible.books import fetch_and_store_chapters

    session = AsyncMock()
    data = {"content_metadata": {"chapter_info": {"chapters": []}}}

    with patch("app.services.audible.books.audible_get", return_value=data), \
         patch("app.services.audible.books.write_track", new_callable=AsyncMock, return_value=0) as mock_write:
        await fetch_and_store_chapters("B08G9PRS1K", "uk", session)

    assert mock_write.await_args.kwargs == {"region": "uk", "confirm": True}
    stamp = session.execute.await_args.args[0]
    compiled = stamp.compile(dialect=postgresql.dialect())
    assert "books.region = " in str(compiled)
    assert "uk" in compiled.params.values()


# ============================================================
# ONE PRODUCT THAT WILL NOT NORMALIZE
# ============================================================

def _unnormalizable_product(asin):
    """A product whose authors container is null: normalize_product raises on
    it on purpose, so a bad answer never overwrites a stored book."""
    return {**_hydration_product(asin), "authors": None}


@pytest.mark.asyncio
async def test_one_unnormalizable_product_costs_only_its_own_book():
    good, bad = "B0GOODONE1", "B0BADONE01"
    facts = ResponseFacts()
    not_fetched: list[str] = []

    async def _get(region, path, params):
        return {"products": [_hydration_product(good), _unnormalizable_product(bad)]}

    with patch("app.services.audible.books.audible_get", new=AsyncMock(side_effect=_get)), \
         patch("app.services.audible.books.persist_books_background") as mock_persist, \
         patch("app.services.audible.books.get_books_from_db", new=AsyncMock(return_value=[])), \
         patch("app.services.audible.books.cache.get", return_value=None):
        result = await get_books_by_asins(
            [good, bad], "us", AsyncMock(), facts=facts,
            not_fetched_asins=not_fetched,
        )

    assert [b["asin"] for b in result] == [good]
    assert not_fetched == [bad]
    assert not facts.is_complete
    assert [b["asin"] for b in mock_persist.call_args.args[0]] == [good]


@pytest.mark.asyncio
async def test_an_unnormalizable_product_is_served_from_the_database_when_stored():
    good, bad = "B0GOODONE1", "B0BADONE01"
    facts = ResponseFacts()
    not_fetched: list[str] = []
    stored = {"asin": bad, "title": "Stored copy"}

    async def _get(region, path, params):
        return {"products": [_hydration_product(good), _unnormalizable_product(bad)]}

    with patch("app.services.audible.books.audible_get", new=AsyncMock(side_effect=_get)), \
         patch("app.services.audible.books.persist_books_background"), \
         patch("app.services.audible.books.get_books_from_db", new=AsyncMock(return_value=[stored])), \
         patch("app.services.audible.books.cache.get", return_value=None):
        result = await get_books_by_asins(
            [good, bad], "us", AsyncMock(), facts=facts, not_fetched_asins=not_fetched,
        )

    assert {b["asin"] for b in result} == {good, bad}
    assert not_fetched == []
    assert facts.is_complete


@pytest.mark.asyncio
async def test_every_product_unnormalizable_with_nothing_stored_is_an_outage():
    bad, other = "B0BADONE01", "B0BADONE02"

    async def _get(region, path, params):
        return {"products": [_unnormalizable_product(bad), _unnormalizable_product(other)]}

    with patch("app.services.audible.books.audible_get", new=AsyncMock(side_effect=_get)), \
         patch("app.services.audible.books.persist_books_background"), \
         patch("app.services.audible.books.get_books_from_db", new=AsyncMock(return_value=[])), \
         patch("app.services.audible.books.cache.get_many", new=AsyncMock(return_value={})), \
         patch("app.services.audible.books.cache.get", return_value=None):
        with pytest.raises(AudibleAPIException):
            await get_books_by_asins([bad, other], "us", AsyncMock())
