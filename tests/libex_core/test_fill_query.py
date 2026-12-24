"""
Which searches the stored fill applies to, and which texts it will measure. A
search outside the rules gets no fill and is never rejected for it: every case
here also pins the neighbouring search that does qualify.
"""

# Standard library
import unicodedata

# Third party
import pytest

# Local
from libex_core.lookup import _fill
from libex_core.lookup._fill import PERSON_MODE, TITLE_MODE, fill_query


def ok(**kwargs):
    query, reason = fill_query(**kwargs)
    assert reason is None and query is not None, kwargs
    return query


def skipped(**kwargs):
    assert fill_query(**kwargs) == (None, "ineligible"), kwargs


def test_a_title_search_is_title_mode_with_its_text_and_its_series_text():
    query = ok(title="Artemis Fowl 7")
    assert (query.mode, query.text, query.series, query.author, query.narrator, query.cjk) == (
        TITLE_MODE, "Artemis Fowl 7", "Artemis Fowl", None, None, False)


def test_a_series_text_keeps_its_stopwords_and_is_the_whole_text_without_a_position():
    assert ok(title="Alice in Wonderland").series == "Alice in Wonderland"
    assert ok(title="Alice in Wonderland 2").series == "Alice in Wonderland"
    assert ok(title="Catch-22").series == "Catch-22"


def test_keywords_stand_in_for_a_title_only_when_there_is_none():
    assert ok(keywords="Atlantis Complex").text == "Atlantis Complex"
    skipped(title="Atlantis Complex", keywords="Atlantis")


def test_a_person_given_beside_a_title_must_match_too_and_is_cleaned():
    query = ok(title="The Martian", author="Andy Weir", narrator="R. C. Bray")
    assert (query.mode, query.author, query.narrator) == (TITLE_MODE, "Andy Weir", "R. C. Bray")


def test_an_author_or_a_narrator_alone_is_person_mode():
    assert ok(author="Eoin Colfer").mode == PERSON_MODE
    assert ok(narrator="Simon Vance").mode == PERSON_MODE
    both = ok(author="Eoin Colfer", narrator="Simon Vance")
    assert (both.mode, both.text, both.series) == (PERSON_MODE, None, None)


@pytest.mark.parametrize("kwargs", [
    {},
    {"title": ""},
    {"publisher": "Hachette", "title": "The Martian"},
    {"publisher": "Hachette", "author": "Eoin Colfer"},
    {"products_sort_by": "-ReleaseDate", "title": "The Martian"},
    {"products_sort_by": "Price", "author": "Eoin Colfer"},
])
def test_a_search_outside_the_rules_gets_no_fill(kwargs):
    skipped(**kwargs)


@pytest.mark.parametrize("sort", [None, "", "Relevance", "relevance", "RELEVANCE"])
def test_a_search_ranked_by_relevance_qualifies(sort):
    ok(title="The Martian", products_sort_by=sort)


def test_an_empty_string_counts_as_not_given():
    query = ok(title="The Martian", author="", narrator="", publisher="", keywords="")
    assert (query.author, query.narrator) == (None, None)


@pytest.mark.parametrize("value", ["a", " a ", "!!", "…", "\x00ab", "ab\x00", 12, b"abc"])
def test_a_text_outside_the_bounds_skips_the_fill_whichever_field_it_is_in(value):
    for field in ("title", "author", "narrator", "keywords"):
        extra = {"author": "Eoin Colfer"} if field != "author" else {"title": "The Martian"}
        skipped(**{**extra, field: value})


def test_the_length_bounds_are_two_to_two_hundred_code_points():
    ok(title="ab")
    ok(title="a" * 200)
    skipped(title="a" * 201)
    skipped(title="a")


def test_the_raw_length_is_checked_before_nfkc_and_is_the_raw_length():
    # Composing marks make the text shorter under NFKC; the bound is still on what arrived.
    shrinks = "e\u0301" * 100
    assert len(shrinks) == 200 and len(unicodedata.normalize("NFKC", shrinks)) == 100
    ok(title=shrinks)
    skipped(title="a" + shrinks)                 # 201 raw, 101 after NFKC
    skipped(title=shrinks + "e\u0301")


def test_the_raw_length_is_checked_before_nfkc_can_grow_it():
    # 70 of these become three code points each: short raw, over the bound after.
    grows = "\ufdfa" * 12          # one code point, 18 after NFKC
    assert len(grows) <= 200 and len(unicodedata.normalize("NFKC", grows)) == 18 * 12
    skipped(title="\ufdfa" * 12 + "ab")
    # A raw text over 200 is refused before it is ever normalized, even if NFKC would shrink it.
    skipped(title="\uff21" * 201)
    ok(title="\uff21" * 200)


def test_text_that_nfkc_makes_too_short_or_unmatchable_is_skipped():
    skipped(title="\uff01\uff01")       # full-width !!
    ok(title="\uff21\uff22")            # full-width AB is "AB"
    assert ok(title="\uff21\uff22").text == "AB"


def test_a_cjk_text_is_marked_and_a_latin_one_is_not():
    assert ok(title="魔法使いの弟子").cjk is True
    assert ok(title="Harry Potter").cjk is False
    assert ok(title="Harry Potterと賢者の石").cjk is True


def test_the_answer_never_depends_on_anything_but_the_search():
    assert fill_query(title="The Martian") == fill_query(title="The Martian")
    assert _fill.MAX_RAW_LENGTH == 200 and _fill.MAX_TEXT_LENGTH == 200 and _fill.MIN_TEXT_LENGTH == 2
