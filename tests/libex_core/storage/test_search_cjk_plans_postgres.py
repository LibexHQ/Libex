"""
CJK text on the shared match, on a catalog big enough for the planner to choose:
every query the raw trigram indexes answered before NFKC was added still reaches
an index (an Index Cond, never a sequential scan of books, authors, series or
narrators), spaced names and mixed Latin and Japanese text included. A text of
two characters has no trigram and scanned before too. Needs Docker, through the
container fixture in conftest.
"""

# Third party
import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

# Local
from libex_core.storage.base import Base
from libex_core.storage.read import search
from tests.libex_core.storage._support import core_tables, create_extensions

pytestmark = [pytest.mark.integration, pytest.mark.timeout(300)]

ROWS = 30000
NOT_NULL = "explicit, whisper_sync, has_pdf, is_listenable, is_buyable, is_vvab, created_at, updated_at"
NOT_NULL_VALUES = "false, false, false, true, true, false, now(), now()"
# Sixteen kana, so a hash becomes text whose trigrams are selective.
KANA = "あいうえおかきくけこさしすせそた"
HEX = "0123456789abcdef"


def kana(expr):
    return f"translate({expr}, '{HEX}', '{KANA}')"


@pytest_asyncio.fixture
async def big(postgres_url):
    engine = create_async_engine(postgres_url, poolclass=NullPool)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all, tables=core_tables())
        await create_extensions(conn)
        await conn.run_sync(Base.metadata.create_all, tables=core_tables())
        await conn.execute(text(
            f"INSERT INTO books (asin, region, title, subtitle, {NOT_NULL}) "
            f"SELECT 'BULK' || lpad(g::text, 6, '0'), 'jp', {kana('substr(md5(g::text), 1, 8)')} || '魔法', "
            f"{kana('substr(md5(g::text), 9, 6)')}, {NOT_NULL_VALUES} FROM generate_series(1, {ROWS}) g"
        ))
        await conn.execute(text(
            f"INSERT INTO authors (asin, name, region, fetched_description, created_at, updated_at) "
            f"SELECT 'AUTH' || lpad(g::text, 6, '0'), {kana('substr(md5(g::text), 1, 2)')} || ' ' || {kana('substr(md5(g::text), 3, 2)')}, "
            "'jp', false, now(), now() FROM generate_series(1, 20000) g"
        ))
        await conn.execute(text(
            f"INSERT INTO series (asin, title, region, fetched_description, created_at, updated_at) "
            f"SELECT 'SER' || lpad(g::text, 7, '0'), {kana('substr(md5(g::text), 1, 6)')}, "
            "'jp', false, now(), now() FROM generate_series(1, 20000) g"
        ))
        for table in ("books", "authors", "series"):
            await conn.execute(text(f"ANALYZE {table}"))
    yield engine
    await engine.dispose()


async def _plan(engine, statement, params):
    async with AsyncSession(engine) as s:
        await s.execute(text("SET LOCAL pg_trgm.word_similarity_threshold = 0.6"))
        # Small tables are scanned whatever the indexes can do; with scans off, a
        # predicate no index answers still shows as one.
        await s.execute(text("SET LOCAL enable_seqscan = off"))
        return "\n".join(r[0] for r in (await s.execute(text("EXPLAIN " + statement), params)).all())


def _book_statement(value):
    field = search._field("title", value)
    return search._book_query({"title": field}, "jp", None, 10, None)


def _assert_indexed(plan, table):
    assert f"Seq Scan on {table}" not in plan, plan
    assert "Index Cond" in plan, plan


async def test_a_spaced_name_is_answered_from_an_index(big):
    statement, params = search._entity_query("authors", "a", "name", "東野 圭吾", True, False, "jp", 10, "asin")
    plan = await _plan(big, statement, params)
    _assert_indexed(plan, "authors")
    # Both ways in: the raw name index and the folded one, which holds a wide space.
    assert "ix_authors_name_trgm" in plan and "ix_authors_fold_name_gin" in plan, plan
    assert "'%東野\u3000圭吾%'" in plan, plan


async def test_a_spaced_name_that_nothing_stores_is_answered_from_an_index_too(big):
    statement, params = search._entity_query("series", "s", "title", "村上 春樹", True, False, "jp", 10, "asin")
    _assert_indexed(await _plan(big, statement, params), "series")


async def test_a_mixed_latin_and_japanese_title_is_answered_from_an_index(big):
    statement, params = _book_statement("Re:ゼロ")
    _assert_indexed(await _plan(big, statement, params), "books")


async def test_a_title_with_a_run_is_answered_from_an_index(big):
    statement, params = _book_statement("あいうえおかきく魔法")
    plan = await _plan(big, statement, params)
    _assert_indexed(plan, "books")
    # Both ways in: the raw columns' own indexes and the folded one.
    assert "ix_books_title_trgm" in plan and "ix_books_fold_title_gin" in plan, plan


async def test_a_spaced_name_that_has_a_run_is_answered_from_an_index(big):
    statement, params = search._entity_query("authors", "a", "name", "あいうえおか 太郎", True, False, "jp", 10, "asin")
    _assert_indexed(await _plan(big, statement, params), "authors")


async def test_a_two_character_text_has_no_trigram_and_is_not_claimed_to_use_an_index(big):
    """The honest baseline: it scanned before NFKC was added and still does."""
    statement, params = _book_statement("魔法")
    plan = await _plan(big, statement, params)
    assert "Scan on books" in plan
