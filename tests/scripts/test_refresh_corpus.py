"""
Corpus refresh: dispatcher, ramp, and abort-condition tests.

refresh_corpus.py runs once, unattended, against the whole book corpus
(1,137,198 rows at the time this was written) with nobody watching it live --
a silent bug in how it groups work, paces itself, or decides to stop is not
caught by a human noticing something looks wrong, it is caught by the corpus
being wrong afterwards or the run never stopping. Scoped to what is pure and
therefore actually testable without a live Audible/Postgres pair: the region
grouping a bad chunk would 404 against, the gate a stuck limit would never
recover from, the ramp's own climb/retreat arithmetic, and the abort
conditions that are the only thing standing between a degraded exit IP and a
run that keeps hammering it. The dispatcher loop itself (_run/_dry_run), the
persist-queue drain, and the signal-handling wiring are operational glue
around this logic, not the content of it, and are left to a live run to
prove -- covering them here would mean re-implementing get_books_by_asins,
persist_queue and a testcontainers Postgres session as fakes, which is
exactly the "three nested mocks" shape that means the thing under test is
too coupled to unit test honestly.

Also covers containment: _verify_dedicated_proxy refusing to start -- logged
as well as raised -- against anything but this script's own dedicated exit,
mirroring scripts/backfill_chapters.py's own tests for the same function.
"""

# Standard library
import asyncio
import logging
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch

# Third party
import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

# Local
from libex_core.exceptions import AudibleAPIException, NotFoundException
from libex_core.storage.models import Author, Series
from libex_core.storage.store import LocalStore
from tests.scripts.conftest import set_hosted_transport
from scripts.refresh_corpus import (
    _Gate,
    _RegionSignal,
    _Ramp,
    _Run,
    _ThrottleSentinel,
    _check_abort,
    _chunks_for_page,
    _read_page,
    _verify_dedicated_proxy,
    format_cursor,
    parse_cursor,
)
import scripts.refresh_corpus as refresh_corpus


# ============================================================
# _chunks_for_page — THE DISPATCHER
# ============================================================

def test_chunks_for_page_groups_by_region():
    """A chunk mixing regions would 404 most of what it asked for -- the
    grouping is not a convenience, it is what makes a chunk fetchable at all."""
    rows = [("B0US00001", "us"), ("B0UK00001", "uk"), ("B0US00002", "us")]

    chunks = _chunks_for_page(rows, size=50)

    assert {region for region, _ in chunks} == {"us", "uk"}
    for region, asins in chunks:
        assert all(a.startswith(f"B0{region.upper()}") for a in asins)


def test_chunks_for_page_splits_a_region_past_the_chunk_size():
    """One region's page is itself sliced at `size`, so a region with more
    rows on a page than the chunk size still produces fetchable chunks."""
    rows = [(f"B0US{i:05d}", "us") for i in range(5)]

    chunks = _chunks_for_page(rows, size=2)

    assert [len(asins) for _, asins in chunks] == [2, 2, 1]
    assert [a for _, asins in chunks for a in asins] == [r[0] for r in rows]


def test_chunks_for_page_collapses_duplicate_asins_within_a_region():
    """get_books_by_asins already dedupes internally -- doing it here too
    keeps the chunk count (and so the progress/rate accounting built on it)
    honest rather than counting the same ASIN twice."""
    rows = [("B0US00001", "us"), ("B0US00001", "us"), ("B0US00002", "us")]

    chunks = _chunks_for_page(rows, size=50)

    assert chunks == [("us", ["B0US00001", "B0US00002"])]


def test_chunks_for_page_orders_regions_deterministically():
    """Region order is sorted rather than page-arrival order, so two runs
    over the same page produce the same chunk sequence and log lines are
    comparable across restarts."""
    rows = [("B0UK00001", "uk"), ("B0AU00001", "au"), ("B0US00001", "us")]

    chunks = _chunks_for_page(rows, size=50)

    assert [region for region, _ in chunks] == ["au", "uk", "us"]


def test_chunks_for_page_empty_page_produces_no_chunks():
    """The exhausted-corpus case: an empty page must not produce an empty
    chunk, which the fan-out would then dispatch as a zero-ASIN fetch."""
    assert _chunks_for_page([], size=50) == []


# ============================================================
# _Gate — THE CONCURRENCY LIMIT THAT CAN SHRINK
# ============================================================

@pytest.mark.asyncio
async def test_gate_admits_up_to_the_limit():
    gate = _Gate(limit=2)
    await gate.acquire()
    await gate.acquire()
    assert gate.limit == 2


@pytest.mark.asyncio
async def test_gate_blocks_past_the_limit_until_a_release():
    """A third acquire past a limit of two must wait, not run -- this is the
    entire reason a Semaphore was replaced: the limit has to bind acquires
    made before a step-down too, not just ones made after it."""
    gate = _Gate(limit=1)
    await gate.acquire()

    third_ran = False

    async def _third():
        nonlocal third_ran
        await gate.acquire()
        third_ran = True

    task = asyncio.create_task(_third())
    await asyncio.sleep(0)
    assert third_ran is False

    await gate.release()
    await asyncio.sleep(0)
    assert third_ran is True
    task.cancel()


@pytest.mark.asyncio
async def test_gate_step_down_does_not_cancel_work_already_in_flight():
    """A step-down must take effect as tasks finish, not by revoking a permit
    already granted -- asyncio has no way to force a running task to stop,
    and set_limit must not pretend otherwise."""
    gate = _Gate(limit=2)
    await gate.acquire()
    await gate.acquire()

    await gate.set_limit(1)

    assert gate.limit == 1  # already-granted permits are unaffected


@pytest.mark.asyncio
async def test_gate_step_down_blocks_the_next_acquire_until_enough_release():
    """The new, lower limit binds the NEXT acquire: with two active against a
    limit stepped down to one, a third acquire must wait for two releases,
    not one."""
    gate = _Gate(limit=2)
    await gate.acquire()
    await gate.acquire()
    await gate.set_limit(1)

    admitted = False

    async def _waiter():
        nonlocal admitted
        await gate.acquire()
        admitted = True

    task = asyncio.create_task(_waiter())
    await asyncio.sleep(0)
    await gate.release()
    await asyncio.sleep(0)
    assert admitted is False  # one release still leaves 1 active >= limit 1

    await gate.release()
    await asyncio.sleep(0)
    assert admitted is True
    task.cancel()


# ============================================================
# _RegionSignal.p95 — THE LATENCY WINDOW
# ============================================================

def test_region_signal_p95_is_none_before_the_window_fills():
    """A region with too little traffic to fill its window must contribute to
    neither a step-up nor a step-down decision -- reporting a p95 on a
    half-full window would let one slow sample look like sustained
    degradation, or one lucky one look like sustained health."""
    signal = _RegionSignal()
    for _ in range(5):
        signal.latencies.append(0.1)

    assert len(signal.latencies) < signal.latencies.maxlen
    assert signal.p95() is None


def test_region_signal_p95_reports_the_95th_percentile_once_full():
    signal = _RegionSignal()
    window = signal.latencies.maxlen
    for i in range(window):
        signal.latencies.append(float(i))  # 0..window-1, evenly spaced

    p95 = signal.p95()

    ordered = list(range(window))
    expected = ordered[min(window - 1, int(window * 0.95))]
    assert p95 == expected


# ============================================================
# _Ramp — CLIMBS ON EVIDENCE, RETREATS ON ONE BAD REGION
# ============================================================

async def _fill_window(ramp, region, value, count=None):
    """Feeds `count` (default: a full window) clean samples of `value` for a
    region so its p95/best_p95 are established deterministically."""
    window = _RegionSignal().latencies.maxlen
    for _ in range(count or window):
        await ramp.record(region, value, failed=False)


@pytest.mark.asyncio
async def test_ramp_steps_up_only_once_every_warm_region_is_clean_together():
    """A step-up requires every region with a full window to be
    independently clean for RAMP_INTERVAL chunks AT THE SAME TIME. Filling
    the window itself already contributes LATENCY_WINDOW clean records to the
    streak (record() bumps clean_streak on every clean sample, not only once
    the window is full), so the boundary this pins is at RAMP_INTERVAL total
    clean records, not RAMP_INTERVAL on top of a full window."""
    gate = _Gate(limit=refresh_corpus.CONCURRENCY_START)
    ramp = _Ramp(gate)

    window = _RegionSignal().latencies.maxlen
    await _fill_window(ramp, "us", 0.1)
    await _fill_window(ramp, "uk", 0.1)
    assert ramp._regions["us"].clean_streak == window

    interval = refresh_corpus.RAMP_INTERVAL
    remaining_to_one_short = (interval - 1) - window
    for _ in range(remaining_to_one_short):
        await ramp.record("us", 0.1, failed=False)
        await ramp.record("uk", 0.1, failed=False)
    assert ramp._regions["us"].clean_streak == interval - 1
    assert gate.limit == refresh_corpus.CONCURRENCY_START  # not yet: one short

    await ramp.record("us", 0.1, failed=False)
    await ramp.record("uk", 0.1, failed=False)
    assert gate.limit > refresh_corpus.CONCURRENCY_START


@pytest.mark.asyncio
async def test_ramp_one_lagging_region_holds_back_a_warm_ones_climb():
    """The joint condition is the whole point: a region whose clean streak
    resets (it just reported one slower-than-usual sample, not enough to
    trip a step-down on its own) must hold the shared gate back even though
    another region has been clean for RAMP_INTERVAL chunks straight."""
    gate = _Gate(limit=refresh_corpus.CONCURRENCY_START)
    ramp = _Ramp(gate)
    window = _RegionSignal().latencies.maxlen
    interval = refresh_corpus.RAMP_INTERVAL

    await _fill_window(ramp, "us", 0.1)
    await _fill_window(ramp, "uk", 0.1)
    for _ in range(interval - window):
        await ramp.record("us", 0.1, failed=False)
    # "uk" lags a single step behind "us"
    for _ in range(interval - window - 1):
        await ramp.record("uk", 0.1, failed=False)

    assert ramp._regions["us"].clean_streak >= interval
    assert ramp._regions["uk"].clean_streak < interval
    assert gate.limit == refresh_corpus.CONCURRENCY_START  # held back by "uk"


@pytest.mark.asyncio
async def test_ramp_steps_down_on_one_degraded_region_and_freezes_the_climb():
    """One region past DEGRADE_P95_RATIO relative to its own best is enough
    to step the shared gate down and freeze further climbing for the rest of
    the run -- every region shares the same VPN exit, so one region's
    trouble is evidence about the shared ceiling, not just about itself."""
    gate = _Gate(limit=refresh_corpus.CONCURRENCY_START + refresh_corpus.RAMP_STEP)
    ramp = _Ramp(gate)
    # Past DEGRADE_WARMUP_SAMPLES before degrading, so this exercises a
    # settled baseline rather than first-window jitter -- the warmup
    # deliberately ignores the latter, which is a separate test.
    for _ in range(refresh_corpus.DEGRADE_WARMUP_SAMPLES):
        await ramp.record("us", 0.1, failed=False)
    starting_limit = gate.limit

    degraded = 0.1 * refresh_corpus.DEGRADE_P95_RATIO + 1.0
    await _fill_window(ramp, "us", degraded)

    assert gate.limit < starting_limit
    assert ramp.frozen is True


@pytest.mark.asyncio
async def test_ramp_a_failure_resets_the_clean_streak_without_touching_the_gate():
    """A single failed chunk must cost that region its clean streak (so a
    step-up needs a fresh run of successes) without itself moving the gate --
    only sustained latency degradation, not one failure, triggers a
    step-down."""
    gate = _Gate(limit=refresh_corpus.CONCURRENCY_START)
    ramp = _Ramp(gate)
    await _fill_window(ramp, "us", 0.1, count=5)

    await ramp.record("us", elapsed=None, failed=True)

    assert ramp._regions["us"].clean_streak == 0
    assert gate.limit == refresh_corpus.CONCURRENCY_START


# ============================================================
# _check_abort — THE CONDITIONS THAT STOP THE RUN
# ============================================================

def _sentinel_with_throttle(count):
    sentinel = _ThrottleSentinel()
    sentinel.throttled = count
    return sentinel


@pytest.mark.asyncio
async def test_check_abort_stops_on_any_throttled_response():
    """A single absorbed 429 is the earliest possible warning that the exit
    IP is in trouble -- this must not wait for a second one."""
    run = _Run(cursor=None)
    sentinel = _sentinel_with_throttle(1)

    _check_abort(run, sentinel)

    assert run.stopping is True
    assert run.abort_reason is not None and "throttled" in run.abort_reason


@pytest.mark.asyncio
async def test_check_abort_does_not_stop_with_no_throttle_and_a_clean_history():
    run = _Run(cursor=None)
    sentinel = _ThrottleSentinel()

    _check_abort(run, sentinel)

    assert run.stopping is False
    assert run.abort_reason is None


def test_check_abort_stops_on_chunk_failure_rate_at_the_threshold():
    """The rate check only engages once ABORT_CHUNK_FAILURE_MIN samples exist
    -- fewer than that and a run of early bad luck could trip it on noise
    rather than a real trend."""
    run = _Run(cursor=None)
    sentinel = _ThrottleSentinel()
    minimum = refresh_corpus.ABORT_CHUNK_FAILURE_MIN
    rate = refresh_corpus.ABORT_CHUNK_FAILURE_RATE
    failing = int(minimum * rate)
    for _ in range(failing):
        run.recent_failures.append(True)
    for _ in range(minimum - failing):
        run.recent_failures.append(False)

    _check_abort(run, sentinel)

    assert run.stopping is True
    assert "failure rate" in run.abort_reason


def test_check_abort_does_not_stop_below_the_minimum_sample_count():
    """Failing every one of a handful of chunks must not abort the run before
    ABORT_CHUNK_FAILURE_MIN samples exist to judge a rate from."""
    run = _Run(cursor=None)
    sentinel = _ThrottleSentinel()
    minimum = refresh_corpus.ABORT_CHUNK_FAILURE_MIN
    for _ in range(minimum - 1):
        run.recent_failures.append(True)

    _check_abort(run, sentinel)

    assert run.stopping is False


def test_check_abort_reports_only_the_first_reason():
    """abort() is called once per condition-check cycle at most in practice,
    but the guard itself must still keep the first reason if it is ever
    called twice -- the exit line should name the actual trigger, not
    whatever happened to run last."""
    run = _Run(cursor=None)
    run.abort("first reason")

    run.abort("second reason")

    assert run.abort_reason == "first reason"


@pytest.mark.asyncio
async def test_the_ramp_does_not_freeze_on_first_window_jitter():
    """A degrade signal from a region that has barely been sampled must not
    freeze the ramp for the rest of the run.

    Measured on the first live pass: the ramp froze at the opening rung 1.3
    minutes in against a perfectly healthy exit. best_p95 takes any new
    minimum, so the first full window sets the bar, and the samples that
    tripped it were 1104ms against a 469ms best -- 2.35x, past the ratio, on
    ordinary jitter. The freeze is permanent, so that run spent its whole life
    at CONCURRENCY_START for no reason.

    Feeds a fast baseline and then a spike, both inside the warmup, and
    asserts the ramp is still live."""
    gate = _Gate(limit=refresh_corpus.CONCURRENCY_START)
    ramp = _Ramp(gate)

    window = refresh_corpus.LATENCY_WINDOW
    for _ in range(window):
        await ramp.record("us", 0.469, failed=False)
    # A spike well past the ratio, still inside the warmup.
    for _ in range(window):
        await ramp.record("us", 1.104, failed=False)

    assert ramp.frozen is False, "froze on jitter before it had a settled baseline"
    assert gate.limit == refresh_corpus.CONCURRENCY_START


# ============================================================
# _install_audible_observer -- PROVES A CALL IS ACTUALLY RECORDED
#
# Every downstream guard in this script (the ramp's latency step-down, the
# 5xx abort, the chunk-failure abort) reads `record is not None` off the
# per-chunk ContextVar this wrapper populates. If the wrapper stopped being
# installed, or stopped writing into the record it's handed, the run would
# lose its own latency and failure signal silently -- nothing here raises
# on that, it just stops slowing down or aborting when it should. Proving
# installation happened is not enough; this proves a call is recorded.
# ============================================================

@pytest.mark.asyncio
async def test_install_audible_observer_records_a_successful_call(monkeypatch):
    async def _fake_audible_get(region, path, params=None, extra_headers=None):
        return {"ok": True}

    monkeypatch.setattr(refresh_corpus.books_service, "audible_get", _fake_audible_get)
    refresh_corpus._install_audible_observer()

    record: dict = {}
    token = refresh_corpus._chunk_observation.set(record)
    try:
        result = await refresh_corpus.books_service.audible_get("us", "/1.0/catalog/products")
    finally:
        refresh_corpus._chunk_observation.reset(token)

    assert result == {"ok": True}
    assert record["failed"] is False
    assert isinstance(record["elapsed"], float)


@pytest.mark.asyncio
async def test_install_audible_observer_records_a_failed_call(monkeypatch):
    """The exception path is what the ramp's failure signal and the
    chunk-failure abort both depend on -- a wrapper that only recorded the
    success branch would leave every real fetch failure invisible to
    _refresh_chunk's own observer read."""
    async def _fake_audible_get(region, path, params=None, extra_headers=None):
        raise RuntimeError("Audible unavailable")

    monkeypatch.setattr(refresh_corpus.books_service, "audible_get", _fake_audible_get)
    refresh_corpus._install_audible_observer()

    record: dict = {}
    token = refresh_corpus._chunk_observation.set(record)
    try:
        with pytest.raises(RuntimeError):
            await refresh_corpus.books_service.audible_get("us", "/1.0/catalog/products")
    finally:
        refresh_corpus._chunk_observation.reset(token)

    assert record["failed"] is True
    assert record["error_type"] == "RuntimeError"
    assert isinstance(record["elapsed"], float)


@pytest.mark.asyncio
async def test_install_audible_observer_is_a_noop_when_no_record_is_current():
    """Outside of _refresh_chunk's own ContextVar.set() window (the default,
    None), the wrapper must still forward the call and its result/exception
    unchanged -- it observes, it never gates."""
    async def _fake_audible_get(region, path, params=None, extra_headers=None):
        return {"ok": True}

    with patch.object(refresh_corpus.books_service, "audible_get", _fake_audible_get):
        refresh_corpus._install_audible_observer()
        assert refresh_corpus._chunk_observation.get() is None
        result = await refresh_corpus.books_service.audible_get("us", "/1.0/catalog/products")

    assert result == {"ok": True}


# ============================================================
# _verify_dedicated_proxy -- containment: refuse to egress from the host
#
# _verify_dedicated_proxy reads app.services.audible._hosted_client's own
# transport_summary(), never AUDIBLE_PROXY_URL directly -- the hosted
# instance is built exactly once, at app.services.audible's own import time,
# so a test exercising this guard has to install a LibexClient of its own as
# that name (set_hosted_transport, tests/scripts/conftest.py) to put a
# particular transport in place. restore_audible_transport snapshots and
# restores the original instance around every test below, by identity, so
# none of them leak their configured state into a test that runs after
# them. There is no "unconfigured" state to exercise separately from
# "direct" anymore -- a LibexClient always has a concrete direct-or-proxy
# transport the moment it is constructed, so the case below (a blank proxy,
# allow_direct_egress=True) is the only way this guard is ever reached
# without a proxy.
# ============================================================

def test_verify_dedicated_proxy_refuses_on_configured_direct_egress(restore_audible_transport):
    """None (and, by LibexClient's own contract, "") both configure direct
    egress when allow_direct_egress=True is passed alongside them --
    httpx.AsyncClient would get proxy=None and this script's traffic would
    egress direct from the container, the production host's own address.
    Must refuse."""
    set_hosted_transport(None, allow_direct_egress=True)
    with pytest.raises(SystemExit, match="direct"):
        _verify_dedicated_proxy()


def test_verify_dedicated_proxy_refuses_when_the_configured_host_does_not_qualify(restore_audible_transport):
    """A hostname naming some OTHER exit -- the shared production proxy, or
    backfill_chapters's own dedicated one -- must fail exactly like a direct
    egress. This is what stops a copy-pasted backfill exit from being
    reused here."""
    set_hosted_transport("http://libex-backfill-vpn:8888")
    with pytest.raises(SystemExit, match="libex-backfill-vpn"):
        _verify_dedicated_proxy()


def test_verify_dedicated_proxy_failure_never_names_credentials(restore_audible_transport):
    """The failure message names the hostname only, proving a credentialed
    but wrongly-named value can't leak into the SystemExit text either."""
    set_hosted_transport(
        "http://opsuser:s3cr3t-token@libex-backfill-vpn:8888"
    )
    with pytest.raises(SystemExit) as exc_info:
        _verify_dedicated_proxy()
    assert "s3cr3t-token" not in str(exc_info.value)
    assert "opsuser" not in str(exc_info.value)


def test_verify_dedicated_proxy_passes_when_a_refresh_named_proxy_is_configured(restore_audible_transport):
    set_hosted_transport("http://libex-refresh-vpn:8888")
    _verify_dedicated_proxy()  # must not raise


def test_verify_dedicated_proxy_logs_error_before_raising_on_direct_egress(
    restore_audible_transport, caplog,
):
    """SystemExit alone never reaches the libex logger -- it propagates
    straight out of the process, so unattended it would survive only as
    stderr text. The refusal must also land as a structured ERROR record
    (rotating file handler, Axiom) before the raise, not instead of it."""
    set_hosted_transport(None, allow_direct_egress=True)
    with caplog.at_level(logging.ERROR, logger="libex"):
        with pytest.raises(SystemExit):
            _verify_dedicated_proxy()

    error_records = [r for r in caplog.records if r.levelno == logging.ERROR]
    assert len(error_records) == 1
    record = error_records[0]
    assert "AUDIBLE_PROXY_URL" in record.getMessage()
    assert record.proxy_host == "unset"
    assert record.proxy_configured is False


def test_verify_dedicated_proxy_logs_error_with_hostname_when_wrongly_named(
    restore_audible_transport, caplog,
):
    """A wrongly-named but set value logs proxy_configured=True and the
    actual (safe) hostname it resolved to -- distinct from the direct-egress
    case, and still never the raw, possibly-credentialed value."""
    set_hosted_transport(
        "http://opsuser:s3cr3t-token@libex-backfill-vpn:8888"
    )
    with caplog.at_level(logging.ERROR, logger="libex"):
        with pytest.raises(SystemExit):
            _verify_dedicated_proxy()

    error_records = [r for r in caplog.records if r.levelno == logging.ERROR]
    assert len(error_records) == 1
    record = error_records[0]
    assert record.proxy_host == "libex-backfill-vpn"
    assert record.proxy_configured is True
    full_text = record.getMessage() + " ".join(
        str(v) for v in vars(record).values() if isinstance(v, str)
    )
    assert "s3cr3t-token" not in full_text
    assert "opsuser" not in full_text


def test_verify_dedicated_proxy_logs_nothing_at_error_when_correctly_named(
    restore_audible_transport, caplog,
):
    """The success path must not also emit the refusal record -- proves the
    logger.error call is gated on the same condition as the raise, not
    unconditional."""
    set_hosted_transport("http://libex-refresh-vpn:8888")
    with caplog.at_level(logging.ERROR, logger="libex"):
        _verify_dedicated_proxy()
    assert [r for r in caplog.records if r.levelno == logging.ERROR] == []


# ============================================================
# _raise_process_limits — THE RAISE MUST REACH THE LIVE SEMAPHORE
# ============================================================

def test_raise_process_limits_reaches_the_semaphore_the_walk_uses(monkeypatch):
    from libex_core.audible import _concurrency
    from app.services.db import persist_queue

    monkeypatch.setattr(_concurrency, "AUDIBLE_CONCURRENCY_LIMIT", 10)
    monkeypatch.setattr(_concurrency, "_audible_semaphore", None)
    monkeypatch.setattr(_concurrency, "_audible_semaphore_loop", None)
    monkeypatch.setattr(persist_queue, "_bg_write_semaphore", None)
    monkeypatch.setattr(persist_queue, "_BG_WRITE_CONCURRENCY_LIMIT", persist_queue._BG_WRITE_CONCURRENCY_LIMIT)
    monkeypatch.setattr(refresh_corpus.audible_client, "_AUDIBLE_POOL_LIMITS", refresh_corpus.audible_client._AUDIBLE_POOL_LIMITS)

    refresh_corpus._raise_process_limits()

    async def build():
        return _concurrency._get_audible_semaphore()

    semaphore = asyncio.run(build())
    assert semaphore._value == refresh_corpus.CONCURRENCY_MAX
    assert refresh_corpus.CONCURRENCY_MAX > 10


def test_raise_process_limits_refuses_when_the_semaphore_is_already_built(monkeypatch):
    from libex_core.audible import _concurrency

    monkeypatch.setattr(_concurrency, "_audible_semaphore", asyncio.Semaphore(1))

    with pytest.raises(RuntimeError, match="Audible semaphore already built"):
        refresh_corpus._raise_process_limits()


# ============================================================
# Resume cursor -- books are keyed (asin, region)
# ============================================================

def test_cursor_round_trips_through_its_log_text():
    assert parse_cursor(format_cursor(("B0US00001", "uk"))) == ("B0US00001", "uk")
    assert format_cursor(None) == "(start)"


@pytest.mark.parametrize("text", ["B0US00001", "B0US00001:", ":us", "B0US00001:xx", "(start)", ""])
def test_a_cursor_without_a_valid_region_is_refused_not_guessed(text):
    """A bare ASIN is what an old log line holds. Reinterpreting it under any
    region would silently skip or repeat rows of an hours-long run."""
    with pytest.raises(ValueError):
        parse_cursor(text)


def test_the_resume_flag_rejects_a_bare_asin_loudly():
    with pytest.raises(ValueError):
        parse_cursor("B0US00001")
    with pytest.raises(ValueError):
        parse_cursor("B0US00001", refresh_corpus._WALKS[refresh_corpus.MODE_SERIES])


@pytest.mark.asyncio
async def test_read_page_keysets_on_the_composite_primary_key():
    from sqlalchemy.dialects import postgresql

    result = MagicMock()
    result.all = MagicMock(return_value=[])
    session = AsyncMock()
    session.execute = AsyncMock(return_value=result)

    await _read_page(session, ("B0US00001", "uk"), 10)

    sql = str(session.execute.call_args.args[0].compile(dialect=postgresql.dialect()))
    assert "ORDER BY books.asin, books.region" in sql
    assert "(books.asin, books.region) > (%(param_1)s, %(param_2)s)" in sql


@pytest.mark.asyncio
async def test_remaining_books_counts_past_the_pair_not_the_asin():
    from sqlalchemy.dialects import postgresql

    result = MagicMock()
    result.scalar_one = MagicMock(return_value=3)
    session = AsyncMock()
    session.execute = AsyncMock(return_value=result)

    assert await refresh_corpus._remaining_books(session, ("B0US00001", "de")) == 3

    sql = str(session.execute.call_args.args[0].compile(dialect=postgresql.dialect()))
    assert "(books.asin, books.region) > " in sql


def test_chunks_keep_the_same_asin_in_every_region_it_is_stored_under():
    """Dedupe is per region: the same asin in two regions is two fetches."""
    chunks = _chunks_for_page([("B0SAME001", "us"), ("B0SAME001", "uk")], size=50)
    assert sorted(chunks) == [("uk", ["B0SAME001"]), ("us", ["B0SAME001"])]


# ============================================================
# Failed chunks: named in the log, and they stop the run counting as clean
# ============================================================

@pytest.mark.asyncio
async def test_a_failed_chunk_warning_names_its_first_and_last_asin(caplog):
    run = _Run(None)
    ramp = MagicMock()
    ramp.record = AsyncMock()

    async def _boom(*args, **kwargs):
        raise RuntimeError("db down")

    session_cm = MagicMock()
    session_cm.__aenter__ = AsyncMock(return_value=MagicMock())
    session_cm.__aexit__ = AsyncMock(return_value=False)
    with patch.object(refresh_corpus, "AsyncSessionFactory", return_value=session_cm), \
         patch.object(refresh_corpus.books_service, "get_books_by_asins", _boom), \
         caplog.at_level(logging.WARNING, logger="libex"):
        await refresh_corpus._refresh_chunk("us", ["B000000001", "B000000002", "B000000003"], run, ramp)

    record = next(r for r in caplog.records if r.getMessage() == "Refresh: chunk failed")
    assert record.first_asin == "B000000001"
    assert record.last_asin == "B000000003"
    assert run.chunks_failed == 1


@pytest.mark.asyncio
async def test_a_chunk_the_fetch_reports_as_failed_names_its_asins_and_error_type(caplog):
    """get_books_by_asins falls back to stored rows and returns normally, so the
    failure only shows in the observation it fills in."""
    run = _Run(None)
    ramp = MagicMock()
    ramp.record = AsyncMock()

    async def _fell_back(asins, region, session, use_cache=True):
        refresh_corpus._chunk_observation.get().update(failed=True, error_type="AudibleAPIException")
        return [MagicMock()]

    session_cm = MagicMock()
    session_cm.__aenter__ = AsyncMock(return_value=MagicMock())
    session_cm.__aexit__ = AsyncMock(return_value=False)
    with patch.object(refresh_corpus, "AsyncSessionFactory", return_value=session_cm), \
         patch.object(refresh_corpus.books_service, "get_books_by_asins", _fell_back), \
         caplog.at_level(logging.WARNING, logger="libex"):
        await refresh_corpus._refresh_chunk("us", ["B000000001", "B000000002", "B000000003"], run, ramp)

    record = next(r for r in caplog.records if r.getMessage() == "Refresh: chunk failed")
    assert record.first_asin == "B000000001"
    assert record.last_asin == "B000000003"
    assert record.error_type == "AudibleAPIException"
    assert run.chunks_failed == 1
    assert run.books_refreshed == 0


@pytest.mark.asyncio
async def test_a_run_with_a_failed_chunk_exits_2_and_is_not_clean(caplog):
    async def _failing_chunk(region, asins, run, ramp, walk=None):
        run.chunks_done += 1
        run.chunks_failed += 1

    pages = iter([[("B000000001", "us")], []])

    async def _read(session, cursor, size, mode):
        return next(pages)

    session_cm = MagicMock()
    session_cm.__aenter__ = AsyncMock(return_value=MagicMock())
    session_cm.__aexit__ = AsyncMock(return_value=False)
    with patch.object(refresh_corpus, "_verify_dedicated_proxy"), \
         patch.object(refresh_corpus, "_verify_backlog_headroom"), \
         patch.object(refresh_corpus, "_raise_process_limits"), \
         patch.object(refresh_corpus, "_install_audible_observer"), \
         patch.object(refresh_corpus, "_install_persist_shed_observer"), \
         patch.object(refresh_corpus.signal, "signal"), \
         patch.object(refresh_corpus, "AsyncSessionFactory", return_value=session_cm), \
         patch.object(refresh_corpus, "_remaining_books", AsyncMock(return_value=1)), \
         patch.object(refresh_corpus, "_read_page", _read), \
         patch.object(refresh_corpus, "_refresh_chunk", _failing_chunk), \
         patch.object(refresh_corpus, "_wait_for_backlog", AsyncMock()), \
         patch.object(refresh_corpus, "_drain_persist_queue", AsyncMock(return_value=True)), \
         patch.object(refresh_corpus, "engine", MagicMock(dispose=AsyncMock())), \
         caplog.at_level(logging.INFO, logger="libex"):
        code = await refresh_corpus._run(None)

    stopped = next(r for r in caplog.records if r.getMessage() == "Refresh: stopped")
    assert code == 2
    assert stopped.clean_exit is False
    assert stopped.chunks_failed == 1


# ============================================================
# Modes: --missing-html and --series-missing-html
# ============================================================

def _stored_books():
    """Rows chosen so each side of the missing-HTML predicate is the only
    reason one of them is selected, and each excluded shape is present."""
    from datetime import datetime, timezone
    from libex_core.storage.models import Book

    stamp = datetime(2026, 1, 1, tzinfo=timezone.utc)

    def book(asin, region="us", **kw):
        return Book(
            asin=asin, region=region, title="T", created_at=stamp, updated_at=stamp,
            explicit=False, whisper_sync=False, has_pdf=False, is_listenable=True,
            is_buyable=True, is_vvab=False, **kw,
        )

    return [
        book("B0DESCONLY", description="d"),                                   # selected: description side
        book("B0SUMONLY1", summary="s"),                                       # selected: summary side
        book("B0BOTHMISS", description="d", summary="s"),                      # selected
        book("B0FILLED01", description="d", summary="s",
             description_html="<p>d</p>", summary_html="<p>s</p>"),            # excluded
        book("B0HALFFILL", description="d", summary="s",
             description_html="<p>d</p>"),                                     # selected: summary still missing
        book("B0NOTEXT01"),                                                    # excluded: nothing to twin
        book("B0EMPTYHTM", description="d", description_html=""),             # excluded: answered, empty
        book("B0DESCONLY", region="uk", description="d"),                      # selected: same asin, other region
    ]


def _stored_series():
    from datetime import datetime, timezone
    from libex_core.storage.models import Series

    stamp = datetime(2026, 1, 1, tzinfo=timezone.utc)

    def series(asin, region="us", **kw):
        return Series(asin=asin, region=region, title="S", created_at=stamp, updated_at=stamp, **kw)

    return [
        series("B0SERMISS1", description="d"),                                 # selected
        series("B0SERFILL1", description="d", description_html="<p>d</p>"),    # excluded
        series("B0SERNONE1"),                                                  # excluded: no description
        series("B0SERMISS2", region="de", description="d"),                    # selected
    ]


@pytest.fixture
async def seeded(tmp_path):
    url = f"sqlite+aiosqlite:///{tmp_path / 'refresh.db'}"
    store = LocalStore(url)
    await store.upgrade()
    await store.close()
    engine = create_async_engine(url)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as session:
        session.add_all(_stored_books() + _stored_series())
        await session.commit()
    async with factory() as session:
        yield session
    await engine.dispose()


MISSING_BOOKS = [("B0BOTHMISS", "us"), ("B0DESCONLY", "uk"), ("B0DESCONLY", "us"),
                 ("B0HALFFILL", "us"), ("B0SUMONLY1", "us")]
ALL_BOOKS = sorted((b.asin, b.region) for b in _stored_books())
MISSING_SERIES = [("B0SERMISS1", "us"), ("B0SERMISS2", "de")]


async def _walk(session, mode, size):
    """Every page of a walk, following the cursor the way _run does."""
    pages, cursor = [], None
    while True:
        rows = await _read_page(session, cursor, size, mode)
        if not rows:
            return pages
        pages.append(rows)
        cursor = rows[-1]


async def test_a_missing_html_page_holds_only_rows_missing_html(seeded):
    rows = await _read_page(seeded, None, 100, refresh_corpus.MODE_MISSING_HTML)
    assert rows == MISSING_BOOKS
    for filled in ("B0FILLED01", "B0NOTEXT01", "B0EMPTYHTM"):
        assert filled not in {asin for asin, _ in rows}


async def test_the_default_walk_still_returns_every_book(seeded):
    assert await _read_page(seeded, None, 100) == ALL_BOOKS
    assert await _read_page(seeded, None, 100, refresh_corpus.MODE_ALL) == ALL_BOOKS


async def test_a_filtered_walk_continues_across_a_page_boundary_without_skip_or_repeat(seeded):
    pages = await _walk(seeded, refresh_corpus.MODE_MISSING_HTML, 2)
    assert [len(p) for p in pages] == [2, 2, 1]
    assert [row for page in pages for row in page] == MISSING_BOOKS


async def test_the_cursor_is_applied_inside_the_filter(seeded):
    # B0DESCONLY:us is selected, B0FILLED01 is not: the page after the first
    # keeps filtering, it does not fall back to the plain keyset.
    rows = await _read_page(seeded, ("B0DESCONLY", "us"), 100, refresh_corpus.MODE_MISSING_HTML)
    assert rows == [("B0HALFFILL", "us"), ("B0SUMONLY1", "us")]


async def test_the_remaining_count_matches_the_predicate_and_the_cursor(seeded):
    assert await refresh_corpus._remaining_books(seeded, None, refresh_corpus.MODE_MISSING_HTML) == len(MISSING_BOOKS)
    assert await refresh_corpus._remaining_books(
        seeded, ("B0DESCONLY", "us"), refresh_corpus.MODE_MISSING_HTML) == 2
    assert await refresh_corpus._remaining_books(seeded, None) == len(ALL_BOOKS)


async def test_the_series_walk_reads_the_series_table_and_filters_it(seeded):
    rows = await _read_page(seeded, None, 100, refresh_corpus.MODE_SERIES)
    assert rows == MISSING_SERIES
    assert await refresh_corpus._remaining_books(seeded, None, refresh_corpus.MODE_SERIES) == 2
    assert await refresh_corpus._remaining_books(
        seeded, ("B0SERMISS1", "us"), refresh_corpus.MODE_SERIES) == 1
    pages = await _walk(seeded, refresh_corpus.MODE_SERIES, 1)
    assert [row for page in pages for row in page] == MISSING_SERIES


@pytest.mark.parametrize("keep, drop", [
    ("description.is_not(None) & Book.description_html.is_(None)", "summary"),
    ("summary.is_not(None) & Book.summary_html.is_(None)", "description"),
])
def test_each_side_of_the_missing_html_predicate_selects_on_its_own(keep, drop):
    from sqlalchemy.dialects import postgresql

    sql = str(refresh_corpus._books_missing_html().compile(dialect=postgresql.dialect()))
    assert f"books.{drop} IS NOT NULL AND books.{drop}_html IS NULL" in sql
    assert " OR " in sql


@pytest.mark.asyncio
async def test_a_series_chunk_fetches_one_series_uncached_and_counts_it():
    run = _Run(None)
    ramp = MagicMock()
    ramp.record = AsyncMock()
    fetched = AsyncMock(return_value={"asin": "B0SERMISS1"})
    books = AsyncMock()

    session = MagicMock()
    session_cm = MagicMock()
    session_cm.__aenter__ = AsyncMock(return_value=session)
    session_cm.__aexit__ = AsyncMock(return_value=False)
    with patch.object(refresh_corpus, "AsyncSessionFactory", return_value=session_cm), \
         patch.object(refresh_corpus.series_service, "get_series", fetched), \
         patch.object(refresh_corpus.books_service, "get_books_by_asins", books):
        await refresh_corpus._refresh_chunk("us", ["B0SERMISS1"], run, ramp, refresh_corpus._WALKS[refresh_corpus.MODE_SERIES])

    fetched.assert_awaited_once_with("B0SERMISS1", "us", session, use_cache=False)
    books.assert_not_called()
    assert run.books_refreshed == 1 and run.chunks_failed == 0


@pytest.mark.asyncio
async def test_a_book_chunk_still_goes_through_get_books_by_asins_not_the_series_fetch():
    run = _Run(None)
    ramp = MagicMock()
    ramp.record = AsyncMock()
    series = AsyncMock()
    books = AsyncMock(return_value=[MagicMock(), MagicMock()])

    session_cm = MagicMock()
    session_cm.__aenter__ = AsyncMock(return_value=MagicMock())
    session_cm.__aexit__ = AsyncMock(return_value=False)
    with patch.object(refresh_corpus, "AsyncSessionFactory", return_value=session_cm), \
         patch.object(refresh_corpus.series_service, "get_series", series), \
         patch.object(refresh_corpus.books_service, "get_books_by_asins", books):
        await refresh_corpus._refresh_chunk("us", ["B0A000001", "B0A000002"], run, ramp)

    series.assert_not_called()
    assert books.await_args.kwargs == {"use_cache": False}
    assert run.books_refreshed == 2


@pytest.mark.asyncio
async def test_a_failed_series_fetch_is_a_failed_chunk_not_a_refresh():
    run = _Run(None)
    ramp = MagicMock()
    ramp.record = AsyncMock()

    session_cm = MagicMock()
    session_cm.__aenter__ = AsyncMock(return_value=MagicMock())
    session_cm.__aexit__ = AsyncMock(return_value=False)
    with patch.object(refresh_corpus, "AsyncSessionFactory", return_value=session_cm), \
         patch.object(refresh_corpus.series_service, "get_series", AsyncMock(side_effect=RuntimeError("down"))):
        await refresh_corpus._refresh_chunk("us", ["B0SERMISS1"], run, ramp, refresh_corpus._WALKS[refresh_corpus.MODE_SERIES])

    assert run.chunks_failed == 1 and run.books_refreshed == 0


async def _series_chunk_with(exc, caplog):
    run = _Run(None)
    ramp = MagicMock()
    ramp.record = AsyncMock()
    session_cm = MagicMock()
    session_cm.__aenter__ = AsyncMock(return_value=MagicMock())
    session_cm.__aexit__ = AsyncMock(return_value=False)
    with patch.object(refresh_corpus, "AsyncSessionFactory", return_value=session_cm), \
         patch.object(refresh_corpus.series_service, "get_series", AsyncMock(side_effect=exc)), \
         caplog.at_level(logging.DEBUG, logger="libex"):
        await refresh_corpus._refresh_chunk("de", ["B0SERMISS1"], run, ramp, refresh_corpus._WALKS[refresh_corpus.MODE_SERIES])
    return run


@pytest.mark.asyncio
async def test_a_series_the_fetch_reports_not_found_is_counted_not_failed(caplog):
    run = await _series_chunk_with(NotFoundException("gone"), caplog)

    assert run.books_not_found == 1
    assert run.chunks_failed == 0 and run.books_refreshed == 0
    assert list(run.recent_failures) == [False]
    record = next(r for r in caplog.records if r.getMessage() == "Refresh: series not found")
    assert record.levelno == logging.DEBUG
    assert record.region == "de" and record.asin == "B0SERMISS1"
    assert not any(r.getMessage() == "Refresh: chunk failed" for r in caplog.records)


@pytest.mark.asyncio
async def test_a_transient_series_error_fails_the_chunk_and_is_not_a_not_found(caplog):
    run = await _series_chunk_with(AudibleAPIException("503"), caplog)

    assert run.chunks_failed == 1
    assert run.books_not_found == 0 and run.books_refreshed == 0
    assert list(run.recent_failures) == [True]
    assert not any(r.getMessage() == "Refresh: series not found" for r in caplog.records)


@pytest.mark.asyncio
async def test_the_observer_wraps_the_series_fetch_as_well_as_the_books_fetch(monkeypatch):
    async def _fake(region, path, params=None, extra_headers=None):
        raise RuntimeError("Audible unavailable")

    monkeypatch.setattr(refresh_corpus.books_service, "audible_get", _fake)
    monkeypatch.setattr(refresh_corpus.series_service, "audible_get", _fake)
    monkeypatch.setattr(refresh_corpus.authors_service, "audible_get", _fake)
    refresh_corpus._install_audible_observer()

    record: dict = {}
    token = refresh_corpus._chunk_observation.set(record)
    try:
        with pytest.raises(RuntimeError):
            await refresh_corpus.series_service.audible_get("us", "/1.0/catalog/products/B0SERMISS1")
    finally:
        refresh_corpus._chunk_observation.reset(token)

    assert record["failed"] is True and record["error_type"] == "RuntimeError"


def test_a_series_cursor_round_trips_and_carries_its_prefix():
    text = format_cursor(("B0SERMISS1", "de"), refresh_corpus._WALKS[refresh_corpus.MODE_SERIES])
    assert text == "series:B0SERMISS1:de"
    assert parse_cursor(text, refresh_corpus._WALKS[refresh_corpus.MODE_SERIES]) == ("B0SERMISS1", "de")
    assert format_cursor(None, refresh_corpus._WALKS[refresh_corpus.MODE_SERIES]) == "(start)"


@pytest.mark.parametrize("text", ["B0SERMISS1:de", "B0SERMISS1", "series:B0SERMISS1", "series::de", "series:B0SERMISS1:xx", ""])
def test_the_series_walk_refuses_a_cursor_that_is_not_its_own(text):
    with pytest.raises(ValueError):
        parse_cursor(text, refresh_corpus._WALKS[refresh_corpus.MODE_SERIES])


def test_the_books_walks_refuse_a_series_cursor():
    with pytest.raises(ValueError):
        parse_cursor("series:B0SERMISS1:de")


async def _run_main(monkeypatch, *argv):
    """Runs main() with the work stubbed out; returns what it would have run."""
    import sys

    ran = {}

    def fake_run(coro_or_none):
        return 0

    monkeypatch.setattr(sys, "argv", ["refresh_corpus.py", *argv])
    monkeypatch.delenv("REFRESH_RESUME_FROM", raising=False)
    monkeypatch.setattr(refresh_corpus, "setup_logging", lambda: None)
    monkeypatch.setattr(refresh_corpus, "_run", lambda cursor, mode=None: ran.update(run=(cursor, mode)) or "run")
    monkeypatch.setattr(refresh_corpus, "_dry_run", lambda cursor, pages, mode=None: ran.update(dry=(cursor, pages, mode)) or "dry")
    monkeypatch.setattr(refresh_corpus.asyncio, "run", fake_run)
    refresh_corpus.main()
    return ran


async def test_main_hands_the_mode_and_a_parsed_cursor_to_the_run(monkeypatch):
    assert await _run_main(monkeypatch) == {"run": (None, refresh_corpus.MODE_ALL)}
    assert await _run_main(monkeypatch, "--missing-html", "--resume-from", "B0A000001:uk") == {
        "run": (("B0A000001", "uk"), refresh_corpus.MODE_MISSING_HTML)}
    assert await _run_main(monkeypatch, "--series-missing-html", "--resume-from", "series:B0A000001:uk") == {
        "run": (("B0A000001", "uk"), refresh_corpus.MODE_SERIES)}
    assert await _run_main(monkeypatch, "--series-missing-html", "--dry-run") == {
        "dry": (None, 2, refresh_corpus.MODE_SERIES)}


@pytest.mark.parametrize("argv", [
    ("--series-missing-html", "--resume-from", "B0A000001:uk"),
    ("--missing-html", "--resume-from", "series:B0A000001:uk"),
    ("--resume-from", "series:B0A000001:uk"),
    ("--series-missing-html", "--resume-from", "B0A000001"),
    ("--missing-html", "--resume-from", "B0A000001"),
])
async def test_main_refuses_a_cursor_from_the_other_walk_before_running_anything(monkeypatch, argv):
    with pytest.raises(SystemExit) as stopped:
        await _run_main(monkeypatch, *argv)
    assert stopped.value.code == 2


async def test_the_two_mode_flags_are_mutually_exclusive(monkeypatch):
    with pytest.raises(SystemExit) as stopped:
        await _run_main(monkeypatch, "--missing-html", "--series-missing-html")
    assert stopped.value.code == 2


@pytest.mark.asyncio
async def test_a_series_run_walks_in_chunks_of_one_and_logs_a_series_cursor(caplog):
    chunks, modes = [], []
    pages = iter([[("B0SERMISS1", "us"), ("B0SERMISS2", "de"), ("B0SERMISS3", "us")], []])

    async def _chunk(region, asins, run, ramp, walk=None):
        chunks.append((region, list(asins), walk is refresh_corpus._WALKS[refresh_corpus.MODE_SERIES]))
        run.chunks_done += 1
        run.books_refreshed += len(asins)

    async def _read(session, cursor, size, mode):
        modes.append(mode)
        return next(pages)

    session_cm = MagicMock()
    session_cm.__aenter__ = AsyncMock(return_value=MagicMock())
    session_cm.__aexit__ = AsyncMock(return_value=False)
    with patch.object(refresh_corpus, "_verify_dedicated_proxy"), \
         patch.object(refresh_corpus, "_verify_backlog_headroom"), \
         patch.object(refresh_corpus, "_raise_process_limits"), \
         patch.object(refresh_corpus, "_install_audible_observer"), \
         patch.object(refresh_corpus, "_install_persist_shed_observer"), \
         patch.object(refresh_corpus.signal, "signal"), \
         patch.object(refresh_corpus, "AsyncSessionFactory", return_value=session_cm), \
         patch.object(refresh_corpus, "_remaining_books", AsyncMock(return_value=3)), \
         patch.object(refresh_corpus, "_read_page", _read), \
         patch.object(refresh_corpus, "_refresh_chunk", _chunk), \
         patch.object(refresh_corpus, "_wait_for_backlog", AsyncMock()), \
         patch.object(refresh_corpus, "_drain_persist_queue", AsyncMock(return_value=True)), \
         patch.object(refresh_corpus, "engine", MagicMock(dispose=AsyncMock())), \
         caplog.at_level(logging.INFO, logger="libex"):
        code = await refresh_corpus._run(None, refresh_corpus.MODE_SERIES)

    assert code == 0
    assert sorted(chunks) == [("de", ["B0SERMISS2"], True), ("us", ["B0SERMISS1"], True), ("us", ["B0SERMISS3"], True)]
    assert set(modes) == {refresh_corpus.MODE_SERIES}
    assert "RESUME CURSOR: series:B0SERMISS3:us" in [r.getMessage() for r in caplog.records]


# ============================================================
# Modes: --series-missing-profile and --authors-missing-profile
# ============================================================

SERIES_PROFILE = refresh_corpus._WALKS[refresh_corpus.MODE_SERIES_PROFILE]
AUTHORS_PROFILE = refresh_corpus._WALKS[refresh_corpus.MODE_AUTHORS_PROFILE]


def _profile_rows():
    now = datetime.now(timezone.utc)
    stamp = datetime(2026, 1, 1, tzinfo=timezone.utc)

    def series(asin, region="us", **kw):
        return Series(asin=asin, region=region, title="S", created_at=stamp, updated_at=stamp, **kw)

    def author(asin, name, region="us", days=None):
        checked = None if days is None else now - timedelta(days=days)
        return Author(asin=asin, name=name, region=region, profile_checked_at=checked,
                      created_at=stamp, updated_at=stamp)

    return [
        series("B0SERNULL1"),                                  # selected
        series("B0SERNULL2", region="de"),                     # selected
        series("B0SERDONE1", profile_checked_at=now),          # excluded: stamped
        author("B0AUTHNEW1", "Never Fetched"),                 # due: no stamp
        author("B0AUTHTWIN", "Twin One"),                      # due, shares its pair with the next row
        author("B0AUTHTWIN", "Twin Two"),
        author("B0AUTHTWIN", "Twin One", region="de"),         # a different pair, same asin
        author("B0AUTHAGE9", "Fresh Enough", days=29),         # not due: inside the window
        author("B0AUTHAGE1", "Stale Enough", days=31),         # due: past the window
        author("B0AUTHSIB1", "Sibling Fresh", region="uk", days=1),
        author("B0AUTHSIB1", "Sibling Unstamped", region="uk"),  # due: a row of the pair is unstamped
        author("B0AUTHSIB1", "Sibling Old", region="uk", days=40),  # due: and one is stale
        Author(asin=None, name="No Asin", region="us", created_at=stamp, updated_at=stamp),
    ]


AUTHORS_DUE = [("B0AUTHAGE1", "us"), ("B0AUTHNEW1", "us"), ("B0AUTHSIB1", "uk"),
               ("B0AUTHTWIN", "de"), ("B0AUTHTWIN", "us")]
SERIES_UNFETCHED = [("B0SERNULL1", "us"), ("B0SERNULL2", "de")]


@pytest.fixture
async def profiles(tmp_path):
    url = f"sqlite+aiosqlite:///{tmp_path / 'profiles.db'}"
    store = LocalStore(url)
    await store.upgrade()
    await store.close()
    engine = create_async_engine(url)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as session:
        session.add_all(_profile_rows())
        await session.commit()
    async with factory() as session:
        yield session
    await engine.dispose()


async def test_the_series_profile_walk_holds_only_series_never_fetched(profiles):
    mode = refresh_corpus.MODE_SERIES_PROFILE
    assert await _read_page(profiles, None, 100, mode) == SERIES_UNFETCHED
    assert await refresh_corpus._remaining_books(profiles, None, mode) == 2
    assert await refresh_corpus._remaining_books(profiles, ("B0SERNULL1", "us"), mode) == 1
    pages = await _walk(profiles, mode, 1)
    assert [row for page in pages for row in page] == SERIES_UNFETCHED


@pytest.mark.parametrize("size", [1, 2, 3, 100])
async def test_the_authors_walk_yields_each_due_pair_once_across_any_page_boundary(profiles, size):
    pages = await _walk(profiles, refresh_corpus.MODE_AUTHORS_PROFILE, size)
    assert [row for page in pages for row in page] == AUTHORS_DUE


async def test_the_authors_walk_applies_the_window_and_the_asin_filter(profiles):
    rows = await _read_page(profiles, None, 100, refresh_corpus.MODE_AUTHORS_PROFILE)
    asins = [r[0] for r in rows]
    assert "B0AUTHAGE9" not in asins       # 29 days: skipped
    assert "B0AUTHAGE1" in asins           # 31 days: refreshed
    assert None not in asins               # no asin: never walked
    # Rows of a pair are the writer's to stamp together; the walk lists the pair once.
    assert asins.count("B0AUTHSIB1") == 1 and asins.count("B0AUTHTWIN") == 2


async def test_the_authors_remaining_count_is_pairs_not_rows_and_respects_the_cursor(profiles):
    mode = refresh_corpus.MODE_AUTHORS_PROFILE
    assert await refresh_corpus._remaining_books(profiles, None, mode) == len(AUTHORS_DUE)
    assert await refresh_corpus._remaining_books(profiles, ("B0AUTHNEW1", "us"), mode) == 3
    assert await _read_page(profiles, ("B0AUTHNEW1", "us"), 100, mode) == AUTHORS_DUE[2:]


async def test_each_run_takes_its_author_cutoff_from_its_own_start(profiles):
    mode = refresh_corpus.MODE_AUTHORS_PROFILE
    base = datetime.now(timezone.utc)
    try:
        refresh_corpus._begin_run(base)
        assert ("B0AUTHAGE9", "us") not in await _read_page(profiles, None, 100, mode)
        refresh_corpus._begin_run(base + timedelta(days=5))  # 29-day row is now 34 days old
        assert ("B0AUTHAGE9", "us") in await _read_page(profiles, None, 100, mode)
    finally:
        refresh_corpus._run_started = None


def test_the_recheck_window_is_thirty_days():
    assert refresh_corpus.AUTHOR_RECHECK_DAYS == 30


@pytest.mark.parametrize("mode, prefix", [
    (refresh_corpus.MODE_SERIES_PROFILE, "series-profile:"),
    (refresh_corpus.MODE_AUTHORS_PROFILE, "authors-profile:"),
])
def test_each_profile_walk_has_its_own_cursor_that_round_trips_and_nothing_else_reads(mode, prefix):
    walk = refresh_corpus._WALKS[mode]
    text = format_cursor(("B0AUTHNEW1", "uk"), walk)
    assert text == f"{prefix}B0AUTHNEW1:uk"
    assert parse_cursor(text, walk) == ("B0AUTHNEW1", "uk")
    for other in (refresh_corpus._WALKS[m] for m in refresh_corpus._WALKS if refresh_corpus._WALKS[m] is not walk):
        with pytest.raises(ValueError):
            parse_cursor(text, other)
    for bad in ("B0AUTHNEW1:uk", f"{prefix}B0AUTHNEW1", f"{prefix}B0AUTHNEW1:xx", f"{prefix}:uk", ""):
        with pytest.raises(ValueError):
            parse_cursor(bad, walk)


def test_the_other_walks_refuse_the_profile_cursors():
    for text in ("series-profile:B0A000001:uk", "authors-profile:B0A000001:uk"):
        with pytest.raises(ValueError):
            parse_cursor(text)
        with pytest.raises(ValueError):
            parse_cursor(text, refresh_corpus._WALKS[refresh_corpus.MODE_SERIES])


async def test_main_hands_each_profile_mode_its_cursor(monkeypatch):
    assert await _run_main(monkeypatch, "--series-missing-profile", "--resume-from", "series-profile:B0A000001:uk") == {
        "run": (("B0A000001", "uk"), refresh_corpus.MODE_SERIES_PROFILE)}
    assert await _run_main(monkeypatch, "--authors-missing-profile", "--dry-run") == {
        "dry": (None, 2, refresh_corpus.MODE_AUTHORS_PROFILE)}
    with pytest.raises(SystemExit) as stopped:
        await _run_main(monkeypatch, "--authors-missing-profile", "--resume-from", "series-profile:B0A000001:uk")
    assert stopped.value.code == 2
    with pytest.raises(SystemExit) as stopped:
        await _run_main(monkeypatch, "--authors-missing-profile", "--series-missing-profile")
    assert stopped.value.code == 2


def test_every_walk_names_the_module_its_fetch_resolves_audible_get_through():
    assert SERIES_PROFILE.service_module is refresh_corpus.series_service
    assert AUTHORS_PROFILE.service_module is refresh_corpus.authors_service
    assert callable(refresh_corpus.authors_service.get_author)


def _session_cm():
    cm = MagicMock()
    cm.__aenter__ = AsyncMock(return_value=MagicMock())
    cm.__aexit__ = AsyncMock(return_value=False)
    return cm


async def _author_chunk(monkeypatch, audible_get, stored, stamp=None):
    """One authors-walk chunk through the real get_author, with the observer
    installed over a stand-in audible_get. Returns the run and the persist spy.
    stamp stands in for the walk's not-found stamping write."""
    walk = AUTHORS_PROFILE if stamp is None else replace(AUTHORS_PROFILE, stamp_not_found=stamp)
    spy = MagicMock()
    monkeypatch.setattr(refresh_corpus.books_service, "audible_get", audible_get)
    monkeypatch.setattr(refresh_corpus.series_service, "audible_get", audible_get)
    monkeypatch.setattr(refresh_corpus.authors_service, "audible_get", audible_get)
    monkeypatch.setattr(refresh_corpus.authors_service, "persist_author_background", spy)
    monkeypatch.setattr(refresh_corpus.authors_service, "get_author_from_db", AsyncMock(return_value=stored))
    refresh_corpus._install_audible_observer()

    run = _Run(None)
    ramp = MagicMock()
    ramp.record = AsyncMock()
    with patch.object(refresh_corpus, "AsyncSessionFactory", return_value=_session_cm()):
        await refresh_corpus._refresh_chunk("us", ["B0AUTHNEW1"], run, ramp, walk)
    return run, spy


async def test_an_outage_answered_from_the_db_is_a_failed_chunk_and_never_stamps(monkeypatch):
    async def down(region, path, params=None, extra_headers=None):
        raise AudibleAPIException("503")

    stamp = AsyncMock(return_value=True)
    run, spy = await _author_chunk(monkeypatch, down, {"asin": "B0AUTHNEW1", "name": "Stored"}, stamp)

    stamp.assert_not_called()
    assert run.chunks_failed == 1
    assert run.books_refreshed == 0
    spy.assert_not_called()


async def test_a_confirmed_author_fetch_counts_and_hands_the_profile_to_the_stamping_write(monkeypatch):
    async def answer(region, path, params=None, extra_headers=None):
        return {"contributor": {"name": "Brandon Sanderson", "bio": "<p>bio</p>"}}

    run, spy = await _author_chunk(monkeypatch, answer, None)

    assert run.chunks_failed == 0 and run.books_refreshed == 1
    data = spy.call_args.args[0]
    assert data["asin"] == "B0AUTHNEW1" and data["region"] == "us"
    assert spy.call_args.kwargs == {"confirm": True}


async def test_an_author_audible_does_not_have_is_counted_and_stamped(monkeypatch):
    stamp = AsyncMock(return_value=True)

    async def gone(region, path, params=None, extra_headers=None):
        raise NotFoundException("404")

    run, spy = await _author_chunk(monkeypatch, gone, None, stamp)

    assert run.books_not_found == 1
    assert run.chunks_failed == 0 and run.books_refreshed == 0
    spy.assert_not_called()
    stamp.assert_awaited_once()
    assert stamp.await_args.args[1:] == ("B0AUTHNEW1", "us")


async def test_an_authors_chunk_fetches_one_pair_uncached():
    run = _Run(None)
    ramp = MagicMock()
    ramp.record = AsyncMock()
    fetched = AsyncMock(return_value={"asin": "B0AUTHNEW1"})
    cm = _session_cm()
    with patch.object(refresh_corpus, "AsyncSessionFactory", return_value=cm), \
         patch.object(refresh_corpus.authors_service, "get_author", fetched):
        await refresh_corpus._refresh_chunk("jp", ["B0AUTHNEW1"], run, ramp, AUTHORS_PROFILE)

    fetched.assert_awaited_once_with("B0AUTHNEW1", "jp", await cm.__aenter__(), use_cache=False)
    assert run.books_refreshed == 1


async def test_the_dry_run_counts_pairs_for_the_authors_walk(profiles, caplog):
    @asynccontextmanager
    async def factory():
        yield profiles

    with patch.object(refresh_corpus, "AsyncSessionFactory", factory), \
         caplog.at_level(logging.INFO, logger="libex"):
        await refresh_corpus._dry_run(None, 1, refresh_corpus.MODE_AUTHORS_PROFILE)

    corpus = next(r for r in caplog.records if r.getMessage() == "Refresh dry run: corpus")
    assert corpus.books_remaining == len(AUTHORS_DUE) and corpus.chunk_size == 1
    assert corpus.mode == refresh_corpus.MODE_AUTHORS_PROFILE
    page = next(r for r in caplog.records if r.getMessage() == "Refresh dry run: page")
    assert page.rows == len(AUTHORS_DUE) and page.chunks == len(AUTHORS_DUE)
    assert "RESUME CURSOR: authors-profile:B0AUTHTWIN:us" in [r.getMessage() for r in caplog.records]


async def test_a_failed_not_found_stamp_is_a_failed_chunk_not_a_not_found(monkeypatch, caplog):
    async def gone(region, path, params=None, extra_headers=None):
        raise NotFoundException("404")

    stamp = AsyncMock(return_value=False)
    with caplog.at_level(logging.WARNING, logger="libex"):
        run, _ = await _author_chunk(monkeypatch, gone, None, stamp)

    assert run.chunks_failed == 1 and run.books_not_found == 0
    assert list(run.recent_failures) == [True]
    assert any(r.getMessage() == "Refresh: not-found stamp failed" for r in caplog.records)


@pytest.mark.parametrize("mode, writer_name, stamps", [
    (refresh_corpus.MODE_SERIES_PROFILE, "stamp_series_profile_checked", True),
    (refresh_corpus.MODE_SERIES, "stamp_series_profile_checked", False),
])
async def test_a_series_not_found_is_stamped_only_by_the_profile_walk(mode, writer_name, stamps):
    stamp = AsyncMock(return_value=True)
    walk = refresh_corpus._WALKS[mode]
    if stamps:
        walk = replace(walk, stamp_not_found=stamp)
    run = _Run(None)
    ramp = MagicMock()
    ramp.record = AsyncMock()
    with patch.object(refresh_corpus, "AsyncSessionFactory", side_effect=lambda: _session_cm()), \
         patch.object(refresh_corpus.series_service, "get_series", AsyncMock(side_effect=NotFoundException("gone"))):
        await refresh_corpus._refresh_chunk("de", ["B0SERNULL2"], run, ramp, walk)

    assert run.books_not_found == 1 and run.chunks_failed == 0
    assert stamp.await_count == int(stamps)
    if stamps:
        assert stamp.await_args.args[1:] == ("B0SERNULL2", "de")


async def test_a_series_outage_never_stamps(monkeypatch):
    stamp = AsyncMock(return_value=True)
    run = _Run(None)
    ramp = MagicMock()
    ramp.record = AsyncMock()
    with patch.object(refresh_corpus, "AsyncSessionFactory", side_effect=lambda: _session_cm()), \
         patch.object(refresh_corpus.series_service, "get_series", AsyncMock(side_effect=AudibleAPIException("503"))):
        await refresh_corpus._refresh_chunk("de", ["B0SERNULL2"], run, ramp, replace(SERIES_PROFILE, stamp_not_found=stamp))

    stamp.assert_not_called()
    assert run.chunks_failed == 1


# ============================================================
# Mode: --missing-preview
# ============================================================

PREVIEW_WALK = refresh_corpus._WALKS[refresh_corpus.MODE_MISSING_PREVIEW]
PREVIEW_NULL = [("B0PREVNUL1", "de"), ("B0PREVNUL1", "us"), ("B0PREVNUL2", "us")]


def _preview_book(asin, region, flag):
    from libex_core.storage.models import Book

    stamp = datetime(2026, 1, 1, tzinfo=timezone.utc)
    return Book(
        asin=asin, region=region, title="T", created_at=stamp, updated_at=stamp,
        explicit=False, whisper_sync=False, has_pdf=False, is_listenable=True,
        is_buyable=True, is_vvab=False, is_preview_enabled=flag,
    )


@pytest.fixture
async def previews(tmp_path):
    url = f"sqlite+aiosqlite:///{tmp_path / 'previews.db'}"
    store = LocalStore(url)
    await store.upgrade()
    await store.close()
    engine = create_async_engine(url)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    books = [_preview_book(*row) for row in [
        ("B0PREVNUL1", "us", None), ("B0PREVNUL1", "de", None), ("B0PREVNUL2", "us", None),
        ("B0PREVTRUE", "us", True), ("B0PREVFALS", "us", False),
    ]]
    async with factory() as session:
        session.add_all(books)
        await session.commit()
    async with factory() as session:
        yield session
    await engine.dispose()


async def test_the_preview_walk_holds_only_null_rows_and_never_a_stored_false(previews):
    mode = refresh_corpus.MODE_MISSING_PREVIEW
    rows = await _read_page(previews, None, 100, mode)
    assert rows == PREVIEW_NULL
    assert ("B0PREVFALS", "us") not in rows and ("B0PREVTRUE", "us") not in rows
    pages = await _walk(previews, mode, 1)
    assert [row for page in pages for row in page] == PREVIEW_NULL
    assert await _read_page(previews, ("B0PREVNUL1", "us"), 100, mode) == [("B0PREVNUL2", "us")]


async def test_the_preview_dry_run_counts_only_null_rows(previews, caplog):
    @asynccontextmanager
    async def factory():
        yield previews

    with patch.object(refresh_corpus, "AsyncSessionFactory", factory), \
         caplog.at_level(logging.INFO, logger="libex"):
        await refresh_corpus._dry_run(None, 1, refresh_corpus.MODE_MISSING_PREVIEW)

    corpus = next(r for r in caplog.records if r.getMessage() == "Refresh dry run: corpus")
    assert corpus.books_remaining == len(PREVIEW_NULL) and corpus.chunk_size == refresh_corpus.CHUNK_SIZE
    assert corpus.mode == refresh_corpus.MODE_MISSING_PREVIEW
    assert "RESUME CURSOR: preview:B0PREVNUL2:us" in [r.getMessage() for r in caplog.records]


def test_the_preview_walk_fetches_books_uncached_in_full_chunks():
    assert PREVIEW_WALK.fetch is refresh_corpus._fetch_books_chunk
    assert PREVIEW_WALK.service_module is refresh_corpus.books_service
    assert PREVIEW_WALK.chunk_size == refresh_corpus.CHUNK_SIZE == 50


def test_the_preview_cursor_round_trips_and_every_other_walk_refuses_it():
    text = format_cursor(("B0PREVNUL1", "uk"), PREVIEW_WALK)
    assert text == "preview:B0PREVNUL1:uk"
    assert parse_cursor(text, PREVIEW_WALK) == ("B0PREVNUL1", "uk")
    for walk in (w for w in refresh_corpus._WALKS.values() if w is not PREVIEW_WALK):
        with pytest.raises(ValueError):
            parse_cursor(text, walk)
    # Nor does it read a plain books cursor, a bare asin, or a bad region.
    for bad in ("B0PREVNUL1:uk", "preview:B0PREVNUL1", "preview:B0PREVNUL1:xx", "series:B0PREVNUL1:uk", ""):
        with pytest.raises(ValueError):
            parse_cursor(bad, PREVIEW_WALK)


async def test_main_wires_the_preview_mode_and_refuses_foreign_cursors(monkeypatch):
    assert await _run_main(monkeypatch, "--missing-preview", "--resume-from", "preview:B0A000001:uk") == {
        "run": (("B0A000001", "uk"), refresh_corpus.MODE_MISSING_PREVIEW)}
    assert await _run_main(monkeypatch, "--missing-preview", "--dry-run") == {
        "dry": (None, 2, refresh_corpus.MODE_MISSING_PREVIEW)}
    for argv in (
        ("--missing-preview", "--resume-from", "B0A000001:uk"),
        ("--missing-html", "--resume-from", "preview:B0A000001:uk"),
        ("--resume-from", "preview:B0A000001:uk"),
        ("--missing-preview", "--missing-html"),
        ("--missing-preview", "--authors-missing-profile"),
    ):
        with pytest.raises(SystemExit) as stopped:
            await _run_main(monkeypatch, *argv)
        assert stopped.value.code == 2
