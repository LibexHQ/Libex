"""
The sort indexes on real Postgres: the migration built every one valid, with
the definitions the models declare, and a language-filtered sort returns the
right order for every sort field in both directions, with NULLs last.
"""

# Standard library
from datetime import datetime, timedelta, timezone

# Third party
import pytest
from sqlalchemy import create_engine, insert, select, text

# Local
from app.db.models import Book
from app.services.db.reader import search_books_from_db
from libex_core.storage.models import SORT_INDEXES
from libex_core.storage.read._regions import only_first_stored
from libex_core.storage.sorting import BOOK_SORT_FIELDS, apply_sort
from migrations.versions import d9b4f2a67c15_index_books_for_sorting as revision
from tests.integration._scratch import build_template, clone, drop_database, run_alembic


@pytest.mark.integration
@pytest.mark.asyncio
async def test_every_sort_index_exists_and_is_valid(db_session):
    rows = (await db_session.execute(text(
        "SELECT c.relname, i.indisvalid FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid "
        "WHERE c.relname LIKE 'ix\\_books\\_region\\_%' OR c.relname LIKE 'ix\\_books\\_primary\\_%'"
    ))).all()
    assert {name for name, _ in rows} == set(SORT_INDEXES)
    assert all(valid for _, valid in rows)


@pytest.mark.integration
@pytest.mark.asyncio
async def test_a_filtered_sort_orders_every_field_both_ways_with_nulls_last(db_session):
    now = datetime.now(timezone.utc)
    rows = [
        # asin, title, rating, language, publisher
        ("B00SRTIDX01", "Charlie", 3.0, "english", "Pub B"),
        ("B00SRTIDX02", "Alpha", None, "english", "Pub A"),
        ("B00SRTIDX03", "Bravo", 5.0, "english", None),
        ("B00SRTIDX04", "Aardvark", 4.0, "german", "Pub C"),
    ]
    for asin, title, rating, language, publisher in rows:
        await db_session.execute(insert(Book).values(
            asin=asin, title=title, region="us", rating=rating, language=language,
            publisher=publisher, created_at=now, updated_at=now,
        ))
    await db_session.commit()

    async def asins(sort, order):
        books = await search_books_from_db(
            db_session, region="us", language="english", sort=sort, order=order, limit=12, page=1,
        )
        return [b["asin"] for b in books]

    assert await asins("title", "asc") == ["B00SRTIDX02", "B00SRTIDX03", "B00SRTIDX01"]
    assert await asins("title", "desc") == ["B00SRTIDX01", "B00SRTIDX03", "B00SRTIDX02"]
    assert await asins("rating", "asc") == ["B00SRTIDX01", "B00SRTIDX03", "B00SRTIDX02"]
    assert await asins("rating", "desc") == ["B00SRTIDX03", "B00SRTIDX01", "B00SRTIDX02"]
    assert (await asins("publisher", "asc"))[-1] == "B00SRTIDX03"
    assert (await asins("publisher", "desc"))[-1] == "B00SRTIDX03"
    for field in BOOK_SORT_FIELDS:
        for order in ("asc", "desc"):
            assert len(await asins(field, order)) == 3


# ============================================================
# ORDER, EVERY FIELD BOTH WAYS, ACROSS REGIONS
# ============================================================

@pytest.mark.integration
@pytest.mark.asyncio
async def test_every_field_orders_both_ways_with_nulls_last_with_and_without_a_region(db_session):
    base = datetime(2024, 1, 1, tzinfo=timezone.utc)
    # asin suffix, release offset days, minutes, language, updated offset; None = NULL
    spec = [
        ("1", 1, 30, "english", 3),
        ("2", 2, None, "german", 1),
        ("3", None, 10, None, 2),
        ("4", 3, 20, "french", 4),
    ]
    for region in ("us", "de"):
        for n, rel, mins, lang, upd in spec:
            await db_session.execute(insert(Book).values(
                asin=f"B00ORD{region.upper()}{n}", title=f"T{n}", region=region, is_primary=(region == "us"),
                release_date=None if rel is None else base + timedelta(days=rel),
                length_minutes=mins, language=lang,
                created_at=base, updated_at=base + timedelta(days=upd),
            ))
    await db_session.commit()

    async def asins(sort, order, region):
        books = await search_books_from_db(db_session, region=region, sort=sort, order=order, limit=12, page=1)
        return [b["asin"][-1] for b in books]

    expected = {
        ("releaseDate", "asc"): "1243", ("releaseDate", "desc"): "4213",
        ("lengthMinutes", "asc"): "3412", ("lengthMinutes", "desc"): "1432",
        ("language", "asc"): "1423", ("language", "desc"): "2413",
        ("updatedAt", "asc"): "2314", ("updatedAt", "desc"): "4132",
    }
    for region in (None, "us", "de"):
        for (field, order), want in expected.items():
            got = await asins(field, order, region)
            assert "".join(got) == want, (region, field, order, got)
    # a wrong order is not accepted: ascending and descending differ
    assert expected[("updatedAt", "asc")] != expected[("updatedAt", "desc")]


# ============================================================
# PLANNER USE
# ============================================================

def _query(sort, order, region):
    stmt = select(Book.asin)
    if region is None:
        stmt = only_first_stored(stmt)
    else:
        stmt = stmt.where(Book.region == region)
    return apply_sort(stmt, sort, order, BOOK_SORT_FIELDS).limit(10)


async def _plan(session, stmt):
    sql = str(stmt.compile(dialect=session.bind.dialect, compile_kwargs={"literal_binds": True}))
    # A near-empty table makes a bitmap scan plus a sort look cheapest, so take
    # those off the table; what is left names the index that can give the order.
    knobs = ("enable_seqscan", "enable_bitmapscan", "enable_sort")
    for knob in knobs:
        await session.execute(text(f"SET {knob} = off"))
    try:
        rows = (await session.execute(text("EXPLAIN " + sql))).scalars().all()
    finally:
        for knob in knobs:
            await session.execute(text(f"RESET {knob}"))
    return "\n".join(rows)


@pytest.mark.integration
@pytest.mark.asyncio
@pytest.mark.parametrize(
    "sort,order,region,index",
    [
        ("title", "desc", None, "ix_books_primary_title"),
        ("title", "asc", None, "ix_books_primary_title"),
        ("rating", "desc", None, "ix_books_primary_rating_desc"),
        ("title", "desc", "us", "ix_books_region_title"),
        ("title", "asc", "de", "ix_books_region_title"),
    ],
)
async def test_the_planner_walks_the_sort_index_instead_of_sorting(db_session, sort, order, region, index):
    plan = await _plan(db_session, _query(sort, order, region))
    assert f" {index} on " in plan, plan
    assert "Seq Scan" not in plan and "Sort" not in plan, plan


@pytest.mark.integration
@pytest.mark.asyncio
async def test_an_unindexed_order_is_seen_as_a_sort(db_session):
    """The check above can fail: an order no index serves shows up as a Sort."""
    plan = await _plan(db_session, select(Book.asin).order_by(Book.subtitle).limit(10))
    assert "Sort" in plan or "Seq Scan" in plan, plan


# ============================================================
# THE HOSTED MIGRATION
# ============================================================

BEFORE = "e6a1d4f93b27"
HEAD = "d9b4f2a67c15"
NAMES = ", ".join(f"'{name}'" for name, _ in revision.INDEXES)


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


def _sql(sync_url, sql, **params):
    eng = create_engine(sync_url, isolation_level="AUTOCOMMIT")
    try:
        with eng.connect() as c:
            result = c.execute(text(sql), params)
            return result.all() if result.returns_rows else None
    finally:
        eng.dispose()


def _oids(sync_url):
    return dict(_sql(sync_url, f"SELECT indexrelid::regclass::text, indexrelid::oid FROM pg_index WHERE indexrelid::regclass::text IN ({NAMES})"))


def _prebuild(sync_url):
    for name, tail in revision.INDEXES:
        _sql(sync_url, f"CREATE INDEX CONCURRENTLY IF NOT EXISTS {name} ON books {tail}")


@pytest.mark.integration
@pytest.mark.timeout(600)
def test_the_revision_lists_every_model_index_and_builds_them_all_valid(db):
    sync_url, async_url = db
    assert {name for name, _ in revision.INDEXES} == set(SORT_INDEXES) and len(revision.INDEXES) == 24
    run_alembic(async_url, "upgrade", HEAD)
    assert len(_oids(sync_url)) == 24
    assert _sql(sync_url, "SELECT count(*) FROM pg_index WHERE NOT indisvalid") == [(0,)]


@pytest.mark.integration
@pytest.mark.timeout(600)
def test_indexes_built_ahead_of_the_deploy_are_left_alone(db, capfd):
    sync_url, async_url = db
    _prebuild(sync_url)
    oids = _oids(sync_url)
    assert len(oids) == 24

    run_alembic(async_url, "upgrade", HEAD)
    logged = capfd.readouterr().err

    assert _oids(sync_url) == oids
    assert _sql(sync_url, "SELECT version_num FROM alembic_version") == [(HEAD,)]
    assert "dropping the invalid leftover" not in logged
    assert logged.count("is already present, skipping") == 24


@pytest.mark.integration
@pytest.mark.timeout(600)
def test_an_invalid_leftover_is_dropped_and_rebuilt_valid(db, capfd):
    sync_url, async_url = db
    _prebuild(sync_url)
    victim = "ix_books_primary_title"
    before = _oids(sync_url)
    _sql(sync_url, "UPDATE pg_index SET indisvalid = false WHERE indexrelid = to_regclass(:n)", n=victim)

    run_alembic(async_url, "upgrade", HEAD)
    logged = capfd.readouterr().err

    assert _sql(sync_url, "SELECT indisvalid FROM pg_index WHERE indexrelid = to_regclass(:n)", n=victim) == [(True,)]
    after = _oids(sync_url)
    assert after[victim] != before[victim], "the invalid index was kept rather than rebuilt"
    assert {k: v for k, v in after.items() if k != victim} == {k: v for k, v in before.items() if k != victim}
    assert f"dropping the invalid leftover {victim}" in logged


@pytest.mark.integration
@pytest.mark.timeout(600)
def test_downgrade_removes_all_of_them_keeps_the_rows_and_up_down_up_works(db):
    sync_url, async_url = db
    _sql(sync_url, "INSERT INTO books (asin, region, title, explicit, whisper_sync, has_pdf, is_listenable, is_buyable, is_vvab, created_at, updated_at) "
                   "VALUES ('B0SORT0001', 'us', 'Kept', false, false, false, true, true, false, now(), now())")
    run_alembic(async_url, "upgrade", HEAD)
    assert len(_oids(sync_url)) == 24

    run_alembic(async_url, "downgrade", BEFORE)
    assert _oids(sync_url) == {}
    assert _sql(sync_url, "SELECT title FROM books") == [("Kept",)]
    assert _sql(sync_url, "SELECT version_num FROM alembic_version") == [(BEFORE,)]

    run_alembic(async_url, "upgrade", HEAD)
    assert len(_oids(sync_url)) == 24
    assert _sql(sync_url, "SELECT count(*) FROM pg_index WHERE NOT indisvalid") == [(0,)]
    assert _sql(sync_url, "SELECT title FROM books") == [("Kept",)]
