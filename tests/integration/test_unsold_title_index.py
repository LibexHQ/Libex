"""
The migration behind the stored fill's index, on real Postgres: it builds
CONCURRENTLY, is partial on the unsold state and trigram over the folded title,
replaces an INVALID leftover from a killed build, leaves a valid index alone,
keeps books readable while the build waits on an older snapshot, and a
downgrade removes it. The index is used by the fill's own read.
"""

# Standard library
import threading
import time

# Third party
import pytest
from sqlalchemy import create_engine, text

# Local
from libex_core.storage.models import UNSOLD_PRODUCT_STATE
from tests.integration._scratch import (
    build_template,
    clone,
    drop_database,
    run_alembic,
)

pytestmark = [pytest.mark.integration, pytest.mark.timeout(300)]

BEFORE = "c5e8a2d94f16"
NAME = "ix_books_unsold_fold_title_gin"


@pytest.fixture(scope="module")
def template():
    name = build_template(BEFORE)
    yield name
    drop_database(name)


@pytest.fixture
def db(template):
    name, sync_url, async_url = clone(template)
    yield sync_url, async_url
    drop_database(name)


def _index(sync_url):
    eng = create_engine(sync_url)
    try:
        with eng.connect() as c:
            return c.execute(
                text(
                    "SELECT i.indisvalid, pg_get_indexdef(i.indexrelid) FROM pg_index i "
                    "WHERE i.indexrelid = to_regclass(:n)"
                ),
                {"n": NAME},
            ).first()
    finally:
        eng.dispose()


def _oid(sync_url):
    eng = create_engine(sync_url)
    try:
        with eng.connect() as c:
            return c.execute(text("SELECT to_regclass(:n)::oid"), {"n": NAME}).scalar()
    finally:
        eng.dispose()


def _rewind(sync_url):
    eng = create_engine(sync_url, isolation_level="AUTOCOMMIT")
    with eng.connect() as c:
        # Puts the chain back before the revision so upgrade runs it again.
        c.execute(text("UPDATE alembic_version SET version_num = :v"), {"v": BEFORE})
    eng.dispose()


def test_upgrade_builds_a_valid_partial_trigram_index_on_the_unsold_rows(db):
    sync_url, async_url = db
    assert _index(sync_url) is None
    run_alembic(async_url, "upgrade", "head")
    valid, definition = _index(sync_url)
    assert valid
    assert "USING gin" in definition and "gin_trgm_ops" in definition
    assert "libex_fold(normalize(((title || ' '::text) || coalesce(subtitle, ''::text)), nfkc))" in definition.lower()
    assert f"WHERE (product_state = '{UNSOLD_PRODUCT_STATE}'::text)" in definition


def test_the_index_holds_only_the_unsold_rows(db):
    sync_url, async_url = db
    run_alembic(async_url, "upgrade", "head")
    eng = create_engine(sync_url, isolation_level="AUTOCOMMIT")
    with eng.connect() as c:
        c.execute(text(
            "INSERT INTO books (asin, region, title, product_state, explicit, whisper_sync, has_pdf, "
            "is_listenable, is_buyable, is_vvab, created_at, updated_at) VALUES "
            f"('B0UNSOLD01', 'us', 'Atlantis Complex', '{UNSOLD_PRODUCT_STATE}', false, false, false, true, false, false, now(), now()), "
            "('B0SOLD0001', 'us', 'Atlantis Complex', 'AVAILABLE', false, false, false, true, true, false, now(), now())"
        ))
        c.execute(text("SET enable_seqscan = off"))
        plan = "\n".join(r[0] for r in c.execute(text(
            "EXPLAIN SELECT asin FROM books WHERE product_state = :s "
            "AND public.libex_fold('atlantis') OPERATOR(public.<%) public.libex_fold(normalize(title || ' ' || coalesce(subtitle, ''), NFKC))"
        ), {"s": UNSOLD_PRODUCT_STATE}).all())
        # The sold row's predicate is not the index's, so it cannot be answered from it.
        sold_plan = "\n".join(r[0] for r in c.execute(text(
            "EXPLAIN SELECT asin FROM books WHERE product_state = 'AVAILABLE' "
            "AND public.libex_fold('atlantis') OPERATOR(public.<%) public.libex_fold(normalize(title || ' ' || coalesce(subtitle, ''), NFKC))"
        )).all())
    eng.dispose()
    assert NAME in plan, plan
    assert NAME not in sold_plan, sold_plan


def test_an_invalid_leftover_is_replaced_on_rerun(db):
    sync_url, async_url = db
    run_alembic(async_url, "upgrade", "head")
    eng = create_engine(sync_url, isolation_level="AUTOCOMMIT")
    with eng.connect() as c:
        # What a killed CONCURRENTLY build leaves behind.
        c.execute(text("UPDATE pg_index SET indisvalid = false WHERE indexrelid = to_regclass(:n)"), {"n": NAME})
    eng.dispose()
    assert _index(sync_url)[0] is False
    _rewind(sync_url)
    run_alembic(async_url, "upgrade", "head")
    assert _index(sync_url)[0] is True


def test_a_valid_index_is_left_in_place_on_rerun(db):
    sync_url, async_url = db
    run_alembic(async_url, "upgrade", "head")
    before = _oid(sync_url)
    assert before is not None
    _rewind(sync_url)
    run_alembic(async_url, "upgrade", "head")
    assert _oid(sync_url) == before


def test_downgrade_removes_the_index_and_nothing_else(db):
    sync_url, async_url = db
    run_alembic(async_url, "upgrade", "head")
    run_alembic(async_url, "downgrade", BEFORE)
    assert _index(sync_url) is None
    eng = create_engine(sync_url)
    with eng.connect() as c:
        assert c.execute(text("SELECT to_regclass('ix_books_fold_title_gin') IS NOT NULL")).scalar()
    eng.dispose()


def _capture(errors, fn, *args):
    try:
        fn(*args)
    except Exception as exc:  # noqa: BLE001 - handed back to the test thread
        errors.append(exc)


def test_books_stays_readable_while_the_build_waits_on_an_older_snapshot(db):
    sync_url, async_url = db
    engines = [
        create_engine(sync_url, isolation_level="REPEATABLE READ"),
        create_engine(sync_url, isolation_level="AUTOCOMMIT"),
        create_engine(sync_url, isolation_level="AUTOCOMMIT"),
    ]
    holder, reader, watcher = (e.connect() for e in engines)
    errors = []
    try:
        # An open snapshot older than the build, which the concurrent build must wait out.
        holder.execute(text("SELECT 1 FROM authors LIMIT 1"))
        thread = threading.Thread(target=lambda: _capture(errors, run_alembic, async_url, "upgrade", "head"))
        thread.start()
        deadline = time.monotonic() + 60
        waiting = 0
        while thread.is_alive() and time.monotonic() < deadline:
            waiting = watcher.execute(text(
                "SELECT count(*) FROM pg_stat_activity "
                "WHERE query LIKE 'CREATE INDEX CONCURRENTLY%' AND wait_event_type = 'Lock' "
                "AND datname = current_database()"
            )).scalar()
            if waiting:
                break
            time.sleep(0.2)
        assert waiting, "the build never reached its wait"
        reader.execute(text("SET statement_timeout = '2s'"))
        assert reader.execute(text("SELECT 1 FROM books LIMIT 1")).all() == []
        # Longer than a 5s lock_timeout would allow, so one put on the build fails here.
        time.sleep(6)
        assert thread.is_alive() and errors == []
        holder.rollback()
        thread.join(60)
        assert not thread.is_alive()
        assert errors == []
        assert _index(sync_url)[0] is True
    finally:
        for c in (holder, reader, watcher):
            c.close()
        for e in engines:
            e.dispose()
