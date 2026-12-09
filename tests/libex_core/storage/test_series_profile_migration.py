"""
The revision that adds the series profile fields (authors, narrators, genres,
rating, num_ratings, num_reviews), the two profile_checked_at stamps and the two
refresh-walk indexes, in both chains. The core chain runs on SQLite here, up,
down and up again with rows in place; the hosted chain's Postgres run is in the
integration suite.
"""

# Standard library
import importlib.util
from pathlib import Path
from unittest.mock import patch

# Third party
import pytest
import sqlalchemy as sa
from alembic import command
from sqlalchemy import create_engine, inspect

# Local
from libex_core.storage.base import Base
from libex_core.storage.dialect import configure_sqlite
from libex_core.storage.models import Author, Series
from libex_core.storage.upgrade import _config, set_foreign_keys

ROOT = Path(__file__).resolve().parents[3]
REVISION = "7d0b8ad68d38"
PARENT = "a7c3e91d5b24"
SERIES_ADDED = {"authors", "narrators", "genres", "rating", "num_ratings", "num_reviews", "profile_checked_at"}
INDEXES = {"ix_series_unfetched": "series", "ix_authors_profile_check": "authors"}
STAMP = "2026-01-01 00:00:00"


def _load(directory: Path, name: str):
    path = next(directory.glob(f"{REVISION}_*.py"))
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


CORE = _load(ROOT / "libex_core" / "storage" / "migrations" / "versions", "core_series_profile")
HOSTED = _load(ROOT / "migrations" / "versions", "hosted_series_profile")


@pytest.fixture
def engine(tmp_path):
    eng = create_engine(f"sqlite:///{tmp_path / 'store.db'}")
    configure_sqlite(eng, wal=False)
    yield eng
    eng.dispose()


def _run(engine, revision, *, down=False):
    with engine.connect() as connection:
        set_foreign_keys(connection, False)
        try:
            with connection.begin():
                (command.downgrade if down else command.upgrade)(_config(connection), revision)
        finally:
            set_foreign_keys(connection, True)


def _columns(engine, table):
    return {c["name"]: c for c in inspect(engine).get_columns(table)}


def _index_names(engine, table):
    return {i["name"] for i in inspect(engine).get_indexes(table)}


def _insert_rows(engine):
    with engine.begin() as c:
        c.exec_driver_sql(
            "INSERT INTO series (asin, title, region, description, fetched_description, created_at, updated_at) "
            f"VALUES ('S1', 's', 'us', 'plain', 0, '{STAMP}', '{STAMP}')"
        )
        c.exec_driver_sql(
            "INSERT INTO authors (asin, name, region, fetched_description, created_at, updated_at) "
            f"VALUES ('A1', 'a', 'us', 0, '{STAMP}', '{STAMP}')"
        )


def test_the_core_revision_adds_nullable_columns_and_indexes_and_keeps_rows_null(engine):
    _run(engine, PARENT)
    assert not SERIES_ADDED & set(_columns(engine, "series"))
    _insert_rows(engine)

    _run(engine, REVISION)

    series = _columns(engine, "series")
    for name in SERIES_ADDED:
        assert series[name]["nullable"] and series[name]["default"] is None, name
    assert _columns(engine, "authors")["profile_checked_at"]["nullable"]
    for index, table in INDEXES.items():
        assert index in _index_names(engine, table)
    with engine.connect() as c:
        row = c.exec_driver_sql(
            "SELECT description, authors, narrators, genres, rating, num_ratings, num_reviews, profile_checked_at "
            "FROM series"
        ).one()
        assert row == ("plain", None, None, None, None, None, None, None)
        assert c.exec_driver_sql("SELECT profile_checked_at FROM authors").scalar() is None


def test_the_core_revision_goes_back_down_dropping_only_its_own_and_runs_up_again(engine):
    _run(engine, REVISION)
    _insert_rows(engine)
    with engine.begin() as c:
        c.exec_driver_sql("UPDATE series SET authors = '[]', rating = 4.5, profile_checked_at = '2026-01-02 00:00:00'")

    _run(engine, PARENT, down=True)

    assert not SERIES_ADDED & set(_columns(engine, "series"))
    assert "profile_checked_at" not in _columns(engine, "authors")
    for index, table in INDEXES.items():
        assert index not in _index_names(engine, table)
    with engine.connect() as c:
        assert c.exec_driver_sql("SELECT asin, title, description FROM series").one() == ("S1", "s", "plain")
        assert c.exec_driver_sql("SELECT asin, name FROM authors").one() == ("A1", "a")
    _run(engine, REVISION)
    assert SERIES_ADDED <= set(_columns(engine, "series"))


def test_the_migrated_schema_matches_the_models(engine):
    _run(engine, REVISION)
    for model in (Series, Author):
        table = model.__table__
        assert set(_columns(engine, table.name)) == {c.name for c in table.columns}, table.name
        for index in table.indexes:
            if index.name in INDEXES:
                assert index.name in _index_names(engine, table.name)
    series = Base.metadata.tables["series"].columns
    assert isinstance(series["rating"].type, sa.Double)
    assert isinstance(series["num_ratings"].type, sa.Integer)
    assert all(series[n].nullable and series[n].default is None for n in SERIES_ADDED)


def test_both_chains_carry_the_revision_on_the_same_parent():
    assert CORE.down_revision == PARENT and HOSTED.down_revision == PARENT
    assert CORE.revision == HOSTED.revision == REVISION


def _hosted_sql(step):
    statements = []
    # Offline, so no database is asked whether an index is already valid.
    with patch.object(HOSTED, "op") as op, patch.object(HOSTED, "context") as context:
        context.is_offline_mode.return_value = True
        op.execute.side_effect = lambda sql: statements.append(str(sql))
        step()
    return statements


def test_the_hosted_upgrade_bounds_its_lock_then_adds_each_column_only_if_missing():
    statements = _hosted_sql(HOSTED.upgrade)
    assert statements[0] == "SET LOCAL lock_timeout = '5s'"
    adds = [s for s in statements if "ADD COLUMN" in s]
    assert len(adds) == 8
    assert all("ADD COLUMN IF NOT EXISTS" in s for s in adds)
    assert not [s for s in adds if "DEFAULT" in s or "NOT NULL" in s]
    assert "ALTER TABLE authors ADD COLUMN IF NOT EXISTS profile_checked_at TIMESTAMP WITH TIME ZONE" in adds
    assert "ALTER TABLE series ADD COLUMN IF NOT EXISTS authors JSONB" in adds
    assert sorted(s for s in statements if s.startswith("CREATE INDEX")) == [
        "CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_authors_profile_check ON authors "
        "(profile_checked_at, asin, region) WHERE asin IS NOT NULL",
        "CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_series_unfetched ON series "
        "(asin, region) WHERE profile_checked_at IS NULL",
    ]


def test_the_hosted_downgrade_drops_every_column_and_index_if_present():
    statements = _hosted_sql(HOSTED.downgrade)
    drops = [s for s in statements if "DROP COLUMN" in s]
    assert len(drops) == 8 and all("IF EXISTS" in s for s in drops)
    assert sorted(s for s in statements if "DROP INDEX" in s) == [
        "DROP INDEX CONCURRENTLY IF EXISTS ix_authors_profile_check",
        "DROP INDEX CONCURRENTLY IF EXISTS ix_series_unfetched",
    ]
