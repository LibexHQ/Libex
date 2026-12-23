"""
The revision that adds books.description_html, books.summary_html and
series.description_html, in both migration chains. The hosted chain and the
embedded one each carry it under the same revision id, as a different step: the
two have different parents, separate version tables, and the same effect.

The core chain is run against SQLite here, up and back down, with rows in
place. The hosted chain's Postgres run is in the integration suite.
"""

# Standard library
import importlib.util
import re
from pathlib import Path
from unittest.mock import patch

# Third party
import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, inspect

# Local
from libex_core.storage.base import Base
from libex_core.storage.dialect import configure_sqlite
from libex_core.storage.models import Book, Series
from libex_core.storage.upgrade import _config, set_foreign_keys

ROOT = Path(__file__).resolve().parents[3]
REVISION = "a7c3e91d5b24"
NEXT = "0f6d3b8c2a54"  # the head now; three revisions above this one
CORE_PARENT = "e4a9c7d25b81"
HOSTED_PARENT = "d9b4f2a67c15"

ADDED = {"books": {"description_html", "summary_html"}, "series": {"description_html"}}
STAMP = "2026-01-01 00:00:00"


def _load(directory: Path, name: str):
    path = next(directory.glob(f"{REVISION}_*.py"))
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


CORE = _load(ROOT / "libex_core" / "storage" / "migrations" / "versions", "core_description_html")
HOSTED = _load(ROOT / "migrations" / "versions", "hosted_description_html")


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


def _revision(engine):
    with engine.connect() as c:
        return c.exec_driver_sql("SELECT version_num FROM libex_core_alembic_version").scalar()


def _insert_rows(engine):
    with engine.begin() as c:
        c.exec_driver_sql(
            "INSERT INTO books (asin, title, region, description, explicit, whisper_sync, has_pdf, "
            f"is_listenable, is_buyable, is_vvab, created_at, updated_at) VALUES "
            f"('B1', 'one', 'us', 'plain', 0, 0, 0, 1, 1, 0, '{STAMP}', '{STAMP}')"
        )
        c.exec_driver_sql(
            "INSERT INTO series (asin, title, region, description, fetched_description, created_at, updated_at) "
            f"VALUES ('S1', 's', 'us', 'plain', 0, '{STAMP}', '{STAMP}')"
        )


# ============================================================
# THE CORE CHAIN, ON SQLITE
# ============================================================

def test_the_core_revision_adds_three_nullable_text_columns_with_no_default_and_keeps_rows(engine):
    _run(engine, CORE_PARENT)
    for table, names in ADDED.items():
        assert not names & set(_columns(engine, table))
    _insert_rows(engine)

    _run(engine, REVISION)

    assert _revision(engine) == REVISION
    for table, names in ADDED.items():
        columns = _columns(engine, table)
        for name in names:
            assert isinstance(columns[name]["type"], sa.Text)
            assert columns[name]["nullable"] and columns[name]["default"] is None
    with engine.connect() as c:
        assert c.exec_driver_sql("SELECT description, description_html, summary_html FROM books").one() == (
            "plain", None, None)
        assert c.exec_driver_sql("SELECT description, description_html FROM series").one() == ("plain", None)


def test_the_core_revision_goes_back_down_dropping_only_its_columns_and_keeping_rows(engine):
    _run(engine, REVISION)
    _insert_rows(engine)
    with engine.begin() as c:
        c.exec_driver_sql("UPDATE books SET description_html = '<p>x</p>', summary_html = '<p>y</p>'")
        c.exec_driver_sql("UPDATE series SET description_html = '<p>x</p>'")

    _run(engine, CORE_PARENT, down=True)

    assert _revision(engine) == CORE_PARENT
    for table, names in ADDED.items():
        assert not names & set(_columns(engine, table))
    with engine.connect() as c:
        assert c.exec_driver_sql("SELECT asin, title, description FROM books").one() == ("B1", "one", "plain")
        assert c.exec_driver_sql("SELECT asin, description FROM series").one() == ("S1", "plain")
    _run(engine, REVISION)  # and it can go up again
    assert _revision(engine) == REVISION


def test_the_migrated_core_schema_matches_the_models_for_the_new_columns(engine):
    _run(engine, NEXT)  # the head: the models carry every later column too
    for model in (Book, Series):
        table = model.__table__
        migrated = _columns(engine, table.name)
        for column in table.columns:
            assert column.name in migrated, (table.name, column.name)
        assert set(migrated) == {c.name for c in table.columns}, table.name
    for table, names in ADDED.items():
        for name in names:
            model_column = Base.metadata.tables[table].columns[name]
            assert model_column.nullable and model_column.default is None
            assert model_column.server_default is None
            assert isinstance(model_column.type, sa.Text)


# ============================================================
# BOTH CHAINS
# ============================================================

def test_each_chain_has_this_revision_on_its_own_parent_below_the_head():
    core = ScriptDirectory(str(ROOT / "libex_core" / "storage" / "migrations"))
    config = Config(str(ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(ROOT / "migrations"))
    hosted = ScriptDirectory.from_config(config)
    assert core.get_heads() == [NEXT] and hosted.get_heads() == [NEXT]
    assert core.get_revision(REVISION).down_revision == CORE_PARENT
    assert hosted.get_revision(REVISION).down_revision == HOSTED_PARENT
    assert CORE_PARENT != HOSTED_PARENT
    assert CORE.down_revision == CORE_PARENT and HOSTED.down_revision == HOSTED_PARENT


def _operations(module):
    """What a revision's upgrade and downgrade ask of alembic, in order."""
    calls = []
    with patch.object(module, "op") as op:
        batch = op.batch_alter_table.return_value.__enter__.return_value
        op.batch_alter_table.side_effect = lambda table: (
            calls.append(("table", table)) or op.batch_alter_table.return_value
        )
        batch.add_column.side_effect = lambda col: calls.append(("add", col.name, str(col.type), col.nullable, col.server_default))
        batch.drop_column.side_effect = lambda name: calls.append(("drop", name))
        module.upgrade()
        module.downgrade()
    return calls


def test_the_core_revision_adds_three_nullable_columns_without_a_default_and_drops_them_in_reverse():
    calls = _operations(CORE)
    adds = [c for c in calls if c[0] == "add"]
    assert sorted(c[1] for c in adds) == ["description_html", "description_html", "summary_html"]
    assert all(c[2] == "TEXT" and c[3] is True and c[4] is None for c in adds)
    assert sorted(c[1] for c in calls if c[0] == "drop") == sorted(c[1] for c in adds)


def _hosted_sql(step):
    statements = []
    with patch.object(HOSTED, "op") as op:
        op.execute.side_effect = lambda sql: statements.append(str(sql))
        step()
    return statements


def test_the_hosted_upgrade_bounds_its_lock_wait_then_adds_each_column_only_if_missing():
    """Like every earlier hosted revision that touches books: lock_timeout
    first, so a long-held lock fails it after 5s instead of queueing every
    writer behind it, and IF NOT EXISTS, so a rerun after a stamp rewind or a
    restart is harmless."""
    statements = _hosted_sql(HOSTED.upgrade)
    assert statements[0] == "SET LOCAL lock_timeout = '5s'"
    adds = [s for s in statements if "ADD COLUMN" in s]
    assert sorted(adds) == sorted([
        "ALTER TABLE books ADD COLUMN IF NOT EXISTS description_html TEXT",
        "ALTER TABLE books ADD COLUMN IF NOT EXISTS summary_html TEXT",
        "ALTER TABLE series ADD COLUMN IF NOT EXISTS description_html TEXT",
    ])
    assert not [s for s in adds if "DEFAULT" in s or "NOT NULL" in s]


def test_the_hosted_downgrade_drops_exactly_those_columns_if_they_exist():
    statements = _hosted_sql(HOSTED.downgrade)
    assert sorted(statements) == sorted([
        "ALTER TABLE books DROP COLUMN IF EXISTS description_html",
        "ALTER TABLE books DROP COLUMN IF EXISTS summary_html",
        "ALTER TABLE series DROP COLUMN IF EXISTS description_html",
    ])


def test_the_revision_id_is_shared_across_the_chains_and_only_this_one_is():
    """Alembic never sees the two directories together, and each chain keeps its
    own version table, so one id in both is a label and not a collision. The
    test stands so that a second shared id, or a chain that stops being
    separate, is a decision and not an accident."""
    def ids(directory):
        return {
            re.search(r"""^revision\b[^=]*=\s*['"]([0-9a-f]+)['"]""", path.read_text(), re.M).group(1)
            for path in directory.glob("*.py")
        }

    core = ids(ROOT / "libex_core" / "storage" / "migrations" / "versions")
    hosted = ids(ROOT / "migrations" / "versions")
    assert core & hosted == {REVISION, "7d0b8ad68d38", "c5e8a2d94f16", NEXT}
