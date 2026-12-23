"""
Japanese, Chinese and Korean text is matched as a substring after NFKC, on the
text and on the stored column alike: a stored full-width letter or ideographic
space is found by what a caller types, and a typed full-width % or _ is a plain
character after NFKC and is escaped, never a wildcard. The match is shared, so
every surface it reaches is pinned: the book title, the book's author, narrator
and series fields, and /db/search's author and series. Every case also pins what
must NOT come back. Needs Docker, through the container fixture in conftest.
"""

# Standard library
import re

# Third party
import pytest
import pytest_asyncio
from sqlalchemy import insert
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

# Local
from libex_core.storage.base import Base
from libex_core.storage.models import Author, Narrator, Series, author_book, book_narrator, book_series
from libex_core.storage.read import search
from tests.libex_core.storage._support import STAMP, _book, core_tables, create_extensions

pytestmark = pytest.mark.integration

IDEOGRAPHIC_SPACE = "\u3000"


@pytest_asyncio.fixture
async def pg(postgres_url):
    engine = create_async_engine(postgres_url, poolclass=NullPool)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all, tables=core_tables())
        await create_extensions(conn)
        await conn.run_sync(Base.metadata.create_all, tables=core_tables())
    async with AsyncSession(engine, expire_on_commit=False) as s:
        s.add_all([
            _book("B0JPSPACE1", f"魔法使いの弟子{IDEOGRAPHIC_SPACE}第一巻", region="jp"),
            _book("B0JPPLAIN1", "魔法使いの弟子", region="jp"),
            _book("B0JPOTHER1", "賢者の石の物語", region="jp"),
            _book("B0JPFULLX1", "魔法使いＸ本", region="jp"),
            _book("B0JPPCT001", "魔法使い100％の本", region="jp"),
            _book("B0JPSHORT1", "魔法の国", region="jp"),
            _book("B0KRHANGL1", "해리 포터와 마법사의 돌", region="jp"),
        ])
        s.add_all([
            Author(id=1, asin="A0JPAUTH01", name=f"山田{IDEOGRAPHIC_SPACE}太郎", region="jp", created_at=STAMP,
                   updated_at=STAMP, fetched_description=False),
            Author(id=2, asin="A0JPAUTH02", name="山田 花子", region="jp", created_at=STAMP,
                   updated_at=STAMP, fetched_description=False),
            Narrator(name=f"声優{IDEOGRAPHIC_SPACE}花子", created_at=STAMP, updated_at=STAMP, fetched_description=False),
            Series(asin="S0JPSERIE1", title=f"魔法{IDEOGRAPHIC_SPACE}シリーズ", region="jp", created_at=STAMP,
                   updated_at=STAMP, fetched_description=False),
        ])
        await s.flush()
        await s.execute(insert(author_book).values(author_id=1, book_asin="B0JPSPACE1", book_region="jp"))
        await s.execute(insert(author_book).values(author_id=2, book_asin="B0JPOTHER1", book_region="jp"))
        await s.execute(insert(book_narrator).values(
            narrator_name=f"声優{IDEOGRAPHIC_SPACE}花子", book_asin="B0JPSPACE1", book_region="jp"))
        await s.execute(insert(book_series).values(
            book_asin="B0JPSPACE1", book_region="jp", series_asin="S0JPSERIE1", series_region="jp", position="1"))
        await s.commit()
        yield s
    await engine.dispose()


def _asins(records):
    return sorted(r["asin"] for r in records)


# ============================================================
# NFKC ON EVERY SURFACE THE SHARED MATCH REACHES
# ============================================================

async def test_a_title_with_an_ideographic_space_is_found_by_the_plain_space(pg):
    found = await search.search_books_ranked(pg, title="魔法使いの弟子 第一巻", region="jp")
    assert _asins(found) == ["B0JPSPACE1"]
    # By its own stored text too, and a different volume is not it.
    assert _asins(await search.search_books_ranked(pg, title=f"魔法使いの弟子{IDEOGRAPHIC_SPACE}第一巻", region="jp")) == ["B0JPSPACE1"]
    assert await search.search_books_ranked(pg, title="魔法使いの弟子 第二巻", region="jp") == []


async def test_a_title_with_a_full_width_letter_is_found_by_the_plain_letter(pg):
    assert _asins(await search.search_books_ranked(pg, title="魔法使いX本", region="jp")) == ["B0JPFULLX1"]
    assert await search.search_books_ranked(pg, title="魔法使いY本", region="jp") == []


async def test_a_different_cjk_title_is_not_matched(pg):
    found = _asins(await search.search_books_ranked(pg, title="賢者の石の物語", region="jp"))
    assert found == ["B0JPOTHER1"]
    assert await search.search_books_ranked(pg, title="竜の騎士の物語", region="jp") == []


async def test_a_two_character_text_has_no_index_run_and_still_matches(pg):
    found = _asins(await search.search_books_ranked(pg, title="魔法", region="jp"))
    assert found == sorted(["B0JPSPACE1", "B0JPPLAIN1", "B0JPFULLX1", "B0JPPCT001", "B0JPSHORT1"])


async def test_hangul_is_matched_as_a_substring_too(pg):
    assert _asins(await search.search_books_ranked(pg, title="마법사의 돌", region="jp")) == ["B0KRHANGL1"]


async def test_the_authors_field_of_a_book_search_compares_after_nfkc(pg):
    found = await search.search_books_ranked(pg, author="山田 太郎", region="jp")
    assert _asins(found) == ["B0JPSPACE1"]
    assert await search.search_books_ranked(pg, author="山田 次郎", region="jp") == []


async def test_the_narrators_field_of_a_book_search_compares_after_nfkc(pg):
    found = await search.search_books_ranked(pg, narrator="声優 花子", region="jp")
    assert _asins(found) == ["B0JPSPACE1"]
    assert await search.search_books_ranked(pg, narrator="声優 太郎", region="jp") == []


async def test_the_series_field_of_a_book_search_compares_after_nfkc(pg):
    found = await search.search_books_ranked(pg, series="魔法 シリーズ", region="jp")
    assert _asins(found) == ["B0JPSPACE1"]
    assert await search.search_books_ranked(pg, series="魔法 ストーリー", region="jp") == []


async def test_the_author_search_compares_after_nfkc(pg):
    found = await search.search_authors_ranked(pg, "山田 太郎", region="jp")
    assert [a["asin"] for a in found] == ["A0JPAUTH01"]
    assert [a["asin"] for a in await search.search_authors_ranked(pg, "山田 花子", region="jp")] == ["A0JPAUTH02"]
    assert await search.search_authors_ranked(pg, "山田 次郎", region="jp") == []


async def test_the_series_search_compares_after_nfkc(pg):
    found = await search.search_series_ranked(pg, "魔法 シリーズ", region="jp")
    assert [s["asin"] for s in found] == ["S0JPSERIE1"]
    assert await search.search_series_ranked(pg, "魔法 ストーリー", region="jp") == []


# ============================================================
# A FULL-WIDTH WILDCARD IS A PLAIN CHARACTER
# ============================================================

async def test_a_full_width_percent_is_matched_as_the_character_not_a_wildcard(pg):
    assert _asins(await search.search_books_ranked(pg, title="魔法使い100％", region="jp")) == ["B0JPPCT001"]
    assert _asins(await search.search_books_ranked(pg, title="魔法使い100%", region="jp")) == ["B0JPPCT001"]
    # NFKC turns it into a real %, which has to be escaped: it must not match
    # every title that starts the same.
    assert await search.search_books_ranked(pg, title="魔法使い％", region="jp") == []
    assert await search.search_books_ranked(pg, title="魔法使い%", region="jp") == []


async def test_a_full_width_underscore_is_matched_as_the_character_not_a_wildcard(pg):
    assert await search.search_books_ranked(pg, title="魔法使い＿本", region="jp") == []
    assert await search.search_books_ranked(pg, title="魔法使い_本", region="jp") == []


async def test_a_wildcard_in_a_name_search_matches_nothing(pg):
    assert await search.search_authors_ranked(pg, "山田％", region="jp") == []
    assert await search.search_series_ranked(pg, "魔法＿リーズ", region="jp") == []


# ============================================================
# THE STATEMENTS
# ============================================================

def _statements():
    cjk = ("魔法使いの弟子", True)
    fields = {"title": cjk, "author": ("山田 太郎", True), "narrator": ("声優 花子", True), "series": ("魔法 シリーズ", True)}
    yield search._book_query(fields, "jp", None, 10, None)[0]
    for drive in ("author", "series", "narrator"):
        yield search._book_query(fields, "jp", None, 10, drive)[0]
    yield search._entity_query("authors", "a", "name", "山田 太郎", True, False, "jp", 10, "asin")[0]
    yield search._entity_query("series", "s", "title", "魔法 シリーズ", True, False, "jp", 10, "asin")[0]
    yield search._fill_title_query("魔法使いの弟子", "魔法使いの弟子", True, "jp", None, None, 100)[0]


def test_every_like_in_a_statement_names_its_escape_character():
    checked = 0
    for statement in _statements():
        likes = statement.count(" LIKE ") + statement.count(" ILIKE ")
        assert likes and likes == statement.count("ESCAPE E'\\\\'"), statement
        checked += 1
    assert checked == 7


def test_the_book_and_name_statements_keep_the_raw_match_and_add_the_nfkc_one():
    """The raw ILIKE is the match before NFKC was added, and the raw trigram
    indexes answer it, so it stays as its own arm; the NFKC arm can only add."""
    for statement in list(_statements())[:6]:
        assert "normalize(" in statement and "NFKC" in statement
        assert re.search(r"\b(b\.title|b\.subtitle|au\.name|se\.title|bn\.narrator_name|nr\.name|a\.name|s\.title) ILIKE ", statement), statement


def test_the_fill_statement_compares_only_the_nfkc_text():
    statement = search._fill_title_query("魔法使いの弟子", "魔法使いの弟子", True, "jp", None, None, 100)[0]
    assert "normalize(b.title, NFKC) ILIKE" in statement
    assert "b.title ILIKE" not in statement and "b.subtitle ILIKE" not in statement
    assert search._FILL_FOLDED in statement


def test_a_text_is_never_part_of_the_sql():
    statement, params = search._fill_title_query("魔法使いの弟子", "魔法使いの弟子", True, "jp", None, None, 100)
    assert "魔法" not in statement
    assert any("魔法使いの弟子" in str(v) for v in params.values())


# ============================================================
# THE CJK RUN THE INDEX NARROWS ON
# ============================================================

def test_the_run_is_the_longest_stretch_of_three_or_more_cjk_characters():
    assert search._cjk_run("ハリー・ポッター") == "ハリー・ポッター"
    assert search._cjk_run("ab魔法使いcd") == "魔法使い"
    assert search._cjk_run("魔法 使いの弟子") == "使いの弟子"
    assert search._cjk_run("해리 포터와 마법사의 돌") == "마법사의"


def test_no_run_means_no_index_narrowing():
    assert search._cjk_run("魔法") is None
    assert search._cjk_run("魔法 使い") is None
    assert search._cjk_run("Harry Potter") is None
    assert search._cjk_run("") is None


def test_contains_cjk_tells_text_with_and_without():
    assert search.contains_cjk("魔法") and search.contains_cjk("Harry 魔")
    assert not search.contains_cjk("Harry Potter") and not search.contains_cjk("Ünïcödé")


# ============================================================
# WHAT THE SHARED MATCH DOES AND DOES NOT ADD
# ============================================================

def _compat_books():
    return [
        # Spelled in half-width kana, in decomposed kana and with a compatibility ideograph.
        _book("B0JPHALF01", "ﾊﾘｰ・ﾎﾟｯﾀｰと賢者の石", region="jp"),
        _book("B0JPNFD001", "こ\u3099うえんの魔法使い", region="jp"),
        _book("B0JPCOMPT1", "\uf900の物語と魔法使い", region="jp"),
        _book("B0JPNFDRAW", "魔法使いか\u3099x", region="jp"),
    ]


async def test_a_stored_compatibility_spelling_is_found_exactly_as_before_nfkc(pg):
    """Half-width kana, decomposed kana and a compatibility ideograph are not
    newly found through the shared match: narrowing runs through an index that
    holds the stored spelling. They were not found before either, so this pins
    that nothing regressed and states the limit, which the fill does not have."""
    pg.add_all(_compat_books())
    await pg.commit()
    assert await search.search_books_ranked(pg, title="ハリー・ポッターと賢者の石", region="jp") == []
    assert await search.search_books_ranked(pg, title="ごうえんの魔法使い", region="jp") == []
    assert await search.search_books_ranked(pg, title="\u8c48の物語と魔法使い", region="jp") == []


async def test_a_match_the_raw_text_made_before_nfkc_is_still_made(pg):
    pg.add_all(_compat_books())
    await pg.commit()
    # The stored text holds the query's characters as typed (か, then a combining mark).
    assert _asins(await search.search_books_ranked(pg, title="魔法使いか", region="jp")) == ["B0JPNFDRAW"]


# ============================================================
# NO FULL SCAN WHERE THE RAW INDEXES ANSWERED BEFORE
# ============================================================

def test_the_trigram_count_of_a_pattern_counts_what_pg_trgm_takes():
    assert search._trigram_count("魔法") == 0 and search._trigram_count("魔") == 0
    assert search._trigram_count("魔法使い") == 2
    assert search._trigram_count("東野 圭吾") == 3
    assert search._trigram_count("Re:ゼロ") == 3
    assert search._trigram_count("...") == 0 and search._trigram_count("") == 0


async def test_a_spaced_name_is_found_where_it_is_stored_with_a_wide_space_and_not_when_it_is_not_there(pg):
    assert [a["asin"] for a in await search.search_authors_ranked(pg, "山田 太郎", region="jp")] == ["A0JPAUTH01"]
    assert await search.search_authors_ranked(pg, "山田 太助", region="jp") == []
