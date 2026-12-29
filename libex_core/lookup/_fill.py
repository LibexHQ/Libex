"""
The stored fill: books Audible still lists but no longer sells, added to a
catalog search where the search names them.

A search's results become one merged list, Audible's rows with the fills set
among them, and every page is a slice of it. `fill_query` decides whether a
search qualifies, `_fill_tiers` grades and places the candidates, `plan_page`
works out which of Audible's pages a slice needs, and `fill_page` runs a page
end to end through three callables the caller supplies: one fetches an Audible
page, one reads the candidates and one reads the full records of the fills that
land on the page. What comes back is the page's rows in order, Audible's raw
and the fills' own, for the caller to settle.

Audible is asked at the caller's own limit and on the caller's own page grid, so
each of its rows, repeats and skips included, is the row it would show with no
fill. Positions are counted in the rows Audible sent, before any are filtered.
Where Audible's rows end only matters for fills placed after them; it is read
from the last page seen when that is short, and otherwise from `total_results`
clamped to ten pages, so a large total that drifts never moves anything.

The fill never makes a search worse. A fill that is skipped, fails or runs out
of time, or one that would need more than two Audible requests, gives the page
Audible alone would have given. Only Audible failing is an error, whichever
request of the page it was.

What a caller typed is never logged or repeated, nor is any ASIN: every record
here is a count or a reason. Nothing here reads the environment.
"""

# Standard library
import asyncio
import logging
import time
from bisect import bisect_left
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

# Core
from libex_core.audible.books import settle_flags_list
from libex_core.audible.search import AUDIBLE_SEARCH_OFFSET_CEILING
from libex_core.lookup import _fill_tiers as tiers
from libex_core.lookup import _store

if TYPE_CHECKING:
    from libex_core.storage.read.search import FillCandidate, FillScan
    from libex_core.storage.store import LocalStore

logger = logging.getLogger("libex")

# The whole fill, from the first read to the last, gets this long in total. It
# counts the time spent in the store, never the time spent waiting on Audible.
FILL_TIMEOUT_SECONDS = 0.5

# A page is planned within two Audible requests. A third is only ever the fetch
# of the plain page when the plan could not be kept.
MAX_PLANNED_REQUESTS = 2
MAX_REQUESTS = 3

# The longest text, before and after NFKC (which can make text far longer), a
# fill will measure, and the shortest. A text outside it skips the fill.
MAX_RAW_LENGTH = 200
MIN_TEXT_LENGTH = 2
MAX_TEXT_LENGTH = 200

# Placement never reads the number of rows Audible reports beyond this many
# pages of the caller's limit.
TOTAL_CLAMP_PAGES = 10

TITLE_MODE = "title"
PERSON_MODE = "person"

AUDIBLE = "audible"
FILL = "fill"

FetchPage = Callable[[int], Awaitable[tuple[list[dict[str, Any]], int | None]]]
ReadCandidates = Callable[[], "Awaitable[FillScan]"]
HydrateFills = Callable[["list[FillCandidate]"], Awaitable[list[dict[str, Any]]]]


class FillPlanError(RuntimeError):
    """The planner asked for an Audible page that cannot exist: a bug in the
    planner, not an outage. fill_page logs it as an error and gives the page
    Audible alone gives."""


@dataclass(frozen=True, slots=True)
class FillQuery:
    """A search the fill applies to. `text` is None for an author or narrator
    search; every text is NFKC and stripped. `series` is the text without a
    trailing position, with its stopwords."""

    mode: str
    text: str | None
    series: str | None
    author: str | None
    narrator: str | None
    cjk: bool


@dataclass(frozen=True, slots=True)
class Slot:
    """One row of a merged page: a raw Audible product or a fill's record."""

    kind: str
    record: dict[str, Any]


@dataclass(frozen=True, slots=True)
class FilledPage:
    slots: list[Slot]
    audible_requests: int


@dataclass(frozen=True, slots=True)
class PagePlan:
    """The slice of the merged list a page is. `first_row` and `end_row` bound
    the Audible rows in it, `fills` is each fill on it as (index, position) and
    `pages` the Audible pages those rows are on."""

    first_row: int
    end_row: int
    fills: tuple[tuple[int, int], ...]
    pages: tuple[int, ...]


# ============================================================
# WHICH SEARCHES QUALIFY
# ============================================================

def _bounded(value: Any) -> str | None:
    """The text as the fill will measure it, or None when it is outside what a
    fill reads. The raw length is checked first, because NFKC can make text
    many times longer."""
    if not isinstance(value, str) or len(value) > MAX_RAW_LENGTH:
        return None
    cleaned = tiers.clean(value)
    if not MIN_TEXT_LENGTH <= len(cleaned) <= MAX_TEXT_LENGTH or "\x00" in cleaned:
        return None
    return cleaned if tiers._reader()._matchable(cleaned) else None


def fill_query(
    *,
    title: str | None = None,
    author: str | None = None,
    narrator: str | None = None,
    keywords: str | None = None,
    publisher: str | None = None,
    products_sort_by: str | None = None,
) -> tuple[FillQuery | None, str | None]:
    """(the query, None) when the fill applies to this search and (None,
    "ineligible") when it does not. The answer depends on the search alone,
    never on the page, so every page of a search agrees.

    A search qualifies when it is ranked by relevance, names no publisher (a
    stored book has none to filter on), and has either one text, the title or
    the keywords, or only an author or a narrator. A person given beside a text
    must match too. Text outside the bounds of `_bounded` skips the fill; it
    never rejects the search."""
    if publisher or (products_sort_by and products_sort_by.casefold() != "relevance"):
        return None, "ineligible"
    if title and keywords:
        return None, "ineligible"
    text = title or keywords
    if not text and not (author or narrator):
        return None, "ineligible"
    cleaned = {}
    for name, value in (("text", text), ("author", author), ("narrator", narrator)):
        if value:
            cleaned[name] = _bounded(value)
            if cleaned[name] is None:
                return None, "ineligible"
    cleaned_text = cleaned.get("text")
    prepared = tiers._reader()
    return FillQuery(
        mode=TITLE_MODE if cleaned_text else PERSON_MODE,
        text=cleaned_text,
        series=tiers.split_position(cleaned_text)[0] if cleaned_text else None,
        author=cleaned.get("author"),
        narrator=cleaned.get("narrator"),
        cjk=bool(cleaned_text and prepared.contains_cjk(cleaned_text)),
    ), None


# ============================================================
# THE PLANNER
# ============================================================

def merged_positions(anchors: Sequence[int], end: int | None) -> list[int]:
    """Where each fill sits in the merged list. A fill anchored after the last
    Audible row (`end`) follows it, in order; with `end` None Audible is taken
    to have rows for every anchor."""
    return [(a if end is None else min(a, end)) + j for j, a in enumerate(anchors)]


def plan_page(
    anchors: Sequence[int], page: int, limit: int, end: int | None, size: int | None = None
) -> PagePlan:
    """The slice of the merged list that is page `page` at `limit`: `size`
    rows (the limit unless given) from row page * limit.

    The fills before the slice take Audible rows' places, so the slice begins
    that many rows early in Audible's own list, and the fills in it leave that
    many fewer rows to show. The rows can be on one Audible page or two. A page
    outside what Audible serves (its pages end where offset plus limit passes
    AUDIBLE_SEARCH_OFFSET_CEILING, and it answers past that with a repeating
    page rather than an error) raises FillPlanError before anything is asked."""
    size = limit if size is None else size
    start = page * limit
    positions = merged_positions(anchors, end)
    before = bisect_left(positions, start)
    after = bisect_left(positions, start + size)
    first = start - before
    last = first + size - (after - before)
    if end is not None:
        last = min(last, end)
    last = max(last, first)
    pages = tuple(range(first // limit, (last - 1) // limit + 1)) if last > first else ()
    for k in pages:
        if k < 0 or (k + 1) * limit > AUDIBLE_SEARCH_OFFSET_CEILING:
            raise FillPlanError("the page needs an Audible page past Audible's last")
    return PagePlan(first, last, tuple((j, positions[j]) for j in range(before, after)), pages)


def _interleave(
    start: int, audible: list[dict[str, Any]], fills: "list[tuple[int, Slot | None]]"
) -> list[Slot]:
    """The slots of a page: Audible's rows with each fill at its position. A
    fill that is None keeps its place and shows nothing."""
    slots: list[Slot] = []
    taken = 0
    cursor = start
    for position, fill in fills:
        count = position - cursor
        slots.extend(Slot(AUDIBLE, row) for row in audible[taken:taken + count])
        taken += count
        if fill is not None:
            slots.append(fill)
        cursor = position + 1
    slots.extend(Slot(AUDIBLE, row) for row in audible[taken:])
    return slots


# ============================================================
# RUNNING A PAGE
# ============================================================

class _TooManyRequests(Exception):
    """The page needs more Audible requests than a plan may make."""


@dataclass
class _Run:
    """One page's state: the Audible pages fetched so far, how many requests
    that took, and the time left to the fill."""

    region: str
    page: int
    limit: int
    fetch_page: FetchPage
    timeout: float
    pages: dict[int, tuple[list[dict[str, Any]], int | None]] = field(default_factory=dict)
    requests: int = 0
    spent: float = 0.0
    skip: str | None = None
    error_type: str | None = None
    candidates: int = 0
    on_page: int = 0

    async def _fetch(self, k: int) -> None:
        rows, total = await self.fetch_page(k)
        self.pages[k] = (rows, total if type(total) is int and total >= 0 else None)

    async def fetch(self, wanted: Sequence[int], *, allowed: int) -> None:
        """Fetches the pages not yet held, together. Raises _TooManyRequests,
        before asking, when that would pass `allowed` requests in all. An error
        from any request is raised as it is, the others cancelled."""
        missing = [k for k in wanted if k not in self.pages]
        if not missing:
            return
        if self.requests + len(missing) > allowed:
            raise _TooManyRequests
        self.requests += len(missing)
        if len(missing) == 1:
            await self._fetch(missing[0])
        else:
            await _together(*(self._fetch(k) for k in missing))

    def end(self) -> int | None:
        """Where Audible's rows end, as far as this request can tell.

        A page that came back short is where they end, and is believed over
        any total. An empty page only says they end at or before it, so the
        total, when there is one, says where. Failing both, the total of the
        last page fetched, clamped to ten pages so that a large one that
        drifts never reaches placement. Never before a row that was seen.

        An empty page with no total, past the first, that no held page below it
        settles says only that they end at or before it: that is not an end,
        and is left out (see `end_unknown`)."""
        if not self.pages:
            return None
        limit = self.limit
        seen = max(((k + 1) * limit for k, (rows, _) in self.pages.items() if len(rows) >= limit), default=0)
        ends = []
        for k, (rows, total) in self.pages.items():
            if len(rows) < limit:
                if self._unknown(k):
                    continue
                end = k * limit + len(rows)
                ends.append(min(end, total) if not rows and total is not None else end)
        if ends:
            return max(min(ends), seen)
        total = self.pages[max(self.pages)][1]
        return None if total is None else max(min(total, TOTAL_CLAMP_PAGES * limit), seen)

    def _unknown(self, k: int) -> bool:
        rows, total = self.pages[k]
        if rows or total is not None or k == 0:
            return False
        # Settled by the page right below being full, or by a held page below
        # being short and itself settled: that page is where the rows end.
        below = self.pages.get(k - 1)
        return not (below and len(below[0]) >= self.limit) and not any(
            j < k and len(held[0]) < self.limit and not self._unknown(j) for j, held in self.pages.items()
        )

    def end_unknown(self) -> bool:
        """Whether an empty page with no total leaves where Audible's rows end
        open. Fetching the pages below it settles it."""
        return any(self._unknown(k) for k in self.pages)

    def audible_rows(self, first: int, last: int) -> list[dict[str, Any]]:
        rows = []
        for i in range(first, last):
            held = self.pages.get(i // self.limit)
            if held is not None and i % self.limit < len(held[0]):
                rows.append(held[0][i % self.limit])
        return rows

    async def bounded(self, work: Callable[[], Awaitable[Any]]) -> Any:
        """Runs one piece of the fill's work within what is left of its time.
        Anything but cancellation is caught: the work is skipped, with its
        reason noted, and None returned. Neither the error's text nor its
        arguments are ever read, only its class."""
        scope = asyncio.timeout(max(self.timeout - self.spent, 0))
        began = time.monotonic()
        try:
            async with scope:
                return await work()
        except Exception as exc:
            if scope.expired():
                self.skip = "timeout"
            else:
                self.skip, self.error_type = "error", type(exc).__name__
            return None
        finally:
            self.spent += time.monotonic() - began


def _asins(rows: list[dict[str, Any]]) -> list[Any]:
    return [row.get("asin") for row in rows]


async def _together(*coroutines: Awaitable[Any]) -> list[Any]:
    """Runs the coroutines together and returns their results in order. The
    first to fail cancels the rest and is raised as itself, not as a group."""
    try:
        async with asyncio.TaskGroup() as group:
            tasks = [group.create_task(c) for c in coroutines]
    except ExceptionGroup as failed:
        raise failed.exceptions[0] from None
    return [t.result() for t in tasks]


async def fill_page(
    query: FillQuery,
    *,
    region: str,
    page: int,
    limit: int,
    fetch_page: FetchPage,
    read_candidates: ReadCandidates,
    hydrate: HydrateFills,
    unpaged_cap: int | None = None,
    timeout: float = FILL_TIMEOUT_SECONDS,
) -> FilledPage:
    """One page of a search, Audible's rows with the stored fills among them.

    `fetch_page(k)` returns Audible's raw page k at `limit` and the total it
    reported (None when unknown) and raises when Audible fails; a page Audible
    says has nothing is `([], None)`. `read_candidates()` returns the reader's
    FillScan, and raises for a read that failed; `hydrate(fills)` returns the full
    records of the fills on the page. Page 0 reads the candidates while Audible
    answers; a later page reads them first, because the plan depends on them.

    With `unpaged_cap`, for a search that has no pages, the answer is the
    `limit` Audible rows and every fill anchored before the last of them, at
    most `unpaged_cap` rows. An empty list is a page past the end, or nothing
    to show.

    An error from `fetch_page` is raised. Everything the fill does is bounded,
    caught and logged by reason; what it could not do gives the page Audible
    alone gives."""
    if unpaged_cap is not None and page != 0:
        raise ValueError("a search without pages has only page 0")
    run = _Run(region, page, limit, fetch_page, timeout)
    if page == 0:
        scan = (await _together(run.fetch([0], allowed=MAX_PLANNED_REQUESTS), run.bounded(read_candidates)))[1]
    else:
        scan = await run.bounded(read_candidates)

    placed: list[tiers.Placed] = []
    if scan is not None:
        run.candidates = len(scan.candidates)
        run.skip = scan.skipped
        if scan.candidates:
            async def grade() -> list[tiers.Placed]:
                return tiers.place(tiers.rank(query.text, scan.candidates, cjk=query.cjk))

            placed = await run.bounded(grade) or []

    slots: list[Slot] | None = None
    if placed:
        try:
            slots = await _merged_page(run, placed, hydrate, unpaged_cap)
        except _TooManyRequests:
            run.skip = "requests"
            logger.error("Search stored fill needed more Audible requests than it may make", extra={
                "region": region, "page": page, "limit": limit, "audible_requests": run.requests,
            })
        except FillPlanError:
            run.skip = "plan"
            logger.error("Search stored fill planned a page Audible cannot serve", extra={
                "region": region, "page": page, "limit": limit,
            })
    if slots is None:
        placed = []
        slots = await _plain_page(run)
    _log(run, query, placed, slots)
    return FilledPage(slots, run.requests)


async def _plain_page(run: _Run) -> list[Slot]:
    """The page Audible alone gives, its rows as Audible sent them."""
    await run.fetch([run.page], allowed=MAX_REQUESTS)
    return [Slot(AUDIBLE, row) for row in run.pages[run.page][0]]


async def _merged_page(
    run: _Run, placed: list[tiers.Placed], hydrate: HydrateFills, unpaged_cap: int | None
) -> list[Slot] | None:
    """The page with its fills, or None when the fill could not be kept."""
    anchors = [p.anchor for p in placed]
    size = None
    if unpaged_cap is not None:
        size = min(unpaged_cap, run.limit + sum(1 for a in anchors if a < run.limit))
    # Planned first with the end of Audible's rows as far as it is known (not at
    # all, on a page after the first), then again with what the pages fetched
    # showed of it. Knowing the end only takes rows away, so the second plan
    # never needs a page the first did not: the pages are asked for once, and
    # a second ask finds them held.
    plan = plan_page(anchors, run.page, run.limit, run.end(), size)
    # A page of fills alone (one row a page) shows nothing of where Audible's
    # rows end, which decides where the fills go: ask for it.
    await run.fetch(plan.pages or ((run.page,) if plan.fills and not run.pages else ()), allowed=MAX_PLANNED_REQUESTS)
    plan = plan_page(anchors, run.page, run.limit, run.end(), size)
    await run.fetch(plan.pages, allowed=MAX_PLANNED_REQUESTS)
    if run.end_unknown():
        # Only an upper bound on the end is known. Walk down a page at a time
        # until a held page settles it, within the two requests a fill may
        # spend. When that cannot settle it the plain page is given instead;
        # MAX_REQUESTS is only for that plain page's own fallback fetch.
        allowed = MAX_PLANNED_REQUESTS
        while run.end_unknown():
            below = [k - 1 for k in run.pages if run._unknown(k) and k - 1 not in run.pages]
            if not below:
                raise _TooManyRequests
            await run.fetch(below, allowed=allowed)
        plan = plan_page(anchors, run.page, run.limit, run.end(), size)
    audible = run.audible_rows(plan.first_row, plan.end_row)
    # A fill Audible also returned on this page stays where Audible put it.
    shown = {row.get("asin") for row in audible}
    wanted = [placed[j].candidate for j, _ in plan.fills if placed[j].candidate.asin not in shown]
    records: dict[str, dict[str, Any]] = {}
    if wanted:
        found = await run.bounded(lambda: hydrate(wanted))
        if found is None:
            return None
        records = {r["asin"]: r for r in found if r.get("asin")}
    run.on_page = len(records)
    fills = [
        (position, Slot(FILL, records[asin]) if (asin := placed[j].candidate.asin) in records else None)
        for j, position in plan.fills
    ]
    return _interleave(run.page * run.limit, audible, fills)


def _log(run: _Run, query: FillQuery, placed: list[tiers.Placed], slots: list[Slot]) -> None:
    """One line for the page: what the fill did, or why it did not. Counts and
    reasons only; a caller's text and every ASIN stay out."""
    common = {"region": run.region, "page": run.page, "limit": run.limit, "mode": query.mode}
    if run.skip is not None:
        extra = {**common, "reason": run.skip, "audible_requests": run.requests}
        if run.error_type is not None:
            extra["error_type"] = run.error_type
        # An unexpected failure is worth a line of its own; a timeout or a
        # skipped read is the fill working as designed.
        logger.log(logging.WARNING if run.skip == "error" else logging.INFO, "Search stored fill skipped", extra=extra)
        return
    graded = {t: sum(1 for p in placed if p.tier == t) for t in (tiers.T1, tiers.T2, tiers.T3, tiers.PERSON)}
    logger.info("Search stored fill", extra={
        **common,
        "candidates": run.candidates,
        "tier_t1": graded[tiers.T1],
        "tier_t2": graded[tiers.T2],
        "tier_t3": graded[tiers.T3],
        "tier_person": graded[tiers.PERSON],
        "on_page": sum(1 for s in slots if s.kind == FILL),
        "audible_requests": run.requests,
        "fill_took": round(run.spent * 1000, 2),
    })


# ============================================================
# READING THE STORE
# ============================================================

_FAILED = object()


def _query_canceled(exc: Exception) -> bool:
    """Whether the server cancelled the statement for running past its limit.
    SQLAlchemy carries the driver's error as `orig`, which has its SQLSTATE."""
    orig = getattr(exc, "orig", None)
    return (getattr(orig, "sqlstate", None) or getattr(orig, "pgcode", None)) == "57014"


def stored_reads(
    store: "LocalStore", query: FillQuery, region: str
) -> "tuple[ReadCandidates, HydrateFills]":
    """The two reads of a fill from a LocalStore, each in a session of its own
    that nothing else shares. A session that ran a statement the server
    cancelled is rolled back before it is let go. A read that failed raises,
    which the fill catches and skips: a broken store never turns a search into
    an error."""
    from sqlalchemy.exc import DBAPIError

    from libex_core.storage.read import search as reader

    async def read_one(session: Any) -> "FillScan":
        try:
            if query.mode == PERSON_MODE:
                return await reader.fill_person_candidates(
                    session, region, author=query.author, narrator=query.narrator)
            return await reader.fill_title_candidates(
                session, region, query.text, series=query.series, author=query.author, narrator=query.narrator)
        except DBAPIError as exc:
            if not _query_canceled(exc):
                raise
            await session.rollback()
            return reader.FillScan([], "timeout")

    async def read_candidates() -> "FillScan":
        scan = await _store._read(store, "search fill", read_one, _FAILED)
        if scan is _FAILED:
            # Raised, so the fill's own bounding notes the skip and its class.
            raise RuntimeError("the candidates could not be read")
        return scan

    async def hydrate(fills: "list[FillCandidate]") -> list[dict[str, Any]]:
        async def read(session: Any) -> list[dict[str, Any]]:
            return await reader.hydrate_fill_books(session, fills)

        rows = await _store._read(store, "search fill books", read, _FAILED)
        if rows is _FAILED:
            raise RuntimeError("the fills could not be read")
        return settle_flags_list(rows)

    return read_candidates, hydrate
