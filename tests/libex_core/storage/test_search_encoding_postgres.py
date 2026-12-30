"""
A Postgres server whose encoding is not UTF8, where normalize() raises: the
core migration still upgrades and leaves out the unsold-title index, the fill
skips itself with a reason instead of failing, and the shared CJK match falls
back to the raw match it had before NFKC. The migrations' own guard is held by
a stub of alembic's op, since an empty table never runs normalize. Needs Docker,
through the container fixture in conftest.
"""

# Standard library
import uuid
from pathlib import Path
from unittest.mock import MagicMock, patch

# Third party
import pytest
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

# Local
from libex_core.storage.models import UNSOLD_PRODUCT_STATE, Author
from libex_core.storage.read import search
from libex_core.storage.store import LocalStore
from tests.libex_core.storage._support import STAMP, _book
from tests.libex_core.test_fold_function_text import _load

ROOT = Path(__file__).resolve().parents[3]
HOSTED = _load(ROOT / "migrations" / "versions", "0f6d3b8c2a54")
CORE = _load(ROOT / "libex_core" / "storage" / "migrations" / "versions", "0f6d3b8c2a54")


async def _database(base_url: str, encoding: str) -> str:
    name = "t_" + uuid.uuid4().hex[:12]
    engine = create_async_engine(base_url, poolclass=NullPool, isolation_level="AUTOCOMMIT")
    try:
        async with engine.connect() as connection:
            await connection.execute(text(
                f"CREATE DATABASE \"{name}\" TEMPLATE template0 ENCODING '{encoding}' LC_COLLATE 'C' LC_CTYPE 'C'"
            ))
    finally:
        await engine.dispose()
    return make_url(base_url).set(database=name).render_as_string(hide_password=False)


@pytest.fixture
async def ascii_url(postgres_url):
    url = await _database(postgres_url, "SQL_ASCII")
    store = LocalStore(url)
    try:
        await store.upgrade()
    finally:
        await store.close()
    return url


@pytest.fixture
async def ascii_session(ascii_url):
    engine = create_async_engine(ascii_url, poolclass=NullPool)
    async with AsyncSession(engine, expire_on_commit=False) as s:
        s.add_all([
            _book("B0ASCII001", "魔法使いの弟子", region="jp"),
            _book("B0ASCII002", "賢者の石", region="jp", product_state=UNSOLD_PRODUCT_STATE, is_buyable=False),
            # Folds to the query but is not the same text, so the NFKC arm would be asked.
            _book("B0ASCII003", "Café魔法使いの弟子", region="jp"),
        ])
        s.add(Author(id=1, asin="A0ASCII001", name="山田\u3000太郎", region="jp", created_at=STAMP,
                     updated_at=STAMP, fetched_description=False))
        await s.commit()
    async with AsyncSession(engine, expire_on_commit=False) as s:
        yield s
    await engine.dispose()


@pytest.mark.integration
async def test_the_core_chain_upgrades_a_non_utf8_server_without_the_index(ascii_url):
    engine = create_async_engine(ascii_url, poolclass=NullPool)
    try:
        async with engine.connect() as c:
            assert (await c.execute(text("SHOW server_encoding"))).scalar() == "SQL_ASCII"
            indexes = {r[0] for r in await c.execute(text("SELECT indexname FROM pg_indexes WHERE tablename = 'books'"))}
            version = (await c.execute(text("SELECT version_num FROM libex_core_alembic_version"))).scalar()
    finally:
        await engine.dispose()
    assert "ix_books_unsold_fold_title_gin" not in indexes
    # The rest of the chain is there: this one is the head, and the folded index before it.
    assert "ix_books_fold_title_gin" in indexes and version == CORE.revision


@pytest.mark.integration
async def test_the_fill_skips_with_a_reason_on_a_non_utf8_server(ascii_session):
    title = await search.fill_title_candidates(ascii_session, "jp", "賢者の石")
    assert title == search.FillScan([], "unsupported_encoding")
    # The state is a fresh read each time, and the person read skips the same way.
    async with AsyncSession(ascii_session.bind) as fresh:
        assert (await search.fill_person_candidates(fresh, "jp", author="Eoin Colfer")).skipped == "unsupported_encoding"
    async with AsyncSession(ascii_session.bind) as fresh:
        assert (await search.fill_title_candidates(fresh, "jp", "Atlantis Complex")).skipped == "unsupported_encoding"


@pytest.mark.integration
async def test_the_cjk_search_answers_from_the_raw_match_on_a_non_utf8_server(ascii_session):
    found = await search.search_books_ranked(ascii_session, title="魔法使いの弟子", region="jp")
    assert sorted(b["asin"] for b in found) == ["B0ASCII001", "B0ASCII003"]
    assert await search.search_books_ranked(ascii_session, title="竜の騎士の物語", region="jp") == []
    # The rows the NFKC arm would be asked about, which is where normalize() raises.
    cafe = await search.search_books_ranked(ascii_session, title="Cafe魔法使いの弟子", region="jp")
    assert [b["asin"] for b in cafe] == []
    assert await search.search_authors_ranked(ascii_session, "山田 太郎", region="jp") == []
    assert await search.search_series_ranked(ascii_session, "魔法 シリーズ", region="jp") == []


def test_the_match_without_nfkc_names_no_normalize_and_keeps_the_raw_arm():
    fields = {"title": ("魔法使いの弟子", True)}
    plain, _ = search._book_query(fields, "jp", None, 10, None, False)
    assert "normalize(" not in plain and "b.title ILIKE" in plain
    with_nfkc, _ = search._book_query(fields, "jp", None, 10, None, True)
    assert "normalize(" in with_nfkc and "b.title ILIKE" in with_nfkc
    authors, _ = search._entity_query("authors", "a", "name", "山田 太郎", True, False, "jp", 10, "asin", False)
    assert "normalize(" not in authors and "a.name ILIKE" in authors


@pytest.mark.parametrize("module", [HOSTED, CORE], ids=["hosted", "core"])
@pytest.mark.parametrize("encoding, builds", [("UTF8", True), ("SQL_ASCII", False), ("LATIN1", False)])
def test_a_revision_builds_the_index_only_on_a_utf8_server(module, encoding, builds):
    op = MagicMock()
    op.get_bind.return_value.execute.return_value.scalar.return_value = encoding
    op.get_bind.return_value.dialect.name = "postgresql"
    with patch.object(module, "op", op), patch.object(module, "context", create=True) as context:
        context.is_offline_mode.return_value = False
        module.upgrade()
    statements = [str(c.args[0]) for c in op.execute.call_args_list]
    assert any("CREATE INDEX" in s and module.NAME in s for s in statements) is builds
