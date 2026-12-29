"""
What the stored fill does around the page it plans: it never makes a search
worse, so every way the fill can fail (a read that errors, runs out of time or is
skipped, a third Audible request, a bad hydrate) gives the page Audible alone
gives, while Audible failing on any request is the one error a caller sees. The
fill's own failures are caught as exceptions but never as cancellation, are
logged by class and reason with counts only, and never repeat what a caller
typed, a database error's text or an ASIN.
"""

# Standard library
import asyncio
import logging
from contextlib import asynccontextmanager

# Third party
import pytest
from sqlalchemy.exc import DBAPIError

# Local
from libex_core.exceptions import AudibleAPIException
from libex_core.lookup import _fill, _fill_tiers
from libex_core.lookup._fill import FillPlanError
from libex_core.storage.read import search as reader
from libex_core.storage.read.search import FillScan
from tests.libex_core._fill_support import FakeAudible, candidate

QUERY = _fill.FillQuery(mode=_fill.PERSON_MODE, text=None, series=None, author="Planted Sentinel Name", narrator=None, cjk=False)
SENTINEL = "zq9-sentinel-from-the-database"


def rows(prefix, n):
    return [f"{prefix}{i:04d}" for i in range(n)]


def served(filled):
    return [(s.kind, s.record["asin"]) for s in filled.slots]


def fills(n=4, prefix="F"):
    return [candidate(f"{prefix}{j:04d}", f"Title {j}") for j in range(n)]


async def hydrate_all(wanted):
    return [{"asin": c.asin} for c in wanted]


def run(fake, *, page=0, limit=10, scan=None, read=None, hydrate=hydrate_all, query=QUERY, **kwargs):
    async def default_read():
        return scan if scan is not None else FillScan(fills())

    return _fill.fill_page(
        query, region="us", page=page, limit=limit,
        fetch_page=lambda k: fake.page(k, limit), read_candidates=read or default_read, hydrate=hydrate, **kwargs,
    )


def records(caplog, message):
    return [r for r in caplog.records if r.getMessage() == message]


def plain(fake_rows, page, limit):
    return [("audible", a) for a in fake_rows[page * limit:(page + 1) * limit]]


# ============================================================
# What the fill does when it works
# ============================================================

async def test_a_fill_is_placed_among_audibles_rows_with_the_first_row_audibles(caplog):
    caplog.set_level(logging.INFO, logger="libex")
    audible = rows("A", 30)
    got = served(await run(FakeAudible(audible)))
    assert got[0] == ("audible", "A0000")
    assert [kind for kind, _ in got] == ["audible", "audible", "fill", "audible", "audible", "fill",
                                          "audible", "audible", "fill", "audible"]
    done = records(caplog, "Search stored fill")[0]
    assert (done.region, done.page, done.limit, done.mode) == ("us", 0, 10, "person")
    assert (done.candidates, done.tier_person, done.on_page, done.audible_requests) == (4, 4, 3, 1)


async def test_page_zero_reads_the_store_while_audible_answers_and_a_later_page_reads_it_first():
    events = []

    class Slow(FakeAudible):
        async def page(self, k, limit):
            events.append(f"audible-start-{k}")
            await asyncio.sleep(0.05)
            events.append(f"audible-end-{k}")
            return await super().page(k, limit)

    async def read():
        events.append("read-start")
        await asyncio.sleep(0.01)
        events.append("read-end")
        return FillScan(fills())

    await run(Slow(rows("A", 40)), read=read)
    assert events[:2] == ["audible-start-0", "read-start"]
    assert events.index("read-end") < events.index("audible-end-0")
    events.clear()
    await run(Slow(rows("A", 40)), page=2, read=read)
    assert events.index("read-end") < events.index("audible-start-1")


async def test_a_fill_audible_also_returned_on_the_page_stays_where_audible_put_it():
    audible = rows("A", 30)
    audible[4] = "F0000"
    got = served(await run(FakeAudible(audible)))
    # Audible's own copy is in its place, the stored copy is not added and its
    # slot is not refilled, so the page is one row shorter.
    assert got.count(("audible", "F0000")) == 1 and ("fill", "F0000") not in got
    assert len(got) == 9


async def test_audibles_own_repeated_rows_are_served_twice_as_they_are_without_a_fill():
    audible = rows("A", 30)
    audible[3] = audible[2]
    got = served(await run(FakeAudible(audible)))
    assert got.count(("audible", audible[2])) == 2


async def test_only_the_fills_on_the_page_are_read_in_full_and_never_more_than_the_limit():
    asked = []

    async def hydrate(wanted):
        asked.append([c.asin for c in wanted])
        return await hydrate_all(wanted)

    scan = FillScan(fills(300))
    await run(FakeAudible(rows("A", 400)), page=3, limit=10, scan=scan, hydrate=hydrate)
    assert len(asked) == 1 and 0 < len(asked[0]) <= 10
    await run(FakeAudible(rows("A", 400)), page=0, limit=50, scan=scan, hydrate=hydrate)
    assert len(asked[1]) <= 50
    await run(FakeAudible(rows("A", 400)), page=2, limit=1, scan=scan, hydrate=hydrate)
    assert len(asked[2]) <= 1


async def test_no_page_of_fills_alone_is_trusted_without_asking_audible_where_it_ends():
    fake = FakeAudible([])
    got = served(await run(fake, page=1, limit=1, scan=FillScan(fills(2))))
    assert got == [("fill", "F0001")]
    assert len(fake.requests) >= 1


async def test_a_book_the_store_no_longer_holds_costs_only_its_own_slot():
    async def hydrate(wanted):
        return [{"asin": c.asin} for c in wanted if c.asin != "F0001"]

    got = served(await run(FakeAudible(rows("A", 30)), hydrate=hydrate))
    assert ("fill", "F0001") not in got and ("fill", "F0000") in got and ("fill", "F0002") in got


# ============================================================
# The unpaged shape
# ============================================================

@pytest.mark.parametrize(("anchors", "audible_count", "want_fills", "want_audible"), [
    ([1, 2, 3, 4], 30, 4, 5),      # the most: nine rows
    ([1, 2, 3, 4, 5, 6, 7], 30, 4, 5),   # the rest anchor after Audible's fifth row
    ([3], 30, 1, 5),
    ([5, 6], 30, 0, 5),
    ([], 30, 0, 5),
    ([1, 2, 3, 4], 2, 4, 2),       # Audible has two rows: its rows then the fills, kept to nine
    ([1, 2], 0, 2, 0),
])
async def test_an_unpaged_search_is_audibles_five_with_every_fill_anchored_before_the_fifth(
    monkeypatch, anchors, audible_count, want_fills, want_audible
):
    monkeypatch.setattr(_fill.tiers, "place", lambda ranked: [
        _fill_tiers.Placed(c, "P", anchors[i]) for i, (_, c) in enumerate(ranked)
    ])
    filled = await run(
        FakeAudible(rows("A", audible_count)), limit=5, scan=FillScan(fills(len(anchors)) if anchors else []),
        unpaged_cap=9,
    )
    got = served(filled)
    assert len([g for g in got if g[0] == "fill"]) == want_fills
    assert len([g for g in got if g[0] == "audible"]) == want_audible
    assert len(got) <= 9
    if audible_count:
        assert got[0] == ("audible", "A0000")


async def test_an_unpaged_search_has_only_page_zero():
    with pytest.raises(ValueError):
        await run(FakeAudible(rows("A", 10)), page=1, limit=5, unpaged_cap=9)


# ============================================================
# Audible failing
# ============================================================

class Outage(FakeAudible):
    def __init__(self, sequence, failing, **kwargs):
        super().__init__(sequence, **kwargs)
        self.failing = failing

    async def page(self, k, limit):
        if k == self.failing:
            raise AudibleAPIException("outage")
        return await super().page(k, limit)


async def test_audible_failing_is_raised_and_the_fill_is_cancelled():
    cancelled = []

    async def read():
        try:
            await asyncio.sleep(5)
        except asyncio.CancelledError:
            cancelled.append(True)
            raise

    with pytest.raises(AudibleAPIException):
        await run(Outage(rows("A", 40), failing=0), read=read)
    assert cancelled == [True]


async def test_audible_failing_on_either_half_of_a_straddle_is_an_outage_not_half_a_page():
    for failing in (1, 2):
        with pytest.raises(AudibleAPIException):
            await run(Outage(rows("A", 60), failing=failing), page=2, limit=10, scan=FillScan(fills(5)))


# ============================================================
# The fill failing
# ============================================================

async def test_a_read_that_errors_gives_the_page_audible_gives_and_logs_the_class_not_the_text(caplog):
    caplog.set_level(logging.DEBUG, logger="libex")
    audible = rows("A", 30)

    async def read():
        raise RuntimeError(SENTINEL)

    for page in (0, 2):
        caplog.clear()
        got = served(await run(FakeAudible(audible), page=page, read=read))
        assert got == plain(audible, page, 10)
        skipped = records(caplog, "Search stored fill skipped")[0]
        assert (skipped.reason, skipped.error_type) == ("error", "RuntimeError")
        assert SENTINEL not in caplog.text
        assert all(SENTINEL not in str(v) for r in caplog.records for v in vars(r).values())


async def test_a_database_error_with_planted_text_leaves_it_out_of_every_record(caplog):
    caplog.set_level(logging.DEBUG, logger="libex")

    async def read():
        raise DBAPIError("SELECT 1", {"p": SENTINEL}, Exception(SENTINEL))

    got = served(await run(FakeAudible(rows("A", 30)), read=read))
    assert got == plain(rows("A", 30), 0, 10)
    assert SENTINEL not in caplog.text
    assert all(SENTINEL not in str(v) for r in caplog.records for v in vars(r).values())
    assert records(caplog, "Search stored fill skipped")[0].error_type == "DBAPIError"


async def test_cancellation_is_not_swallowed_by_the_fill():
    async def read():
        raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        await run(FakeAudible(rows("A", 30)), page=2, read=read)

    task = asyncio.ensure_future(run(FakeAudible(rows("A", 30)), page=2, read=lambda: asyncio.sleep(10)))
    await asyncio.sleep(0.01)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


async def test_a_read_that_runs_out_of_the_whole_fills_time_is_dropped_and_logged(caplog):
    caplog.set_level(logging.INFO, logger="libex")

    async def stalled():
        await asyncio.sleep(30)

    began = asyncio.get_running_loop().time()
    got = served(await run(FakeAudible(rows("A", 30)), read=stalled, timeout=0.05))
    assert asyncio.get_running_loop().time() - began < 2
    assert got == plain(rows("A", 30), 0, 10)
    assert records(caplog, "Search stored fill skipped")[0].reason == "timeout"


async def test_the_time_waiting_for_audible_is_not_the_fills_time():
    class Slow(FakeAudible):
        async def page(self, k, limit):
            await asyncio.sleep(0.15)
            return await super().page(k, limit)

    got = served(await run(Slow(rows("A", 30)), page=1, timeout=0.1))
    assert ("fill", "F0000") in got or any(kind == "fill" for kind, _ in got)


async def test_the_reads_share_one_time_so_a_slow_hydrate_after_a_slow_read_is_dropped(caplog):
    caplog.set_level(logging.INFO, logger="libex")

    async def read():
        await asyncio.sleep(0.06)
        return FillScan(fills())

    async def hydrate(wanted):
        await asyncio.sleep(0.06)
        return await hydrate_all(wanted)

    got = served(await run(FakeAudible(rows("A", 30)), read=read, hydrate=hydrate, timeout=0.1))
    assert got == plain(rows("A", 30), 0, 10)
    assert records(caplog, "Search stored fill skipped")[0].reason == "timeout"
    each_alone = served(await run(FakeAudible(rows("A", 30)), read=read, hydrate=hydrate, timeout=1.0))
    assert any(kind == "fill" for kind, _ in each_alone)


async def test_a_hydrate_that_fails_gives_the_plain_page_even_when_audible_must_be_asked_again(caplog):
    async def hydrate(wanted):
        raise RuntimeError(SENTINEL)

    audible = rows("A", 80)
    fake = FakeAudible(audible)
    got = served(await run(fake, page=3, limit=10, scan=FillScan(fills(30)), hydrate=hydrate))
    assert got == plain(audible, 3, 10)
    assert len(fake.requests) <= 3 and (3, 10) in fake.requests
    assert SENTINEL not in caplog.text


@pytest.mark.parametrize("reason", ["broad", "cjk_unindexed", "unmatchable", "unsupported_encoding", "too_many", "timeout"])
async def test_every_reason_the_reader_skips_is_logged_and_gives_the_plain_page(caplog, reason):
    caplog.set_level(logging.INFO, logger="libex")
    audible = rows("A", 30)
    for page in (0, 1):
        caplog.clear()
        got = served(await run(FakeAudible(audible), page=page, scan=FillScan([], reason)))
        assert got == plain(audible, page, 10)
        skipped = records(caplog, "Search stored fill skipped")
        assert len(skipped) == 1 and skipped[0].reason == reason
        assert (skipped[0].region, skipped[0].page, skipped[0].limit, skipped[0].mode) == ("us", page, 10, "person")


async def test_a_candidate_read_that_failed_is_a_skipped_fill_and_never_a_successful_empty_one(monkeypatch, caplog):
    caplog.set_level(logging.INFO, logger="libex")

    async def broken(session, *args, **kwargs):
        raise DBAPIError("SELECT 1", {}, Exception(SENTINEL))

    class Session:
        async def close(self):
            pass

        async def rollback(self):
            pass

    class Store:
        @asynccontextmanager
        async def session(self):
            yield Session()

    monkeypatch.setattr(reader, "fill_person_candidates", broken)
    read_person, _ = _fill.stored_reads(Store(), QUERY, "us")
    audible = rows("A", 30)
    got = served(await run(FakeAudible(audible), read=read_person))
    assert got == plain(audible, 0, 10)
    skipped = records(caplog, "Search stored fill skipped")
    assert len(skipped) == 1 and (skipped[0].reason, skipped[0].error_type) == ("error", "RuntimeError")
    assert records(caplog, "Search stored fill") == []
    assert SENTINEL not in caplog.text


async def test_a_failed_read_is_the_plain_page_and_an_empty_one_is_too(caplog):
    caplog.set_level(logging.INFO, logger="libex")

    async def failed():
        return None

    audible = rows("A", 30)
    assert served(await run(FakeAudible(audible), read=failed)) == plain(audible, 0, 10)
    assert served(await run(FakeAudible(audible), scan=FillScan([]))) == plain(audible, 0, 10)
    assert records(caplog, "Search stored fill")[0].candidates == 0


async def test_candidates_that_grade_to_nothing_add_nothing(caplog):
    title_query = _fill.FillQuery(mode=_fill.TITLE_MODE, text="quiet harbour lights", series="quiet harbour lights",
                                  author=None, narrator=None, cjk=False)
    weak = FillScan([candidate(f"B0WEAK{i:05d}", ws=0.3, cov=0.1) for i in range(5)])
    audible = rows("A", 30)
    assert served(await run(FakeAudible(audible), scan=weak, query=title_query)) == plain(audible, 0, 10)


@pytest.mark.parametrize("page", [0, 2])
async def test_a_bug_in_the_planner_gives_the_plain_page_and_is_logged_as_an_error(monkeypatch, caplog, page):
    def broken(*args, **kwargs):
        raise FillPlanError(SENTINEL)

    monkeypatch.setattr(_fill, "plan_page", broken)
    audible = rows("A", 40)
    got = served(await run(FakeAudible(audible), page=page))
    assert got == plain(audible, page, 10)
    errors = [r for r in caplog.records if r.levelno == logging.ERROR]
    assert [r.getMessage() for r in errors] == ["Search stored fill planned a page Audible cannot serve"]
    assert (errors[0].region, errors[0].page, errors[0].limit) == ("us", page, 10)
    assert SENTINEL not in caplog.text


async def test_an_unexpected_failure_is_a_warning_and_a_timeout_or_a_skip_is_not(caplog):
    caplog.set_level(logging.DEBUG, logger="libex")
    audible = rows("A", 30)

    async def broken():
        raise RuntimeError(SENTINEL)

    async def stalled():
        await asyncio.sleep(30)

    await run(FakeAudible(audible), read=broken)
    await run(FakeAudible(audible), read=stalled, timeout=0.02)
    await run(FakeAudible(audible), scan=FillScan([], "broad"))
    levels = {r.reason: r.levelno for r in caplog.records if r.getMessage() == "Search stored fill skipped"}
    assert levels == {"error": logging.WARNING, "timeout": logging.INFO, "broad": logging.INFO}


# ============================================================
# The request counter
# ============================================================

STORED = [f"S{i:04d}" for i in range(30)]


def stored_scan():
    return FillScan([candidate(a, f"Title {i}") for i, a in enumerate(STORED)])


async def test_an_empty_page_with_no_total_is_settled_by_the_page_below_before_fills_are_placed():
    audible = rows("A", 10)
    fake = FakeAudible(audible, total=None)
    got = [a for _, a in served(await run(fake, page=2, scan=stored_scan()))]
    assert {0, 1} <= {r[0] for r in fake.requests}
    assert len(fake.requests) <= _fill.MAX_PLANNED_REQUESTS
    # Audible's rows end at 10, so page 2 carries stored matches 10-19 and
    # never the 0-9 that page 1 already ended on.
    assert got == STORED[10:20] and got != STORED[0:10]


async def test_walking_pages_past_the_end_of_audible_with_no_total_repeats_no_stored_match_and_misses_none():
    audible = rows("A", 10)
    seen = []
    for page in (0, 1, 2):
        seen += [a for kind, a in served(await run(FakeAudible(audible, total=None), page=page, scan=stored_scan())) if kind == "fill"]
    # Audible's ten rows are on the first pages; of the stored ones, 0-19 are
    # all there is room for, each shown once.
    assert len(seen) == len(set(seen)) and seen == STORED[:20]


async def test_walking_pages_with_audible_empty_everywhere_shows_every_stored_match_once_and_never_guesses(caplog):
    caplog.set_level(logging.INFO, logger="libex")
    shown, asked = {}, {}
    for page in (0, 1, 2, 3):
        fake = FakeAudible([], total=None)
        shown[page] = [a for _, a in served(await run(fake, page=page, scan=stored_scan()))]
        asked[page] = fake.requests
    # Pages 0-2 each carry their own ten stored matches, settled within two
    # requests; page 3 cannot be settled in two, so it is the plain (empty)
    # page, whose own fetch is the one request beyond the fill's two.
    assert shown == {0: STORED[0:10], 1: STORED[10:20], 2: STORED[20:30], 3: []}
    assert asked == {0: [(0, 10)], 1: [(0, 10), (1, 10)], 2: [(1, 10), (0, 10)], 3: [(2, 10), (1, 10), (3, 10)]}
    served_all = shown[0] + shown[1] + shown[2]
    assert served_all == STORED and len(set(served_all)) == len(served_all)
    skipped = records(caplog, "Search stored fill skipped")
    assert [r.reason for r in skipped] == ["requests"]


async def test_an_end_that_the_budget_cannot_settle_gives_the_plain_page_and_never_a_guess(caplog):
    caplog.set_level(logging.INFO, logger="libex")
    fake = FakeAudible([], total=None)
    assert served(await run(fake, page=3, scan=stored_scan())) == []
    # Two requests spent trying to settle the end, one for the plain page.
    assert fake.requests == [(2, 10), (1, 10), (3, 10)]
    skipped = records(caplog, "Search stored fill skipped")
    assert len(skipped) == 1 and skipped[0].reason == "requests"
    assert records(caplog, "Search stored fill") == []


async def test_a_page_whose_end_takes_a_third_request_to_settle_never_makes_it_and_gives_the_plain_page(caplog):
    caplog.set_level(logging.INFO, logger="libex")
    title_query = _fill.FillQuery(mode=_fill.TITLE_MODE, text="quiet harbour", series="quiet harbour",
                                  author=None, narrator=None, cjk=False)
    scan = FillScan([candidate(f"T{i:04d}", f"A long title with quiet harbour in it {i}", ws=0.9, cov=0.1) for i in range(30)])
    fake = FakeAudible([], total=None)
    got = await run(fake, page=2, limit=10, scan=scan, query=title_query)
    # The plain page 2 is held after one request and the walk-down needs page 1
    # and then page 0: that is a third request, which a fill may not make.
    assert served(got) == []
    assert fake.requests == [(1, 10), (2, 10)]
    skipped = records(caplog, "Search stored fill skipped")
    assert len(skipped) == 1 and skipped[0].reason == "requests"


async def test_a_plan_that_needs_a_third_request_degrades_to_the_plain_page(monkeypatch, caplog):
    audible = rows("A", 80)
    real = _fill.plan_page

    def greedy(anchors, page, limit, end, size=None):
        plan = real(anchors, page, limit, end, size)
        return _fill.PagePlan(plan.first_row, plan.end_row, plan.fills, (3, 4, 5))

    monkeypatch.setattr(_fill, "plan_page", greedy)
    fake = FakeAudible(audible)
    got = served(await run(fake, page=2, limit=10))
    assert got == plain(audible, 2, 10)
    assert len(fake.requests) <= 3
    assert [r for r in fake.requests if r == (2, 10)]
    exceeded = records(caplog, "Search stored fill needed more Audible requests than it may make")
    assert [r.levelno for r in exceeded] == [logging.ERROR]
    skipped = records(caplog, "Search stored fill skipped")[0]
    assert skipped.reason == "requests"


async def test_two_requests_for_a_page_are_allowed_and_a_third_never_planned(monkeypatch):
    real = _fill.plan_page
    seen = []

    def spy(anchors, page, limit, end, size=None):
        plan = real(anchors, page, limit, end, size)
        seen.append(plan.pages)
        return plan

    monkeypatch.setattr(_fill, "plan_page", spy)
    fake = FakeAudible(rows("A", 80))
    await run(fake, page=3, limit=10, scan=FillScan(fills(20)))
    assert len(fake.requests) <= _fill.MAX_PLANNED_REQUESTS
    assert _fill.MAX_PLANNED_REQUESTS == 2 and _fill.MAX_REQUESTS == 3


# ============================================================
# Logs
# ============================================================

async def test_no_record_holds_a_query_an_asin_or_the_text_of_an_error(caplog):
    caplog.set_level(logging.DEBUG, logger="libex")
    audible = rows("ZAUD", 30)

    async def read_ok():
        return FillScan([candidate("ZFILL00001", "Planted Sentinel Name")] + fills(3, "ZFILL0"))

    await run(FakeAudible(audible), read=read_ok)
    await run(FakeAudible(audible), page=1, scan=FillScan([], "broad"))
    for record in caplog.records:
        text = record.getMessage() + " " + " ".join(str(v) for k, v in vars(record).items() if k not in ("args", "msg"))
        assert "ZFILL" not in text and "ZAUD" not in text and "Planted Sentinel" not in text


# ============================================================
# Reading the store
# ============================================================

class _Session:
    def __init__(self):
        self.rolled_back = 0
        self.closed = False

    async def rollback(self):
        self.rolled_back += 1


class _Store:
    def __init__(self):
        self.sessions = []

    @asynccontextmanager
    async def session(self):
        session = _Session()
        self.sessions.append(session)
        try:
            yield session
        finally:
            session.closed = True


class _Cancelled(Exception):
    sqlstate = "57014"


def _dbapi_error(code):
    orig = _Cancelled(SENTINEL)
    orig.sqlstate = code
    return DBAPIError("SELECT 1", {}, orig)


TITLE_QUERY = _fill.FillQuery(mode=_fill.TITLE_MODE, text="quiet harbour", series="quiet harbour", author=None, narrator=None, cjk=False)


async def test_a_statement_the_server_cancelled_is_rolled_back_and_is_a_timeout(monkeypatch, caplog):
    store = _Store()

    async def cancelled(session, region, text, **kwargs):
        raise _dbapi_error("57014")

    monkeypatch.setattr(reader, "fill_title_candidates", cancelled)
    read_candidates, _ = _fill.stored_reads(store, TITLE_QUERY, "us")
    scan = await read_candidates()
    assert (scan.skipped, scan.candidates) == ("timeout", [])
    assert [s.rolled_back for s in store.sessions] == [1]
    assert store.sessions[0].closed
    assert SENTINEL not in caplog.text


async def test_any_other_database_error_is_a_failed_read_and_each_read_has_a_session_of_its_own(monkeypatch):
    store = _Store()

    async def broken(session, region, text, **kwargs):
        raise _dbapi_error("42601")

    async def person(session, region, **kwargs):
        return FillScan([candidate("B0PERSON01")])

    monkeypatch.setattr(reader, "fill_title_candidates", broken)
    monkeypatch.setattr(reader, "fill_person_candidates", person)
    read_title, _ = _fill.stored_reads(store, TITLE_QUERY, "us")
    with pytest.raises(RuntimeError):
        await read_title()
    assert [s.rolled_back for s in store.sessions] == [0] and store.sessions[0].closed
    read_person, _ = _fill.stored_reads(store, QUERY, "us")
    assert (await read_person()).candidates[0].asin == "B0PERSON01"
    assert len(store.sessions) == 2 and store.sessions[0] is not store.sessions[1]


async def test_the_reader_is_given_the_search_exactly(monkeypatch):
    store = _Store()
    seen = {}

    async def title(session, region, text, **kwargs):
        seen.update(region=region, text=text, **kwargs)
        return FillScan([])

    monkeypatch.setattr(reader, "fill_title_candidates", title)
    query = _fill.FillQuery(mode=_fill.TITLE_MODE, text="quiet harbour", series="quiet", author="An Author", narrator="A Voice", cjk=False)
    read_candidates, _ = _fill.stored_reads(store, query, "de")
    await read_candidates()
    assert seen == {"region": "de", "text": "quiet harbour", "series": "quiet", "author": "An Author", "narrator": "A Voice"}
