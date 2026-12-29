"""
The stored fill's readers on a real Postgres: only unsold books of the asked
region are candidates, the match components are pg_trgm's own, a broad title
stops short instead of truncating, a person matches by exact name only, the
read runs timed and read-only with the timeout first, and the partial index is
the one the title read uses. Every case also pins what must NOT come back.
Needs Docker, through the container fixture in conftest.
"""

# Standard library
import re
from datetime import datetime, timezone

# Third party
import pytest
import pytest_asyncio
from sqlalchemy import event, insert, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

# Local
from libex_core.storage.base import Base
from libex_core.storage.models import (
    UNSOLD_PRODUCT_STATE,
    Author,
    Narrator,
    Series,
    author_book,
    book_narrator,
    book_series,
)
from libex_core.storage.read import search
from tests.libex_core.storage._support import STAMP, _book, core_tables, create_extensions

pytestmark = pytest.mark.integration

UNSOLD = UNSOLD_PRODUCT_STATE


def _unsold(asin, title, region="us", **kw):
    return _book(asin, title, region=region, product_state=UNSOLD, is_buyable=False, **kw)


def _author(id, name, region="us", asin=None):
    return Author(id=id, asin=asin or f"A0FILL{id:05d}", name=name, region=region, created_at=STAMP,
                  updated_at=STAMP, fetched_description=False)


def _series(asin, title, region="us"):
    return Series(asin=asin, title=title, region=region, created_at=STAMP, updated_at=STAMP,
                  fetched_description=False)


async def _link(session, asin, region="us", *, authors=(), narrators=(), series=()):
    for author_id in authors:
        await session.execute(insert(author_book).values(author_id=author_id, book_asin=asin, book_region=region))
    for name in narrators:
        await session.execute(insert(book_narrator).values(narrator_name=name, book_asin=asin, book_region=region))
    for series_asin, position in series:
        await session.execute(insert(book_series).values(
            book_asin=asin, book_region=region, series_asin=series_asin, series_region=region, position=position))


async def _catalog(session):
    session.add_all([
        _unsold("B0ATLANTIS", "Artemis Fowl 7: The Atlantis Complex", subtitle="Artemis Fowl 7"),
        _unsold("B0ATLCODE0", "Atlantis Code"),
        # The same title sold, in another region, and in a state that is not unsold.
        _book("B0ATLSOLD0", "The Atlantis Complex", product_state="AVAILABLE"),
        _book("B0ATLPRE00", "The Atlantis Complex Preorder", product_state="AVAILABLE_FOR_PREORDER"),
        _book("B0ATLNULL0", "The Atlantis Complex Unknown"),
        _unsold("B0ATLUK000", "The Atlantis Complex", region="uk"),
        _unsold("B0UNRELAT0", "Completely Different Words"),
        # A series of unsold books, positions that sort wrongly as text.
        _unsold("B0SER00001", "Wheel Story", release_date=datetime(2020, 1, 1, tzinfo=timezone.utc)),
        _unsold("B0SER00002", "Wheel Story Two"),
        _unsold("B0SER00010", "Wheel Story Ten"),
        _unsold("B0SERNONUM", "Wheel Story Side"),
        # People.
        _unsold("B0TOLK0001", "The Hobbit", release_date=datetime(2019, 1, 1, tzinfo=timezone.utc)),
        _unsold("B0TOLK0002", "Unfinished Tales", release_date=datetime(2021, 1, 1, tzinfo=timezone.utc)),
        _unsold("B0TOLK0003", "Silmarillion Notes", release_date=datetime(2022, 1, 1, tzinfo=timezone.utc)),
        _book("B0TOLKSOLD", "The Sold One", product_state="AVAILABLE"),
        _unsold("B0TOLKUK00", "The Hobbit", region="uk"),
        _unsold("B0COLFER01", "Colfer Novel"),
        _unsold("B0ACCENT01", "Accent Novel"),
        # Full-width, ideographic space, and plain CJK.
        _unsold("B0CJKFULL1", "魔法使いの弟子　第一巻"),
        _unsold("B0CJKPLAIN", "魔法使いの弟子"),
        _unsold("B0CJKOTHER", "賢者の石の物語"),
        _unsold("B0CJKPCT00", "魔法使い100％の本"),
        _unsold("B0CJKUNDER", "魔法使いＸ本"),
        _book("B0CJKSOLD1", "魔法使いの弟子", product_state="AVAILABLE"),
        # Half-width kana, decomposed kana and a compatibility ideograph.
        _unsold("B0CJKHALF1", "ﾊﾘｰ・ﾎﾟｯﾀｰと賢者の石"),
        _unsold("B0CJKNFD01", "こ\u3099うえんの魔法使い"),
        _unsold("B0CJKCOMP1", "\uf900の物語と魔法使い"),
        _unsold("B0CJKSPAC2", "東野\u3000圭吾の探偵"),
    ])
    session.add_all([
        _author(1, "J. R. R. Tolkien"), _author(2, "Eoin Colfer"), _author(3, "Sébastien Fitzek"),
        _author(4, "J. R. R. Tolkien", region="uk"), _author(5, "Other Writer"),
    ])
    session.add_all([Narrator(name=n, created_at=STAMP, updated_at=STAMP, fetched_description=False)
                     for n in ("R. C. Bray", "Rob Inglis", "Nina Voice")])
    session.add_all([_series("S0WHEEL001", "The Wheel Cycle"), _series("S0WHEEL002", "Wheel Cycle Extras")])
    await session.flush()
    for asin, position in (("B0SER00001", "1"), ("B0SER00002", "2"), ("B0SER00010", "10"), ("B0SERNONUM", "Side")):
        await _link(session, asin, series=[("S0WHEEL001", position)])
    await _link(session, "B0TOLK0001", authors=[1], narrators=["Rob Inglis"])
    await _link(session, "B0TOLK0002", authors=[1], narrators=["Nina Voice"])
    await _link(session, "B0TOLK0003", authors=[1], series=[("S0WHEEL002", "3")])
    await _link(session, "B0TOLKSOLD", authors=[1])
    await _link(session, "B0TOLKUK00", "uk", authors=[4])
    await _link(session, "B0COLFER01", authors=[2], narrators=["R. C. Bray"])
    await _link(session, "B0ACCENT01", authors=[3], narrators=["R. C. Bray"])
    await _link(session, "B0UNRELAT0", authors=[5])
    await session.commit()


@pytest_asyncio.fixture
async def engine(postgres_url):
    engine = create_async_engine(postgres_url, poolclass=NullPool)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all, tables=core_tables())
        await create_extensions(conn)
        await conn.run_sync(Base.metadata.create_all, tables=core_tables())
    async with AsyncSession(engine, expire_on_commit=False) as seeding:
        await _catalog(seeding)
    yield engine
    await engine.dispose()


@pytest_asyncio.fixture
async def fresh(engine):
    """A new session for the read under test, as the fill gets: its first
    statement is the reader's own."""
    async with AsyncSession(engine, expire_on_commit=False) as session:
        yield session


def _asins(scan):
    return [c.asin for c in scan.candidates]


# ============================================================
# TITLE MODE
# ============================================================

async def test_only_unsold_books_of_the_asked_region_are_candidates(fresh):
    scan = await search.fill_title_candidates(fresh, "us", "The Atlantis Complex")
    assert scan.skipped is None
    assert "B0ATLANTIS" in _asins(scan)
    # Sold, preordered, unknown-state and other-region books are never added.
    for asin in ("B0ATLSOLD0", "B0ATLPRE00", "B0ATLNULL0", "B0ATLUK000"):
        assert asin not in _asins(scan)
    assert {c.region for c in scan.candidates} == {"us"}


async def test_the_same_title_in_another_region_is_found_there_only(fresh):
    uk = await search.fill_title_candidates(fresh, "uk", "The Atlantis Complex")
    assert _asins(uk) == ["B0ATLUK000"]
    de = await search.fill_title_candidates(fresh, "de", "The Atlantis Complex")
    assert de.candidates == [] and de.skipped is None


async def test_an_unrelated_title_is_not_a_candidate(fresh):
    scan = await search.fill_title_candidates(fresh, "us", "The Atlantis Complex")
    assert "B0UNRELAT0" not in _asins(scan)
    assert (await search.fill_title_candidates(fresh, "us", "zzzz qqqq")).candidates == []


async def test_the_components_are_pg_trgms_own(fresh):
    scan = await search.fill_title_candidates(fresh, "us", "Atlantis Complex")
    row = next(c for c in scan.candidates if c.asin == "B0ATLANTIS")
    folded = "artemis fowl 7: the atlantis complex artemis fowl 7"
    assert row.folded_title == folded
    expected = (await fresh.execute(text(
        "SELECT public.word_similarity('atlantis complex', :f), public.similarity('atlantis complex', :f)"
    ), {"f": folded})).one()
    assert row.ws == pytest.approx(expected[0], abs=1e-6)
    assert row.cov == pytest.approx(expected[1], abs=1e-6)
    # Contained in the title: ws is full, cov is only what the query covers.
    assert row.ws == pytest.approx(1.0) and row.cov < 0.7
    assert row.title == "Artemis Fowl 7: The Atlantis Complex" and row.subtitle == "Artemis Fowl 7"


async def test_a_near_miss_is_a_candidate_with_a_lower_score_than_the_real_title(fresh):
    scan = await search.fill_title_candidates(fresh, "us", "Atlantis Complex")
    by = {c.asin: c for c in scan.candidates}
    assert by["B0ATLANTIS"].ws > by["B0ATLCODE0"].ws
    assert by["B0ATLCODE0"].ws < 0.9


async def test_the_series_side_keeps_stopwords_and_reports_position(fresh):
    scan = await search.fill_title_candidates(fresh, "us", "Wheel Cycle", series="The Wheel Cycle")
    by = {c.asin: c for c in scan.candidates}
    assert {"B0SER00001", "B0SER00002", "B0SER00010", "B0SERNONUM"} <= set(by)
    assert by["B0SER00010"].series_title == "The Wheel Cycle" and by["B0SER00010"].series_position == "10"
    assert by["B0SER00010"].series_ws == pytest.approx(1.0) and by["B0SER00010"].series_cov == pytest.approx(1.0)
    # A book that is in no series matching the text is not reached through one.
    assert "B0UNRELAT0" not in by


async def test_a_title_without_a_series_has_no_series_components(fresh):
    scan = await search.fill_title_candidates(fresh, "us", "Atlantis Complex")
    row = next(c for c in scan.candidates if c.asin == "B0ATLANTIS")
    assert (row.series_title, row.series_position, row.series_ws, row.series_cov) == (None, None, None, None)


async def test_a_book_in_two_series_is_reported_with_the_better_matching_one(engine):
    async with AsyncSession(engine, expire_on_commit=False) as s:
        await _link(s, "B0SER00002", series=[("S0WHEEL002", "9")])
        await s.commit()
    async with AsyncSession(engine) as s:
        scan = await search.fill_title_candidates(s, "us", "Wheel Story Two", series="Wheel Cycle Extras")
    row = next(c for c in scan.candidates if c.asin == "B0SER00002")
    assert row.series_title == "Wheel Cycle Extras" and row.series_position == "9"


async def test_the_order_is_total_and_repeats(engine):
    async with AsyncSession(engine) as s:
        first = await search.fill_title_candidates(s, "us", "Wheel Story")
    async with AsyncSession(engine) as s:
        again = await search.fill_title_candidates(s, "us", "Wheel Story")
    assert _asins(first) == _asins(again)
    keys = [(-c.cov, -c.ws, c.asin) for c in first.candidates]
    assert keys == sorted(keys)
    assert len(set(_asins(first))) == len(first.candidates)


async def test_equal_scores_are_ordered_by_asin(engine):
    async with AsyncSession(engine, expire_on_commit=False) as s:
        s.add_all([_unsold(a, "Twin Title Book") for a in ("B0TWIN0003", "B0TWIN0001", "B0TWIN0002")])
        await s.commit()
    async with AsyncSession(engine) as s:
        scan = await search.fill_title_candidates(s, "us", "Twin Title Book")
    assert _asins(scan) == ["B0TWIN0001", "B0TWIN0002", "B0TWIN0003"]


async def test_reaching_the_scan_limit_returns_nothing_and_says_broad(engine):
    async with AsyncSession(engine) as s:
        everything = await search.fill_title_candidates(s, "us", "Wheel Story")
    n = len(everything.candidates)
    assert n >= 3
    async with AsyncSession(engine) as s:
        exact = await search.fill_title_candidates(s, "us", "Wheel Story", max_scan=n)
    # Exactly the limit is still tiered; one more candidate than the limit is not.
    assert _asins(exact) == _asins(everything) and exact.skipped is None
    async with AsyncSession(engine) as s:
        broad = await search.fill_title_candidates(s, "us", "Wheel Story", max_scan=n - 1)
    assert broad.candidates == [] and broad.skipped == "broad"


async def test_each_supplied_person_must_match(engine):
    async def titles(**people):
        async with AsyncSession(engine) as s:
            return _asins(await search.fill_title_candidates(s, "us", "The Hobbit", **people))
    assert await titles() == ["B0TOLK0001"]
    assert await titles(author="J. R. R. Tolkien") == ["B0TOLK0001"]
    assert await titles(author="J.R.R. Tolkien", narrator="Rob Inglis") == ["B0TOLK0001"]
    # Right title, wrong author or narrator: not added.
    assert await titles(author="Eoin Colfer") == []
    assert await titles(narrator="Nina Voice") == []
    assert await titles(author="J. R. R. Tolkien", narrator="Nina Voice") == []


async def test_text_with_no_letter_or_digit_reads_nothing(fresh):
    for query in ("!!!", "   ", "..."):
        scan = await search.fill_title_candidates(fresh, "us", query)
        assert scan == search.FillScan([], "unmatchable")


# ============================================================
# PERSON MODE
# ============================================================

async def test_a_person_matches_by_exact_name_after_folding(engine):
    async def books(region="us", **who):
        async with AsyncSession(engine) as s:
            return _asins(await search.fill_person_candidates(s, region, **who))
    right = ["B0TOLK0001", "B0TOLK0002", "B0TOLK0003"]
    for spelling in ("J. R. R. Tolkien", "J.R.R. Tolkien", "JRR Tolkien", "jrr tolkien", "j r r tolkien"):
        assert sorted(await books(author=spelling)) == right, spelling
    assert await books(author="Sebastien Fitzek") == ["B0ACCENT01"]
    assert await books(author="Sébastien Fitzek") == ["B0ACCENT01"]
    # Near misses add nothing: a fuzzy name would add a stranger's catalogue in bulk.
    for wrong in ("Tolkien", "J. R. Tolkien", "Eoin Colfe", "Eoin Colfers", "E. Colfer", "Colfer"):
        assert await books(author=wrong) == [], wrong
    assert await books(author="Eoin Colfer") == ["B0COLFER01"]


async def test_a_person_is_read_in_the_asked_region_and_unsold_books_only(engine):
    async with AsyncSession(engine) as s:
        us = _asins(await search.fill_person_candidates(s, "us", author="J. R. R. Tolkien"))
    async with AsyncSession(engine) as s:
        uk = _asins(await search.fill_person_candidates(s, "uk", author="J. R. R. Tolkien"))
    assert "B0TOLKSOLD" not in us and "B0TOLKUK00" not in us
    assert uk == ["B0TOLKUK00"]


async def test_a_narrator_alone_and_with_an_author(engine):
    async def books(**who):
        async with AsyncSession(engine) as s:
            return sorted(_asins(await search.fill_person_candidates(s, "us", **who)))
    assert await books(narrator="R. C. Bray") == ["B0ACCENT01", "B0COLFER01"]
    assert await books(narrator="RC Bray") == ["B0ACCENT01", "B0COLFER01"]
    assert await books(narrator="R. Bray") == []
    assert await books(narrator="R. C. Bray", author="Eoin Colfer") == ["B0COLFER01"]
    assert await books(narrator="Rob Inglis", author="Eoin Colfer") == []
    assert await books(narrator="R. C. Bray", author="Nobody Here") == []


async def test_a_persons_books_are_ordered_series_then_numeric_position_then_newest(engine):
    async with AsyncSession(engine, expire_on_commit=False) as s:
        s.add_all([_unsold("B0PA000001", "Zed Alone", release_date=datetime(2018, 1, 1, tzinfo=timezone.utc)),
                   _unsold("B0PA000002", "Alpha Alone", release_date=datetime(2023, 1, 1, tzinfo=timezone.utc)),
                   _unsold("B0PA000003", "Series Ten"), _unsold("B0PA000004", "Series Two"),
                   _unsold("B0PA000005", "Series One"), _unsold("B0PA000006", "Series Side")])
        s.add(_author(50, "Order Author"))
        await s.flush()
        for asin in ("B0PA000001", "B0PA000002", "B0PA000003", "B0PA000004", "B0PA000005", "B0PA000006"):
            await _link(s, asin, authors=[50])
        for asin, position in (("B0PA000003", "10"), ("B0PA000004", "2"), ("B0PA000005", "1"), ("B0PA000006", "Side")):
            await _link(s, asin, series=[("S0WHEEL001", position)])
        await s.commit()
    async with AsyncSession(engine) as s:
        scan = await search.fill_person_candidates(s, "us", author="Order Author")
    # 1, 2, 10 (not 1, 10, 2), then the non-numeric position, then no series by
    # newest release first.
    assert _asins(scan) == ["B0PA000005", "B0PA000004", "B0PA000003", "B0PA000006", "B0PA000002", "B0PA000001"]
    assert all(c.ws is None and c.cov is None for c in scan.candidates)


async def test_a_person_is_cut_at_the_limit_in_order(engine):
    async with AsyncSession(engine) as s:
        full = _asins(await search.fill_person_candidates(s, "us", author="J. R. R. Tolkien"))
    async with AsyncSession(engine) as s:
        cut = _asins(await search.fill_person_candidates(s, "us", author="J. R. R. Tolkien", limit=2))
    assert len(full) == 3 and cut == full[:2]


async def test_a_book_with_two_matching_author_rows_is_listed_once(engine):
    async with AsyncSession(engine, expire_on_commit=False) as s:
        s.add(_author(60, "J. R. R. Tolkien", asin="A0FILLDUP60"))
        await s.flush()
        await _link(s, "B0TOLK0001", authors=[60])
        await s.commit()
    async with AsyncSession(engine) as s:
        scan = await search.fill_person_candidates(s, "us", author="J. R. R. Tolkien")
    assert _asins(scan).count("B0TOLK0001") == 1


async def test_a_person_search_needs_someone_to_search_for(fresh):
    with pytest.raises(ValueError):
        await search.fill_person_candidates(fresh, "us")
    assert (await search.fill_person_candidates(fresh, "us", author="...")).skipped == "unmatchable"


# ============================================================
# THE TRANSACTION
# ============================================================

def _record(engine):
    seen = []

    @event.listens_for(engine.sync_engine, "before_cursor_execute")
    def _capture(conn, cursor, statement, parameters, context, executemany):
        seen.append(statement)

    return seen


async def test_the_timeout_is_the_first_statement_and_the_read_is_timed_and_read_only(engine):
    seen = _record(engine)
    async with AsyncSession(engine) as s:
        await search.fill_title_candidates(s, "us", "Atlantis Complex")
        assert seen[0] == "SET LOCAL statement_timeout = 300"
        assert (await s.execute(text("SHOW statement_timeout"))).scalar() == "300ms"
        assert (await s.execute(text("SHOW transaction_read_only"))).scalar() == "on"
        with pytest.raises(DBAPIError):
            await s.execute(text("DELETE FROM books"))


async def test_the_person_read_is_timed_first_and_read_only_too(engine):
    seen = _record(engine)
    async with AsyncSession(engine) as s:
        await search.fill_person_candidates(s, "us", author="Eoin Colfer")
        assert seen[0] == "SET LOCAL statement_timeout = 300"
        assert (await s.execute(text("SHOW transaction_read_only"))).scalar() == "on"


async def test_the_hydration_is_timed_first_and_read_only_too(engine):
    async with AsyncSession(engine) as s:
        page = (await search.fill_title_candidates(s, "us", "Atlantis Complex")).candidates
    seen = _record(engine)
    async with AsyncSession(engine) as s:
        assert await search.hydrate_fill_books(s, page)
        assert seen[0] == "SET LOCAL statement_timeout = 300"
        assert (await s.execute(text("SHOW transaction_read_only"))).scalar() == "on"
    seen.clear()
    async with AsyncSession(engine) as s:
        assert await search.hydrate_fill_books(s, []) == []
    assert seen == []


async def test_a_statement_past_the_timeout_is_cancelled(engine, monkeypatch):
    monkeypatch.setattr(search, "FILL_STATEMENT_TIMEOUT_MS", 200)
    async with AsyncSession(engine) as s:
        await search._prepare_fill(s)
        with pytest.raises(DBAPIError, match="statement timeout"):
            await s.execute(text("SELECT pg_sleep(3)"))


async def test_a_skipped_read_runs_no_statement_at_all(engine):
    seen = _record(engine)
    async with AsyncSession(engine) as s:
        # Two CJK characters have no trigram: the read would scan the region.
        assert (await search.fill_title_candidates(s, "us", "魔法")).skipped == "cjk_unindexed"
        assert (await search.fill_title_candidates(s, "us", "魔")).skipped == "cjk_unindexed"
        assert (await search.fill_title_candidates(s, "us", "...")).skipped == "unmatchable"
        assert (await search.fill_person_candidates(s, "us", author="...")).skipped == "unmatchable"
    assert seen == []


# ============================================================
# CJK TITLES
# ============================================================

async def test_a_cjk_title_with_a_run_of_three_is_read_through_the_index_path(fresh):
    scan = await search.fill_title_candidates(fresh, "us", "魔法使いの弟子")
    assert scan.skipped is None
    # Sold copies, other titles and NFKC-different titles are not candidates.
    assert sorted(_asins(scan)) == ["B0CJKFULL1", "B0CJKPLAIN"]
    by = {c.asin: c for c in scan.candidates}
    # Scored by length: the whole title is a full match, the longer one a part.
    assert by["B0CJKPLAIN"].ws == by["B0CJKPLAIN"].cov == pytest.approx(1.0)
    assert by["B0CJKFULL1"].cov == pytest.approx(len("魔法使いの弟子") / len("魔法使いの弟子 第一巻"), abs=1e-6)
    assert _asins(scan)[0] == "B0CJKPLAIN"
    assert "B0CJKSOLD1" not in by and "B0CJKOTHER" not in by


async def test_a_cjk_title_is_found_by_the_plain_space_where_it_is_stored_with_a_wide_one(fresh):
    scan = await search.fill_title_candidates(fresh, "us", "魔法使いの弟子 第一巻")
    assert _asins(scan) == ["B0CJKFULL1"]
    assert (await search.fill_title_candidates(fresh, "us", "魔法使いの弟子 第二巻")).candidates == []


async def test_a_cjk_title_is_read_in_its_own_region_only(fresh):
    assert (await search.fill_title_candidates(fresh, "uk", "魔法使いの弟子")).candidates == []


async def test_a_full_width_percent_is_a_character_in_the_cjk_read(fresh):
    assert _asins(await search.fill_title_candidates(fresh, "us", "魔法使い100％")) == ["B0CJKPCT00"]
    assert (await search.fill_title_candidates(fresh, "us", "魔法使い％")).candidates == []


async def test_a_stored_half_width_decomposed_or_compatibility_spelling_is_found(fresh):
    """The unsold index holds the title after NFKC, so the spellings the shared
    match cannot reach are found by the fill."""
    half = await search.fill_title_candidates(fresh, "us", "ハリー・ポッターと賢者の石")
    assert _asins(half) == ["B0CJKHALF1"]
    nfd = await search.fill_title_candidates(fresh, "us", "ごうえんの魔法使い")
    assert _asins(nfd) == ["B0CJKNFD01"]
    comp = await search.fill_title_candidates(fresh, "us", "\u8c48の物語と魔法使い")
    assert _asins(comp) == ["B0CJKCOMP1"]
    # Not the other way round, and not a neighbour.
    assert (await search.fill_title_candidates(fresh, "us", "ハリー・ポッターと魔法の石")).candidates == []
    assert (await search.fill_title_candidates(fresh, "us", "ごうえんの賢者の石")).candidates == []


async def test_a_spaced_cjk_text_is_read_through_the_index_and_found_across_a_wide_space(fresh):
    scan = await search.fill_title_candidates(fresh, "us", "東野 圭吾")
    assert scan.skipped is None and _asins(scan) == ["B0CJKSPAC2"]
    assert (await search.fill_title_candidates(fresh, "us", "東野 次郎")).candidates == []


async def test_the_cjk_read_can_use_the_partial_index(engine):
    """With the full folded index gone the only trigram index left is the
    partial one, so the plan shows whether the read's predicate can use it.
    Which of the two a planner prefers on a catalog this small is a tie."""
    await _bulk(engine)
    async with engine.begin() as conn:
        await conn.execute(text("DROP INDEX ix_books_fold_title_gin"))
    statement, params = search._fill_title_query("魔法使いの弟子", "魔法使いの弟子", True, "us", None, None, 1000)
    plan = await _plan(engine, statement, params, bitmap_only=True)
    assert _narrows_through(plan, "ix_books_unsold_fold_title_gin", "libex_fold("), plan
    assert "~~ '%魔法使いの弟子%'" in plan, plan
    spaced, spaced_params = search._fill_title_query("東野 圭吾", "東野 圭吾", True, "us", None, None, 1000)
    assert _narrows_through(await _plan(engine, spaced, spaced_params, bitmap_only=True), "ix_books_unsold_fold_title_gin", "libex_fold("), spaced
    drifted = statement.replace(f"product_state = '{UNSOLD}'", "product_state = 'AVAILABLE'")
    assert drifted != statement
    other = await _plan(engine, drifted, params, bitmap_only=True)
    assert "ix_books_unsold_fold_title_gin" not in other, other


# ============================================================
# THE INDEX
# ============================================================

async def test_the_models_create_the_partial_index_with_the_readers_predicate(engine):
    async with engine.connect() as conn:
        definition = (await conn.execute(text(
            "SELECT pg_get_indexdef(indexrelid) FROM pg_index WHERE indexrelid = to_regclass('ix_books_unsold_fold_title_gin')"
        ))).scalar()
    assert "USING gin" in definition and "gin_trgm_ops" in definition
    assert f"WHERE (product_state = '{UNSOLD}'::text)" in definition


NOT_NULL = "explicit, whisper_sync, has_pdf, is_listenable, is_buyable, is_vvab, created_at, updated_at"
NOT_NULL_VALUES = "false, false, false, true, true, false, now(), now()"


async def _bulk(engine):
    """Enough rows, mostly sold, for the planner to prefer an index and to
    choose between the full and the partial one."""
    async with engine.begin() as conn:
        await conn.execute(text(
            f"INSERT INTO books (asin, region, title, product_state, {NOT_NULL}) "
            "SELECT 'BULK' || lpad(g::text, 6, '0'), 'us', 'Bulk ' || substr(md5(g::text), 1, 10) || ' tale', "
            f"CASE WHEN g % 20 = 0 THEN '{UNSOLD}' ELSE 'AVAILABLE' END, {NOT_NULL_VALUES} "
            "FROM generate_series(1, 20000) g"
        ))
        await conn.execute(text("ANALYZE books"))


async def _plan(engine, statement, params, *, bitmap_only=False):
    async with AsyncSession(engine) as s:
        await s.execute(text("SET LOCAL pg_trgm.word_similarity_threshold = 0.6"))
        if bitmap_only:
            # The two GIN indexes against each other, not against a scan.
            await s.execute(text("SET LOCAL enable_seqscan = off"))
            await s.execute(text("SET LOCAL enable_indexscan = off"))
        return "\n".join(r[0] for r in (await s.execute(text("EXPLAIN " + statement), params)).all())


def _narrows_through(plan, index, condition):
    """The plan scans `index` on `condition`, not the whole index: an index with
    no condition on it is read end to end, which is a scan with extra steps."""
    return re.search(rf"on {index}\b[^\n]*\n\s+Index Cond: \({re.escape(condition)}", plan) is not None


async def test_the_title_read_uses_the_partial_index(engine):
    await _bulk(engine)
    statement, params = search._fill_title_query("atlantis complex", "atlantis complex", False, "us", None, None, 1000)
    plan = await _plan(engine, statement, params)
    assert _narrows_through(plan, "ix_books_unsold_fold_title_gin", "libex_fold(") and "%> 'atlantis complex'::text" in plan, plan


async def test_a_read_with_a_different_predicate_does_not_use_it(engine):
    """The index is only usable when the reader's predicate implies its own,
    so a drifted literal would silently fall back to the full index or a scan."""
    await _bulk(engine)
    statement, params = search._fill_title_query("atlantis complex", "atlantis complex", False, "us", None, None, 1000)
    drifted = statement.replace(f"product_state = '{UNSOLD}'", "product_state = 'AVAILABLE'")
    assert drifted != statement
    plan = await _plan(engine, drifted, params)
    assert "ix_books_unsold_fold_title_gin" not in plan, plan


# ============================================================
# HYDRATION
# ============================================================

async def test_hydration_returns_the_single_lookups_record_and_no_score(fresh):
    scan = await search.fill_title_candidates(fresh, "us", "Atlantis Complex")
    page = [c for c in scan.candidates if c.asin == "B0ATLANTIS"]
    records = await search.hydrate_fill_books(fresh, page)
    assert [r["asin"] for r in records] == ["B0ATLANTIS"]
    assert records[0]["productState"] == UNSOLD
    assert not {"ws", "cov", "score", "series_ws", "series_cov", "folded_title"} & set(records[0])
    assert await search.hydrate_fill_books(fresh, []) == []


async def test_hydration_keeps_the_order_given_and_is_bounded(fresh):
    scan = await search.fill_person_candidates(fresh, "us", author="J. R. R. Tolkien")
    backwards = list(reversed(scan.candidates))
    records = await search.hydrate_fill_books(fresh, backwards)
    assert [r["asin"] for r in records] == [c.asin for c in backwards]
    with pytest.raises(ValueError):
        await search.hydrate_fill_books(fresh, backwards * 30)
