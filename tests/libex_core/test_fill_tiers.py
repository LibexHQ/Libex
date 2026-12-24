"""
How the stored fill grades a candidate and where it places it: each rule at the
value it holds and just below it, the digit guard, the series position, CJK,
the order inside a tier and the anchors. Every rule is pinned with the case it
must reject as well as the one it must accept, and the grades are checked
against the prototype they were measured with on 4,292 candidates from the
2026-12-22 dump.
"""

# Standard library
import gzip
import json
import random
from pathlib import Path

# Third party
import pytest

# Local
from libex_core.lookup import _fill_tiers as tiers
from libex_core.lookup._fill_tiers import T1, T2, T3, rank, split_position, tier
from tests.libex_core._fill_support import candidate, f4

FIXTURE = Path(__file__).parent.parent / "fixtures" / "fill_tier_parity.json.gz"


# ============================================================
# Parity with the measured prototype
# ============================================================

def _parity_rows():
    with gzip.open(FIXTURE, "rt", encoding="utf-8") as handle:
        return json.load(handle)


def test_the_grades_equal_the_prototypes_on_the_dump_battery():
    rows = _parity_rows()
    assert len(rows) > 4000
    wrong = []
    for query, title, subtitle, folded, ws, cov, series_ws, series_cov, position, expected in rows:
        got = tier(query, candidate(
            title=title, subtitle=subtitle, folded_title=folded, ws=ws, cov=cov,
            series_title="x" if series_ws is not None else None, series_position=position,
            series_ws=series_ws, series_cov=series_cov,
        ))
        if got != expected:
            wrong.append((query, title, expected, got))
    assert wrong == []


def test_the_parity_battery_holds_every_grade_and_the_ungraded():
    expected = [row[-1] for row in _parity_rows()]
    for grade in (T1, T2, T3, None):
        assert grade in expected
    assert expected.count(T1) > 100 and expected.count(T2) > 1000


# ============================================================
# Each threshold, at its value and below it
# ============================================================

# A query no title squashes to, so only the components decide.
Q = "quiet harbour lights"


@pytest.mark.parametrize(("ws", "cov", "want"), [
    (1.0, 0.8, T1),            # coverage at the T1 bar
    (1.0, 0.79, T2),           # just under it is T2, not T1
    (0.84, 0.8, T1),           # coverage names the book whatever the words say
    (0.9, 0.5, T2),            # words and coverage at the T2 bar
    (0.9, 0.49, T3),           # coverage under it falls to T3
    (0.89, 0.5, T2),           # under 0.9 the typo band takes it
    (0.89, 0.34, T3),
    (0.875, 0.35, T2),         # the typo band, at its coverage bar
    (0.875, 0.34, T3),         # under the band's coverage
    (0.85, 0.35, T2),          # the band's floor
    (0.85, 0.34, T3),
    (0.85, 0.0, T3),           # T3 at its ws bar
    (0.84, 0.7, None),         # under it, and under the T1 coverage, nothing is added
    (0.0, 0.0, None),
])
def test_the_latin_thresholds_at_and_below_each_value(ws, cov, want):
    assert tier(Q, candidate(ws=ws, cov=cov)) == want


def test_a_ratio_of_exactly_point_nine_arrives_as_a_float4_and_still_passes():
    assert f4(0.9) < 0.9
    assert tier(Q, candidate(ws=f4(0.9), cov=0.5)) == T2


def test_one_word_never_reaches_t2_however_well_it_matches():
    got = tier("harbour", candidate(ws=1.0, cov=0.7))
    assert got == T3
    assert tier("harbour lights", candidate(ws=1.0, cov=0.7)) == T2


def test_stopwords_do_not_make_a_second_word():
    assert tier("the harbour", candidate(ws=1.0, cov=0.7)) == T3


def test_an_exact_title_is_t1_whatever_the_components_say():
    assert tier("The Hobbit!", candidate(title="The Hobbit", ws=0.0, cov=0.0)) == T1
    assert tier("Hobbit, The", candidate(title="The Hobbit", ws=0.0, cov=0.0)) is None


def test_an_exact_title_and_subtitle_is_t1():
    book = candidate(title="Dune", subtitle="Book One", ws=0, cov=0, folded_title="dune book one")
    assert tier("Dune: Book One", book) == T1


# ============================================================
# Series
# ============================================================

def _series(position, ws=1.0, cov=1.0, **kwargs):
    return candidate(series_title="Quiet Harbour", series_position=position, series_ws=ws, series_cov=cov, **kwargs)


def test_a_series_name_alone_makes_every_book_of_it_t2():
    assert tier("quiet harbour", _series("3")) == T2
    assert tier("quiet harbour", _series(None)) == T2


@pytest.mark.parametrize(("ws", "cov", "want"), [
    (0.9, 0.8, T2),
    (0.9, 0.79, None),     # "Smith" against "Smith and Bauer": too little of the name
    (0.89, 1.0, None),
])
def test_a_series_name_needs_both_measures(ws, cov, want):
    assert tier("quiet harbour", _series("3", ws=ws, cov=cov)) == want


def test_a_series_and_position_is_t1_when_the_stored_position_is_that_number():
    assert tier("Quiet Harbour 3", _series("3")) == T1
    assert tier("Quiet Harbour #3", _series("3")) == T1
    assert tier("Quiet Harbour Book 3", _series("3.0")) == T1
    assert tier("Quiet Harbour 3", _series(" 3 ")) == T1


def test_a_series_and_position_is_not_t1_for_another_position_or_a_weak_series():
    assert tier("Quiet Harbour 3", _series("4")) is None
    assert tier("Quiet Harbour 3", _series("3.5")) is None
    assert tier("Quiet Harbour 3", _series("three")) is None
    assert tier("Quiet Harbour 3", _series(None)) is None
    assert tier("Quiet Harbour 3", _series("3", ws=0.89)) is None
    assert tier("Quiet Harbour 3", _series("3", cov=0.79)) is None


def test_a_position_in_the_query_keeps_the_series_from_making_every_book_t2():
    assert tier("Quiet Harbour 3", _series("4", ws=1.0, cov=1.0, title="Quiet Harbour Four")) is None


def test_a_position_in_the_query_still_keeps_the_series_from_making_a_book_t2_when_its_title_holds_the_number():
    # The digit guard passes (the title has a 3), so only the position check
    # stops the series name from grading this fourth book.
    book = candidate(title="Three Nights At Sea 3", ws=0.2, cov=0.2, series_title="Quiet Harbour",
                     series_position="4", series_ws=1.0, series_cov=1.0)
    assert tier("Quiet Harbour 3", book) is None
    assert tier("Quiet Harbour", book) == T2


def test_the_digit_exemption_checks_the_position_not_the_title():
    # The title holds no 7, the stored position is 7: this is the seventh book.
    assert tier("Artemis Fowl 7", _series("7", title="The Atlantis Complex")) == T1
    assert tier("Artemis Fowl 8", _series("7", title="The Atlantis Complex")) is None


# ============================================================
# The digit guard
# ============================================================

def test_a_position_the_book_does_not_hold_is_never_a_title_match_however_much_title_it_covers():
    first = candidate(
        title="Artemis Fowl", ws=1.0, cov=0.85, series_title="Artemis Fowl", series_position="1",
        series_ws=1.0, series_cov=1.0,
    )
    assert tier("Artemis Fowl 7", first) is None
    assert tier("Artemis Fowl 1", first) == T1
    assert tier("Artemis Fowl", first) == T1

@pytest.mark.parametrize("number", ["1", "8", "17"])
def test_a_query_number_the_title_lacks_never_grades_the_seventh_book(number):
    book = candidate(
        title="Artemis Fowl 7: The Atlantis Complex", subtitle="Artemis Fowl 7", ws=0.87, cov=0.44,
        series_title="Artemis Fowl", series_position="7", series_ws=0.9, series_cov=0.8,
    )
    assert tier(f"Artemis Fowl {number}", book) is None


def test_a_numbered_sibling_is_not_the_book_asked_for():
    sibling = candidate(title="Short Poetry Collection 059", ws=0.95, cov=0.9)
    assert tier("Short Poetry Collection 153", sibling) is None
    own = candidate(title="Short Poetry Collection 153", ws=1.0, cov=1.0)
    assert tier("Short Poetry Collection 153", own) == T1


def test_the_times_in_a_title_are_told_apart():
    other = candidate(title="AP NewsWatch 9:30 p.m. EDT", ws=0.97, cov=0.9)
    assert tier("AP NewsWatch 7:30 p.m. EDT", other) is None


def test_digit_runs_compare_as_strings():
    assert tier("Collection 2", candidate(title="Collection 002", ws=0.95, cov=0.9)) is None


def test_the_guard_leaves_a_query_without_numbers_alone():
    assert tier("quiet harbour lights", candidate(title="Quiet Harbour Lights 2", ws=1.0, cov=0.6)) == T2


def test_full_width_digits_count_as_digits():
    assert tier("Quiet Harbour １２", candidate(title="Quiet Harbour 12 Lights", ws=1.0, cov=0.6)) == T2
    assert tier("Quiet Harbour １２", candidate(title="Quiet Harbour 13 Lights", ws=1.0, cov=0.6)) is None


# ============================================================
# Reading a position out of the query
# ============================================================

@pytest.mark.parametrize(("text", "name", "number"), [
    ("Artemis Fowl 7", "Artemis Fowl", 7),
    ("Artemis Fowl #7", "Artemis Fowl", 7),
    ("Artemis Fowl#7", "Artemis Fowl", 7),
    ("Artemis Fowl Book 7", "Artemis Fowl", 7),
    ("Artemis Fowl, Book 7", "Artemis Fowl", 7),
    ("Artemis Fowl: Vol. 7", "Artemis Fowl", 7),
    ("Artemis Fowl vol 7", "Artemis Fowl", 7),
    ("Artemis Fowl bk. 7", "Artemis Fowl", 7),
    ("Artemis Fowl No. 7", "Artemis Fowl", 7),
    ("Artemis Fowl Volume 7", "Artemis Fowl", 7),
    ("Asterix Band 7", "Asterix", 7),
    ("Asterix Tome 7", "Asterix", 7),
    ("Astérix Livre 7", "Astérix", 7),
    ("Asterix Libro 7", "Asterix", 7),
    ("Asterix Livro 7", "Asterix", 7),
    ("Asterix Volumen 7", "Asterix", 7),
    ("Asterix Teil 7", "Asterix", 7),
    ("Asterix Buch 7", "Asterix", 7),
    ("ナルト 第7巻", "ナルト", 7),
    ("ナルト第7", "ナルト", 7),
])
def test_a_trailing_position_is_read_in_each_language(text, name, number):
    assert split_position(text) == (name, number)


@pytest.mark.parametrize("text", [
    "Catch-22",
    "1984",
    "Fahrenheit-451",
    "Artemis Fowl",
    "Artemis Fowl 7 and a half",
    "Book 7",
    "7",
    "Artemis Fowl 1234",
    "Casino2",
    "Artemis Fowl Book7",
])
def test_a_number_that_is_part_of_a_title_is_not_a_position(text):
    assert split_position(text) == (text, None)


def test_a_word_that_ends_in_a_marker_is_not_one():
    assert split_position("Casino 7") == ("Casino", 7)
    assert split_position("Volcano 7") == ("Volcano", 7)


def test_catch_22_is_graded_as_a_title_and_not_as_book_22_of_catch():
    book = candidate(title="Catch-22", ws=1.0, cov=1.0)
    assert tier("Catch-22", book) == T1
    series_catch = candidate(
        title="Something Else", series_title="Catch", series_position="22", series_ws=1.0, series_cov=1.0)
    assert tier("Catch-22", series_catch) is None


# ============================================================
# Japanese, Chinese and Korean
# ============================================================

@pytest.mark.parametrize(("ratio", "text", "want"), [
    (0.75, "魔法使いの弟子", T1),
    (0.74, "魔法使いの弟子", T2),
    (0.5, "魔法使い", T2),
    (0.49, "魔法使い", None),
    (0.5, "魔法使", None),          # three characters: too short for T2
    (0.9, "魔法", T1),             # T1 has no length floor
    (1.0, "魔法使いの弟子", T1),
])
def test_cjk_grades_by_the_share_of_the_title_and_never_reaches_t3(ratio, text, want):
    assert tier(text, candidate(ws=ratio, cov=ratio), cjk=True) == want


def test_cjk_ignores_the_latin_rules():
    assert tier("魔法使い", candidate(ws=0.5, cov=0.5, series_ws=1.0, series_cov=1.0), cjk=True) == T2
    assert tier("魔法使い", candidate(ws=0.3, cov=0.3, series_ws=1.0, series_cov=1.0), cjk=True) is None


# ============================================================
# Order, anchors and where fills land
# ============================================================

def _asins(ranked):
    return [c.asin for _, c in ranked]


def test_ranking_orders_a_tier_by_coverage_then_ws_then_position_then_title_then_asin():
    books = [
        candidate("B0000000E4", "E", ws=1.0, cov=0.5, series_position="2"),
        candidate("B0000000E3", "D", ws=1.0, cov=0.5, series_position="2"),
        candidate("B0000000E2", "C", ws=1.0, cov=0.5, series_position="10"),
        candidate("B0000000E1", "B", ws=1.0, cov=0.5, series_position="x"),
        candidate("B0000000E0", "A", ws=1.0, cov=0.5, series_position=None),
        candidate("B0000000D0", "Z", ws=0.95, cov=0.5),
        candidate("B0000000C0", "Z", ws=1.0, cov=0.6),
    ]
    ranked = rank("quiet harbour", books)
    assert [t for t, _ in ranked] == [T2] * 7
    assert _asins(ranked) == [
        "B0000000C0",                  # more of the title covered
        "B0000000E3", "B0000000E4",    # position 2, then by title
        "B0000000E2",                  # position 10 sorts after 2 as a number
        "B0000000E0", "B0000000E1",    # no number last, by title
        "B0000000D0",                  # lower word similarity
    ]


def test_the_order_is_the_same_whatever_order_the_reader_returned():
    books = [candidate(f"B0TIE{i:05d}", "Same Title", ws=1.0, cov=0.6) for i in range(30)]
    books += [candidate(f"B0TIEX{i:04d}", f"Title {i}", ws=0.9, cov=0.6, series_position=str(i % 7)) for i in range(30)]
    expected = _asins(rank("quiet harbour", books))
    rng = random.Random(1)
    for _ in range(20):
        shuffled = books[:]
        rng.shuffle(shuffled)
        assert _asins(rank("quiet harbour", shuffled)) == expected


def test_an_asin_breaks_a_tie_of_everything_else():
    a = candidate("B0AAAAAAAA", "Same", ws=1.0, cov=0.6)
    b = candidate("B0BBBBBBBB", "Same", ws=1.0, cov=0.6)
    assert _asins(rank("quiet harbour", [b, a])) == ["B0AAAAAAAA", "B0BBBBBBBB"]


def test_ranking_leaves_out_what_it_does_not_grade_and_orders_the_tiers():
    books = [
        candidate("B0THREE000", ws=0.86),
        candidate("B0NONE0000", ws=0.7),
        candidate("B0TWO000000", ws=1.0, cov=0.6),
        candidate("B0ONE000000", ws=1.0, cov=0.9),
    ]
    assert [(t, c.asin) for t, c in rank("quiet harbour", books)] == [
        (T1, "B0ONE000000"), (T2, "B0TWO000000"), (T3, "B0THREE000"),
    ]


def test_a_person_search_keeps_the_readers_order_and_grades_nothing_away():
    books = [candidate(f"B0P{i:07d}", title=f"T{9 - i}") for i in range(5)]
    ranked = rank(None, books)
    assert [t for t, _ in ranked] == ["P"] * 5
    assert _asins(ranked) == [b.asin for b in books]


def _anchors(*counts):
    """Anchors for that many T1, T2 and T3 fills."""
    ranked = []
    for grade, n in zip((T1, T2, T3), counts):
        ranked += [(grade, candidate(f"B0{grade}{i:06d}")) for i in range(n)]
    return [p.anchor for p in tiers.place(ranked)]


def test_a_lone_tier_starts_at_its_start_and_keeps_its_gap():
    assert _anchors(5) == [1, 2, 3, 4, 5]
    assert _anchors(0, 4) == [2, 4, 6, 8]
    assert _anchors(0, 0, 4) == [10, 13, 16, 19]


def test_person_fills_are_placed_like_t2():
    ranked = [("P", candidate(f"B0P{i:07d}")) for i in range(4)]
    assert [p.anchor for p in tiers.place(ranked)] == [2, 4, 6, 8]


def test_tiers_interleave_by_anchor_then_strength_and_the_anchors_only_grow():
    assert _anchors(3, 3) == [1, 2, 3, 4, 5, 6]
    assert _anchors(1, 1, 1) == [1, 2, 10]
    assert _anchors(0, 2, 2) == [2, 4, 10, 13]


def test_a_fill_is_never_first_and_two_never_touch():
    for counts in [(1,), (0, 1), (5, 5, 5), (0, 0, 9), (30, 30, 30)]:
        anchors = _anchors(*counts)
        assert anchors[0] >= 1
        assert all(b > a for a, b in zip(anchors, anchors[1:]))


def test_the_first_anchor_is_one_even_if_a_tier_were_to_start_at_zero(monkeypatch):
    monkeypatch.setitem(tiers.PLACEMENT, T1, (0, 1))
    assert _anchors(3) == [1, 2, 3]


def test_t3_is_never_anchored_inside_the_first_ten_audible_rows():
    rng = random.Random(7)
    for _ in range(300):
        counts = (rng.randint(0, 12), rng.randint(0, 12), rng.randint(1, 12))
        ranked = []
        for grade, n in zip((T1, T2, T3), counts):
            ranked += [(grade, candidate(f"B0{grade}{i:06d}")) for i in range(n)]
        for placed in tiers.place(ranked):
            if placed.tier == T3:
                assert placed.anchor >= 10


def test_the_same_candidates_in_any_order_are_placed_the_same():
    books = [candidate(f"B0S{i:07d}", f"Title {i}", ws=1.0, cov=0.5 + (i % 5) / 20) for i in range(25)]
    first = [(p.candidate.asin, p.anchor) for p in tiers.place(rank("quiet harbour", books))]
    shuffled = books[:]
    random.Random(3).shuffle(shuffled)
    assert [(p.candidate.asin, p.anchor) for p in tiers.place(rank("quiet harbour", shuffled))] == first
