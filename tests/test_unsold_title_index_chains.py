"""
The unsold-title index in both migration chains and the models: one name, one
definition and one predicate literal, the shared constant, a hosted revision
that renders as concurrent and idempotent SQL, and a chain head the files agree
on. A literal that drifts in one place stops the fill's read from using the
index, and nothing else would notice.
"""

# Standard library
import io
import re
from pathlib import Path

# Third party
from alembic import command
from alembic.config import Config
from sqlalchemy.dialects import postgresql
from sqlalchemy.schema import CreateIndex

# Local
from libex_core.storage import models
from libex_core.storage.read import search
from libex_core.storage.upgrade import include_object_for
from tests.libex_core.test_fold_function_text import _load

ROOT = Path(__file__).resolve().parent.parent
HOSTED = _load(ROOT / "migrations" / "versions", "0f6d3b8c2a54")
CORE = _load(ROOT / "libex_core" / "storage" / "migrations" / "versions", "0f6d3b8c2a54")

NAME = "ix_books_unsold_fold_title_gin"


def _render(action, span):
    config = Config(str(ROOT / "alembic.ini"))
    config.output_buffer = io.StringIO()
    getattr(command, action)(config, span, sql=True)
    return config.output_buffer.getvalue()


def _model_index():
    book = models.Book.__table__
    return next(i for i in book.indexes if i.name == NAME)


def test_both_chains_and_the_models_name_the_same_index_and_predicate():
    assert HOSTED.NAME == CORE.NAME == NAME == models.UNSOLD_TITLE_INDEX_NAME
    assert HOSTED.TAIL == CORE.TAIL
    ddl = str(CreateIndex(_model_index()).compile(dialect=postgresql.dialect()))
    assert " ".join(ddl.split()) == f"CREATE INDEX {NAME} ON {HOSTED.TAIL}"


def test_the_predicate_literal_is_the_shared_constant_everywhere():
    assert models.UNSOLD_PRODUCT_STATE == "NOT_AVAILABLE_FOR_PURCHASE"
    for tail in (HOSTED.TAIL, CORE.TAIL):
        assert f"WHERE product_state = '{models.UNSOLD_PRODUCT_STATE}'" in tail
    assert search._UNSOLD == f"product_state = '{models.UNSOLD_PRODUCT_STATE}'"
    # No second copy of the literal in the readers.
    source = (ROOT / "libex_core" / "storage" / "read" / "search.py").read_text()
    assert "NOT_AVAILABLE_FOR_PURCHASE" not in source


def test_the_readers_expression_is_the_indexs_expression():
    expression = "public.libex_fold(normalize(title || ' ' || coalesce(subtitle, ''), NFKC))"
    assert expression in HOSTED.TAIL
    assert search._FILL_FOLDED == "public.libex_fold(normalize(b.title || ' ' || coalesce(b.subtitle, ''), NFKC))"
    assert search._FILL_FOLDED.replace("b.", "") == expression


def test_the_revisions_follow_the_current_head_in_each_chain():
    for module, directory in ((HOSTED, ROOT / "migrations" / "versions"),
                              (CORE, ROOT / "libex_core" / "storage" / "migrations" / "versions")):
        assert module.revision == "0f6d3b8c2a54" and module.down_revision == "c5e8a2d94f16"
        assert re.fullmatch(r"[0-9a-f]{12}", module.revision)
        assert next(directory.glob("0f6d3b8c2a54_*.py"))
        # Nothing else claims c5e8 as its parent, so this is the only head.
        parents = [m for m in directory.glob("*.py") if "down_revision" in m.read_text()
                   and re.search(r"^down_revision[^=]*=\s*['\"]c5e8a2d94f16['\"]", m.read_text(), re.M)]
        assert [p.name[:12] for p in parents] == ["0f6d3b8c2a54"]


def test_the_hosted_upgrade_renders_a_concurrent_idempotent_build_after_the_leftover_drop():
    sql = _render("upgrade", "c5e8a2d94f16:0f6d3b8c2a54")
    build = f"CREATE INDEX CONCURRENTLY IF NOT EXISTS {NAME} ON {HOSTED.TAIL}"
    drop = f"DROP INDEX CONCURRENTLY IF EXISTS {NAME}"
    assert build in sql and drop in sql
    assert sql.index(drop) < sql.index(build)
    assert "lock_timeout" not in sql and "CASCADE" not in sql


def test_the_hosted_downgrade_drops_it_concurrently():
    sql = _render("downgrade", "0f6d3b8c2a54:c5e8a2d94f16")
    assert f"DROP INDEX CONCURRENTLY IF EXISTS {NAME}" in sql
    assert "DROP TABLE" not in sql and "CASCADE" not in sql


def test_the_core_chain_builds_it_plainly_and_only_on_postgres():
    source = (ROOT / "libex_core" / "storage" / "migrations" / "versions" /
              "0f6d3b8c2a54_index_unsold_books_for_the_stored_fill.py").read_text()
    assert "CONCURRENTLY" not in source.split('"""', 2)[2]
    assert source.count("!= 'postgresql'") == 2


def test_alembic_compare_leaves_the_index_to_the_migrations():
    index = _model_index()
    for dialect in ("postgresql", "sqlite"):
        assert include_object_for(dialect)(index, NAME, "index", False, None) is False
    assert NAME in models.EXPRESSION_INDEX_NAMES and NAME not in models.FOLDED_INDEX_NAMES
