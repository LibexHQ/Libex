"""The pure checks behind the sandbox's search-fill battery, on synthetic pages."""

# Local
from tests.sandbox.fill_helpers import (
    UNSOLD,
    ab_report,
    audible_asins,
    first_page_problems,
    is_fill,
    mark,
    mismatch,
    page_zero_noise,
    placement_problems,
)


def row(asin, fill=False):
    return {"asin": asin, "productState": UNSOLD if fill else "AVAILABLE", "_fill": fill}


def page(letters, *fills):
    return [row(c) for c in letters] + [row(f, True) for f in fills]


def test_a_stored_copy_is_marked_by_its_updated_at_and_audibles_row_is_not():
    rows = [{"asin": "A", "updatedAt": None}, {"asin": "F", "updatedAt": "2026-12-15T08:50:32+00:00"}]
    mark(rows)
    assert [is_fill(r) for r in rows] == [False, True]
    # An unsold row Audible sent itself has no updatedAt and stays Audible's.
    own = [{"asin": "X", "productState": UNSOLD, "updatedAt": None}]
    mark(own)
    assert not is_fill(own[0])


def test_mismatch_counts_a_swap_a_drop_and_a_repeat():
    assert mismatch(list("abcd"), list("abcd")) == 0
    assert mismatch(list("abcd"), list("abdc")) == 2
    assert mismatch(list("abcd"), list("abd")) == 1
    assert mismatch(list("abccd"), list("abcd")) == 1


def test_first_page_accepts_real_noise_and_rejects_a_three_row_swap():
    off = page("abcdefghij")
    # Audible's own adjacent swap (two rows) is inside the bound of 2.
    assert not first_page_problems(page("abcdefghji"), off, 2)
    # The fill took slots: the on page is the off page's leading rows.
    assert not first_page_problems(page("abcdefg", "F"), off, 2)
    # Rows reordered, or foreign rows in, past the bound: refused.
    assert first_page_problems(page("cbadefghij"), off, 2)
    assert first_page_problems(page("abcdefgXYZ"), off, 2)
    assert first_page_problems(page("jihgfedcba"), off, 2)


def walk(*pages):
    """A walk as run_walk returns it."""
    return {"pages": list(pages), "requests": [1] * len(pages), "fills": [None] * len(pages), "end": 200}


def test_page_zero_noise_is_read_from_repeated_off_walks_of_one_search():
    same = [walk(page("abcdefghij"), page("klmnopqrst")), walk(page("abcdefghij"), page("klmnopqrst"))]
    assert page_zero_noise(same) == 0
    # Only the first page counts: the second page moving is not first-page noise.
    assert page_zero_noise([walk(page("abcdefghij"), page("klm")), walk(page("abcdefghij"), page("zzz"))]) == 0
    moved = [walk(page("abcdefghij")), walk(page("abcdefghji")), walk(page("abcdefghij"))]
    assert page_zero_noise(moved) == 2
    assert page_zero_noise([walk(page("abc"))]) == 0
    assert page_zero_noise([walk(), walk(page("abc"))]) == 0  # a walk that served nothing


def test_ab_report_passes_clean_walks_and_refuses_lost_dropped_and_reordered_rows():
    off = [[page("abcdefghij")]] * 3
    assert ab_report([page("abcdefghi", "F")], [1], off, 10)["ok"]
    assert not ab_report([page("abcde", "F")], [1], off, 10)["ok"]  # rows lost beyond the horizon
    assert not ab_report([page("jihgfedcba")], [1], off, 10)["ok"]  # reordered
    assert not ab_report([page("abcdXYZhij")], [1], off, 10)["ok"]  # replaced
    # A straddled page or a skipped fill read each allow one page of rows, and no more.
    assert ab_report([page("abcdxfghij")], [2], off, 3)["ok"]
    assert not ab_report([page("abcdxfghij")], [1], off, 1)["ok"]
    assert ab_report([page("abcdxfghij")], [1], off, 3, skipped=1)["ok"]


def test_audible_rows_leave_the_fills_out():
    assert audible_asins([page("ab", "F")]) == ["a", "b"]


def test_placement_follows_the_planned_positions_and_audibles_row_count():
    # T2 at anchor 2 behind two Audible rows; T1 at slot 1.
    assert placement_problems([row("a"), row("F", True), row("b")], [["F", "T1", 1]], 10, 10) == []
    assert placement_problems([row("a"), row("b"), row("F", True)], [["F", "T2", 2]], 10, 10) == []
    # With Audible empty the fills start at slot 0; with Audible rows, never.
    assert placement_problems([row("F", True)], [["F", "T2", 2]], 10, 0) == []
    assert placement_problems([row("F", True), row("a")], [["F", "T2", 2]], 10, 1)
    # A T3 packs after Audible's rows only when they ran out before the page did.
    assert placement_problems([row("a"), row("F", True)], [["F", "T3", 10]], 10, 1) == []
    assert placement_problems([row("a"), row("b"), row("c"), row("F", True)], [["F", "T3", 10]], 10, 10)
    # A planned fill missing from the page, and one off its position.
    assert placement_problems([row("a"), row("b"), row("c")], [["F", "T2", 2]], 10, 10)
    assert placement_problems([row("a"), row("F", True), row("b")], [["F", "T2", 2]], 10, 10)


def test_a_planned_book_audible_sent_itself_is_not_held_to_the_plan():
    # Audible's own copy of a planned book shifts the rest, so the position check stands down.
    assert placement_problems([row("a"), row("F"), row("b")], [["F", "T2", 2]], 10, 10) == []
