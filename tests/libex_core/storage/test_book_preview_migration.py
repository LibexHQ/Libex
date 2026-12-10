"""
The revision that adds books.goodreads_ratings, books.sample_url,
books.is_preview_enabled and the preview walk index, in both chains. The core
chain runs on SQLite here, up, down and up again with rows in place; the hosted
chain's Postgres run is in the integration suite.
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
from libex_core.storage.models import Book
from libex_core.storage.upgrade import _config, set_foreign_keys

ROOT = Path(__file__).resolve().parents[3]
REVISION = "c5e8a2d94f16"
PARENT = "7d0b8ad68d38"
ADDED = {"goodreads_ratings", "sample_url", "is_preview_enabled"}
INDEX = "ix_books_preview_unfetched"
STAMP = "2026-01-01 00:00:00"


def _load(directory: Path, name: str):
    path = next(directory.glob(f"{REVISION}_*.py"))
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


CORE = _load(ROOT / "libex_core" / "storage" / "migrations" / "versions", "core_book_preview")
HOSTED = _load(ROOT / "migrations" / "versions", "hosted_book_preview")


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


def _columns(engine):
    return {c["name"]: c for c in inspect(engine).get_columns("books")}


def _indexes(engine):
    return {i["name"]: i for i in inspect(engine).get_indexes("books")}


def _insert_book(engine):
    with engine.begin() as c:
        c.exec_driver_sql(
            "INSERT INTO books (asin, title, region, explicit, whisper_sync, has_pdf, "
            "is_listenable, is_buyable, is_vvab, created_at, updated_at) "
            f"VALUES ('B1', 't', 'us', 0, 0, 0, 1, 1, 0, '{STAMP}', '{STAMP}')"
        )


def test_the_core_revision_adds_nullable_columns_and_the_index_and_keeps_rows_null(engine):
    _run(engine, PARENT)
    assert not ADDED & set(_columns(engine))
    _insert_book(engine)

    _run(engine, REVISION)

    columns = _columns(engine)
    for name in ADDED:
        assert columns[name]["nullable"] and columns[name]["default"] is None, name
    assert INDEX in _indexes(engine)
    assert _indexes(engine)[INDEX]["column_names"] == ["asin", "region"]
    with engine.connect() as c:
        row = c.exec_driver_sql(
            "SELECT title, goodreads_ratings, sample_url, is_preview_enabled FROM books"
        ).one()
    assert row == ("t", None, None, None)


def test_the_core_revision_goes_back_down_dropping_only_its_own_and_runs_up_again(engine):
    _run(engine, REVISION)
    _insert_book(engine)
    with engine.begin() as c:
        c.exec_driver_sql(
            "UPDATE books SET goodreads_ratings = '{}', sample_url = 'u', is_preview_enabled = 1"
        )

    _run(engine, PARENT, down=True)

    assert not ADDED & set(_columns(engine))
    assert INDEX not in _indexes(engine)
    with engine.connect() as c:
        assert c.exec_driver_sql("SELECT asin, title FROM books").one() == ("B1", "t")
    _run(engine, REVISION)
    assert ADDED <= set(_columns(engine))
    assert INDEX in _indexes(engine)


def test_the_migrated_schema_matches_the_model(engine):
    _run(engine, REVISION)
    table = Book.__table__
    assert set(_columns(engine)) == {c.name for c in table.columns}
    assert INDEX in {i.name for i in table.indexes} and INDEX in _indexes(engine)
    columns = Base.metadata.tables["books"].columns
    assert isinstance(columns["sample_url"].type, sa.Text)
    assert isinstance(columns["is_preview_enabled"].type, sa.Boolean)
    assert all(columns[n].nullable and columns[n].default is None for n in ADDED)


def test_the_index_only_holds_the_unfetched_rows(engine):
    _run(engine, REVISION)
    assert "is_preview_enabled IS NULL" in _indexes(engine)[INDEX]["dialect_options"]["sqlite_where"].text


def test_both_chains_carry_the_revision_on_the_same_parent():
    assert CORE.down_revision == PARENT and HOSTED.down_revision == PARENT
    assert CORE.revision == HOSTED.revision == REVISION


def _hosted_sql(step):
    statements = []
    # Offline, so no database is asked whether the index is already valid.
    with patch.object(HOSTED, "op") as op, patch.object(HOSTED, "context") as context:
        context.is_offline_mode.return_value = True
        op.execute.side_effect = lambda sql: statements.append(str(sql))
        step()
    return statements


def test_the_hosted_upgrade_bounds_its_lock_then_adds_each_column_only_if_missing():
    statements = _hosted_sql(HOSTED.upgrade)
    assert statements[0] == "SET LOCAL lock_timeout = '5s'"
    adds = [s for s in statements if "ADD COLUMN" in s]
    assert sorted(adds) == [
        "ALTER TABLE books ADD COLUMN IF NOT EXISTS goodreads_ratings JSONB",
        "ALTER TABLE books ADD COLUMN IF NOT EXISTS is_preview_enabled BOOLEAN",
        "ALTER TABLE books ADD COLUMN IF NOT EXISTS sample_url TEXT",
    ]
    assert [s for s in statements if s.startswith("CREATE INDEX")] == [
        "CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_books_preview_unfetched ON books "
        "(asin, region) WHERE is_preview_enabled IS NULL"
    ]


def test_the_hosted_downgrade_drops_every_column_and_the_index_if_present():
    statements = _hosted_sql(HOSTED.downgrade)
    drops = [s for s in statements if "DROP COLUMN" in s]
    assert len(drops) == 3 and all("IF EXISTS" in s for s in drops)
    assert [s for s in statements if "DROP INDEX" in s] == [
        "DROP INDEX CONCURRENTLY IF EXISTS ix_books_preview_unfetched"
    ]
