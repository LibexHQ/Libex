"""
The hosted revision that adds books.goodreads_ratings, books.sample_url,
books.is_preview_enabled and the preview walk index, on real Postgres: upgrade
keeps rows and leaves the new columns NULL, the index is valid and partial, the
downgrade removes only them, and a rerun after the stamp is rewound is harmless.
"""

# Third party
import pytest
from sqlalchemy import create_engine, text

# Local
from tests.integration._scratch import build_template, clone, drop_database, run_alembic

BEFORE = "7d0b8ad68d38"
HEAD = "c5e8a2d94f16"
COLUMNS = ["goodreads_ratings", "is_preview_enabled", "sample_url"]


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


def _sql(sync_url, sql):
    eng = create_engine(sync_url, isolation_level="AUTOCOMMIT")
    try:
        with eng.connect() as c:
            result = c.execute(text(sql))
            return result.all() if result.returns_rows else None
    finally:
        eng.dispose()


def _columns(sync_url):
    return [r[0] for r in _sql(
        sync_url,
        "SELECT column_name FROM information_schema.columns WHERE table_name = 'books' "
        f"AND column_name IN ({', '.join(repr(c) for c in COLUMNS)}) ORDER BY 1",
    )]


def _indexes(sync_url):
    return _sql(
        sync_url,
        "SELECT i.indexrelid::regclass::text, i.indisvalid, pg_get_expr(i.indpred, i.indrelid) "
        "FROM pg_index i WHERE i.indexrelid::regclass::text = 'ix_books_preview_unfetched'",
    )


def _seed(sync_url):
    _sql(sync_url, (
        "INSERT INTO books (asin, title, region, explicit, whisper_sync, has_pdf, "
        "is_listenable, is_buyable, is_vvab, created_at, updated_at) "
        "VALUES ('B0PREVBK01', 't', 'us', false, false, false, true, true, false, now(), now())"
    ))


@pytest.mark.integration
@pytest.mark.timeout(600)
def test_the_upgrade_adds_nullable_columns_and_a_valid_partial_index_and_keeps_rows(db):
    sync_url, async_url = db
    assert _columns(sync_url) == [] and _indexes(sync_url) == []
    _seed(sync_url)

    run_alembic(async_url, "upgrade", HEAD)

    assert _columns(sync_url) == COLUMNS
    types = dict(_sql(sync_url, (
        "SELECT column_name, data_type FROM information_schema.columns WHERE table_name = 'books' "
        "AND column_name IN ('goodreads_ratings', 'sample_url', 'is_preview_enabled')")))
    assert types == {"goodreads_ratings": "jsonb", "sample_url": "text", "is_preview_enabled": "boolean"}
    nullable = _sql(sync_url, "SELECT DISTINCT is_nullable FROM information_schema.columns WHERE "
                              "table_name = 'books' AND column_name IN ('goodreads_ratings', "
                              "'sample_url', 'is_preview_enabled')")
    assert nullable == [("YES",)]
    assert _indexes(sync_url) == [("ix_books_preview_unfetched", True, "(is_preview_enabled IS NULL)")]
    assert _sql(sync_url, "SELECT goodreads_ratings, sample_url, is_preview_enabled FROM books") == [
        (None, None, None)]
    assert _sql(sync_url, "SELECT version_num FROM alembic_version") == [(HEAD,)]


@pytest.mark.integration
@pytest.mark.timeout(600)
def test_the_downgrade_drops_only_its_own_and_keeps_the_rows(db):
    sync_url, async_url = db
    run_alembic(async_url, "upgrade", HEAD)
    _seed(sync_url)
    _sql(sync_url, "UPDATE books SET goodreads_ratings = '{}'::jsonb, sample_url = 'u', is_preview_enabled = true")

    run_alembic(async_url, "downgrade", BEFORE)

    assert _columns(sync_url) == [] and _indexes(sync_url) == []
    assert _sql(sync_url, "SELECT asin, title FROM books") == [("B0PREVBK01", "t")]
    assert _sql(sync_url, "SELECT version_num FROM alembic_version") == [(BEFORE,)]


@pytest.mark.integration
@pytest.mark.timeout(600)
def test_a_rerun_after_the_stamp_is_rewound_is_harmless_and_keeps_stored_values(db):
    sync_url, async_url = db
    run_alembic(async_url, "upgrade", HEAD)
    _seed(sync_url)
    _sql(sync_url, "UPDATE books SET sample_url = 'u', is_preview_enabled = false, "
                   "goodreads_ratings = '{\"rating\": \"4.0 on\"}'::jsonb")
    _sql(sync_url, f"UPDATE alembic_version SET version_num = '{BEFORE}'")

    run_alembic(async_url, "upgrade", HEAD)

    assert _columns(sync_url) == COLUMNS
    assert [i[1] for i in _indexes(sync_url)] == [True]
    assert _sql(sync_url, "SELECT sample_url, is_preview_enabled, goodreads_ratings->>'rating' FROM books") == [
        ("u", False, "4.0 on")]
    assert _sql(sync_url, "SELECT version_num FROM alembic_version") == [(HEAD,)]
