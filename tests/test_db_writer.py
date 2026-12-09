"""
DB writer service unit tests.
Tests upsert_author null-asin upgrade logic and race condition handling.
All DB interactions are mocked — we test our logic not SQLAlchemy.
"""

# Standard library
import asyncio
import logging
import re
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

# Third party
import pytest
from sqlalchemy import String, select
from sqlalchemy.dialects import postgresql
from sqlalchemy.exc import IntegrityError

# Local
from app.core.config import get_settings
from app.db.models import Book
from app.services.db.persist_queue import (
    _PERSIST_CHUNK_SIZE,
    persist_author_books_cache_background,
)
from app.services.db.writer import (
    _BLANK_CHARS,
    _BOOK_UPSERT,
    _book_params,
    _longer_wins,
    _series_params,
    upsert_author,
    upsert_book,
    upsert_series_profile,
    upsert_track,
    reconcile_genres,
    upsert_genres,
)

settings = get_settings()


# ============================================================
# HELPERS
# ============================================================

def _scalar(value):
    """Returns a mock result whose scalar_one_or_none returns value."""
    r = MagicMock()
    r.scalar_one_or_none.return_value = value
    return r


def _fetchone(id_):
    """Returns a mock result whose fetchone returns (id_,)."""
    r = MagicMock()
    r.fetchone.return_value = (id_,) if id_ is not None else None
    return r


def _session(*side_effects):
    """Builds a mock AsyncSession with the given execute side_effects."""
    s = AsyncMock()
    s.execute = AsyncMock(side_effect=list(side_effects))
    s.rollback = AsyncMock()
    return s


def _set_clauses(sql: str) -> dict[str, str]:
    """Splits an upsert's DO UPDATE SET into column -> merge expression.

    Searching the statement text cannot do this job, and the way it fails is
    worth spelling out, because the blank-guard checks further down are what
    it defeats. Asking whether f"{column} = CASE WHEN (btrim(" is in the SQL is
    true for a bare, unguarded `group` column: the fragment it finds is
    sitting inside the correctly guarded `sku_group` clause. Any column whose
    name ends another column's name is certified on the strength of an
    expression that is not its own -- a check that passes without ever
    looking at the thing it is checking. That is not hypothetical: `title`
    ends `subtitle` on this table today, and both `content_type` and
    `episode_type` are ended by `type`.

    Splitting the assignments apart on the commas between them means each
    column is only ever judged on the expression Postgres will apply to it,
    and a name that is a prefix, suffix or substring of another buys nothing.
    Commas inside parentheses and inside quoted text are stepped over, and
    identifier quoting is stripped from the name, because a column named for
    a reserved word arrives as "group".

    Depth is tracked for parentheses only, not brackets, so a bare
    ARRAY[...] literal on the right-hand side would defeat the depth-0 comma
    split. Unreachable against the statement this is actually called on --
    no Book column merges through an ARRAY-typed literal today -- and it
    fails loudly with an assertion rather than mis-splitting silently, so it
    is left rather than widened. Revisit if a guarded column's merge ever
    becomes an array literal."""
    _, separator, assignments = sql.partition(" DO UPDATE SET ")
    assert separator, "statement has no DO UPDATE SET clause to read"

    parts: list[str] = []
    buffer: list[str] = []
    depth = 0
    quote = None
    index = 0
    while index < len(assignments):
        char = assignments[index]
        if quote is not None:
            buffer.append(char)
            if char == quote:
                if assignments[index + 1:index + 2] == quote:
                    buffer.append(quote)
                    index += 2
                    continue
                quote = None
            index += 1
            continue
        if char in "'\"":
            quote = char
        elif char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
        elif char == "," and depth == 0:
            parts.append("".join(buffer))
            buffer = []
            index += 1
            continue
        buffer.append(char)
        index += 1
    parts.append("".join(buffer))

    clauses = {}
    for part in parts:
        column, separator, expression = part.strip().partition(" = ")
        assert separator, f"unreadable assignment in the SET clause: {part!r}"
        clauses[column.strip('"')] = expression.strip()
    return clauses


# ============================================================
# EXISTING ASIN ROW — SHORT CIRCUIT (step 1)
# ============================================================

@pytest.mark.asyncio
async def test_upsert_author_returns_existing_id_when_asin_row_exists():
    """When fully-upgraded row already exists, returns its id immediately."""
    session = _session(_scalar(42))
    result = await upsert_author(session, {
        "asin": "B000APHM1K",
        "name": "Vince Flynn",
        "region": "us",
    })
    assert result == 42


@pytest.mark.asyncio
async def test_upsert_author_only_one_execute_when_asin_row_exists():
    """Short-circuit path issues only one SELECT — no UPDATE or INSERT."""
    session = _session(_scalar(42))
    await upsert_author(session, {
        "asin": "B000APHM1K",
        "name": "Vince Flynn",
        "region": "us",
    })
    assert session.execute.call_count == 1


@pytest.mark.asyncio
async def test_upsert_author_no_rollback_on_short_circuit():
    """Short-circuit path never calls rollback."""
    session = _session(_scalar(42))
    await upsert_author(session, {
        "asin": "B000APHM1K",
        "name": "Vince Flynn",
        "region": "us",
    })
    session.rollback.assert_not_called()


# ============================================================
# NULL-ASIN UPGRADE — HAPPY PATH (step 2)
# ============================================================

@pytest.mark.asyncio
async def test_upsert_author_upgrades_null_asin_row():
    """When no upgraded row exists but a null-asin row does, it is upgraded."""
    session = _session(_scalar(None), _scalar(42), MagicMock())
    result = await upsert_author(session, {
        "asin": "B000APHM1K",
        "name": "Vince Flynn",
        "region": "us",
    })
    assert result == 42


@pytest.mark.asyncio
async def test_upsert_author_upgrade_three_executes():
    """Upgrade path issues three execute calls: existing SELECT, null SELECT, UPDATE."""
    session = _session(_scalar(None), _scalar(42), MagicMock())
    await upsert_author(session, {
        "asin": "B000APHM1K",
        "name": "Vince Flynn",
        "region": "us",
    })
    assert session.execute.call_count == 3


@pytest.mark.asyncio
async def test_upsert_author_upgrade_returns_null_row_id():
    """Upgrade returns the null-asin row's id, not a newly generated one."""
    session = _session(_scalar(None), _scalar(99), MagicMock())
    result = await upsert_author(session, {
        "asin": "B000APHM1K",
        "name": "Vince Flynn",
        "region": "us",
        "image": "https://example.com/img.jpg",
    })
    assert result == 99


# ============================================================
# NULL-ASIN UPGRADE — RACE CONDITION
# ============================================================

@pytest.mark.asyncio
async def test_upsert_author_upgrade_race_condition_returns_id():
    """
    When a concurrent request upgraded between our SELECT and UPDATE, the
    IntegrityError is caught and the WINNER's row id is returned — not the
    null-asin row's id. Returning the null row would link the caller's book
    to a permanent asin-less duplicate instead of the row the winner produced,
    since our own UPDATE never took effect. null_id and winner_id are
    deliberately different values so a test that let either one through would
    fail: if the test scripted both as 42, asserting `result == 42` would pass
    whether the fix returned the ghost or the canonical row.
    """
    null_id = 42
    winner_id = 99
    session = _session(
        _scalar(None),           # step 1: no fully-upgraded row yet
        _scalar(null_id),        # step 2: null-asin row found
        IntegrityError("duplicate", {}, Exception()),  # UPDATE loses the race
        _scalar(winner_id),      # re-query after rollback finds the winner's row
    )
    result = await upsert_author(session, {
        "asin": "B000APHM1K",
        "name": "Vince Flynn",
        "region": "us",
    })
    assert result == winner_id
    assert result != null_id


@pytest.mark.asyncio
async def test_upsert_author_upgrade_race_condition_rolls_back_to_savepoint():
    """IntegrityError during upgrade rolls the failed UPDATE back to its SAVEPOINT."""
    null_id = 42
    winner_id = 99
    session = _session(
        _scalar(None),
        _scalar(null_id),
        IntegrityError("duplicate", {}, Exception()),
        _scalar(winner_id),
    )
    await upsert_author(session, {
        "asin": "B000APHM1K",
        "name": "Vince Flynn",
        "region": "us",
    })
    session.begin_nested.return_value.rollback.assert_awaited_once()


@pytest.mark.asyncio
async def test_upsert_author_upgrade_race_condition_spares_the_transaction():
    """
    Losing the upgrade race undoes the failed UPDATE and nothing else. A
    session-wide rollback here would discard whatever else the caller has
    written in the same transaction — a batched book persist writes fifty
    books before it commits — and would do it silently, since the race is
    swallowed and never reaches the caller.
    """
    null_id = 42
    winner_id = 99
    session = _session(
        _scalar(None),
        _scalar(null_id),
        IntegrityError("duplicate", {}, Exception()),
        _scalar(winner_id),
    )
    await upsert_author(session, {
        "asin": "B000APHM1K",
        "name": "Vince Flynn",
        "region": "us",
    })
    session.rollback.assert_not_called()


@pytest.mark.asyncio
async def test_upsert_author_upgrade_race_condition_does_not_reraise():
    """
    IntegrityError during upgrade is swallowed — does not propagate — and the
    function still resolves to the winner's row rather than merely returning
    "something" non-None.
    """
    null_id = 42
    winner_id = 99
    session = _session(
        _scalar(None),
        _scalar(null_id),
        IntegrityError("duplicate", {}, Exception()),
        _scalar(winner_id),
    )
    result = await upsert_author(session, {
        "asin": "B000APHM1K",
        "name": "Vince Flynn",
        "region": "us",
    })
    assert result == winner_id


# ============================================================
# NO EXISTING ROWS — STANDARD UPSERT (step 3)
# ============================================================

@pytest.mark.asyncio
async def test_upsert_author_with_asin_no_existing_rows_inserts():
    """When neither upgraded nor null-asin row exists, INSERT is used."""
    session = _session(_scalar(None), _scalar(None), _fetchone(7))
    result = await upsert_author(session, {
        "asin": "B000APHM1K",
        "name": "Vince Flynn",
        "region": "us",
    })
    assert result == 7


@pytest.mark.asyncio
async def test_upsert_author_with_asin_no_existing_rows_three_executes():
    """Standard insert path issues three execute calls: two SELECTs then INSERT."""
    session = _session(_scalar(None), _scalar(None), _fetchone(7))
    await upsert_author(session, {
        "asin": "B000APHM1K",
        "name": "Vince Flynn",
        "region": "us",
    })
    assert session.execute.call_count == 3


# ============================================================
# NULL-ASIN INSERT PATH
# ============================================================

@pytest.mark.asyncio
async def test_upsert_author_null_asin_existing_row_returns_id():
    """When author has no ASIN and a matching null-asin row exists, returns id."""
    session = _session(_scalar(55))
    result = await upsert_author(session, {
        "asin": None,
        "name": "Vince Flynn",
        "region": "us",
    })
    assert result == 55


@pytest.mark.asyncio
async def test_upsert_author_null_asin_existing_row_one_execute():
    """Existing null-asin path issues only one SELECT."""
    session = _session(_scalar(55))
    await upsert_author(session, {
        "asin": None,
        "name": "Vince Flynn",
        "region": "us",
    })
    assert session.execute.call_count == 1


@pytest.mark.asyncio
async def test_upsert_author_null_asin_new_row_inserts():
    """When no null-asin row exists and no ASIN, inserts new row."""
    session = _session(_scalar(None), _fetchone(88))
    result = await upsert_author(session, {
        "asin": None,
        "name": "New Author",
        "region": "us",
    })
    assert result == 88


# ============================================================
# NULL-ASIN LOOKUPS — DUPLICATE TOLERANCE
# ============================================================
# The unique constraint doesn't cover null asins (Postgres treats NULLs as
# distinct), so a concurrent-write race can leave two null-asin rows for the
# same (name, region). The lookups order by id and take the oldest so every
# writer converges on one row instead of raising MultipleResultsFound.

def _compiled(stmt) -> str:
    """Compiles a statement to SQL with literals inlined, for substring checks."""
    return str(stmt.compile(compile_kwargs={"literal_binds": True})).upper()


@pytest.mark.asyncio
async def test_upsert_author_upgrade_lookup_orders_and_limits():
    """The step-2 null-asin lookup takes the oldest row: ORDER BY id LIMIT 1."""
    session = _session(_scalar(None), _scalar(42), MagicMock())
    await upsert_author(session, {
        "asin": "B000APHM1K",
        "name": "Vince Flynn",
        "region": "us",
    })
    # second execute is the null-asin lookup
    null_lookup = session.execute.call_args_list[1].args[0]
    sql = _compiled(null_lookup)
    assert "ORDER BY" in sql
    assert "LIMIT" in sql


@pytest.mark.asyncio
async def test_upsert_author_no_asin_lookup_orders_and_limits():
    """The no-asin branch's existing-row lookup also takes the oldest row."""
    session = _session(_scalar(55))
    await upsert_author(session, {
        "asin": None,
        "name": "Vince Flynn",
        "region": "us",
    })
    # first (only) execute is the null-asin lookup
    lookup = session.execute.call_args_list[0].args[0]
    sql = _compiled(lookup)
    assert "ORDER BY" in sql
    assert "LIMIT" in sql


@pytest.mark.asyncio
async def test_upsert_author_upgrade_lookup_still_filters_null_asin():
    """Duplicate tolerance didn't change what the lookup matches: null-asin only."""
    session = _session(_scalar(None), _scalar(42), MagicMock())
    await upsert_author(session, {
        "asin": "B000APHM1K",
        "name": "Vince Flynn",
        "region": "us",
    })
    null_lookup = session.execute.call_args_list[1].args[0]
    sql = _compiled(null_lookup)
    assert "ASIN IS NULL" in sql


# ============================================================
# NULL-ASIN INSERT — PARTIAL-INDEX CONFLICT HANDLING
# ============================================================
# A partial unique index on (name, region) WHERE asin IS NULL means a concurrent
# insert of the same null-asin author conflicts instead of duplicating. The
# insert path catches that, rolls the INSERT back to its own SAVEPOINT, and
# returns the row the winner inserted.

@pytest.mark.asyncio
async def test_upsert_author_null_asin_insert_conflict_returns_winner_id():
    """
    When the null-asin insert hits the partial-index conflict, it undoes the
    INSERT and returns the id of the row the concurrent winner inserted.
    """
    session = _session(
        _scalar(None),                               # initial lookup: no row yet
        IntegrityError("duplicate", {}, Exception()),  # insert loses the race
        _scalar(42),                                 # reselect finds the winner
    )
    result = await upsert_author(session, {
        "asin": None,
        "name": "Racey Author",
        "region": "us",
    })
    assert result == 42


@pytest.mark.asyncio
async def test_upsert_author_null_asin_insert_conflict_rolls_back_to_savepoint():
    """A conflict on the null-asin insert rolls that INSERT back to its SAVEPOINT."""
    session = _session(
        _scalar(None),
        IntegrityError("duplicate", {}, Exception()),
        _scalar(42),
    )
    await upsert_author(session, {
        "asin": None,
        "name": "Racey Author",
        "region": "us",
    })
    session.begin_nested.return_value.rollback.assert_awaited_once()


@pytest.mark.asyncio
async def test_upsert_author_null_asin_insert_conflict_spares_the_transaction():
    """
    Same guarantee as the upgrade path: the loser of the insert race undoes
    its own INSERT and leaves the rest of the caller's transaction standing.
    """
    session = _session(
        _scalar(None),
        IntegrityError("duplicate", {}, Exception()),
        _scalar(42),
    )
    await upsert_author(session, {
        "asin": None,
        "name": "Racey Author",
        "region": "us",
    })
    session.rollback.assert_not_called()


@pytest.mark.asyncio
async def test_upsert_author_null_asin_insert_conflict_does_not_reraise():
    """A conflict on the null-asin insert is swallowed — it does not propagate."""
    session = _session(
        _scalar(None),
        IntegrityError("duplicate", {}, Exception()),
        _scalar(99),
    )
    # should not raise
    result = await upsert_author(session, {
        "asin": None,
        "name": "Racey Author",
        "region": "us",
    })
    assert result == 99


# ============================================================
# GUARD CLAUSES
# ============================================================

@pytest.mark.asyncio
async def test_upsert_author_missing_name_returns_none():
    """Author with no name returns None without hitting DB."""
    session = AsyncMock()
    result = await upsert_author(session, {"asin": "B000APHM1K", "region": "us"})
    assert result is None
    session.execute.assert_not_called()


@pytest.mark.asyncio
async def test_upsert_author_missing_region_returns_none():
    """Author with no region returns None without hitting DB."""
    session = AsyncMock()
    result = await upsert_author(session, {"asin": "B000APHM1K", "name": "Vince Flynn"})
    assert result is None
    session.execute.assert_not_called()


@pytest.mark.asyncio
async def test_upsert_author_empty_name_returns_none():
    """Author with empty name string returns None without hitting DB."""
    session = AsyncMock()
    result = await upsert_author(session, {"asin": "B000APHM1K", "name": "  ", "region": "us"})
    assert result is None
    session.execute.assert_not_called()


# ============================================================
# reconcile_genres — upsert then prune
# ============================================================

def _delete_capturing_session(*side_effects):
    """
    AsyncSession that records every executed statement, so a test can tell the
    per-node upserts apart from the final prune delete.
    """
    s = AsyncMock()
    s.executed = []

    async def _execute(stmt, *a, **kw):
        s.executed.append(stmt)
        return MagicMock()

    s.execute = AsyncMock(side_effect=_execute)
    s.rollback = AsyncMock()
    return s


@pytest.mark.asyncio
async def test_reconcile_genres_empty_list_noops():
    """An empty genre list writes nothing."""
    session = _delete_capturing_session()
    await reconcile_genres(session, "us", [])
    session.execute.assert_not_called()


@pytest.mark.asyncio
async def test_reconcile_genres_upserts_every_node_then_prunes():
    """
    reconcile_genres issues one execute per node (the upserts) plus one final
    execute (the prune delete) — so three nodes means four executes.
    """
    session = _delete_capturing_session()
    genres = [
        {"genre_id": "P1", "parent_id": "", "name": "Arts"},
        {"genre_id": "C1", "parent_id": "P1", "name": "Performing"},
        {"genre_id": "G1", "parent_id": "C1", "name": "Film"},
    ]
    await reconcile_genres(session, "us", genres)
    # 3 upserts + 1 prune delete
    assert session.execute.call_count == 4


@pytest.mark.asyncio
async def test_reconcile_genres_last_statement_is_a_delete():
    """The final statement reconcile issues is a DELETE (the prune)."""
    session = _delete_capturing_session()
    genres = [
        {"genre_id": "P1", "parent_id": "", "name": "Arts"},
        {"genre_id": "C1", "parent_id": "P1", "name": "Performing"},
    ]
    await reconcile_genres(session, "us", genres)
    last = session.executed[-1]
    # the prune is a Delete construct; the upserts before it are Inserts
    assert last.__class__.__name__ == "Delete"


@pytest.mark.asyncio
async def test_reconcile_genres_prune_filters_to_region_and_fresh_keys():
    """
    The prune delete is scoped to the region and excludes the fresh keys — its
    compiled SQL names the region and carries a NOT IN over (genre_id, parent_id).
    """
    session = _delete_capturing_session()
    genres = [
        {"genre_id": "P1", "parent_id": "", "name": "Arts"},
        {"genre_id": "C1", "parent_id": "P1", "name": "Performing"},
    ]
    await reconcile_genres(session, "us", genres)
    delete_stmt = session.executed[-1]
    sql = str(delete_stmt.compile(compile_kwargs={"literal_binds": True}))
    assert "catalog_genres" in sql
    assert "NOT IN" in sql.upper()
    # both fresh ids appear in the keep-set of the NOT IN
    assert "P1" in sql and "C1" in sql


# ============================================================
# upsert_genres / reconcile_genres — THE last_checked STAMP
#
# Both writers refresh last_checked on an existing row, not only on a new
# one. Drop it from the DO UPDATE SET and an established region's rows keep
# the timestamp they were first inserted with: the oldest stamp never moves,
# the region reads permanently stale, and /categories goes back to a live
# Audible fetch plus a full reconcile on every single call -- quietly, with
# nothing in the response or the logs saying so.
#
# The stamp is read out of its own assignment in the SET clause via
# _set_clauses, and compared against the value the writer's clock returned,
# so the row's insert-time value in the VALUES list cannot answer for it.
# ============================================================

_GENRE_STAMP = datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc)

_GENRE_NODES = [
    {"genre_id": "P1", "parent_id": "", "name": "Arts"},
    {"genre_id": "C1", "parent_id": "P1", "name": "Performing"},
]


@pytest.mark.asyncio
async def test_upsert_genres_refreshes_last_checked_on_an_existing_row():
    """An upsert onto a stored node restamps it with the current time."""
    session = _session(*[MagicMock() for _ in range(len(_GENRE_NODES))])

    with patch("app.services.db.writer._now", return_value=_GENRE_STAMP):
        await upsert_genres(session, "us", _GENRE_NODES)

    clauses = _set_clauses(_compiled(session.execute.call_args_list[0].args[0]))
    assert clauses["LAST_CHECKED"] == f"'{_GENRE_STAMP}'"


@pytest.mark.asyncio
async def test_reconcile_genres_refreshes_last_checked_on_an_existing_row():
    """Reconcile's upserts restamp too -- the prune is not the only thing
    that has to happen for a region to count as freshly checked."""
    session = _session(*[MagicMock() for _ in range(len(_GENRE_NODES) + 1)])

    with patch("app.services.db.writer._now", return_value=_GENRE_STAMP):
        await reconcile_genres(session, "us", _GENRE_NODES)

    clauses = _set_clauses(_compiled(session.execute.call_args_list[0].args[0]))
    assert clauses["LAST_CHECKED"] == f"'{_GENRE_STAMP}'"


# ============================================================
# persist_author_books_cache_background — shrink-refusal backstop
# ============================================================
# The function fires a background asyncio task via create_task; these tests
# intercept create_task and await the same coroutine directly instead of
# letting it run detached, so the write-side logic itself — not just that a
# task got scheduled — is under test.

class _FakeSessionCM:
    """An async context manager standing in for `_BackgroundSession()`."""

    def __init__(self, session):
        self._session = session

    async def __aenter__(self):
        return self._session

    async def __aexit__(self, *exc_info):
        return False


def _fake_cache_row(value, expires_at=None):
    """
    Stands in for the Cache row `SELECT ... FOR UPDATE` locks and reads
    back via `.scalar_one_or_none()` — carries exactly the two attributes
    the guard reads off it (`.value`, `.expires_at`), unexpired by default
    (now + 1h) unless the caller hands a specific expires_at to drive the
    keep-later-expiry rule.
    """
    return SimpleNamespace(
        value=value,
        expires_at=expires_at if expires_at is not None else datetime.now(timezone.utc) + timedelta(hours=1),
    )


async def _run_persist_author_books_cache_background(
    key, asins, stored, stored_expires_at=None, ttl_seconds=None, frozen_now=None,
):
    """
    Drives persist_author_books_cache_background's background task to
    completion: create_task is intercepted so its coroutine is awaited
    directly, and _BackgroundSession / cache.set are patched at the module
    the function reads them from. session.execute(...).scalar_one_or_none()
    is stubbed directly (the guard now takes a `SELECT ... FOR UPDATE` on
    the Cache row instead of calling cache.get) to return a fake row
    carrying `stored`, or None when nothing is stored yet. stored_expires_at
    lets a caller drive the keep-later-expiry rule with a specific stored
    row expiry instead of the unexpired-by-default one hour out.
    frozen_now, when given, pins the module's own _now() so the expiry
    arithmetic in the keep-later comparison is exact rather than off by
    however long the test happened to take to run. Returns the mocked
    cache.set so callers can inspect what -- or whether -- it was written.
    """
    mock_session = AsyncMock()
    row = _fake_cache_row(stored, expires_at=stored_expires_at) if stored is not None else None
    mock_session.execute = AsyncMock(return_value=_scalar(row))
    captured = {}

    def _fake_create_task(coro):
        captured["coro"] = coro
        return MagicMock()

    # No semaphore patch: the module keys its semaphore to the running event
    # loop and rebuilds it whenever that loop changes, and pytest-asyncio hands
    # each test function its own loop, so every test already gets a fresh one.
    with patch("app.services.db.persist_queue._BackgroundSession", return_value=_FakeSessionCM(mock_session)), \
         patch("app.services.db.persist_queue.asyncio.create_task", side_effect=_fake_create_task), \
         patch("app.services.cache.manager.set", new=AsyncMock()) as mock_set:
        if frozen_now is not None:
            with patch("app.services.db.persist_queue._now", return_value=frozen_now):
                persist_author_books_cache_background(key, asins, ttl_seconds=ttl_seconds)
                await captured["coro"]
        else:
            persist_author_books_cache_background(key, asins, ttl_seconds=ttl_seconds)
            await captured["coro"]

    return mock_set


@pytest.mark.asyncio
async def test_persist_author_books_cache_background_shorter_list_unions_in_the_missing_member():
    """A strictly shorter incoming list never drops a stored member — the
    write is the union, incoming first, with the stored-only ASIN appended."""
    mock_set = await _run_persist_author_books_cache_background(
        "author_books:us:B000AUTHOR", ["B0ASIN0001"], stored=["B0ASIN0001", "B0ASIN0002"],
    )
    mock_set.assert_awaited_once()
    written_value = mock_set.await_args.args[2]
    assert written_value == ["B0ASIN0001", "B0ASIN0002"]


@pytest.mark.asyncio
async def test_persist_author_books_cache_background_strict_subset_unions_in_the_missing_member():
    """A same-length-or-longer incoming list that is still a strict subset of
    what's stored still retains every stored member via the union — length
    alone was never the whole check, and it still isn't."""
    mock_set = await _run_persist_author_books_cache_background(
        "author_books:us:B000AUTHOR",
        ["B0ASIN0001", "B0ASIN0001"],
        stored=["B0ASIN0001", "B0ASIN0002"],
    )
    mock_set.assert_awaited_once()
    written_value = mock_set.await_args.args[2]
    assert written_value == ["B0ASIN0001", "B0ASIN0001", "B0ASIN0002"]


@pytest.mark.asyncio
async def test_persist_author_books_cache_background_empty_incoming_unions_in_all_of_stored():
    """An empty incoming list against a non-empty stored one still retains
    every stored member — the union of nothing-new with what's stored is
    just what's stored, appended after the (empty) incoming order."""
    mock_set = await _run_persist_author_books_cache_background(
        "author_books:us:B000AUTHOR", [], stored=["B0ASIN0001"],
    )
    mock_set.assert_awaited_once()
    written_value = mock_set.await_args.args[2]
    assert written_value == ["B0ASIN0001"]


@pytest.mark.asyncio
async def test_persist_author_books_cache_background_equal_length_swap_retains_dropped_member():
    """The old guard (`len(asins) < len(stored) or incoming_set < stored_set`)
    let an equal-length swap through unconditionally and lost the member the
    swap dropped: stored=['A','B','C'], incoming=['A','B','D'] silently lost
    'C'. The union must retain it."""
    mock_set = await _run_persist_author_books_cache_background(
        "author_books:us:B000AUTHOR",
        ["B0ASIN0001", "B0ASIN0002", "B0ASIN0004"],
        stored=["B0ASIN0001", "B0ASIN0002", "B0ASIN0003"],
    )
    mock_set.assert_awaited_once()
    written_value = mock_set.await_args.args[2]
    assert written_value == ["B0ASIN0001", "B0ASIN0002", "B0ASIN0004", "B0ASIN0003"]


@pytest.mark.asyncio
async def test_persist_author_books_cache_background_writes_when_nothing_stored():
    """When nothing is stored yet, the incoming list is written unconditionally."""
    mock_set = await _run_persist_author_books_cache_background(
        "author_books:us:B000AUTHOR", ["B0ASIN0001"], stored=None,
    )
    mock_set.assert_awaited_once()


@pytest.mark.asyncio
async def test_persist_author_books_cache_background_writes_on_same_length_member_swap():
    """A same-length list whose members differ from what's stored (a swap,
    not a shrink) is written normally."""
    mock_set = await _run_persist_author_books_cache_background(
        "author_books:us:B000AUTHOR",
        ["B0ASIN0003", "B0ASIN0002"],
        stored=["B0ASIN0001", "B0ASIN0002"],
    )
    mock_set.assert_awaited_once()


@pytest.mark.asyncio
async def test_persist_author_books_cache_background_persists_exact_order():
    """The incoming list is persisted in exactly the order it was handed,
    with no sorting or reordering applied."""
    incoming = ["B0ASIN0003", "B0ASIN0001", "B0ASIN0002"]
    mock_set = await _run_persist_author_books_cache_background(
        "author_books:us:B000AUTHOR", incoming, stored=None,
    )
    mock_set.assert_awaited_once()
    written_key = mock_set.await_args.args[1]
    written_value = mock_set.await_args.args[2]
    assert written_key == "author_books:us:B000AUTHOR"
    assert written_value == incoming


# ============================================================
# persist_author_books_cache_background — keep-later expiry
# ============================================================
# A plain overwrite of expires_at with whatever this call's own ttl_seconds
# implies would let a degraded (short-TTL) write clobber an already-earned
# long window down to the short one -- these pin that the write keeps
# whichever expiry is LATER, the stored row's or the one this call is
# asking for, in both directions.

@pytest.mark.asyncio
async def test_persist_author_books_cache_background_degraded_write_does_not_shorten_earned_long_window():
    """A stored row with ~20000s left on an already-earned long window,
    written again with the short degraded TTL (900s, matching
    the old degraded write's short TTL), must keep the LATER, longer
    expiry rather than being clobbered down to 900s -- a plain overwrite
    (the pre-fix behavior) would apply the incoming 900s unconditionally
    regardless of what's already been earned."""
    frozen_now = datetime(2026, 1, 1, tzinfo=timezone.utc)
    stored_expires_at = frozen_now + timedelta(seconds=20000)

    mock_set = await _run_persist_author_books_cache_background(
        "author_books:us:B000AUTHOR", ["B0ASIN0001"], stored=["B0ASIN0001"],
        stored_expires_at=stored_expires_at, ttl_seconds=900, frozen_now=frozen_now,
    )

    mock_set.assert_awaited_once()
    written_ttl = mock_set.await_args.kwargs["ttl_seconds"]
    assert written_ttl == 20000


@pytest.mark.asyncio
async def test_persist_author_books_cache_background_long_write_still_extends_a_shorter_stored_window():
    """Complement to the above: a stored row with only 300s left, written
    with the default day-long TTL (ttl_seconds=None -> settings.cache_ttl),
    must extend all the way out to the new, later expiry -- the keep-later
    rule must not freeze the window at whatever was first earned, only
    refuse to shorten it."""
    frozen_now = datetime(2026, 1, 1, tzinfo=timezone.utc)
    stored_expires_at = frozen_now + timedelta(seconds=300)

    mock_set = await _run_persist_author_books_cache_background(
        "author_books:us:B000AUTHOR", ["B0ASIN0001"], stored=["B0ASIN0001"],
        stored_expires_at=stored_expires_at, ttl_seconds=None, frozen_now=frozen_now,
    )

    mock_set.assert_awaited_once()
    written_ttl = mock_set.await_args.kwargs["ttl_seconds"]
    assert written_ttl == settings.cache_ttl


@pytest.mark.asyncio
async def test_persist_author_books_cache_background_no_stored_row_uses_requested_ttl_outright():
    """With nothing stored to compare against, there is no later expiry to
    keep -- the requested ttl_seconds (or the default) is used as-is, same
    as a first write always has been."""
    frozen_now = datetime(2026, 1, 1, tzinfo=timezone.utc)

    mock_set = await _run_persist_author_books_cache_background(
        "author_books:us:B000AUTHOR", ["B0ASIN0001"], stored=None,
        ttl_seconds=900, frozen_now=frozen_now,
    )

    mock_set.assert_awaited_once()
    written_ttl = mock_set.await_args.kwargs["ttl_seconds"]
    assert written_ttl == 900


# ============================================================
# _longer_wins — THE NULL-LENGTH TRAP
# ============================================================
# length(NULL) is NULL and every comparison against NULL is NULL rather than
# false, so a length-vs-length test alone silently resolves to its ELSE branch
# whenever the stored value is NULL. These check the compiled SQL carries the
# guards that stop that; the behaviour they produce against real Postgres is
# proved end to end in tests/integration/test_db_longer_wins.py.

def _longer_wins_sql(new_value="incoming text") -> str:
    """Compiles _longer_wins against a real text column for substring checks."""
    return _compiled(select(_longer_wins(new_value, Book.summary)))


def test_longer_wins_floors_the_stored_length_so_null_can_be_filled():
    """The stored side is floored to a sentinel: without it, a NULL stored
    value makes the comparison NULL, the CASE takes ELSE, and the column can
    never be filled by any later value however long."""
    sql = _longer_wins_sql()
    assert "COALESCE(LENGTH(BOOKS.SUMMARY), -1)" in sql


def test_longer_wins_floors_the_incoming_length_too():
    """The incoming side is floored by the same sentinel, so a NULL incoming
    value measures as absent and loses to anything stored rather than making
    the comparison NULL by a different route."""
    sql = _longer_wins_sql()
    assert "COALESCE(LENGTH(NULLIF(BTRIM(" in sql
    assert "), -1) >" in sql


def test_longer_wins_measures_the_incoming_value_content_free_trimmed():
    """An incoming empty or whitespace-only value is measured as absent, so it
    cannot displace a stored NULL. It carries no more information than NULL
    and would make a never-answered column look like a blank-answered one.

    The trim set is asserted through the constant rather than as a literal.
    Most of _BLANK_CHARS is invisible on screen and several of its members
    are indistinguishable from a plain space, so a spelled-out copy here
    could be corrupted by an ordinary edit with nothing to show it -- and a
    copy that drifted would go on passing while pinning the wrong set. What
    the constant itself contains is pinned separately, by the character-by-
    character table in tests/integration/test_db_blank_answers.py."""
    sql = _longer_wins_sql("   ")

    assert f"NULLIF(BTRIM('   ', '{_BLANK_CHARS}'), '')".upper() in sql


def test_longer_wins_trims_more_than_the_space_character():
    """The set is wider than btrim's bare default, which trims U+0020 alone.
    Asserting through the constant would pass on that default too, since the
    constant would simply be a run of spaces -- so the width is checked here,
    on the two characters that made the difference: a tab, which survives a
    copy-paste into any field, and U+3000, the ordinary space of Japanese
    text and therefore of the jp catalogue."""
    sql = _longer_wins_sql("   ")

    assert "\t" in _BLANK_CHARS and "\u3000" in _BLANK_CHARS
    assert f"'{_BLANK_CHARS}'".upper() in sql


def test_longer_wins_writes_the_incoming_value_untrimmed():
    """Only the measurement is trimmed. The value written is the value
    received, so real text keeps whatever spacing Audible sent."""
    sql = _longer_wins_sql("  padded real text  ")
    assert "THEN '  PADDED REAL TEXT  '" in sql


def test_longer_wins_keeps_the_existing_column_in_the_else_branch():
    """The fallback is still the stored column, so losing the comparison for
    any reason keeps what is already held rather than writing NULL."""
    assert "ELSE BOOKS.SUMMARY" in _longer_wins_sql()


@pytest.mark.parametrize("column", ["DESCRIPTION", "SUMMARY"])
def test_upsert_book_uses_the_guarded_comparison_for_its_text_columns(column):
    """Both of the book columns merged by length carry the guards, so neither
    can be pinned NULL by its first write.

    Read out of the column's own assignment rather than out of the statement
    at large, so a floor sitting in some other column's merge cannot answer
    for this one."""
    session = _session(*[MagicMock() for _ in range(4)])
    asyncio.run(upsert_book(session, {
        "asin": "B0BEXAMPLE",
        "title": "Example",
        "region": "us",
        "description": "a description",
        "summary": "a summary",
    }))
    # The first statement is the per-ASIN advisory lock; the upsert follows it.
    clause = _set_clauses(_compiled(session.execute.call_args_list[1].args[0]))[column]

    assert f"COALESCE(LENGTH(BOOKS.{column}), -1)" in clause


# ============================================================
# _chaptered_wins — THE EMPTY-PAYLOAD OVERWRITE
# ============================================================
# tracks.chapters holds a whole TrackContentDto payload, and a chapterless
# Audible response does not arrive as nothing — it normalizes into a perfectly
# well-formed payload whose chapters list is empty. So the guard is a length
# test on the list inside the payload rather than a null check on the column,
# which is NOT NULL on both sides and would never fire.
#
# These check the compiled SQL carries that test, and carries it as a
# replacement rather than a precondition: both arms of the inner CASE are
# arrays, so the length function is incapable of receiving anything else. The
# behaviour this produces against a real database is proved end to end in
# tests/integration/test_track_chapters_shrinkage.py.

def _track_upsert_sql(payload=None):
    """Compiles the statement upsert_track actually issues. Not _compiled():
    that inlines literals, and a JSONB bind has no literal renderer, so this
    keeps the binds and returns the compiled object for its params too."""
    result = MagicMock()
    result.first = MagicMock(return_value=(0,))
    session = _session(result)
    asyncio.run(upsert_track(session, "B0TRACKSQL", payload or {"chapters": []}, region="us"))
    return session.execute.call_args_list[0].args[0].compile()


def test_chaptered_wins_measures_the_list_inside_the_payload_on_both_sides():
    """Both the incoming payload and the stored one are measured by the length
    of their chapters list. Measuring the payload itself, or testing it for
    null, would call every chapterless response a valid answer -- which is
    precisely how an empty list came to overwrite a stored 21-chapter one."""
    sql = str(_track_upsert_sql())
    assert "jsonb_array_length(CASE WHEN (jsonb_typeof(excluded.chapters[" in sql
    assert "jsonb_array_length(CASE WHEN (jsonb_typeof(tracks.chapters[" in sql


def test_chaptered_wins_keeps_the_type_test_inside_the_length_call():
    """
    The array test sits INSIDE the CASE that jsonb_array_length is handed, not
    in an AND beside it. jsonb_array_length raises 22023 on anything that is
    not a JSON array, and neither side can be assumed well formed -- the
    incoming payload is whatever Audible answered, and a stored one may have
    been written by any earlier version of the normalizer.

    What the CASE buys is not a test but a replacement. Both of its arms are
    arrays: the real value when jsonb_typeof says array, jsonb_build_array()
    otherwise, including when a missing key makes the subscript yield SQL
    NULL. So the length function cannot receive a non-array at all, which is a
    stronger guarantee than any argument about evaluation order -- and it is
    what this assertion actually pins.

    The equivalent AND would in fact survive in both positions this helper is
    used from today. Boolean expressions short-circuit at execution in a
    scalar CASE arm and in a RETURNING list, so neither the ON CONFLICT SET
    nor the returned count can reach the length function with a non-array. It
    is quals the planner reorders: measured on postgresql 16.14, the same AND
    inside a WHERE failed with 22023 against plain built-ins of equal cost,
    with EXPLAIN showing the source order inverted.

    The CASE is kept anyway because _chapter_count is a reusable helper,
    already called from both chapter writers. The first caller to use it in a
    qual -- the obvious "find tracks with no chapters" -- turns the AND into a
    live error against precisely the malformed rows the helper exists to
    tolerate.

    That is also why this cannot be pinned behaviourally, and why a green
    suite is no grounds to flatten it: every position the code uses today is
    one where the AND is safe, so no behavioural test can tell the two forms
    apart. Confirmed by mutation -- the AND form passes every test in
    tests/integration/test_track_chapters_shrinkage.py, on both writers.
    """
    sql = str(_track_upsert_sql())
    assert "jsonb_array_length(CASE WHEN (jsonb_typeof(" in sql
    # The failure mode this excludes: the test hoisted out to sit beside the
    # call rather than wrapping its argument.
    assert "jsonb_array_length(excluded.chapters[" not in sql
    assert "jsonb_array_length(tracks.chapters[" not in sql


def test_chaptered_wins_treats_a_non_array_as_empty_rather_than_an_error():
    """The ELSE arm hands the length function an empty array, so a payload
    whose chapters is null, an object, or a string measures as zero and loses
    to a stored listing -- rather than taking the statement down and leaving
    the write to be retried forever."""
    assert "ELSE jsonb_build_array() END" in str(_track_upsert_sql())


def test_chaptered_wins_floors_on_emptiness_not_on_a_count():
    """
    The threshold is zero on both sides: any non-empty incoming list wins,
    however short.

    Deliberate, and the reason it is pinned. A count floor would look like a
    stronger version of the same rule and is not -- a reissue can genuinely
    re-cut a title into fewer, longer chapters, and a floor would pin the
    first list ever stored and silently refuse every correction after it. The
    only thing an empty list asserts is nothing at all, which is the JSONB
    analogue of the NULL these writers already coalesce away.
    """
    params = _track_upsert_sql().params
    assert {v for k, v in params.items() if k.startswith("jsonb_typeof")} == {"array"}
    assert {v for k, v in params.items() if k.startswith("jsonb_array_length")} == {0}


def test_chaptered_wins_takes_the_incoming_payload_when_neither_lists_chapters():
    """Two empty payloads are not a shrinkage, so the incoming one lands and
    the rest of its fields refresh. The ELSE arm is the incoming value, not
    the stored one -- the guard exists to stop a loss, not to freeze a row
    that has nothing to lose."""
    assert "ELSE excluded.chapters END" in str(_track_upsert_sql())


def test_the_track_upsert_moves_the_whole_payload_as_one_value():
    """chapters is assigned as a single column, never merged field by field. A
    chapterless response also carries runtimeLengthMs 0 and
    brandIntroDurationMs 0, and writing those beside a retained list would
    leave a row disagreeing with itself about a book it never re-measured."""
    sql = str(_track_upsert_sql())
    assert sql.count("SET chapters = CASE") == 1
    assert "jsonb_set" not in sql
    assert "||" not in sql


# ============================================================
# THE BOOK UPSERT — NO RETURNING CLAUSE
# ============================================================

def test_the_book_upsert_carries_no_returning_clause():
    """
    A RETURNING clause on this statement turns on SQLAlchemy's
    use_insertmanyvalues, which rewrites the executemany into batched
    multi-row VALUES groups — and one INSERT ... ON CONFLICT DO UPDATE may not
    affect the same row twice, so a chunk carrying the same ASIN twice (an
    author walk pages a catalog whose sort window shifts under it) raises
    cardinality_violation and drops all fifty books to the per-book replay
    path the batching exists to avoid.

    Pinned here rather than left to the integration test that writes a
    duplicate ASIN, because that test would not catch it: the shared bind
    parameters in the set_ clause defeat the rewrite by themselves, so a
    stray returning() would only silently cost the executemany. The absence
    of the clause is the guard that survives the set_ being rewritten, and
    the only place it is visible is the statement itself.
    """
    assert "RETURNING" not in _compiled(_BOOK_UPSERT)


# ============================================================
# _book_params — SILENCE VERSUS AN ASSERTED FALSE
# ============================================================
# explicit/whisperSync/hasPdf reach _book_params through _asserted_bool, the
# one reader for all six NOT NULL booleans the writer merges. A missing key
# and an explicit false must bind differently: a missing key binds None, so
# the statement's own coalesce can leave a stored answer alone, while an
# explicit false binds False and overwrites it.

_ASSERTED_BOOL_FIELDS = [("explicit", "explicit"), ("whisperSync", "whisper_sync"), ("hasPdf", "has_pdf")]


@pytest.mark.parametrize("field, column", _ASSERTED_BOOL_FIELDS)
def test_book_params_reads_a_missing_flag_as_none_not_false(field, column):
    """A payload that never carries the key must bind None, not a
    fabricated False — a bound None is what lets the statement's own
    coalesce leave a stored answer alone."""
    params = _book_params({"asin": "B0PARAMS01", "region": "us"}, datetime.now(timezone.utc))

    assert params[column] is None


@pytest.mark.parametrize("field, column", _ASSERTED_BOOL_FIELDS)
def test_book_params_reads_an_explicit_false_as_false(field, column):
    """The complement: Audible actually asserting false must still bind
    False, not get folded into the same None bucket as silence — a version
    that mapped every falsy value to None would pass the test above and
    never let a stored True be corrected."""
    params = _book_params(
        {"asin": "B0PARAMS02", "region": "us", field: False}, datetime.now(timezone.utc)
    )

    assert params[column] is False


# ============================================================
# THE NOT NULL BOOLEAN MERGE — THE BIND, NOT stmt.excluded
# ============================================================
# explicit/whisper_sync/has_pdf merge exactly like is_listenable/is_buyable/
# is_vvab: NOT NULL, so there is no null to coalesce against and the merge
# runs on asserted-versus-silent instead. stmt.excluded.<col> would carry the
# INSERT side's own coalesce-to-False rather than what Audible actually sent,
# so a thin update -- the bind itself None -- would read back a concrete
# False off excluded and overwrite a stored True. The behavioural version of
# this is proved end to end in
# tests/integration/test_book_merge_asymmetries.py
# (test_a_normalized_thin_product_does_not_flip_a_stored_flag); this pins the
# statement shape a reviewer would otherwise have to remember the reason for.

@pytest.mark.parametrize("column", ["explicit", "whisper_sync", "has_pdf"])
def test_the_asserted_bool_columns_merge_from_their_own_bind(column):
    """Fails exactly the way a 'simplification' back to
    coalesce(excluded.<col>, books.<col>) would, since that version still
    compiles and still reads as an ordinary coalesce merge."""
    clause = _book_upsert_set_clauses()[column]

    assert clause == f"coalesce(%({column})s, books.{column})", (
        f"{column} no longer merges from its own bind parameter: {clause!r}. "
        f"If this now reads coalesce(excluded.{column}, books.{column}), the "
        "bind was swapped back for stmt.excluded, which re-loses whether "
        "Audible said nothing or said false."
    )


def _book_upsert_insert_values() -> dict[str, str]:
    """The book upsert's INSERT ... VALUES, as column -> its own value
    expression.

    Mirrors _set_clauses's approach for the insert side: the column list and
    the VALUES list are both comma-separated at the same positions, but
    nested calls (coalesce(...), CAST(...)) have commas of their own, so only
    a comma at paren depth 0 is a real boundary."""
    sql = str(_BOOK_UPSERT.compile(dialect=postgresql.dialect()))
    _, separator, rest = sql.partition("INSERT INTO books (")
    assert separator, "statement has no INSERT INTO books ( ... ) to read"
    columns_part, separator, rest = rest.partition(") VALUES (")
    assert separator
    values_part, separator, _ = rest.partition(") ON CONFLICT")
    assert separator

    def _split(text: str) -> list[str]:
        parts, buffer, depth = [], [], 0
        for char in text:
            if char == "(":
                depth += 1
            elif char == ")":
                depth -= 1
            if char == "," and depth == 0:
                parts.append("".join(buffer))
                buffer = []
                continue
            buffer.append(char)
        parts.append("".join(buffer))
        return [p.strip() for p in parts]

    columns = _split(columns_part)
    values = _split(values_part)
    assert len(columns) == len(values)
    return dict(zip(columns, values))


@pytest.mark.parametrize("column", ["explicit", "whisper_sync", "has_pdf"])
def test_the_insert_side_backstops_a_silent_flag_with_false(column):
    """The column is NOT NULL, so a bind reaching it as None would abort the
    whole chunk's statement rather than quietly writing nothing. This is what
    stands between a first-ever write that omits the flag and that failure —
    proved landing in a real row in
    tests/integration/test_book_merge_asymmetries.py
    (test_a_first_write_without_the_field_takes_the_column_default)."""
    compiled = _BOOK_UPSERT.compile(dialect=postgresql.dialect())
    clause = _book_upsert_insert_values()[column]

    match = re.fullmatch(rf"coalesce\(%\({column}\)s, %\((\w+)\)s\)", clause)
    assert match, f"{column}'s insert value is not a coalesce over its own bind: {clause!r}"
    assert compiled.params[match.group(1)] is False


# ============================================================
# THE BOOK MERGE — WHICH COLUMNS TREAT A BLANK AS NO ANSWER
# ============================================================
# What each guard DOES against real Postgres is proved end to end in
# tests/integration/test_db_blank_answers.py. What is pinned here is the set
# it is applied to, which that file cannot defend: an integration test only
# knows about the columns someone remembered to list in it, so a column added
# to the statement later with a bare coalesce would ship with nothing failing.
# This reads the statement itself, so the set has to be revisited rather than
# drifted past.

BLANK_GUARDED_COLUMNS = [
    "title", "subtitle", "publisher", "copyright", "isbn", "language",
    "image", "book_format", "content_type", "content_delivery_type",
    "episode_number", "episode_type", "sku", "sku_group",
    "publication_name", "product_state",
]


def _book_upsert_set_clauses() -> dict[str, str]:
    """The book upsert's merge expressions, as Postgres receives them.

    literal_binds is deliberately not used: every unbound parameter would
    render as a literal NULL inside a != comparison, which is both noisy and
    unreadable at exactly the columns being checked."""
    return _set_clauses(str(_BOOK_UPSERT.compile(dialect=postgresql.dialect())))


@pytest.mark.parametrize("column", BLANK_GUARDED_COLUMNS)
def test_the_blank_guarded_columns_measure_the_incoming_value(column):
    """Each of these merges on answered-versus-blank, not on NULL alone.
    Audible sends an empty string for a field it has no content for, and
    coalesce('', stored) is '' -- so a plain coalesce here hands back a
    blanked column on an ordinary refresh."""
    clause = _book_upsert_set_clauses().get(column, "")

    assert clause.startswith("CASE WHEN (btrim("), (
        f"{column} is listed as blank-guarded but merges as "
        f"{clause or '<nothing: the column is not in the SET clause>'!r}"
    )
    assert "!=" in clause.partition(" THEN ")[0], (
        f"{column}'s guard does not test the trimmed value against the "
        f"blank sentinel with !=, so a flipped operator would keep only "
        f"blanks and discard every real answer: {clause!r}"
    )


def test_the_blank_guard_writes_the_incoming_value_untrimmed():
    """Only the measurement is trimmed. Writing btrim(value) instead would
    silently rewrite Audible's answer, which is a different defect from the
    one being fixed and no more acceptable."""
    clause = _book_upsert_set_clauses()["publisher"]

    assert clause.count("btrim(") == 1
    assert "THEN excluded.publisher ELSE books.publisher" in clause


def test_plans_is_left_on_the_null_only_merge():
    """plans is the deliberate exception and the assertion is the record of
    it. An empty plans array is a real answer -- it is how a book that has
    left the Plus catalogue reports itself -- so guarding it would hold the
    book in a catalogue it has gone from, trading a silent shrink for a
    silent staleness. Extending the guard across the row without deciding
    that trade is what this fails on."""
    clause = _book_upsert_set_clauses()["plans"]

    assert clause == "coalesce(excluded.plans, books.plans)"


# ============================================================
# THE BOOK MERGE — AND WHICH COLUMNS DO NOT
# ============================================================
# The list above is hand-kept, and a hand-kept list has no complement. It can
# only ever say that the columns someone remembered are guarded; it cannot
# say that no other column needs to be. A fifteenth text column added to the
# statement later with a bare coalesce would ship with every test above still
# green, which is exactly how the twelve excluded.* columns came to be
# unguarded in the first place.
#
# So the population is derived from the model rather than typed out, and every
# member of it has to land in one of the three named sets below. A new text
# column fails here until someone decides which.
#
# The alternative — a policy dict in the writer mapping column to merge rule —
# was rejected. A column forgotten there becomes a silent non-write: the
# column simply stops being merged, nothing changes in the row, and there is
# no failure to observe. That is strictly worse than the silent overwrite
# being fixed, which at least leaves evidence in the data.

_LENGTH_MERGED_COLUMNS = [
    "description", "summary", "extended_product_description",
    "description_html", "summary_html",
]

_UNGUARDED_TEXT_COLUMNS = {
    "asin": (
        "The conflict target. It identifies the row being merged and appears "
        "nowhere in the SET clause, so there is no merge here to guard."
    ),
    "region": (
        "Assigned books.region unconditionally — the stored value, never the "
        "incoming one. A book's region is settled by the row it is written "
        "into, so nothing Audible sends can reach the column at all."
    ),
}


def _text_columns() -> list[str]:
    """Every string-typed column on the books table, read from the model.

    String rather than Text, because these columns arrive in three shapes —
    Text, String(n), and the region Enum — and all three subclass String.
    Selecting on the base class is what makes a column added in any of them
    land inside this population instead of quietly outside it."""
    return [c.name for c in Book.__table__.columns if isinstance(c.type, String)]


@pytest.mark.parametrize("column", _text_columns())
def test_every_text_column_measures_a_blank_or_is_named_as_unguarded(column):
    """Read off the statement itself, not off a list of column names, so the
    only way to pass is to actually carry a guard.

    Either shape counts. _answered tests the trimmed incoming value against
    '' directly; _longer_wins measures it through the same trim before
    comparing lengths. They differ in what they do with two real answers, not
    in whether a blank one can win."""
    clause = _book_upsert_set_clauses().get(column, "")

    # The three length-merged columns lead with the one-shot relist CASE, and
    # its ELSE is the longer_wins guard this test has always measured. Read
    # the ELSE branch as the clause, and hold the relist branch's own blank
    # guard separately, so neither half can lose its check unseen.
    relist_prefix = "CASE WHEN (books.manual_entry_at IS NOT NULL"
    if column in _LENGTH_MERGED_COLUMNS:
        assert clause.startswith(relist_prefix), (
            f"{column} no longer leads with the relist CASE: {clause!r}"
        )
        relist_guard, separator, clause = clause.partition(" ELSE ")
        assert separator
        assert clause.endswith(" END")
        clause = clause[: -len(" END")]
        assert "btrim(" in relist_guard and ") != " in relist_guard, (
            f"{column}'s relist branch does not skip a blank incoming value: "
            f"{relist_guard!r}"
        )

    answered_shaped = clause.startswith("CASE WHEN (btrim(")
    length_shaped = clause.startswith("CASE WHEN (coalesce(length(nullif(btrim(")
    guarded = answered_shaped or length_shaped

    assert guarded or column in _UNGUARDED_TEXT_COLUMNS, (
        f"{column} merges on NULL alone, so an empty string from Audible "
        "overwrites whatever is stored. Guard it, or name it in "
        "_UNGUARDED_TEXT_COLUMNS with the reason a blank is a real answer "
        "for that column."
    )

    # The shape check above passes for a guard whose comparison is flipped,
    # since a flipped guard is still a CASE WHEN wrapped around a btrim call.
    # An _answered guard that tests == instead of != keeps only blanks and
    # discards every real answer; a _longer_wins guard that tests < instead
    # of > keeps only the shorter value. Both are the exact inverse of the
    # rule this column exists to enforce, so the operator is checked too.
    guard = clause.partition(" THEN ")[0]
    if answered_shaped:
        assert "!=" in guard, (
            f"{column}'s guard does not test inequality against the blank "
            f"sentinel: {clause!r}"
        )
    elif length_shaped:
        assert ") >" in guard, (
            f"{column}'s length guard does not test for a longer incoming "
            f"value: {clause!r}"
        )


def test_every_text_column_on_the_table_is_accounted_for():
    """The set equality, which the per-column check cannot make on its own.
    It fails in both directions on purpose: a column added to the table and
    left out of all three sets, and a name left behind in one of them after
    the column it described was renamed or dropped. The second matters as
    much as the first — a stale entry in the unguarded map is a standing
    exemption waiting for some future column to be given that name."""
    accounted = (
        set(BLANK_GUARDED_COLUMNS)
        | set(_LENGTH_MERGED_COLUMNS)
        | set(_UNGUARDED_TEXT_COLUMNS)
    )

    assert accounted == set(_text_columns())



# ============================================================
# persist_books_background — CHUNK BOUNDARIES
# ============================================================
# The batched persist slices its book list into transactions of
# _PERSIST_CHUNK_SIZE. _persist_book_chunk is mocked out here so the slicing
# itself is what is measured -- what each chunk then does with a real
# database, including the replay after a lost transaction, is proved in
# tests/integration/test_persist_book_chunk.py.

async def _captured_chunks(books, region="us", **kwargs):
    """
    Drives persist_books_background to completion and returns the chunks it
    handed to _persist_book_chunk, in order.

    create_task is intercepted and its coroutine awaited directly, so the
    slicing runs under the test rather than detached. The chunk lists are
    copied on capture: they are slices of the caller's list, and holding the
    live objects would let a later mutation rewrite what an earlier call is
    asserted to have received. Each chunk opens its own session, so there is
    none to hand in here.
    """
    from app.services.db.persist_queue import persist_books_background

    captured_chunks = []
    captured_regions = []
    captured_confirms = []

    async def _record(chunk, chunk_region, confirm=False):
        captured_chunks.append(list(chunk))
        captured_regions.append(chunk_region)
        captured_confirms.append(confirm)

    captured = {}

    def _fake_create_task(coro):
        captured["coro"] = coro
        return MagicMock()

    with patch("app.services.db.persist_queue.asyncio.create_task", side_effect=_fake_create_task), \
         patch("app.services.db.persist_queue._persist_book_chunk_background", side_effect=_record):
        persist_books_background(books, region, **kwargs)
        await captured["coro"]

    _captured_chunks.confirms = captured_confirms
    return captured_chunks, captured_regions


def _books(count, start=0):
    """count books with distinct ASINs, so a chunk's contents can be checked
    and not merely its length."""
    return [{"asin": f"B0BOOK{i:05d}", "title": f"Book {i}"} for i in range(start, start + count)]


@pytest.mark.asyncio
async def test_persist_books_background_splits_an_exact_multiple_evenly():
    """A list that is an exact multiple of the chunk size produces full
    chunks and no trailing empty one. An empty final chunk would reach
    Postgres as an INSERT with no rows on the cache write."""
    chunks, _ = await _captured_chunks(_books(_PERSIST_CHUNK_SIZE * 2))

    assert [len(c) for c in chunks] == [_PERSIST_CHUNK_SIZE, _PERSIST_CHUNK_SIZE]


@pytest.mark.asyncio
async def test_persist_books_background_carries_one_book_over_the_boundary():
    """One book past an exact multiple gets its own chunk rather than being
    dropped off the end -- the off-by-one that loses the tail of a prolific
    author's catalogue silently, since every other book still persists."""
    chunks, _ = await _captured_chunks(_books(_PERSIST_CHUNK_SIZE + 1))

    assert [len(c) for c in chunks] == [_PERSIST_CHUNK_SIZE, 1]


@pytest.mark.asyncio
async def test_persist_books_background_keeps_one_short_list_in_a_single_chunk():
    """One book under the size stays a single chunk, so the common case of a
    request smaller than the chunk size pays exactly one transaction."""
    chunks, _ = await _captured_chunks(_books(_PERSIST_CHUNK_SIZE - 1))

    assert [len(c) for c in chunks] == [_PERSIST_CHUNK_SIZE - 1]


@pytest.mark.asyncio
async def test_persist_books_background_writes_nothing_for_an_empty_list():
    """No books means no chunk at all, not one empty chunk."""
    chunks, _ = await _captured_chunks([])

    assert chunks == []


@pytest.mark.asyncio
async def test_persist_books_background_writes_nothing_when_no_book_has_an_asin():
    """A list whose books are all unusable collapses to no chunks, the same
    as an empty list -- the ASIN filter runs before the slicing, so an empty
    chunk cannot be produced by filtering either."""
    chunks, _ = await _captured_chunks([{"title": "No ASIN"}, {"asin": None, "title": "Null"}])

    assert chunks == []


@pytest.mark.asyncio
async def test_persist_books_background_chunks_cover_every_book_exactly_once():
    """The chunks reassemble into the original list, in order: nothing
    duplicated across a boundary and nothing skipped at one. Chunk lengths
    alone cannot see a slice that repeated or lost a book while still
    totalling correctly."""
    books = _books(_PERSIST_CHUNK_SIZE * 2 + 7)

    chunks, _ = await _captured_chunks(books)

    assert [book for chunk in chunks for book in chunk] == books


@pytest.mark.asyncio
async def test_persist_books_background_chunks_only_the_books_with_asins():
    """Books without an ASIN are filtered before the slicing, so they neither
    reach a chunk nor take up room in one. Chunking the unfiltered list would
    leave chunks that are short by however many were unusable."""
    books = _books(3) + [{"title": "No ASIN"}] + _books(2, start=3)

    chunks, _ = await _captured_chunks(books)

    assert [book for chunk in chunks for book in chunk] == _books(5)


@pytest.mark.asyncio
async def test_persist_books_background_passes_the_region_to_every_chunk():
    """Every chunk is written for the region the caller asked for. A chunk
    that lost it would key its cache entries under the wrong marketplace, and
    book ASINs are region-specific, so the entry would answer for a book that
    region does not have."""
    _, regions = await _captured_chunks(_books(_PERSIST_CHUNK_SIZE + 1), region="de")

    assert regions == ["de", "de"]


@pytest.mark.asyncio
@pytest.mark.parametrize("kwargs, expected", [({"confirm": True}, True), ({}, False)])
async def test_persist_books_background_hands_the_confirm_flag_to_every_chunk(kwargs, expected):
    """A product fetch asks for the stamp and a listing does not; the flag
    reaches every chunk, never only the first, and defaults to no stamp."""
    await _captured_chunks(_books(_PERSIST_CHUNK_SIZE + 1), **kwargs)

    assert _captured_chunks.confirms == [expected, expected]


def test_persist_chunk_size_matches_the_audible_fetch_chunk():
    """The chunk size is 50 because that is the largest ASIN list a single
    Audible request takes. The two are coupled by intent rather than by a
    shared constant, which is the only reason it is pinned here."""
    assert _PERSIST_CHUNK_SIZE == 50


# ============================================================
# _series_params -- audibleExtras and extrasWithheld
# ============================================================

def test_series_params_binds_the_extras_and_withheld_the_normalizer_produced():
    params = _series_params(
        {"asin": "B0SERIES1X", "name": "S", "region": "us",
         "audibleExtras": {"k": 1}, "extrasWithheld": {"relationships": {"episode": 1}}},
        datetime(2026, 1, 1, tzinfo=timezone.utc),
    )
    assert params["audible_extras"] == {"k": 1}
    assert params["extras_withheld"] == {"relationships": {"episode": 1}}


def test_series_params_binds_none_for_a_series_that_carries_no_extras():
    """A relationship-sourced series carries neither key; None, never an empty
    object, is what lets the merge leave a stored profile untouched."""
    params = _series_params(
        {"asin": "B0SERIES1X", "name": "S", "region": "us"},
        datetime(2026, 1, 1, tzinfo=timezone.utc),
    )
    assert params["audible_extras"] is None and params["extras_withheld"] is None


# ============================================================
# upsert_track — the book row must exist for the region
# ============================================================
# The listing is a child of the (asin, region) book row. The insert is
# conditional on that row in the same statement, so a region the book is not
# stored in is a skipped write with an info line, not a foreign key failure
# logged as an error.

def test_the_track_insert_is_conditional_on_the_book_row_for_the_region():
    sql = str(_track_upsert_sql())
    assert "INSERT INTO tracks (asin, region, chapters, created_at, updated_at) SELECT" in sql
    assert "WHERE EXISTS (SELECT * \nFROM books" in sql
    assert "books.asin = " in sql and "books.region = " in sql


def test_a_track_for_a_region_the_book_is_not_stored_in_is_skipped_quietly(caplog):
    result = MagicMock()
    result.first = MagicMock(return_value=None)
    session = _session(result)
    session.commit = AsyncMock()
    with caplog.at_level(logging.INFO):
        asyncio.run(upsert_track(session, "B0NOBOOK01", {"chapters": [{"t": 1}]}, region="de"))
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]
    assert any("not stored for the region" in r.getMessage() for r in caplog.records)
    assert not any("DB write: track" in r.getMessage() for r in caplog.records)
    session.rollback.assert_not_called()


# ============================================================
# upsert_series_profile — a profile with no region is refused, not logged
# ============================================================

def test_a_series_profile_with_no_region_returns_none_and_logs_no_write(caplog):
    session = _session()
    session.commit = AsyncMock()
    with caplog.at_level(logging.INFO):
        result = asyncio.run(upsert_series_profile(session, {"asin": "B0SERIES01", "name": "Saga"}))
    assert result is None
    session.commit.assert_not_called()
    assert not any("DB write: series" in r.getMessage() for r in caplog.records)
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]


def test_a_series_profile_with_a_region_returns_its_asin_and_logs_the_write(caplog):
    session = _session(MagicMock(), MagicMock())
    session.commit = AsyncMock()
    profile = {"asin": "B0SERIES01", "name": "Saga", "region": "us"}
    with caplog.at_level(logging.INFO):
        result = asyncio.run(upsert_series_profile(session, profile))
    assert result == "B0SERIES01"
    assert any("DB write: series" in r.getMessage() for r in caplog.records)


# ============================================================
# THE CONFIRMATION STAMP, THREADED THROUGH THE HOSTED ENTRY POINTS
# ============================================================

@pytest.mark.parametrize("confirm", [True, False])
def test_the_hosted_writers_hand_confirm_to_the_shared_writers(confirm):
    from app.services.db import writer

    session = AsyncMock()
    book = {"asin": "B0STAMP001", "region": "us", "title": "T"}
    profile = {"asin": "B0SERIES01", "name": "S", "region": "us"}
    author = {"asin": "B0AUTHOR01", "name": "A", "region": "us"}
    with patch.object(writer._books, "write_books", new=AsyncMock()) as books, \
         patch.object(writer._entities, "write_series_profile", new=AsyncMock(return_value="x")) as series, \
         patch.object(writer._entities, "write_author_profile", new=AsyncMock()) as authors, \
         patch.object(writer._entities, "write_track", new=AsyncMock(return_value=1)) as track:
        asyncio.run(writer.upsert_book(session, book, confirm=confirm))
        asyncio.run(writer.upsert_series_profile(session, profile, confirm=confirm))
        asyncio.run(writer.upsert_author_profile(session, author, confirm=confirm))
        asyncio.run(writer.upsert_track(session, "B0STAMP001", {"chapters": []}, region="us", confirm=confirm))

    assert books.await_args.kwargs["confirm"] is confirm
    assert series.await_args.kwargs["confirm"] is confirm
    assert authors.await_args.kwargs["confirm"] is confirm
    assert track.await_args.kwargs["confirm"] is confirm


def test_the_hosted_writers_stamp_nothing_unless_asked():
    from app.services.db import writer

    session = AsyncMock()
    with patch.object(writer._books, "write_books", new=AsyncMock()) as books, \
         patch.object(writer._entities, "write_series_profile", new=AsyncMock(return_value="x")) as series, \
         patch.object(writer._entities, "write_author_profile", new=AsyncMock()) as authors, \
         patch.object(writer._entities, "write_track", new=AsyncMock(return_value=1)) as track:
        asyncio.run(writer.upsert_book(session, {"asin": "B0STAMP001"}))
        asyncio.run(writer.upsert_series_profile(
            session, {"asin": "B0SERIES01", "name": "S", "region": "us"}
        ))
        asyncio.run(writer.upsert_author_profile(
            session, {"asin": "B0AUTHOR01", "name": "A", "region": "us"}
        ))
        asyncio.run(writer.upsert_track(session, "B0STAMP001", {"chapters": []}, region="us"))

    for mock in (books, series, authors, track):
        assert mock.await_args.kwargs["confirm"] is False


@pytest.mark.parametrize("name", [None, "", "   "])
def test_an_author_profile_with_no_usable_name_writes_nothing_and_does_not_raise(name):
    from app.services.db import writer

    session = AsyncMock()
    with patch.object(writer._entities, "write_author_profile", new=AsyncMock()) as authors:
        asyncio.run(writer.upsert_author_profile(
            session, {"asin": "B0AUTHOR01", "name": name, "region": "us"}
        ))
    authors.assert_not_awaited()


def test_an_author_profile_with_a_name_is_still_written():
    from app.services.db import writer

    session = AsyncMock()
    with patch.object(writer._entities, "write_author_profile", new=AsyncMock()) as authors:
        asyncio.run(writer.upsert_author_profile(
            session, {"asin": "B0AUTHOR01", "name": " A ", "region": "us"}
        ))
    authors.assert_awaited_once()
