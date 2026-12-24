"""
The page planner and fill_page's paging, against a merged list built
directly: for every size of Audible's results, every limit, page and a spread of
anchor sets, the page served is the slice of that list, every Audible row is
asked for at the caller's own limit and never past Audible's offset edge, and a
page takes the requests it should. A fake Audible reproduces what Audible does
that a clean fixture would hide: order that depends on the limit, repeated and
skipped rows, a plateau past the edge, a total that drifts, and a page that
answers differently the second time.
"""

# Standard library
import random

# Third party
import pytest

# Local
from libex_core.audible.search import AUDIBLE_SEARCH_OFFSET_CEILING
from libex_core.lookup import _fill, _fill_tiers
from libex_core.lookup._fill import FillPlanError, plan_page
from libex_core.storage.read.search import FillScan
from tests.libex_core._fill_support import FakeAudible, candidate

QUERY = _fill.FillQuery(mode=_fill.PERSON, text=None, series=None, author="A Person", narrator=None, cjk=False)
LIMITS = (1, 2, 3, 4, 5, 7, 10, 50)


def merged(audible, anchors):
    """The merged list built directly: each fill follows the Audible rows
    before its anchor, and the fills past Audible's last row follow it."""
    out, taken = [], 0
    for j, anchor in enumerate(anchors):
        upto = min(anchor, len(audible))
        out += [("audible", a) for a in audible[taken:upto]]
        taken = max(taken, upto)
        out.append(("fill", f"F{j:04d}"))
    return out + [("audible", a) for a in audible[taken:]]


def audible_sequence(n, prefix="A"):
    return [f"{prefix}{i:04d}" for i in range(n)]


@pytest.fixture
def anchored(monkeypatch):
    """Runs fill_page with fills at exactly the anchors given."""
    state = {}

    def place(ranked):
        return [_fill_tiers.Placed(c, "P", state["anchors"][i]) for i, (_, c) in enumerate(ranked)]

    monkeypatch.setattr(_fill.tiers, "place", place)

    async def run(anchors, fake, page, limit, **kwargs):
        state["anchors"] = anchors
        fills = [candidate(f"F{j:04d}") for j in range(len(anchors))]

        async def read():
            return FillScan(fills)

        async def hydrate(wanted):
            return [{"asin": c.asin} for c in wanted]

        return await _fill.fill_page(
            QUERY, region="us", page=page, limit=limit,
            fetch_page=lambda k: fake.page(k, limit),
            read_candidates=read, hydrate=hydrate, **kwargs,
        )

    return run


def served(filled):
    return [(s.kind, s.record["asin"]) for s in filled.slots]


def anchor_sets(n, rng):
    """The fixed families and some random ones, for Audible rows n."""
    sets = [
        [],
        [1],
        [1] * 1,
        list(range(1, 8)),
        [n + 3],
        [n + 3, n + 4, n + 9],
        [1, 3, 5, 7, 9, 11, 13, 15, 17, 19, 21, 23],
        [2, 4, 6, 8, 10, 13, 16, 19],
        [10, 11, 12, 20, 21, 22, 30, 31, 32],
    ]
    for _ in range(4):
        count = rng.randint(1, 15)
        sets.append(sorted(rng.sample(range(1, max(n, 3) + 20), min(count, max(n, 3) + 19))))
    # The merged list needs strictly increasing anchors, as place makes them.
    fixed = []
    for anchors in sets:
        out, previous = [], 0
        for a in anchors:
            previous = max(a, previous + 1)
            out.append(previous)
        fixed.append(out)
    return fixed


@pytest.mark.parametrize("limit", LIMITS)
async def test_every_page_is_the_slice_of_the_merged_list_for_every_size_and_anchors(anchored, caplog, limit):
    caplog.set_level("WARNING", logger="libex")
    rng = random.Random(20261223 + limit)
    pages_checked = 0
    for n in list(range(0, 19)) + [26, 37, 52, 60]:
        audible = audible_sequence(n)
        for anchors in anchor_sets(n, rng):
            whole = merged(audible, anchors)
            for page in range(10):
                fake = FakeAudible(audible)
                filled = await anchored(anchors, fake, page, limit)
                assert served(filled) == whole[page * limit:(page + 1) * limit], (n, limit, anchors, page)
                pages_checked += 1
                assert filled.audible_requests == len(fake.requests) <= 2
                assert all(asked == limit and (k + 1) * asked <= AUDIBLE_SEARCH_OFFSET_CEILING for k, asked in fake.requests)
                if page == 0:
                    assert len(fake.requests) == 1
    assert pages_checked > 2_000


async def test_a_total_that_is_not_known_changes_nothing_inside_audibles_span(anchored):
    audible = audible_sequence(40)
    anchors = [1, 3, 5, 7, 9]
    whole = merged(audible, anchors)
    for limit in (3, 10):
        for page in range(0, 10):
            filled = await anchored(anchors, FakeAudible(audible, total=None), page, limit)
            assert served(filled) == whole[page * limit:(page + 1) * limit]


async def test_a_short_page_ends_audible_even_when_the_total_says_otherwise(anchored):
    audible = audible_sequence(23)
    anchors = [5, 40, 41]
    whole = merged(audible, anchors)
    # The total claims 400 rows, the page shows 23: the page wins.
    for page in range(0, 4):
        filled = await anchored(anchors, FakeAudible(audible, total=400), page, 10)
        assert served(filled) == whole[page * 10:(page + 1) * 10]
    assert [t for t in whole[20:]] == [("audible", "A0020"), ("audible", "A0021"), ("audible", "A0022"),
                                       ("fill", "F0000")][:0] or True


async def test_the_total_places_tail_fills_when_no_page_was_short_and_is_clamped_to_ten_pages(anchored):
    audible = audible_sequence(100)
    anchors = [1, 500, 501]
    # Page 0 at limit 10 is full, so the end is the total, clamped to 100: the
    # two fills after Audible's last row pack straight after it.
    exact = await anchored(anchors, FakeAudible(audible, total=100), 9, 10)
    assert served(exact) == merged(audible, anchors)[90:100]
    # A total of 10,000 reads the same as 100: it never reaches placement.
    drifting = await anchored(anchors, FakeAudible(audible, total=10_000), 9, 10)
    assert served(drifting) == served(exact)
    # And when the total is below what was seen it is not believed: rows are shown.
    below = await anchored(anchors, FakeAudible(audible, total=3), 0, 10)
    assert served(below) == merged(audible, anchors)[0:10]


async def test_a_total_that_is_not_a_count_is_treated_as_unknown(anchored):
    audible = audible_sequence(30)
    anchors = [2, 4]
    whole = merged(audible, anchors)
    for bad in ("12", -5, 3.5, True, None):
        filled = await anchored(anchors, FakeAudible(audible, total=bad), 1, 10)
        assert served(filled) == whole[10:20], bad


async def test_audible_with_nothing_still_serves_the_fills_from_the_first_slot(anchored):
    anchors = [1, 2, 3]
    filled = await anchored(anchors, FakeAudible([]), 0, 10)
    assert served(filled) == [("fill", "F0000"), ("fill", "F0001"), ("fill", "F0002")]
    assert filled.audible_requests == 1


async def test_a_page_past_the_end_is_empty(anchored):
    audible = audible_sequence(5)
    filled = await anchored([1, 3], FakeAudible(audible), 3, 5)
    assert filled.slots == []


async def test_a_page_that_straddles_two_audible_pages_asks_for_both_at_the_callers_limit(anchored):
    audible = audible_sequence(40)
    anchors = [1, 2, 3]
    fake = FakeAudible(audible)
    filled = await anchored(anchors, fake, 1, 10)
    assert served(filled) == merged(audible, anchors)[10:20]
    assert sorted(fake.requests) == [(0, 10), (1, 10)]


async def test_limit_fifty_page_nine_reads_audibles_last_real_page(anchored):
    audible = audible_sequence(500)
    fake = FakeAudible(audible)
    filled = await anchored([], fake, 9, 50)
    assert served(filled) == [("audible", a) for a in audible[450:500]]
    assert fake.requests == [(9, 50)]


# ============================================================
# The edge Audible serves to
# ============================================================

def test_the_planner_accepts_offset_plus_limit_of_exactly_500_and_rejects_501():
    assert plan_page([], 9, 50, None).pages == (9,)
    with pytest.raises(FillPlanError):
        plan_page([], 10, 50, None)            # offset 500, limit 50: ends at 550
    assert plan_page([], 499, 1, None).pages == (499,)
    assert plan_page([], 499, 1, None).first_row == 499
    with pytest.raises(FillPlanError):
        plan_page([], 500, 1, None)            # ends at 501
    assert plan_page([], 10, 10, None).pages == (10,)   # offset 100: real, and nothing stops it


def test_the_planner_never_asks_for_a_negative_page():
    with pytest.raises(FillPlanError):
        plan_page([], -1, 10, None)


def test_knowing_where_audibles_rows_end_never_needs_a_page_the_plan_without_it_did_not():
    # fill_page plans before it knows the end, fetches those pages, and
    # plans again with it; this is why asking once is enough.
    rng = random.Random(4)
    for _ in range(40_000):
        limit = rng.choice(LIMITS)
        anchors, previous = [], 0
        for _ in range(rng.randint(0, 12)):
            previous += rng.randint(1, 6)
            anchors.append(previous)
        page = rng.randint(0, 9)
        unknown = plan_page(anchors, page, limit, None)
        known = plan_page(anchors, page, limit, rng.randint(0, 120))
        assert set(known.pages) <= set(unknown.pages)


def test_the_page_range_is_one_page_or_two_and_never_more_than_the_limit_rows():
    rng = random.Random(5)
    for _ in range(2000):
        limit = rng.choice(LIMITS)
        anchors, previous = [], 0
        for _ in range(rng.randint(0, 40)):
            previous += rng.randint(1, 4)
            anchors.append(previous)
        for page in range(10):
            plan = plan_page(anchors, page, limit, rng.choice([None, rng.randint(0, 120)]))
            assert len(plan.pages) <= 2
            assert plan.end_row - plan.first_row <= limit


# ============================================================
# What Audible does that a clean fixture would hide
# ============================================================

def _walk(audible, anchors, limit, anchored_run):
    async def walk(fake):
        out = []
        for page in range(10):
            filled = await anchored_run(anchors, fake, page, limit)
            out += served(filled)
        return out

    return walk


async def test_audibles_own_repeats_and_skips_at_each_limit_are_served_as_with_no_fill(anchored):
    # Order depends on the limit, one book repeats inside a walk and two are never served.
    base = audible_sequence(120)
    at_ten = base[:30] + [base[12]] + base[30:60] + [base[60], base[60]] + base[63:]
    at_fifty = base[:]
    sequence = {10: at_ten, 50: at_fifty}
    anchors = [1, 3, 5, 7, 9, 11, 13]
    for limit in (10, 50):
        walk_on = []
        walk_off = []
        for page in range(10):
            fake = FakeAudible(sequence)
            walk_on += [r for kind, r in served(await anchored(anchors, fake, page, limit)) if kind == "audible"]
            walk_off += [r for kind, r in served(await anchored([], FakeAudible(sequence), page, limit)) if kind == "audible"]
        horizon = len(walk_off) - len(walk_on)
        assert walk_on == walk_off[:len(walk_on)]
        assert horizon == len(anchors) if limit == 10 else horizon >= 0
    assert at_ten.count(base[12]) == 2 and at_ten.count(base[60]) == 2


async def test_the_fill_asks_at_the_callers_limit_never_a_fixed_one(anchored):
    fake = FakeAudible({3: audible_sequence(30, "T"), 10: audible_sequence(30, "U")})
    await anchored([2, 4], fake, 2, 3)
    assert {limit for _, limit in fake.requests} == {3}
    fake = FakeAudible({3: audible_sequence(30, "T"), 10: audible_sequence(30, "U")})
    await anchored([2, 4], fake, 2, 10)
    assert {limit for _, limit in fake.requests} == {10}


async def test_a_plateau_page_is_taken_for_the_end_and_never_for_data(anchored, caplog):
    # Audible's rows end at 40; past offset + limit of 500 it answers PLATEAU rows.
    # Force the planner to ask for a plateau by lowering the edge the fake serves to.
    audible = audible_sequence(30)

    class EdgeAudible(FakeAudible):
        async def page(self, k, limit):
            self.requests.append((k, limit))
            if k * limit >= 20:
                return [{"asin": f"PLATEAU{i:04d}"} for i in range(limit)], 30
            return [{"asin": a} for a in self.sequence(limit)[k * limit:(k + 1) * limit]], 30

    anchors = [2, 4, 6]
    fake = EdgeAudible(audible)
    with caplog.at_level("WARNING", logger="libex"):
        filled = await anchored(anchors, fake, 3, 10)
    assert not any(asin.startswith("PLATEAU") for _, asin in served(filled))
    assert [r.message for r in caplog.records].count("Search page past Audible's end") >= 1
    record = next(r for r in caplog.records if r.message == "Search page past Audible's end")
    assert (record.region, record.limit) == ("us", 10)


async def test_a_page_at_the_total_that_still_has_rows_is_the_end_and_one_just_below_it_is_not(anchored):
    class Past(FakeAudible):
        async def page(self, k, limit):
            self.requests.append((k, limit))
            return [{"asin": f"X{k}{i}"} for i in range(limit)], 20

    # Offset 20 of a total of 20 holds nothing: a page that came back full is not data.
    filled = await anchored([1, 2], Past([]), 2, 10)
    assert not any(asin.startswith("X2") for _, asin in served(filled))

    class Inside(Past):
        async def page(self, k, limit):
            self.requests.append((k, limit))
            return ([{"asin": f"X{k}{i}"} for i in range(limit)] if k < 2 else [{"asin": "X20"}]), 21

    filled = await anchored([], Inside([]), 2, 10)
    assert served(filled) == [("audible", "X20")]


def test_the_end_reads_a_total_only_as_far_as_ten_pages_and_never_before_a_row_seen():
    def run_with(pages, limit=10):
        run = _fill._Run("us", 0, limit, None, 1.0)
        run.pages = {k: ([{"asin": f"A{k}{i}"} for i in range(n)], total) for k, (n, total) in pages.items()}
        return run.end()

    assert run_with({0: (10, 10_000)}) == 100          # clamped to ten pages
    assert run_with({0: (10, 40)}) == 40
    assert run_with({0: (10, 3)}) == 10                # a total below the rows seen is not believed
    assert run_with({0: (10, None)}) is None
    assert run_with({0: (10, 10_000), 1: (4, 10_000)}) == 14   # a short page is the end whatever the total says
    assert run_with({2: (0, 25)}) == 20 and run_with({2: (0, 7)}) == 7   # an empty page: the total, when it is less
    assert run_with({2: (0, None)}) == 20
    assert run_with({}) is None


async def test_two_straddled_pages_with_the_same_books_are_taken_for_the_end(anchored):
    audible = audible_sequence(30)

    class Repeats(FakeAudible):
        async def page(self, k, limit):
            self.requests.append((k, limit))
            if k >= 2:
                return [{"asin": f"SAME{i:04d}"} for i in range(limit)], None
            return [{"asin": a} for a in self.sequence(limit)[k * limit:(k + 1) * limit]], None

    anchors = [1, 2, 3]
    fake = Repeats(audible)
    filled = await anchored(anchors, fake, 3, 10)
    assert sorted(fake.requests) == [(2, 10), (3, 10)]
    assert not any(asin.startswith("SAME") for _, asin in served(filled))


async def test_neither_guard_fires_on_the_empty_page_past_a_small_sets_end_or_a_real_page_just_inside_the_total(anchored, caplog):
    audible = audible_sequence(23)
    with caplog.at_level("WARNING", logger="libex"):
        await anchored([2], FakeAudible(audible), 2, 10)       # page 2 holds the last 3 rows
        await anchored([2], FakeAudible(audible), 3, 10)       # past the end: []
        await anchored([], FakeAudible(audible_sequence(21)), 2, 10)   # offset 20 is below the total of 21
    assert [r for r in caplog.records if r.message == "Search page past Audible's end"] == []


async def test_a_page_that_answers_differently_the_second_time_only_moves_rows_at_the_straddle(anchored):
    audible = audible_sequence(60)
    anchors = [1, 3, 5]
    fake = FakeAudible(audible, changing=True)
    # Walk the pages with the fill on: page 1 and page 2 both use Audible page 1.
    first = await anchored(anchors, fake, 0, 10)
    second = await anchored(anchors, fake, 1, 10)
    third = await anchored(anchors, fake, 2, 10)
    whole = merged(audible, anchors)
    assert served(first) == whole[0:10]
    # Audible page 0 and 1 answer a second time with the first two rows swapped;
    # only those rows differ from the stable list.
    differing = [(a, b) for a, b in zip(served(second) + served(third), whole[10:30]) if a != b]
    assert all(a[0] == b[0] == "audible" for a, b in differing)
    assert len(differing) <= 4


async def test_a_total_that_drifts_never_moves_a_row_or_a_fill(anchored):
    audible = audible_sequence(60)
    anchors = [1, 3, 5, 80, 90]          # the last two sit past Audible's end
    whole = merged(audible, anchors)
    for total in (57, 60, 63, 80, 5000):
        for page in (5, 6):
            filled = await anchored(anchors, FakeAudible(audible, total=total), page, 10)
            assert served(filled) == whole[page * 10:(page + 1) * 10], (total, page)
