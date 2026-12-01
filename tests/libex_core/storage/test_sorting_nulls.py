"""
apply_sort's ORDER BY against the sort indexes: a NOT NULL column carries no
NULLS clause, so one btree serves both directions; a nullable column keeps
NULLS LAST both ways and has an index whose order matches each direction.
"""

# Standard library
import importlib.util
from pathlib import Path

# Third party
import pytest
from sqlalchemy import select
from sqlalchemy.dialects import postgresql
from sqlalchemy.schema import CreateIndex

# Local
from libex_core.storage.models import SORT_INDEXES, Book
from libex_core.storage.sorting import BOOK_SORT_FIELDS, apply_sort

ROOT = Path(__file__).resolve().parents[3]
DIALECT = postgresql.dialect()


def _load(path):
    spec = importlib.util.spec_from_file_location(path.stem, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


HOSTED = _load(next((ROOT / "migrations" / "versions").glob("d9b4f2a67c15_*.py")))
CORE = _load(next((ROOT / "libex_core" / "storage" / "migrations" / "versions").glob("e4a9c7d25b81_*.py")))


def _order_by(sort, order):
    sql = str(apply_sort(select(Book.asin), sort, order, BOOK_SORT_FIELDS).compile(dialect=DIALECT))
    return sql.split("ORDER BY books.")[1]


def _nullable(sort):
    return BOOK_SORT_FIELDS[sort].expression.nullable


@pytest.mark.parametrize("sort", sorted(BOOK_SORT_FIELDS))
@pytest.mark.parametrize("order", ["asc", "desc"])
def test_every_sort_emits_the_order_by_an_index_serves(sort, order):
    column = BOOK_SORT_FIELDS[sort].key
    clause = _order_by(sort, order)
    word = order.upper()
    if _nullable(sort):
        # NULLS LAST both ways: ascending is the index default, descending needs its own twin.
        assert clause == f"{column} {word} NULLS LAST"
        wanted = f"{column} DESC NULLS LAST" if order == "desc" else column
        keys = [str(i.expressions[1].compile(dialect=DIALECT)) for i in SORT_INDEXES.values() if i.name.startswith("ix_books_region_")]
        assert wanted in [k.replace("books.", "") for k in keys]
    else:
        # No NULLS clause, and the plain index is scanned backwards for desc.
        assert clause == f"{column} {word}"
        assert f"ix_books_region_{column}" in SORT_INDEXES and f"ix_books_region_{column}_desc" not in SORT_INDEXES


def test_a_wrong_null_placement_is_not_what_is_emitted():
    assert "NULLS FIRST" not in _order_by("rating", "desc")
    assert "NULLS" not in _order_by("title", "desc")


def test_the_index_set_is_the_sort_columns_by_two_shapes_and_nullability():
    assert len(SORT_INDEXES) == 24
    assert {c for c, _ in HOSTED.SORT_COLUMNS} == {BOOK_SORT_FIELDS[f].key for f in BOOK_SORT_FIELDS}
    for column, nullable in HOSTED.SORT_COLUMNS:
        assert _nullable_by_key(column) == nullable


def _nullable_by_key(key):
    return next(c for c in BOOK_SORT_FIELDS.values() if c.key == key).expression.nullable


def test_both_migrations_and_the_models_declare_the_same_indexes():
    assert HOSTED.INDEXES == CORE.INDEXES
    from_models = {}
    for name, index in SORT_INDEXES.items():
        ddl = str(CreateIndex(index).compile(dialect=DIALECT)).replace("books.", "")
        from_models[name] = ddl.split(" ON books ", 1)[1].strip()
    assert from_models == dict(HOSTED.INDEXES)
