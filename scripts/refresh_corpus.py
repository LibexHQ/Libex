"""
Corpus repair tool. Re-fetches every book already stored and rewrites it
through the normal fetch/normalize/persist path, so a writer or normalizer
fix reaches existing rows -- the seeder never revisits a released title, so
without a pass here a fix only applies to new books. Not bulk-scraping: it
only re-reads ASINs already in the `books` table and acquires nothing new.

Walks `books` keyset-paginated on `asin`, grouping each page by region before
chunking, since a book ASIN resolves only in its own marketplace. Concurrency
ramps from REFRESH_CONCURRENCY_START on clean latency evidence up to
REFRESH_CONCURRENCY_MAX, and steps back down on degradation. Any 429, or a
sustained run of 5xx, aborts outright -- this is a one-off with no deadline,
and a fresh VPN exit is a minute of work.

RUN IT (its own container, its own dedicated VPN exit -- AUDIBLE_PROXY_URL
must name it explicitly; the run refuses to start unless its hostname
contains "refresh", see _verify_dedicated_proxy). docker-compose.refresh.yml
is the canonical way to run this: its own Portainer stack, its own bundled
VPN sidecar (libex-refresh-vpn, replaceable), and its own DATABASE_URL,
which reaches Postgres at libex-postgres:5432 over libex-db, the network the
API stack creates and this stack joins as external. The stack's other
network, libex-refresh-egress, is this run's own and carries nothing but
this container and its sidecar -- a separate VPN, in-stack or joined as an
external network of its own, satisfies the hostname check the same way,
through either its container name or a network alias, so long as one of
them contains "refresh".

    docker compose -f docker-compose.refresh.yml up -d

The stack ships with --dry-run active (prints the plan, calls nothing); the
real command is the commented-out line right below it in the compose file --
swap the two before a real pass.

Drop --dry-run for the real run. `docker compose -f docker-compose.refresh.yml
stop` reads the stack's own stop_grace_period (610s) rather than needing one
passed by hand; it finishes chunks in flight, prints the resume cursor, and
exits. That grace period must be STRICTLY GREATER than DRAIN_TIMEOUT_SECONDS
-- a SIGTERM landing mid-drain can run one page's drain and then the exit
drain back to back, up to DRAIN_TIMEOUT_SECONDS x 2 (600s worst case), and
610s is chosen to clear that worst case with margin. Docker's default 10s
grace ends in SIGKILL before a drain finishes, which rewinds the resume
cursor a page.

Restart with `--resume-from <asin>:<region>` (or REFRESH_RESUME_FROM), using
the value from the last `RESUME CURSOR:` log line. Books are keyed by
(asin, region), so the cursor is the pair; a bare ASIN is refused rather than
guessed at, because guessing a region would silently skip or repeat rows.

MODES. At most one flag; the default is every book.

    --missing-html          only books with a description or summary stored
                            but no raw HTML beside it (description_html /
                            summary_html NULL). The first run is long, later
                            runs near-zero plus a residue that never fills
                            (404'd books, manual entries, empty upstream
                            summaries); books_remaining reports it.
    --missing-preview       only books whose is_preview_enabled is NULL, i.e.
                            not fetched since that field existed: the same
                            uncached 50-ASIN book fetch, whose write sets it
                            true or false, so the walk shrinks as it goes
                            (a stored false is never walked again). A book
                            Audible no longer returns stays NULL and is asked
                            again next run; nothing is stamped for it. Cursor
                            "preview:ASIN:region"; a plain books cursor is
                            refused here and this one by every other mode.
    --series-missing-html   walks `series` instead, one request per series
                            with a description but no description_html,
                            through the normal series fetch with the cache
                            bypassed. Its cursor is "series:ASIN:region";
                            a books cursor is refused here and a series
                            cursor is refused by the other modes.
    --series-missing-profile
                            walks `series` never fetched for their own
                            record (profile_checked_at NULL): the same
                            uncached series fetch, whose confirmed write
                            stamps the row, so the walk shrinks as it goes.
                            Cursor "series-profile:ASIN:region".
    --authors-missing-profile
                            walks the distinct (asin, region) pairs of
                            `authors` whose profile was never fetched or was
                            last fetched over AUTHOR_RECHECK_DAYS ago, one
                            profile request per pair (bios differ by
                            region); the confirmed write stamps every
                            row of the pair. Authors without an asin are
                            never walked, and the recheck cutoff is fixed
                            when the process starts. Cursor
                            "authors-profile:ASIN:region".

A series or author Audible reports as not found is counted and its stored
row stamped, so the profile walks do not ask again until the recheck window
passes (--series-missing-profile never re-asks); a stamp that fails counts as
a failed chunk. --series-missing-html leaves its not-found series unstamped.

The mode flags are mutually exclusive: a cursor belongs to one walk, and one
run is one ramp against one exit.

ENVIRONMENT.

    DATABASE_URL                      required. Same database the app uses,
                                       host libex-postgres; see RUN IT above.
    AUDIBLE_PROXY_URL                 required. Hostname must contain "refresh".
    REFRESH_RESUME_FROM        (unset) ASIN:region to resume after (exclusive).
    LOG_LEVEL                  INFO    WARNING+ drops the RESUME CURSOR line
                                       and both the 429 and 5xx aborts, which
                                       key off a WARNING-level log record.
    AXIOM_TOKEN                (unset) set to also ship logs to Axiom.
    AXIOM_DATASET               libex
    LOG_RETENTION_DAYS          7      0 keeps everything.
    CACHE_TTL                          86400   seconds until a cached book expires.
    REFRESH_PAGE_SIZE                  25000   rows per keyset page.
    REFRESH_CONCURRENCY_START          6       opening ramp rung.
    REFRESH_CONCURRENCY_MAX            48      ramp ceiling.
    REFRESH_RAMP_STEP                  6       width added per climb.
    REFRESH_RAMP_INTERVAL              150     clean chunks required per climb.
    REFRESH_LATENCY_WINDOW             60      latency samples per rolling window.
    REFRESH_DEGRADE_P95_RATIO          2.0     p95-vs-best-p95 ratio that steps
                                                the ramp down and freezes it.
    REFRESH_ABORT_5XX_WITHIN           20      5xx count that aborts the run.
    REFRESH_ABORT_5XX_WINDOW_SECONDS   120.0   window that count is measured over.
    REFRESH_ABORT_CHUNK_FAILURE_RATE   0.25    sustained chunk-failure rate that aborts.
    REFRESH_ABORT_CHUNK_FAILURE_MIN    40      chunks required before that rate is judged.
    REFRESH_DB_WRITE_CONCURRENCY       8       concurrent background persist transactions.
    REFRESH_BACKLOG_HIGH_WATER         2550    queued books above which dispatch waits;
                                                derived from CONCURRENCY_MAX, so it falls
                                                as that rises -- the run refuses to start
                                                if the derivation leaves no headroom at all.
    REFRESH_DRAIN_TIMEOUT_SECONDS      300.0   bound on waiting for the persist queue,
                                                between pages and at exit. The stack's
                                                stop_grace_period must exceed this.
    REFRESH_PROGRESS_EVERY             100     chunks between progress lines.

Exit codes: 0 clean, 1 aborted (429, sustained 5xx, or chunk-failure rate), 2
finished without aborting but a failed chunk, a shed batch or a drain timeout
means not everything landed. Each failed chunk logs its first and last ASIN.
"""

# Standard library
import argparse
import asyncio
import logging
import os
import signal
import time
from collections import deque
from collections.abc import Awaitable, Callable
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from types import ModuleType
from typing import Any

# Third party
import httpx
from sqlalchemy import ColumnElement, func, literal, select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession

# Database
from app.db.models import Author, Book, Series
from app.db.session import AsyncSessionFactory, engine

# Core
from libex_core.audible import _concurrency as audible_concurrency
from libex_core.audible import client as audible_client
from libex_core.exceptions import NotFoundException
from libex_core.log_safety import safe_asin_for_log
from app.core.logging import get_logger, setup_logging

# Services
import app.services.audible as audible_service
from app.services.audible import books as books_service
from app.services.audible import series as series_service
from app.services.audible.authors import profile as authors_service
from app.services.db import persist_queue
from app.services.db import writer as db_writer

logger = get_logger()

# The walk's position: the (asin, region) of the last book a page ended on.
# Books are keyed by the pair; an asin alone is not a position, since the same
# asin stored for two regions is two rows and a cursor naming only the asin
# would step over the second.
Cursor = tuple[str, str]

_CURSOR_REGIONS = frozenset({"us", "uk", "ca", "au", "de", "fr", "it", "es", "jp", "in", "br"})

MODE_ALL = "all"
MODE_MISSING_HTML = "missing-html"
MODE_MISSING_PREVIEW = "missing-preview"
MODE_SERIES = "series-missing-html"
MODE_SERIES_PROFILE = "series-missing-profile"
MODE_AUTHORS_PROFILE = "authors-missing-profile"

# An author profile older than this is fetched again by --authors-missing-profile.
AUTHOR_RECHECK_DAYS = 30

# The bulk catalog endpoint returns at most 50 products per request. Not
# tunable: a larger value would silently return 50 anyway and drop the rest.
CHUNK_SIZE = 50


def _books_missing_html() -> ColumnElement[bool]:
    """A book with text stored whose raw-HTML twin has never been filled."""
    return (
        (Book.description.is_not(None) & Book.description_html.is_(None))
        | (Book.summary.is_not(None) & Book.summary_html.is_(None))
    )


async def _fetch_books_chunk(asins: list[str], region: str, session: AsyncSession) -> list:
    return await books_service.get_books_by_asins(asins, region, session, use_cache=False)


async def _fetch_series_chunk(asins: list[str], region: str, session: AsyncSession) -> list:
    return [await series_service.get_series(asins[0], region, session, use_cache=False)]


async def _fetch_author_chunk(asins: list[str], region: str, session: AsyncSession) -> list:
    return [await authors_service.get_author(asins[0], region, session, use_cache=False)]


# Set when a run starts: the author recheck cutoff derives from it, so a row
# stamped during the run is newer than the cutoff and the walk never meets it
# again. Unset (a bare query outside a run) falls back to the current time.
_run_started: datetime | None = None


def _begin_run(now: datetime | None = None) -> None:
    global _run_started
    _run_started = now or datetime.now(timezone.utc)


def _authors_due(now: datetime) -> ColumnElement[bool]:
    cutoff = now - timedelta(days=AUTHOR_RECHECK_DAYS)
    return Author.asin.is_not(None) & (
        Author.profile_checked_at.is_(None) | (Author.profile_checked_at < cutoff)
    )


@dataclass(frozen=True)
class _Walk:
    """
    Everything that differs between walks, in one place, so a walk cannot be
    half-defined: each one names the table it pages, the request that
    refreshes a chunk of it, and the service module that request resolves
    audible_get through -- the observer wraps exactly those modules, so a
    walk's fetch is always observed.

    cursor_prefix keeps the key spaces apart: a cursor from one walk fed to
    another would skip or repeat rows without any error, so a prefixed walk
    refuses an unprefixed cursor and an unprefixed one refuses a prefixed
    cursor (its region field is not a region).

    not_found_message, when set, is the debug line for a fetch that raises
    NotFoundException; None where that cannot happen per chunk.

    distinct makes the walk one row per (asin, region) pair, for a table that
    is not unique on the pair.

    stamp_not_found, when set, records a definitive Audible not-found on the
    stored row (it commits; False means the stamp failed), so the walk does
    not ask again.
    """

    model: Any
    missing_filter: ColumnElement[bool] | Callable[[datetime], ColumnElement[bool]] | None
    chunk_size: int
    cursor_prefix: str
    fetch: Callable[[list[str], str, AsyncSession], Awaitable[list]]
    service_module: ModuleType
    not_found_message: str | None = None
    distinct: bool = False
    stamp_not_found: Callable[[AsyncSession, str, str], Awaitable[bool]] | None = None


_WALKS: dict[str, _Walk] = {
    MODE_ALL: _Walk(Book, None, CHUNK_SIZE, "", _fetch_books_chunk, books_service),
    MODE_MISSING_HTML: _Walk(
        Book, _books_missing_html(), CHUNK_SIZE, "", _fetch_books_chunk, books_service
    ),
    MODE_MISSING_PREVIEW: _Walk(
        Book, Book.is_preview_enabled.is_(None), CHUNK_SIZE, "preview:", _fetch_books_chunk, books_service
    ),
    MODE_SERIES: _Walk(
        Series, Series.description.is_not(None) & Series.description_html.is_(None),
        1, "series:", _fetch_series_chunk, series_service, "Refresh: series not found",
    ),
    MODE_SERIES_PROFILE: _Walk(
        Series, Series.profile_checked_at.is_(None),
        1, "series-profile:", _fetch_series_chunk, series_service, "Refresh: series not found",
        stamp_not_found=db_writer.stamp_series_profile_checked,
    ),
    MODE_AUTHORS_PROFILE: _Walk(
        Author, _authors_due,
        1, "authors-profile:", _fetch_author_chunk, authors_service, "Refresh: author not found",
        distinct=True, stamp_not_found=db_writer.stamp_author_profile_checked,
    ),
}


def _scope(stmt, mode: str, cursor: "Cursor | None"):
    """Applies the mode's filter and the keyset condition to a statement."""
    walk = _WALKS[mode]
    condition = walk.missing_filter
    if callable(condition):
        condition = condition(_run_started or datetime.now(timezone.utc))
    if condition is not None:
        stmt = stmt.where(condition)
    if cursor is not None:
        stmt = stmt.where(_after(cursor, walk.model))
    return stmt


def _after(cursor: Cursor, model=Book):
    """
    The keyset condition: rows strictly after `cursor` in (asin, region) order.

    The cursor values are bound with the columns' own types. region is a
    Postgres enum, and a plain string bind makes the row comparison an
    unresolvable enum-against-varchar operator.
    """
    asin, region = cursor
    return tuple_(model.asin, model.region) > tuple_(
        literal(asin, model.asin.type), literal(region, model.region.type)
    )


def format_cursor(cursor: Cursor | None, walk: _Walk = _WALKS[MODE_ALL]) -> str:
    """The RESUME CURSOR text: "ASIN:region" ("series:" first for the series
    walk), or "(start)" before page one."""
    if cursor is None:
        return "(start)"
    return f"{walk.cursor_prefix}{cursor[0]}:{cursor[1]}"


def parse_cursor(text: str, walk: _Walk = _WALKS[MODE_ALL]) -> Cursor:
    """
    Reads an "ASIN:region" resume cursor, raising ValueError on anything else.

    Strict on purpose. A bare ASIN is what this flag took before books were
    keyed by (asin, region), and a restart pasted from an old log line must
    stop, not be reinterpreted: any region chosen for it would silently skip
    or repeat rows of a run that took hours. The series walk requires its
    "series:" prefix and every other mode refuses it, for the same reason.
    """
    text = text.strip()
    if walk.cursor_prefix:
        if not text.startswith(walk.cursor_prefix):
            raise ValueError(
                f"resume cursor {text!r} does not belong to this walk; it "
                f"needs {walk.cursor_prefix}ASIN:region as printed by its RESUME CURSOR line"
            )
        text = text[len(walk.cursor_prefix):]
    asin, sep, region = text.partition(":")
    if not sep or not asin or region not in _CURSOR_REGIONS:
        raise ValueError(
            f"resume cursor {text!r} must be ASIN:region with a region from "
            f"{', '.join(sorted(_CURSOR_REGIONS))}, as printed by the RESUME CURSOR line"
        )
    return asin, region


# ============================================================
# TUNABLES
# ============================================================

def _env_int(name: str, default: int) -> int:
    try:
        return int(os.environ[name])
    except (KeyError, ValueError):
        return default


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.environ[name])
    except (KeyError, ValueError):
        return default


# Rows read per keyset page. Large enough that the short per-region tail
# chunk at the end of a page is negligible, small enough that a restart
# re-does a minute of work rather than an hour.
PAGE_SIZE = _env_int("REFRESH_PAGE_SIZE", 25000)

# The ramp. Opens below AUDIBLE_CONCURRENCY_LIMIT, climbs on clean evidence,
# and holds wherever it stops being clean. MAX is a default ceiling, not a
# measured one -- raise it live if the endpoint is visibly bored.
CONCURRENCY_START = _env_int("REFRESH_CONCURRENCY_START", 6)
CONCURRENCY_MAX = _env_int("REFRESH_CONCURRENCY_MAX", 48)
RAMP_STEP = _env_int("REFRESH_RAMP_STEP", 6)
RAMP_INTERVAL = _env_int("REFRESH_RAMP_INTERVAL", 150)

# Degradation. Latency is sampled per Audible request over a rolling window,
# kept separately per region -- a level's p95 is compared only against that
# region's own best. Past this ratio, the run steps back down a rung and
# stops climbing for good.
LATENCY_WINDOW = _env_int("REFRESH_LATENCY_WINDOW", 60)
DEGRADE_P95_RATIO = _env_float("REFRESH_DEGRADE_P95_RATIO", 2.0)

# Latency samples a region must contribute before the degrade check above is
# allowed to act on it. Three windows rather than one, so the baseline is a
# settled minimum rather than whichever window happened to land first --
# a single window froze a real run at CONCURRENCY_START on nothing but
# first-window jitter. This only delays the check; a genuinely degrading
# exit still trips it once the ramp knows what normal looks like.
DEGRADE_WARMUP_SAMPLES = LATENCY_WINDOW * 3

# Abort thresholds. Any 429 ends the run outright. 5xx is allowed to be noise
# up to a point, because a single upstream 503 is not a throttle.
ABORT_5XX_WITHIN = _env_int("REFRESH_ABORT_5XX_WITHIN", 20)
ABORT_5XX_WINDOW_SECONDS = _env_float("REFRESH_ABORT_5XX_WINDOW_SECONDS", 120.0)
# A chunk that failed is a chunk that did not repair its books. A handful
# across a long run is unremarkable; a sustained rate means the endpoint or
# the database is in trouble and the run should stop rather than burn through
# the corpus writing nothing.
ABORT_CHUNK_FAILURE_RATE = _env_float("REFRESH_ABORT_CHUNK_FAILURE_RATE", 0.25)
ABORT_CHUNK_FAILURE_MIN = _env_int("REFRESH_ABORT_CHUNK_FAILURE_MIN", 40)

# Concurrent background persist transactions. The application default is 2,
# sized so the seeder cannot starve the API's connection pool -- a constraint
# that doesn't exist in a dedicated container. Bounded by app/db/session.py's
# pool (pool_size 10 + max_overflow 10); 8 leaves headroom for the pager.
DB_WRITE_CONCURRENCY = _env_int("REFRESH_DB_WRITE_CONCURRENCY", 8)

# Queued-book count above which the dispatcher stops handing out new chunks.
# Derived from persist_queue's own shed limit so every chunk already in
# flight can land without reaching it. The reserve is (CONCURRENCY_MAX + 1)
# chunks, not CONCURRENCY_MAX: the dispatcher checks this water mark BEFORE
# gate.acquire(), so the chunk being checked hasn't taken a slot yet either.
# See _verify_backlog_headroom for what happens when this goes negative.
BACKLOG_HIGH_WATER = _env_int(
    "REFRESH_BACKLOG_HIGH_WATER",
    persist_queue.backlog_capacity() - (CONCURRENCY_MAX + 1) * CHUNK_SIZE,
)

# How long to wait for the persist queue to empty before giving up on it --
# used both between pages and once at exit. Bounded rather than indefinite:
# a genuinely stuck queue should stop the run, not hang the container forever.
DRAIN_TIMEOUT_SECONDS = _env_float("REFRESH_DRAIN_TIMEOUT_SECONDS", 300.0)

PROGRESS_EVERY = _env_int("REFRESH_PROGRESS_EVERY", 100)


# ============================================================
# PER-CHUNK OBSERVATION
# ============================================================

# One script-level chunk is exactly one Audible request, so a per-chunk
# record populated by the audible_get wrapper is per-request truth. Lives in
# a ContextVar so each chunk task gets its own record automatically.
_chunk_observation: ContextVar[dict[str, Any] | None] = ContextVar(
    "_refresh_chunk_observation", default=None
)


def _install_audible_observer() -> None:
    """
    Wraps the audible_get name each walk's service module resolves, for
    this process only, with a pass-through that times the call and records
    its outcome.

    Observes; never changes anything -- exceptions and responses are
    unchanged. Exists because get_books_by_asins and get_series hide a failed
    fetch behind stored data, correct for a live request but the one thing
    this run must be able to see.
    """
    def wrap(original):
        async def observed(region: str, path: str, params=None, extra_headers=None):
            started = time.monotonic()
            record = _chunk_observation.get()
            try:
                result = await original(region, path, params, extra_headers)
            except BaseException as exc:
                if record is not None:
                    record["elapsed"] = time.monotonic() - started
                    record["failed"] = True
                    record["error_type"] = type(exc).__name__
                raise
            if record is not None:
                record["elapsed"] = time.monotonic() - started
                record["failed"] = False
            return result
        return observed

    for module in {walk.service_module for walk in _WALKS.values()}:
        module.audible_get = wrap(module.audible_get)


def _install_persist_shed_observer(run: "_Run") -> None:
    """
    Wraps persist_queue._spawn, for this process only, to detect a shed batch.

    run.books_refreshed already counted these books as repaired at fetch
    time, before persistence runs, so without this a shed batch is
    indistinguishable from a landed one. The before/after delta in
    _queued_books tells them apart: an admitted batch raises it by `books`,
    a shed one leaves it untouched.
    """
    original = persist_queue._spawn

    def observed(make_coro, books: int) -> None:
        # The private counter, not queued_books(): this watches
        # persist_queue's own internal bookkeeping to catch a shed batch by
        # its absence of effect, not asking a public question about depth.
        before = persist_queue._queued_books
        original(make_coro, books)
        if persist_queue._queued_books == before:
            run.books_shed += books

    persist_queue._spawn = observed


class _ThrottleSentinel(logging.Handler):
    """
    Watches for the throttle line audible_get emits on every 429/5xx,
    including ones a retry absorbed -- otherwise invisible to the observer
    above. Keys on the structured fields (status_code with attempts_left),
    emitted by exactly one call site, rather than message text.
    """

    def __init__(self) -> None:
        super().__init__(level=logging.WARNING)
        self.throttled = 0
        self.server_errors: deque[float] = deque()

    def emit(self, record: logging.LogRecord) -> None:
        status = getattr(record, "status_code", None)
        if status is None or not hasattr(record, "attempts_left"):
            return
        if status == 429:
            self.throttled += 1
        elif isinstance(status, int) and 500 <= status < 600:
            now = time.monotonic()
            self.server_errors.append(now)
            while self.server_errors and now - self.server_errors[0] > ABORT_5XX_WINDOW_SECONDS:
                self.server_errors.popleft()

    @property
    def sustained_server_errors(self) -> bool:
        now = time.monotonic()
        while self.server_errors and now - self.server_errors[0] > ABORT_5XX_WINDOW_SECONDS:
            self.server_errors.popleft()
        return len(self.server_errors) >= ABORT_5XX_WITHIN


# ============================================================
# CONCURRENCY GATE
# ============================================================

class _Gate:
    """
    A concurrency gate whose limit can move while tasks wait on it.

    asyncio.Semaphore can't shrink -- releasing extra permits grows it, but
    nothing takes permits back. A condition variable over an active count
    can, and a step down takes effect as tasks finish rather than by
    cancelling work already in flight.
    """

    def __init__(self, limit: int) -> None:
        self._limit = limit
        self._active = 0
        self._cond = asyncio.Condition()

    @property
    def limit(self) -> int:
        return self._limit

    async def set_limit(self, limit: int) -> None:
        async with self._cond:
            self._limit = limit
            self._cond.notify_all()

    async def acquire(self) -> None:
        async with self._cond:
            while self._active >= self._limit:
                await self._cond.wait()
            self._active += 1

    async def release(self) -> None:
        async with self._cond:
            self._active -= 1
            self._cond.notify()


# ============================================================
# RAMP CONTROLLER
# ============================================================

class _RegionSignal:
    """One region's latency window, best p95, and clean streak."""

    def __init__(self) -> None:
        self.latencies: deque[float] = deque(maxlen=LATENCY_WINDOW)
        self.clean_streak = 0
        self.best_p95: float | None = None
        # Total samples ever seen, not the window's length -- the window is
        # bounded, and what the warmup needs to know is how much evidence this
        # region has contributed overall.
        self.samples = 0

    def p95(self) -> float | None:
        if len(self.latencies) < LATENCY_WINDOW:
            return None
        ordered = sorted(self.latencies)
        return ordered[min(len(ordered) - 1, int(len(ordered) * 0.95))]


class _Ramp:
    """
    Climbs the shared gate on evidence from every region and steps it down
    on degradation in any one.

    The gate stays global -- every region leaves by the same VPN exit -- but
    the signal driving it is tracked per region: each gets its own latency
    window, best p95, and clean streak, so one throttled marketplace's
    evidence isn't diluted by healthy ones and a slow-but-stable region isn't
    judged against another's baseline. A region past DEGRADE_P95_RATIO
    relative to its own best steps the gate down and freezes the climb for
    the rest of the run. A step up requires every region with a full window
    to be independently clean for RAMP_INTERVAL chunks at once.
    """

    def __init__(self, gate: _Gate) -> None:
        self._gate = gate
        self._regions: dict[str, _RegionSignal] = {}
        self._frozen = False

    @property
    def frozen(self) -> bool:
        return self._frozen

    def _signal(self, region: str) -> _RegionSignal:
        return self._regions.setdefault(region, _RegionSignal())

    async def record(self, region: str, elapsed: float | None, failed: bool) -> None:
        signal = self._signal(region)

        if failed:
            signal.clean_streak = 0
            return

        signal.clean_streak += 1
        if elapsed is not None:
            signal.latencies.append(elapsed)
            signal.samples += 1

        p95 = signal.p95()
        if p95 is None:
            return

        if signal.best_p95 is None or p95 < signal.best_p95:
            signal.best_p95 = p95

        # Warming up: let best_p95 settle before this region can freeze the
        # ramp. Climbing stays allowed -- this only gates the degrade branch.
        warming_up = signal.samples < DEGRADE_WARMUP_SAMPLES

        if not warming_up and not self._frozen and p95 > signal.best_p95 * DEGRADE_P95_RATIO:
            await self._step_down(region, signal, p95)
            return

        if not self._frozen and signal.clean_streak >= RAMP_INTERVAL:
            warm = [s for s in self._regions.values() if s.best_p95 is not None]
            if warm and all(s.clean_streak >= RAMP_INTERVAL for s in warm):
                await self._step_up()

    async def _step_up(self) -> None:
        if self._gate.limit >= CONCURRENCY_MAX:
            for signal in self._regions.values():
                signal.clean_streak = 0
            return
        new_limit = min(CONCURRENCY_MAX, self._gate.limit + RAMP_STEP)
        # Reset before the await so a concurrent record() that runs while
        # this is suspended can't independently re-satisfy "all regions
        # clean" and call _step_up() again before this climb has landed.
        for signal in self._regions.values():
            signal.clean_streak = 0
            signal.latencies.clear()
        await self._gate.set_limit(new_limit)
        logger.info("Refresh: ramping up", extra={
            "concurrency": new_limit,
            "ceiling": CONCURRENCY_MAX,
            "regions_warm": len(self._regions),
        })

    async def _step_down(self, region: str, signal: _RegionSignal, p95: float) -> None:
        self._frozen = True
        new_limit = max(CONCURRENCY_START, self._gate.limit - RAMP_STEP)
        await self._gate.set_limit(new_limit)
        best_p95 = signal.best_p95
        for s in self._regions.values():
            s.clean_streak = 0
            s.latencies.clear()
        logger.warning("Refresh: latency degraded, holding below the ceiling", extra={
            "region": region,
            "concurrency": new_limit,
            "p95_ms": round(p95 * 1000, 1),
            "best_p95_ms": round((best_p95 or 0) * 1000, 1),
            "ratio": DEGRADE_P95_RATIO,
        })


# ============================================================
# RUN STATE
# ============================================================

class _Run:
    """Counters, the abort flag, and the cursor the exit line reports."""

    def __init__(self, cursor: Cursor | None) -> None:
        self.cursor = cursor
        self.stopping = False
        self.abort_reason: str | None = None
        self.started = time.monotonic()
        self.pages = 0
        self.chunks_done = 0
        self.chunks_failed = 0
        self.books_refreshed = 0
        self.books_not_found = 0
        self.books_shed = 0
        self.recent_failures: deque[bool] = deque(maxlen=200)

    def request_stop(self, *_args) -> None:
        if not self.stopping:
            logger.info("Refresh: stop requested, finishing the chunks in flight")
        self.stopping = True

    def abort(self, reason: str) -> None:
        if self.abort_reason is None:
            self.abort_reason = reason
        self.stopping = True

    @property
    def elapsed(self) -> float:
        return time.monotonic() - self.started


# ============================================================
# PAGING AND CHUNKING
# ============================================================

async def _read_page(
    session: AsyncSession, cursor: Cursor | None, size: int, mode: str = MODE_ALL
) -> list[tuple[str, str]]:
    """
    One keyset page of (asin, region), ordered by the primary key, of the
    rows the mode selects (see _WALKS).

    `(asin, region) > cursor` on the composite primary key is an index range
    scan with no sort, so the cost of a page does not grow with how far into
    the corpus it is. A bare `asin > cursor` would skip the other regions'
    rows of the asin the previous page ended on.
    """
    model = _WALKS[mode].model
    stmt = _scope(
        select(model.asin, model.region).order_by(model.asin, model.region).limit(size),
        mode, cursor,
    )
    if _WALKS[mode].distinct:
        stmt = stmt.distinct()
    result = await session.execute(stmt)
    return [(row[0], row[1]) for row in result.all()]


def _chunks_for_page(rows: list[tuple[str, str]], size: int) -> list[tuple[str, list[str]]]:
    """
    Splits a page into (region, asins) chunks, grouped by region first.

    Region grouping is the whole point and is done here rather than in the
    query: a book ASIN resolves only in its own marketplace, so a chunk mixing
    regions would 404 most of what it asked for. Duplicate ASINs within a
    region are collapsed — get_books_by_asins does the same thing internally,
    and doing it here keeps the chunk count honest.

    Returns chunks in region order, each of at most `size` ASINs. The last
    chunk of each region in a page is usually short; that raggedness is the
    price of not carrying residuals across a page boundary, where they would
    be lost on a restart.
    """
    by_region: dict[str, list[str]] = {}
    seen: dict[str, set[str]] = {}
    for asin, region in rows:
        bucket = by_region.setdefault(region, [])
        marks = seen.setdefault(region, set())
        if asin in marks:
            continue
        marks.add(asin)
        bucket.append(asin)

    chunks: list[tuple[str, list[str]]] = []
    for region in sorted(by_region):
        asins = by_region[region]
        for start in range(0, len(asins), size):
            chunks.append((region, asins[start:start + size]))
    return chunks


# ============================================================
# THE WORK
# ============================================================

async def _refresh_chunk(
    region: str, asins: list[str], run: _Run, ramp: _Ramp, walk: _Walk = _WALKS[MODE_ALL]
) -> None:
    """
    Re-fetches one chunk and lets the normal path persist it.

    get_books_by_asins is the only write route: it fetches, normalizes and
    hands the result to the background writer, so every writer fix applies
    here automatically and this script has no persistence code of its own.

    use_cache is False, explicitly and non-negotiably. With it True the
    function would answer from the very rows this pass exists to repair and
    never reach Audible at all.

    The series walk sends chunks of one: get_series is a single-series
    request, so a chunk is still exactly one Audible request, persisted by
    the same writer. use_cache is False there for the same reason.
    """
    observation: dict[str, Any] = {}
    _chunk_observation.set(observation)

    failed = False
    try:
        async with AsyncSessionFactory() as session:
            books = await walk.fetch(asins, region, session)
        # A chunk whose Audible request failed still returns rows — the stored
        # ones, via the service's own fallback. The observer is what tells the
        # two apart, so the count only moves when the fetch actually happened.
        if observation.get("failed"):
            failed = True
            logger.warning("Refresh: chunk failed", extra={
                "region": region,
                "asins": len(asins),
                "first_asin": safe_asin_for_log(asins[0]),
                "last_asin": safe_asin_for_log(asins[-1]),
                "error_type": observation.get("error_type"),
            })
        else:
            run.books_refreshed += len(books)
            run.books_not_found += max(0, len(asins) - len(books))
    except NotFoundException:
        # Not counted as a failure, and never a retry signal. In the books walk
        # get_books_by_asins raises this only for an empty ASIN list, and
        # _chunks_for_page never hands this caller one, so it is unreachable
        # there: a 404 for an individual ASIN is absorbed into the normal
        # return as a shortfall, which the success branch above counts via
        # books_not_found. In the series walk get_series raises it for a 404
        # or invalid series ASIN, so this is where that series lands, counted
        # in books_not_found (one per series). An outage with nothing in the
        # DB to fall back on reaches the generic except below instead, as an
        # AudibleAPIException, and counts as a failed chunk there -- which
        # resets the region's clean streak.
        if walk.not_found_message:
            logger.debug(walk.not_found_message, extra={
                "region": region,
                "asin": safe_asin_for_log(asins[0]),
            })
        run.books_not_found += len(asins)
        if walk.stamp_not_found is not None:
            async with AsyncSessionFactory() as stamp_session:
                if not await walk.stamp_not_found(stamp_session, asins[0], region):
                    failed = True
                    run.books_not_found -= len(asins)
                    logger.warning("Refresh: not-found stamp failed", extra={
                        "region": region,
                        "asin": safe_asin_for_log(asins[0]),
                    })
    except Exception as exc:
        failed = True
        logger.warning("Refresh: chunk failed", extra={
            "region": region,
            "asins": len(asins),
            "first_asin": safe_asin_for_log(asins[0]),
            "last_asin": safe_asin_for_log(asins[-1]),
            "error_type": type(exc).__name__,
            "sqlstate": getattr(getattr(exc, "orig", None), "sqlstate", None),
        })

    run.chunks_done += 1
    if failed:
        run.chunks_failed += 1
    run.recent_failures.append(failed)
    await ramp.record(region, observation.get("elapsed"), failed)


async def _wait_for_backlog(run: _Run) -> None:
    """
    Holds the dispatcher while the persist queue is deep.

    Past its bound the queue sheds, and a shed book is one this pass counts as
    repaired and did not repair. Waiting here is the difference between a fast
    run and a fast run that lies about what it did.
    """
    waited = False
    while persist_queue.queued_books() > BACKLOG_HIGH_WATER and not run.stopping:
        if not waited:
            logger.info("Refresh: waiting on the persist backlog", extra={
                "queued_books": persist_queue.queued_books(),
                "high_water": BACKLOG_HIGH_WATER,
            })
            waited = True
        await asyncio.sleep(0.5)


async def _drain_persist_queue(timeout: float) -> bool:
    """
    Waits for the persist queue to empty. Returns whether it actually did.

    Used both to make the per-page resume cursor honest -- persistence is
    fire-and-forget, so a page's fetches all completing is not the same as
    its writes landing, and the cursor must not claim a page whose books
    aren't in the database yet -- and once more at exit, where the same
    question decides whether the shutdown was clean or lossy.
    """
    started = time.monotonic()
    while persist_queue.queued_books() > 0:
        if time.monotonic() - started > timeout:
            return False
        logger.info("Refresh: draining the persist queue", extra={
            "queued_books": persist_queue.queued_books(),
        })
        await asyncio.sleep(2.0)
    return True


def _check_abort(run: _Run, sentinel: _ThrottleSentinel) -> None:
    """Every condition that ends the run rather than slowing it down."""
    if sentinel.throttled:
        run.abort(f"Audible returned {sentinel.throttled} throttled response(s)")
        return
    if sentinel.sustained_server_errors:
        run.abort(
            f"{len(sentinel.server_errors)} upstream 5xx within "
            f"{ABORT_5XX_WINDOW_SECONDS:.0f}s"
        )
        return
    recent = run.recent_failures
    if len(recent) >= ABORT_CHUNK_FAILURE_MIN:
        rate = sum(recent) / len(recent)
        if rate >= ABORT_CHUNK_FAILURE_RATE:
            run.abort(f"chunk failure rate {rate:.0%} over the last {len(recent)} chunks")


def _log_progress(run: _Run, gate: _Gate, ramp: _Ramp, remaining_books: int, mode: str) -> None:
    rate = run.chunks_done / run.elapsed if run.elapsed > 0 else 0.0
    books_per_second = run.books_refreshed / run.elapsed if run.elapsed > 0 else 0.0
    eta_seconds = remaining_books / books_per_second if books_per_second > 0 else 0.0
    logger.info("Refresh: progress", extra={
        "mode": mode,
        "pages": run.pages,
        "chunks_done": run.chunks_done,
        "chunks_failed": run.chunks_failed,
        "books_refreshed": run.books_refreshed,
        "books_not_found": run.books_not_found,
        "books_shed": run.books_shed,
        "concurrency": gate.limit,
        "ramp_frozen": ramp.frozen,
        "queued_books": persist_queue.queued_books(),
        "chunks_per_second": round(rate, 2),
        "elapsed_minutes": round(run.elapsed / 60, 1),
        "eta_minutes": round(eta_seconds / 60, 1),
    })


# ============================================================
# PROCESS LIMITS
# ============================================================

def _verify_dedicated_proxy() -> None:
    """
    Refuses to start unless the configured transport is a proxy whose
    hostname contains "refresh" -- protects the shared exit from
    _raise_process_limits' 48-wide ceiling. Reads the hosted LibexClient's
    own transport_summary() rather than AUDIBLE_PROXY_URL directly: the
    value app.services.audible actually validated and built the hosted
    client from, checked against its hostname only, since the real proxy
    value may carry embedded credentials and must never reach a log line or
    exception message. Logged before the SystemExit, since SystemExit alone
    never reaches the log handlers.

    Reached through the app.services.audible module object rather than a
    name bound into this module's own namespace at import -- a test fixture
    that swaps the hosted instance for a fresh one between tests replaces
    the attribute on that module, and a name captured here at import time
    would keep pointing at the instance that existed when this script was
    first imported instead of picking up the replacement.
    """
    summary = audible_service._hosted_client.transport_summary()
    host = summary.host or ""
    if summary.mode != "proxy" or "refresh" not in host:
        detail = f"host {host!r}" if summary.mode == "proxy" else summary.mode
        logger.error(
            "Refresh: refusing to start, AUDIBLE_PROXY_URL does not name "
            "a refresh-dedicated exit",
            extra={"proxy_host": host or "unset", "proxy_configured": summary.mode == "proxy"},
        )
        raise SystemExit(
            f"AUDIBLE_PROXY_URL ({detail}) does not name a "
            f"refresh-dedicated exit. Refusing to raise concurrency to "
            f"{CONCURRENCY_MAX} against what may be the shared production "
            "proxy -- point this at the dedicated refresh exit before starting."
        )


def _verify_backlog_headroom() -> None:
    """
    Refuses to start when BACKLOG_HIGH_WATER leaves no room to ever admit a
    chunk. At REFRESH_CONCURRENCY_MAX = 99 (unbounded above), the default
    derivation already consumes the whole backlog_capacity() in reserve,
    going negative past that -- and _wait_for_backlog would then block
    forever on a water mark it can never satisfy.

    Refuses rather than clamping with max(...): a clamp would leave the
    guard present but silently useless. Requires at least one full chunk of
    headroom, not merely a positive water mark.
    """
    if BACKLOG_HIGH_WATER < CHUNK_SIZE:
        reserve = (CONCURRENCY_MAX + 1) * CHUNK_SIZE
        raise SystemExit(
            f"BACKLOG_HIGH_WATER={BACKLOG_HIGH_WATER} leaves no room to ever "
            f"admit a chunk (backlog_capacity()={persist_queue.backlog_capacity()} "
            f"minus the derived (CONCURRENCY_MAX + 1) x CHUNK_SIZE reserve "
            f"({reserve}) at REFRESH_CONCURRENCY_MAX={CONCURRENCY_MAX}, unless "
            "REFRESH_BACKLOG_HIGH_WATER was set explicitly). The dispatcher "
            "would block forever waiting on a water mark it can never "
            "satisfy. Lower REFRESH_CONCURRENCY_MAX, or raise "
            "REFRESH_BACKLOG_HIGH_WATER explicitly and accept the reduced "
            "in-flight cushion, before starting."
        )


def _raise_process_limits() -> None:
    """
    Widens the two application limits that would otherwise cap this run
    below anything the ramp could reach -- in this process only, before
    anything has built a client, a semaphore or a session.

    Both are sized for the API process; neither constraint applies to a
    dedicated one-off container, so they're rebound here rather than made
    environment-driven in application code for a script that gets deleted
    after one night. The checks are the safety (explicit raises, so -O cannot strip
    them): the hosted LibexClient instance and the module-level semaphore are both built lazily on first
    use, so a later caller would otherwise silently get the old limits.

    AUDIBLE_CONCURRENCY_LIMIT is rebound on libex_core.audible._concurrency,
    the module that owns the semaphore and reads the limit when it builds
    it; rebinding the name client.py imported would change nothing the
    semaphore sees. _AUDIBLE_POOL_LIMITS stays on libex_core.audible.client,
    which still owns the pool. Both are module-level, read at use time
    rather than captured per instance, so rebinding them here reaches every
    LibexClient this process ever builds, hosted one included.

    The first check used to mean "no Audible client exists anywhere in this
    process" -- a single module-level client made that a whole-process fact.
    Now it means only "the one hosted instance this script knows about has
    not opened a live client yet": is_open is a property of that one
    instance, not a process-wide fact, so a second LibexClient built
    elsewhere in this same process would be invisible to this check. Nothing
    in this script builds a second one, so the guard still does its job here
    -- but the guarantee it gives has narrowed, and a reader relying on it
    for a broader claim would be relying on more than it now proves.
    """
    if audible_service._hosted_client.is_open:
        raise RuntimeError("Audible client already built")
    if audible_concurrency._audible_semaphore is not None:
        raise RuntimeError("Audible semaphore already built")
    if persist_queue._bg_write_semaphore is not None:
        raise RuntimeError("Persist semaphore already built")

    audible_concurrency.AUDIBLE_CONCURRENCY_LIMIT = CONCURRENCY_MAX
    audible_client._AUDIBLE_POOL_LIMITS = httpx.Limits(
        max_connections=CONCURRENCY_MAX,
        max_keepalive_connections=CONCURRENCY_MAX,
        keepalive_expiry=120.0,
    )
    persist_queue._BG_WRITE_CONCURRENCY_LIMIT = DB_WRITE_CONCURRENCY

    logger.info("Refresh: process limits set", extra={
        "audible_concurrency_ceiling": CONCURRENCY_MAX,
        "db_write_concurrency": DB_WRITE_CONCURRENCY,
    })


# ============================================================
# THE RUN
# ============================================================

async def _remaining_books(session: AsyncSession, cursor: Cursor | None, mode: str = MODE_ALL) -> int:
    walk = _WALKS[mode]
    if walk.distinct:
        pairs = _scope(select(walk.model.asin, walk.model.region).distinct(), mode, cursor).subquery()
        stmt = select(func.count()).select_from(pairs)
    else:
        stmt = _scope(select(func.count()).select_from(walk.model), mode, cursor)
    return int((await session.execute(stmt)).scalar_one())


async def _dry_run(cursor: Cursor | None, pages: int, mode: str = MODE_ALL) -> None:
    """
    Prints what the pass would do, without a single Audible call.

    Proves the two things most worth proving before spending an endpoint: that
    the page really does split by region, and that each region really is
    chunked separately at 50 (at 1 for the series walk).
    """
    walk = _WALKS[mode]
    chunk_size = walk.chunk_size
    _begin_run()
    async with AsyncSessionFactory() as session:
        total = await _remaining_books(session, cursor, mode)
        logger.info("Refresh dry run: corpus", extra={
            "mode": mode,
            "books_remaining": total,
            "cursor": format_cursor(cursor, walk),
            "page_size": PAGE_SIZE,
            "chunk_size": chunk_size,
        })
        for page_number in range(pages):
            rows = await _read_page(session, cursor, PAGE_SIZE, mode)
            if not rows:
                logger.info("Refresh dry run: end of corpus")
                return
            chunks = _chunks_for_page(rows, chunk_size)
            per_region: dict[str, int] = {}
            for region, asins in chunks:
                per_region[region] = per_region.get(region, 0) + len(asins)
            logger.info("Refresh dry run: page", extra={
                "page": page_number + 1,
                "rows": len(rows),
                "chunks": len(chunks),
                "regions": len(per_region),
                "books_per_region": per_region,
                "first_asin": rows[0][0],
                "last_asin": rows[-1][0],
            })
            cursor = rows[-1]
        logger.info(f"RESUME CURSOR: {format_cursor(cursor, walk)}")


async def _run(cursor: Cursor | None, mode: str = MODE_ALL) -> int:
    walk = _WALKS[mode]
    chunk_size = walk.chunk_size
    _begin_run()
    _verify_dedicated_proxy()
    _verify_backlog_headroom()
    _raise_process_limits()
    _install_audible_observer()

    sentinel = _ThrottleSentinel()
    logging.getLogger("libex").addHandler(sentinel)

    run = _Run(cursor)
    _install_persist_shed_observer(run)
    signal.signal(signal.SIGTERM, run.request_stop)
    signal.signal(signal.SIGINT, run.request_stop)

    gate = _Gate(CONCURRENCY_START)
    ramp = _Ramp(gate)

    async with AsyncSessionFactory() as session:
        remaining = await _remaining_books(session, cursor, mode)

    logger.info("Refresh: starting", extra={
        "mode": mode,
        "books_remaining": remaining,
        "resume_from": format_cursor(cursor, walk),
        "concurrency_start": CONCURRENCY_START,
        "concurrency_max": CONCURRENCY_MAX,
        "ramp_step": RAMP_STEP,
        "ramp_interval": RAMP_INTERVAL,
        "page_size": PAGE_SIZE,
        "proxy": audible_service._hosted_client.transport_summary().mode == "proxy",
    })

    inflight: set[asyncio.Task] = set()

    async def _dispatch(region: str, asins: list[str]) -> None:
        try:
            await _refresh_chunk(region, asins, run, ramp, walk)
        finally:
            await gate.release()

    try:
        while not run.stopping:
            async with AsyncSessionFactory() as session:
                rows = await _read_page(session, run.cursor, PAGE_SIZE, mode)
            if not rows:
                logger.info("Refresh: end of corpus reached")
                break

            page_end = rows[-1]
            chunks = _chunks_for_page(rows, chunk_size)
            logger.info("Refresh: page", extra={
                "mode": mode,
                "page": run.pages + 1,
                "rows": len(rows),
                "chunks": len(chunks),
                "regions": len({region for region, _ in chunks}),
            })

            for region, asins in chunks:
                if run.stopping:
                    break
                await _wait_for_backlog(run)
                if run.stopping:
                    break
                await gate.acquire()
                task = asyncio.create_task(_dispatch(region, asins))
                inflight.add(task)
                task.add_done_callback(inflight.discard)

                _check_abort(run, sentinel)
                if run.chunks_done and run.chunks_done % PROGRESS_EVERY == 0:
                    _log_progress(run, gate, ramp, remaining - run.books_refreshed, mode)

            # Every chunk of the page has to be dispatched, fetched, AND
            # persisted before the cursor moves. Awaiting `inflight` alone
            # only proves the fetches finished -- persistence runs in fire-
            # and-forget background tasks of its own, so the queue is drained
            # here too; advancing the cursor before either would checkpoint
            # past books this run never actually finished refreshing. If the
            # page's dispatch loop broke early on a stop request, or the
            # drain times out, the cursor stays at the previous page rather
            # than claim one that never fully landed -- a restart re-does at
            # most that one page.
            if inflight:
                await asyncio.gather(*list(inflight), return_exceptions=True)

            _check_abort(run, sentinel)
            if run.abort_reason:
                break

            page_dispatched = not run.stopping
            page_landed = page_dispatched and await _drain_persist_queue(DRAIN_TIMEOUT_SECONDS)

            if page_landed:
                run.pages += 1
                run.cursor = page_end
                logger.info(f"RESUME CURSOR: {format_cursor(run.cursor, walk)}")
            elif page_dispatched:
                # Every chunk fetched, but persistence didn't drain within
                # DRAIN_TIMEOUT_SECONDS -- not a blip this run can wait out
                # safely, since dispatching the next page on top of an
                # already-backed-up queue only makes it worse. Abort rather
                # than re-fetch the same page forever with the cursor pinned.
                run.abort("persist queue failed to drain within DRAIN_TIMEOUT_SECONDS")
                logger.warning("Refresh: page not confirmed complete, cursor held", extra={
                    "cursor": format_cursor(run.cursor, walk),
                })
            else:
                logger.info("Refresh: stop requested mid-page, cursor held at the previous boundary", extra={
                    "cursor": format_cursor(run.cursor, walk),
                })
    finally:
        if inflight:
            await asyncio.gather(*list(inflight), return_exceptions=True)

        # The persist queue is fire-and-forget: exiting here with tasks still
        # queued drops the writes this pass exists to make.
        drained = await _drain_persist_queue(DRAIN_TIMEOUT_SECONDS)

        await engine.dispose()
        logging.getLogger("libex").removeHandler(sentinel)

        if run.abort_reason:
            logger.error("Refresh: ABORTED", extra={"reason": run.abort_reason})
        if not drained:
            logger.error("Refresh: exiting with the persist queue still non-empty", extra={
                "queued_books": persist_queue.queued_books(),
            })
        if run.books_shed:
            logger.warning("Refresh: books were shed during persistence and were not repaired", extra={
                "books_shed": run.books_shed,
            })
        logger.info("Refresh: stopped", extra={
            "mode": mode,
            "pages": run.pages,
            "chunks_done": run.chunks_done,
            "chunks_failed": run.chunks_failed,
            "books_refreshed": run.books_refreshed,
            "books_not_found": run.books_not_found,
            "books_shed": run.books_shed,
            "throttled_responses": sentinel.throttled,
            "final_concurrency": gate.limit,
            "elapsed_minutes": round(run.elapsed / 60, 1),
            "clean_exit": (
                drained
                and run.abort_reason is None
                and run.books_shed == 0
                and run.chunks_failed == 0
            ),
        })
        logger.info(f"RESUME CURSOR: {format_cursor(run.cursor, walk)}")

    if run.abort_reason:
        return 1
    if run.books_shed or run.chunks_failed or not drained:
        return 2
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Re-fetch and rewrite every stored book, region by region."
    )
    parser.add_argument(
        "--resume-from",
        default=os.environ.get("REFRESH_RESUME_FROM") or None,
        help="ASIN:region to resume after (with the walk's own prefix for the "
        "series and author modes), as printed by the RESUME CURSOR line.",
    )
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument(
        "--missing-html",
        action="store_const", const=MODE_MISSING_HTML, dest="mode", default=MODE_ALL,
        help="Only books with a description or summary stored but no raw HTML.",
    )
    modes.add_argument(
        "--missing-preview",
        action="store_const", const=MODE_MISSING_PREVIEW, dest="mode",
        help="Only books whose is_preview_enabled is NULL; books Audible no "
        "longer returns stay NULL and are retried next run.",
    )
    modes.add_argument(
        "--series-missing-html",
        action="store_const", const=MODE_SERIES, dest="mode",
        help="Walk series with a description but no description_html instead of books.",
    )
    modes.add_argument(
        "--series-missing-profile",
        action="store_const", const=MODE_SERIES_PROFILE, dest="mode",
        help="Walk series never fetched for their own record (profile_checked_at NULL).",
    )
    modes.add_argument(
        "--authors-missing-profile",
        action="store_const", const=MODE_AUTHORS_PROFILE, dest="mode",
        help=f"Walk author (asin, region) pairs never fetched or last fetched over "
        f"{AUTHOR_RECHECK_DAYS} days ago.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print the paging and per-region chunking plan. Calls nothing.",
    )
    parser.add_argument(
        "--dry-run-pages",
        type=int,
        default=2,
        help="How many pages --dry-run plans before stopping.",
    )
    args = parser.parse_args()

    # get_logger only fetches the logger. Without this the handlers are never
    # attached and a standalone script emits nothing at all.
    setup_logging()

    # Parsed here, not as the argparse type: which cursor shape is valid
    # depends on the mode, and a wrong-mode cursor must stop the run before it
    # touches anything.
    cursor = None
    if args.resume_from:
        try:
            cursor = parse_cursor(args.resume_from, _WALKS[args.mode])
        except ValueError as e:
            parser.error(str(e))

    if args.dry_run:
        asyncio.run(_dry_run(cursor, args.dry_run_pages, args.mode))
        return

    # 0: clean. 1: aborted (throttled, sustained 5xx, or chunk failure rate).
    # 2: finished without aborting but did not land everything it claimed --
    # a shed batch, or a persist drain that timed out. Distinct from 1 so a
    # supervisor can tell "stopped for its own protection" apart from
    # "finished, but check the log for what didn't make it."
    exit_code = asyncio.run(_run(cursor, args.mode))
    if exit_code:
        raise SystemExit(exit_code)


if __name__ == "__main__":
    main()
