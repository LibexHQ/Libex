"""
descriptionHtml, summaryHtml and a series' descriptionHtml: the markup exactly
as Audible sent it, beside the stripped text the existing fields keep. The twin
is compared byte for byte against the raw value, and a value that is not text
is no twin and no stripped text, with the raw value left in audibleExtras.
"""

# Third party
import pytest

# Local
from libex_core.audible.books import explicit_null_fields, normalize_product
from libex_core.audible.series import normalize_series

REGION = "us"
ASIN = "B0HTML0001"

# Markup that strip_html changes in every way it can: tags, entities, padding,
# paragraph breaks, and a script it must not be trusted to have cleaned.
RAW_DESC = '  <p>Tom &amp; <b>Jerry</b></p>\r\n<ul><li>one</li></ul><a href="x">l</a>\n'
RAW_SUM = '<h2>Head</h2><p>Line one<br>Line two &lt;3</p><script>alert(1)</script>  '

TRUTHY_NON_TEXT = [12, 1.5, True, ["a"], {"a": 1}]


def _product(**extra):
    return {"asin": ASIN, "title": "A Book", **extra}


# ============================================================
# BOOK NORMALIZER
# ============================================================

def test_the_book_twins_are_the_raw_values_byte_for_byte_and_the_plain_fields_are_stripped():
    book = normalize_product(
        _product(merchandising_summary=RAW_DESC, publisher_summary=RAW_SUM), REGION
    )

    assert book["descriptionHtml"] == RAW_DESC
    assert book["summaryHtml"] == RAW_SUM
    # A twin that had been stripped would equal the plain field; they differ.
    assert book["descriptionHtml"] != book["description"]
    assert book["summaryHtml"] != book["summary"]
    assert "<" not in book["description"] and "<" not in book["summary"]
    assert "Tom &amp; Jerry" in book["description"]


def test_each_twin_comes_from_its_own_source_not_the_others():
    book = normalize_product(
        _product(merchandising_summary="<p>D</p>", publisher_summary="<p>S</p>"), REGION
    )

    assert (book["descriptionHtml"], book["summaryHtml"]) == ("<p>D</p>", "<p>S</p>")
    assert (book["description"], book["summary"]) == ("D", "S")


@pytest.mark.parametrize("raw", TRUTHY_NON_TEXT)
@pytest.mark.parametrize("key,field,twin", [
    ("merchandising_summary", "description", "descriptionHtml"),
    ("publisher_summary", "summary", "summaryHtml"),
])
def test_a_summary_that_is_not_text_has_no_twin_and_the_raw_value_is_kept(raw, key, field, twin):
    book = normalize_product(_product(**{key: raw}), REGION)

    assert book[twin] is None and book[field] is None
    assert book["audibleExtras"][key] == raw


def test_an_unreadable_summary_leaves_the_other_twin_alone():
    book = normalize_product(
        _product(merchandising_summary=12, publisher_summary="<p>Real</p>"), REGION
    )

    assert book["descriptionHtml"] is None
    assert book["summaryHtml"] == "<p>Real</p>"


@pytest.mark.parametrize("key", ["merchandising_summary", "publisher_summary"])
def test_a_readable_summary_stays_out_of_the_blob_since_its_twin_carries_it(key):
    book = normalize_product(_product(**{key: "<p>x</p>"}), REGION)

    assert book["audibleExtras"] is None or key not in book["audibleExtras"]


def test_an_empty_string_is_an_empty_twin_and_none_or_absent_is_no_twin():
    empty = normalize_product(_product(merchandising_summary="", publisher_summary=""), REGION)
    null = normalize_product(_product(merchandising_summary=None, publisher_summary=None), REGION)
    absent = normalize_product(_product(), REGION)

    assert (empty["descriptionHtml"], empty["summaryHtml"]) == ("", "")
    for book in (null, absent):
        assert book["descriptionHtml"] is None and book["summaryHtml"] is None


def test_a_null_summary_names_its_stripped_field_and_its_twin():
    assert explicit_null_fields({"merchandising_summary": None}) == ("description", "descriptionHtml")
    assert explicit_null_fields({"publisher_summary": None}) == ("summary", "summaryHtml")
    # Absent is silence, not a null, and a text value is not a null either.
    assert explicit_null_fields({"asin": ASIN}) == ()
    assert explicit_null_fields({"merchandising_summary": "", "publisher_summary": "x"}) == ()


# ============================================================
# SERIES NORMALIZER
# ============================================================

def test_the_series_twin_is_the_raw_summary_and_the_description_is_stripped():
    series = normalize_series({"asin": "B0SERIES01", "title": "S", "publisher_summary": RAW_SUM}, REGION)

    assert series["descriptionHtml"] == RAW_SUM
    assert series["descriptionHtml"] != series["description"]
    assert "<" not in series["description"]


@pytest.mark.parametrize("raw", TRUTHY_NON_TEXT)
def test_a_series_summary_that_is_not_text_has_no_twin_and_the_raw_value_is_kept(raw):
    series = normalize_series({"asin": "B0SERIES01", "title": "S", "publisher_summary": raw}, REGION)

    assert series["descriptionHtml"] is None and series["description"] is None
    assert series["audibleExtras"] == {"publisher_summary": raw}


def test_a_series_with_no_summary_has_no_twin_and_an_empty_one_is_kept_empty():
    assert normalize_series({"asin": "B0SERIES01", "title": "S"}, REGION)["descriptionHtml"] is None
    assert normalize_series(
        {"asin": "B0SERIES01", "title": "S", "publisher_summary": None}, REGION
    )["descriptionHtml"] is None
    assert normalize_series(
        {"asin": "B0SERIES01", "title": "S", "publisher_summary": ""}, REGION
    )["descriptionHtml"] == ""
