"""
The hosted revision that adds the series profile fields, the profile_checked_at
stamps and the two walk indexes, on real Postgres: upgrade keeps rows and leaves
the new columns NULL, the indexes are valid and partial, the downgrade removes
only them, and a rerun after the stamp is rewound is harmless.
"""

# Third party
import pytest
from sqlalchemy import create_engine, text

# Local
from tests.integration._scratch import build_template, clone, drop_database, run_alembic

BEFORE = "a7c3e91d5b24"
HEAD = "7d0b8ad68d38"
SERIES_COLUMNS = ["authors", "genres", "narrators", "num_ratings", "num_reviews", "profile_checked_at", "rating"]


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


def _series_columns(sync_url):
    return [r[0] for r in _sql(
        sync_url,
        "SELECT column_name FROM information_schema.columns WHERE table_name = 'series' "
        f"AND column_name IN ({', '.join(repr(c) for c in SERIES_COLUMNS)}) ORDER BY 1",
    )]


def _indexes(sync_url):
    return _sql(
        sync_url,
        "SELECT i.indexrelid::regclass::text, i.indisvalid, pg_get_expr(i.indpred, i.indrelid) "
        "FROM pg_index i WHERE i.indexrelid::regclass::text IN "
        "('ix_series_unfetched', 'ix_authors_profile_check') ORDER BY 1",
    )


def _seed(sync_url):
    _sql(sync_url, (
        "INSERT INTO series (asin, title, region, description, fetched_description, created_at, updated_at) "
        "VALUES ('B0PROFSER1', 's', 'us', 'plain', false, now(), now())"
    ))
    _sql(sync_url, (
        "INSERT INTO authors (asin, name, region, fetched_description, created_at, updated_at) "
        "VALUES ('B0PROFAUT1', 'a', 'us', false, now(), now())"
    ))


@pytest.mark.integration
@pytest.mark.timeout(600)
def test_the_upgrade_adds_nullable_columns_and_valid_partial_indexes_and_keeps_rows(db):
    sync_url, async_url = db
    assert _series_columns(sync_url) == [] and _indexes(sync_url) == []
    _seed(sync_url)

    run_alembic(async_url, "upgrade", HEAD)

    assert _series_columns(sync_url) == SERIES_COLUMNS
    types = dict(_sql(sync_url, (
        "SELECT column_name, data_type FROM information_schema.columns WHERE table_name = 'series' "
        "AND column_name IN ('authors', 'rating', 'num_ratings', 'profile_checked_at')")))
    assert types == {"authors": "jsonb", "rating": "double precision", "num_ratings": "integer",
                     "profile_checked_at": "timestamp with time zone"}
    assert _sql(sync_url, "SELECT is_nullable FROM information_schema.columns WHERE "
                          "table_name = 'authors' AND column_name = 'profile_checked_at'") == [("YES",)]
    assert _indexes(sync_url) == [
        ("ix_authors_profile_check", True, "(asin IS NOT NULL)"),
        ("ix_series_unfetched", True, "(profile_checked_at IS NULL)"),
    ]
    assert _sql(sync_url, "SELECT authors, rating, profile_checked_at FROM series") == [(None, None, None)]
    assert _sql(sync_url, "SELECT profile_checked_at FROM authors") == [(None,)]
    assert _sql(sync_url, "SELECT version_num FROM alembic_version") == [(HEAD,)]


@pytest.mark.integration
@pytest.mark.timeout(600)
def test_the_downgrade_drops_only_its_own_and_keeps_the_rows(db):
    sync_url, async_url = db
    run_alembic(async_url, "upgrade", HEAD)
    _seed(sync_url)
    _sql(sync_url, "UPDATE series SET authors = '[]'::jsonb, rating = 4.5, profile_checked_at = now()")

    run_alembic(async_url, "downgrade", BEFORE)

    assert _series_columns(sync_url) == [] and _indexes(sync_url) == []
    assert _sql(sync_url, "SELECT column_name FROM information_schema.columns WHERE "
                          "table_name = 'authors' AND column_name = 'profile_checked_at'") == []
    assert _sql(sync_url, "SELECT asin, description FROM series") == [("B0PROFSER1", "plain")]
    assert _sql(sync_url, "SELECT asin, name FROM authors") == [("B0PROFAUT1", "a")]
    assert _sql(sync_url, "SELECT version_num FROM alembic_version") == [(BEFORE,)]


@pytest.mark.integration
@pytest.mark.timeout(600)
def test_a_rerun_after_the_stamp_is_rewound_is_harmless_and_keeps_stored_values(db):
    sync_url, async_url = db
    run_alembic(async_url, "upgrade", HEAD)
    _seed(sync_url)
    _sql(sync_url, "UPDATE series SET rating = 4.5, authors = '[{\"name\": \"x\"}]'::jsonb")
    _sql(sync_url, f"UPDATE alembic_version SET version_num = '{BEFORE}'")

    run_alembic(async_url, "upgrade", HEAD)

    assert _series_columns(sync_url) == SERIES_COLUMNS
    assert [i[1] for i in _indexes(sync_url)] == [True, True]
    assert _sql(sync_url, "SELECT rating, authors->0->>'name' FROM series") == [(4.5, "x")]
    assert _sql(sync_url, "SELECT version_num FROM alembic_version") == [(HEAD,)]
