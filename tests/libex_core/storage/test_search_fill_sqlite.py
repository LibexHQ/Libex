"""
The stored fill's readers on a SQLite store: the same candidates as on
Postgres, found by scoring the region's unsold books here. Every case also pins
what must NOT come back, and the two bounds: more than FILL_SQLITE_MAX_ROWS
books skips the read, and scoring that runs past its deadline skips it, off the
event loop.
"""

# Standard library
import asyncio
import threading
import time
from datetime import datetime, timezone

# Third party
import pytest
import pytest_asyncio
from sqlalchemy import event, insert

# Local
from libex_core.lookup import _store
from libex_core.storage.models import UNSOLD_PRODUCT_STATE, Book, Narrator, book_series
from libex_core.storage.read import _fill_sqlite, _trigram, search
from libex_core.storage.read._unaccent import fold
from libex_core.storage.store import LocalStore
from tests.libex_core.storage._support import STAMP
from tests.libex_core.storage.test_search_fill_postgres import (
    _author,
    _catalog,
    _link,
    _series,
    _unsold,
)

HOSTILE = "x'); DROP TABLE books; -- \\ % _"


@pytest_asyncio.fixture
async def store():
    store = LocalStore("sqlite+aiosqlite://")
    await store.upgrade()
    await store.open()
    yield store
    await store.close()


@pytest_asyncio.fixture
async def stocked(store):
    async with store.write() as session:
        await _catalog(session)
        await extras(session)
    return store


async def extras(session):
    """Rows for the cases the shared catalog leaves out."""
    session.add_all([
        _unsold("B0CJKPDEC0", "魔法使い100本の話"),
        _unsold("B0CJKUSCOR", "魔法_弟子の話"),
        _unsold("B0CJKUWILD", "魔法使弟子の話"),
        _unsold("B0CJKBSLAS", "魔法\\弟子の話"),
        _unsold("B0CJKBPLAI", "魔法弟子の話"),
        _unsold("B0TWIN0003", "Twin Title Book"),
        _unsold("B0TWIN0001", "Twin Title Book"),
        _unsold("B0TWIN0002", "Twin Title Book"),
        _unsold("B0ACCTITLE", "Café Münchën Œuvre"),
        # Coverage and word similarity disagree: the long title holds the whole
        # query (ws 1) but covers little of itself; the short one is the reverse.
        _unsold("B0ORDLONG0", "Quill Brook Marsh Heron Willow Reed Fenwick Alder"),
        _unsold("B0ORDSHORT", "Quill Brookx"),
        # A us book whose author row is a uk one, and one with a title and a
        # subtitle that both hold the text.
        _unsold("B0UKAUTH00", "Border Crossing"),
        _unsold("B0CJKBOTH0", "魔法の鍵", subtitle="魔法の鍵と長い副題がここにある"),
        _unsold("B0SAMESER0", "Twice Linked"),
        # Title and subtitle both hold the text and the subtitle is the shorter.
        _unsold("B0CJKSUB00", "魔法の鍵の長い物語がここにある", subtitle="魔法の鍵と短い"),
        # Books in two series, the read order being the wrong one for the tie-break.
        _unsold("B0TWOSER00", "Two Series Book"), _unsold("B0TWOEXTRA", "Extras Only Book"),
        _unsold("B0TIEBOOK0", "Tie Break Volume"),
        # One author's books, in a series at positions that sort wrongly as text.
        _unsold("B0PA000001", "Zed Alone", release_date=datetime(2018, 1, 1, tzinfo=timezone.utc)),
        _unsold("B0PA000002", "Alpha Alone", release_date=datetime(2023, 1, 1, tzinfo=timezone.utc)),
        _unsold("B0PA000003", "Series Ten"), _unsold("B0PA000004", "Series Two"),
        _unsold("B0PA000005", "Series One"), _unsold("B0PA000006", "Series Side"),
    ])
    # A book linked to a series of another marketplace: that series is not this region's.
    session.add_all([_unsold("B0LINKUK00", "Unlinked Words Here"), _series("S0UKSERIES", "Distant Cycle Name", region="uk")])
    session.add_all([_author(52, "Two Series Author"), _author(53, "Tie Author"),
                     _series("S0EQUAL002", "Same Name"), _series("S0EQUAL001", "Same Name")])
    session.add_all([_author(50, "Order Author"), _author(51, "Uk Only Author", region="uk"),
                     _series("S0TWICE001", "Twice Series", region="us"),
                     _series("S0TWICE001", "Twice Series", region="uk")])
    await session.flush()
    await _link(session, "B0UKAUTH00", authors=[51])
    await _link(session, "B0TWOSER00", authors=[52], series=[("S0WHEEL002", "3"), ("S0WHEEL001", "7")])
    await _link(session, "B0TWOEXTRA", authors=[52], series=[("S0WHEEL002", "1")])
    await _link(session, "B0TIEBOOK0", authors=[53], series=[("S0EQUAL002", "2"), ("S0EQUAL001", "1")])
    for series_region, position in (("us", None), ("uk", "1")):
        await session.execute(insert(book_series).values(
            book_asin="B0SAMESER0", book_region="us", series_asin="S0TWICE001",
            series_region=series_region, position=position))
    await session.execute(insert(book_series).values(
        book_asin="B0LINKUK00", book_region="us", series_asin="S0UKSERIES", series_region="uk", position="1"))
    for asin in ("B0PA000001", "B0PA000002", "B0PA000003", "B0PA000004", "B0PA000005", "B0PA000006"):
        await _link(session, asin, authors=[50])
    for asin, position in (("B0PA000003", "10"), ("B0PA000004", "2"), ("B0PA000005", "1"), ("B0PA000006", "Side")):
        await _link(session, asin, series=[("S0WHEEL001", position)])


async def read(store, call):
    async with store.session() as session:
        return await call(session)


async def titles(store, *args, **kwargs):
    return await read(store, lambda s: search.fill_title_candidates(s, *args, **kwargs))


async def people(store, *args, **kwargs):
    return await read(store, lambda s: search.fill_person_candidates(s, *args, **kwargs))


def asins(scan):
    return [c.asin for c in scan.candidates]


# ============================================================
# TITLE MODE
# ============================================================

async def test_only_unsold_books_of_the_asked_region_are_candidates(stocked):
    scan = await titles(stocked, "us", "The Atlantis Complex")
    assert scan.skipped is None
    assert "B0ATLANTIS" in asins(scan)
    for asin in ("B0ATLSOLD0", "B0ATLPRE00", "B0ATLNULL0", "B0ATLUK000"):
        assert asin not in asins(scan)
    assert {c.region for c in scan.candidates} == {"us"}


async def test_the_same_title_in_another_region_is_found_there_only(stocked):
    assert asins(await titles(stocked, "uk", "The Atlantis Complex")) == ["B0ATLUK000"]
    de = await titles(stocked, "de", "The Atlantis Complex")
    assert de.candidates == [] and de.skipped is None


async def test_an_unrelated_title_is_not_a_candidate(stocked):
    assert "B0UNRELAT0" not in asins(await titles(stocked, "us", "The Atlantis Complex"))
    assert (await titles(stocked, "us", "zzzz qqqq")).candidates == []


async def test_the_components_are_the_ports_over_the_folded_title(stocked):
    row = next(c for c in (await titles(stocked, "us", "Atlantis Complex")).candidates if c.asin == "B0ATLANTIS")
    folded = "artemis fowl 7: the atlantis complex artemis fowl 7"
    assert row.folded_title == folded
    assert row.ws == _trigram.word_similarity("atlantis complex", folded) == 1.0
    assert row.cov == _trigram.similarity("atlantis complex", folded) and row.cov < 0.7
    assert (row.title, row.subtitle) == ("Artemis Fowl 7: The Atlantis Complex", "Artemis Fowl 7")


async def test_a_near_miss_scores_lower_than_the_real_title(stocked):
    by = {c.asin: c for c in (await titles(stocked, "us", "Atlantis Complex")).candidates}
    assert by["B0ATLANTIS"].ws > by["B0ATLCODE0"].ws and by["B0ATLCODE0"].ws < 0.9


async def test_an_accented_title_is_found_by_its_plain_spelling_and_the_other_way(stocked):
    assert "B0ACCTITLE" in asins(await titles(stocked, "us", "cafe munchen oeuvre"))
    assert "B0ACCTITLE" in asins(await titles(stocked, "us", "CAFÉ MÜNCHËN ŒUVRE"))


async def test_the_series_side_keeps_stopwords_and_reports_position(stocked):
    scan = await titles(stocked, "us", "Wheel Cycle", series="The Wheel Cycle")
    by = {c.asin: c for c in scan.candidates}
    assert {"B0SER00001", "B0SER00002", "B0SER00010", "B0SERNONUM"} <= set(by)
    row = by["B0SER00010"]
    assert (row.series_title, row.series_position) == ("The Wheel Cycle", "10")
    assert row.series_ws == 1.0 and row.series_cov == 1.0
    assert "B0UNRELAT0" not in by


async def test_a_title_without_a_series_has_no_series_components(stocked):
    row = next(c for c in (await titles(stocked, "us", "Atlantis Complex")).candidates if c.asin == "B0ATLANTIS")
    assert (row.series_title, row.series_position, row.series_ws, row.series_cov) == (None, None, None, None)


async def test_a_book_in_two_series_is_reported_with_the_better_matching_one(stocked):
    async with stocked.write() as s:
        await _link(s, "B0SER00002", series=[("S0WHEEL002", "9")])
    scan = await titles(stocked, "us", "Wheel Story Two", series="Wheel Cycle Extras")
    row = next(c for c in scan.candidates if c.asin == "B0SER00002")
    assert (row.series_title, row.series_position) == ("Wheel Cycle Extras", "9")


async def test_a_series_of_another_marketplace_does_not_bring_its_book_in(stocked):
    assert (await titles(stocked, "us", "qqq unrelated", series="Distant Cycle Name")).candidates == []
    # The link is real: it is reported once the title itself matches.
    row = next(c for c in (await titles(stocked, "us", "Unlinked Words")).candidates if c.asin == "B0LINKUK00")
    assert (row.series_title, row.series_position) == ("Distant Cycle Name", "1")


async def test_a_book_reached_only_through_its_series_still_reports_its_title_scores(stocked):
    # "Wheel Story Side" is far from the text, but its series is the text.
    scan = await titles(stocked, "us", "zzz unlike words", series="The Wheel Cycle")
    row = next(c for c in scan.candidates if c.asin == "B0SERNONUM")
    assert row.series_ws == 1.0 and row.ws < 0.6 and row.cov < 0.6


async def test_the_order_is_coverage_then_word_similarity_then_asin(stocked):
    scan = await titles(stocked, "us", "Wheel Story")
    keys = [(-c.cov, -c.ws, c.asin) for c in scan.candidates]
    assert keys == sorted(keys) and len(set(asins(scan))) == len(scan.candidates)
    again = await titles(stocked, "us", "Wheel Story")
    assert asins(again) == asins(scan)


async def test_equal_scores_are_ordered_by_asin(stocked):
    assert asins(await titles(stocked, "us", "Twin Title Book")) == ["B0TWIN0001", "B0TWIN0002", "B0TWIN0003"]


async def test_reaching_the_scan_limit_returns_nothing_and_says_broad(stocked):
    n = len((await titles(stocked, "us", "Wheel Story")).candidates)
    assert n >= 3
    exact = await titles(stocked, "us", "Wheel Story", max_scan=n)
    assert len(exact.candidates) == n and exact.skipped is None
    broad = await titles(stocked, "us", "Wheel Story", max_scan=n - 1)
    assert broad.candidates == [] and broad.skipped == "broad"


async def test_each_supplied_person_must_match(stocked):
    async def found(**who):
        return asins(await titles(stocked, "us", "The Hobbit", **who))
    assert await found() == ["B0TOLK0001"]
    assert await found(author="J. R. R. Tolkien") == ["B0TOLK0001"]
    assert await found(author="J.R.R. Tolkien", narrator="Rob Inglis") == ["B0TOLK0001"]
    assert await found(author="Eoin Colfer") == []
    assert await found(narrator="Nina Voice") == []
    assert await found(author="J. R. R. Tolkien", narrator="Nina Voice") == []


async def test_text_with_no_letter_or_digit_reads_nothing(stocked):
    for query in ("!!!", "   ", "..."):
        assert await titles(stocked, "us", query) == search.FillScan([], "unmatchable")


# ============================================================
# CJK TITLES: no index on SQLite, so any length is read
# ============================================================

async def test_a_cjk_title_is_found_and_ranked_by_how_much_of_it_the_text_is(stocked):
    scan = await titles(stocked, "us", "魔法使いの弟子")
    assert scan.skipped is None
    assert asins(scan)[0] == "B0CJKPLAIN" and "B0CJKFULL1" in asins(scan)
    assert "B0CJKSOLD1" not in asins(scan) and "B0CJKOTHER" not in asins(scan)
    row = scan.candidates[0]
    assert row.ws == row.cov == 1.0
    assert (row.series_title, row.series_position, row.series_ws, row.series_cov) == (None, None, None, None)


async def test_a_two_character_cjk_text_is_read_where_postgres_skips_it(stocked):
    scan = await titles(stocked, "us", "魔法")
    assert scan.skipped is None and "B0CJKPLAIN" in asins(scan)
    assert (await titles(stocked, "us", "魔")).skipped is None


async def test_a_stored_full_width_letter_is_found_by_the_plain_one(stocked):
    assert asins(await titles(stocked, "us", "使いX本")) == ["B0CJKUNDER"]
    assert "B0CJKUNDER" not in asins(await titles(stocked, "us", "使いY本"))


async def test_a_full_width_percent_is_a_percent_and_never_a_wildcard(stocked):
    # NFKC turns ％ into %, which a LIKE would read as "anything".
    assert asins(await titles(stocked, "us", "使い100％")) == ["B0CJKPCT00"]
    assert "B0CJKPDEC0" not in asins(await titles(stocked, "us", "使い100％"))
    assert asins(await titles(stocked, "us", "使い100本")) == ["B0CJKPDEC0"]


async def test_a_full_width_underscore_is_an_underscore_and_never_one_character(stocked):
    found = asins(await titles(stocked, "us", "魔法＿弟子"))
    assert found == ["B0CJKUSCOR"]
    assert "B0CJKUWILD" not in found and "B0CJKPLAIN" not in found
    assert asins(await titles(stocked, "us", "魔法_弟子")) == ["B0CJKUSCOR"]


async def test_a_backslash_is_a_backslash(stocked):
    assert asins(await titles(stocked, "us", "魔法\\弟子")) == ["B0CJKBSLAS"]


async def test_a_cjk_text_with_an_ideographic_space_matches_the_plain_one_both_ways(stocked):
    assert "B0CJKSPAC2" in asins(await titles(stocked, "us", "東野 圭吾"))
    assert "B0CJKSPAC2" in asins(await titles(stocked, "us", "東野\u3000圭吾"))
    assert "B0CJKFULL1" in asins(await titles(stocked, "us", "魔法使いの弟子 第一巻"))


async def test_half_width_and_decomposed_kana_and_a_compatibility_ideograph_are_found(stocked):
    assert "B0CJKHALF1" in asins(await titles(stocked, "us", "ハリー・ポッターと賢者の石"))
    assert "B0CJKNFD01" in asins(await titles(stocked, "us", "ごうえんの魔法使い"))
    assert "B0CJKCOMP1" in asins(await titles(stocked, "us", "豈の物語と魔法使い"))


async def test_a_cjk_title_must_also_match_a_supplied_person(stocked):
    async with stocked.write() as s:
        s.add(_author(80, "Mahou Writer"))
        await s.flush()
        await _link(s, "B0CJKPLAIN", authors=[80])
    assert asins(await titles(stocked, "us", "魔法使いの弟子", author="Mahou Writer")) == ["B0CJKPLAIN"]
    assert (await titles(stocked, "us", "魔法使いの弟子", author="Eoin Colfer")).candidates == []


# ============================================================
# PERSON MODE
# ============================================================

async def test_a_person_matches_by_exact_name_after_folding(stocked):
    right = ["B0TOLK0001", "B0TOLK0002", "B0TOLK0003"]
    for spelling in ("J. R. R. Tolkien", "J.R.R. Tolkien", "JRR Tolkien", "jrr tolkien", "j r r tolkien"):
        assert sorted(asins(await people(stocked, "us", author=spelling))) == right, spelling
    assert asins(await people(stocked, "us", author="Sebastien Fitzek")) == ["B0ACCENT01"]
    assert asins(await people(stocked, "us", author="Sébastien Fitzek")) == ["B0ACCENT01"]
    for wrong in ("Tolkien", "J. R. Tolkien", "Eoin Colfe", "Eoin Colfers", "E. Colfer", "Colfer"):
        assert asins(await people(stocked, "us", author=wrong)) == [], wrong
    assert asins(await people(stocked, "us", author="Eoin Colfer")) == ["B0COLFER01"]


async def test_a_person_is_read_in_the_asked_region_and_unsold_books_only(stocked):
    us = asins(await people(stocked, "us", author="J. R. R. Tolkien"))
    assert "B0TOLKSOLD" not in us and "B0TOLKUK00" not in us
    assert asins(await people(stocked, "uk", author="J. R. R. Tolkien")) == ["B0TOLKUK00"]


async def test_a_narrator_alone_and_with_an_author(stocked):
    async def found(**who):
        return sorted(asins(await people(stocked, "us", **who)))
    assert await found(narrator="R. C. Bray") == ["B0ACCENT01", "B0COLFER01"]
    assert await found(narrator="RC Bray") == ["B0ACCENT01", "B0COLFER01"]
    assert await found(narrator="R. Bray") == []
    assert await found(narrator="R. C. Bray", author="Eoin Colfer") == ["B0COLFER01"]
    assert await found(narrator="Rob Inglis", author="Eoin Colfer") == []
    assert await found(narrator="R. C. Bray", author="Nobody Here") == []


async def test_an_author_of_another_region_is_not_this_regions_author(stocked):
    # The uk Tolkien row is linked to a uk book; asking in us must not reach it.
    assert "B0TOLKUK00" not in asins(await people(stocked, "us", author="J. R. R. Tolkien"))
    assert asins(await people(stocked, "de", author="J. R. R. Tolkien")) == []


async def test_a_persons_books_are_ordered_series_then_numeric_position_then_newest(stocked):
    scan = await people(stocked, "us", author="Order Author")
    assert asins(scan) == ["B0PA000005", "B0PA000004", "B0PA000003", "B0PA000006", "B0PA000002", "B0PA000001"]
    assert all(c.ws is None and c.cov is None and c.series_ws is None for c in scan.candidates)
    assert scan.candidates[0].series_title == "The Wheel Cycle" and scan.candidates[0].series_position == "1"


async def test_a_person_is_cut_at_the_limit_in_order(stocked):
    full = asins(await people(stocked, "us", author="J. R. R. Tolkien"))
    assert len(full) == 3 and asins(await people(stocked, "us", author="J. R. R. Tolkien", limit=2)) == full[:2]


async def test_a_book_with_two_matching_author_rows_is_listed_once(stocked):
    async with stocked.write() as s:
        s.add(_author(60, "J. R. R. Tolkien", asin="A0FILLDUP60"))
        await s.flush()
        await _link(s, "B0TOLK0001", authors=[60])
    assert asins(await people(stocked, "us", author="J. R. R. Tolkien")).count("B0TOLK0001") == 1


async def test_a_person_search_needs_someone_to_search_for(stocked):
    with pytest.raises(ValueError):
        await people(stocked, "us")
    assert (await people(stocked, "us", author="...")).skipped == "unmatchable"


# ============================================================
# THE BOUNDS
# ============================================================

def _bulk(count, *, region="us", state=UNSOLD_PRODUCT_STATE, prefix="Filler"):
    return [
        dict(asin=f"B{n:09d}", title=f"{prefix} {n}", region=region, product_state=state,
             created_at=STAMP, updated_at=STAMP, explicit=False, whisper_sync=False, has_pdf=False,
             is_listenable=True, is_buyable=False, is_vvab=False)
        for n in range(count)
    ]


async def test_the_row_cap_is_20000_and_the_20001st_row_skips_the_read(store):
    assert search.FILL_SQLITE_MAX_ROWS == 20000
    async with store.write() as s:
        await s.execute(insert(Book), _bulk(19999))
        s.add(_unsold("B0ZEBRAQST", "Zebra Quest"))
    exactly = await titles(store, "us", "Zebra Quest", seconds=60)
    assert exactly.skipped is None and asins(exactly) == ["B0ZEBRAQST"]
    async with store.write() as s:
        s.add(_unsold("B0ZEBRA002", "Zebra Quest Two"))
    over = await titles(store, "us", "Zebra Quest", seconds=60)
    assert over == search.FillScan([], "too_many")


async def test_books_of_other_regions_and_states_do_not_count_toward_the_cap(store, monkeypatch):
    async with store.write() as s:
        await s.execute(insert(Book), _bulk(30, region="uk", prefix="Elsewhere"))
        await s.execute(insert(Book), [{**r, "asin": "S" + r["asin"][1:]} for r in _bulk(30, state="AVAILABLE", prefix="Sold")])
        s.add(_unsold("B0ZEBRAQST", "Zebra Quest"))
    monkeypatch.setattr(search, "FILL_SQLITE_MAX_ROWS", 1)
    assert asins(await titles(store, "us", "Zebra Quest")) == ["B0ZEBRAQST"]
    monkeypatch.setattr(search, "FILL_SQLITE_MAX_ROWS", 0)
    assert await titles(store, "us", "Zebra Quest") == search.FillScan([], "too_many")


async def test_every_read_is_capped_on_its_own_rows(store, monkeypatch):
    """Two books, one with several authors, narrators and series: each read
    holds more rows than books, so the cap trips on it and not on the books."""
    async with store.write() as s:
        s.add_all([_unsold("B0CAP00001", "Capped Title"), _unsold("B0CAP00002", "Capped Other")])
        s.add_all([_author(i, f"Writer Number {i}") for i in range(1, 6)])
        s.add_all([Narrator(name=f"Reader {i}", created_at=STAMP, updated_at=STAMP, fetched_description=False)
                   for i in range(5)])
        s.add_all([_series(f"S0CAP0000{i}", f"Capped Series {i}") for i in range(5)])
        await s.flush()
        await _link(s, "B0CAP00001", authors=[1, 2, 3, 4, 5], narrators=[f"Reader {i}" for i in range(5)],
                    series=[(f"S0CAP0000{i}", "1") for i in range(5)])
    monkeypatch.setattr(search, "FILL_SQLITE_MAX_ROWS", 3)
    assert (await titles(store, "us", "Capped Title")) == search.FillScan([], "too_many")
    monkeypatch.setattr(search, "FILL_SQLITE_MAX_ROWS", 4)
    assert (await titles(store, "us", "Capped Title")).skipped == "too_many"
    assert (await people(store, "us", author="Writer Number 1")) == search.FillScan([], "too_many")
    assert (await people(store, "us", narrator="Reader 1")) == search.FillScan([], "too_many")
    monkeypatch.setattr(search, "FILL_SQLITE_MAX_ROWS", 5)
    assert asins(await people(store, "us", author="Writer Number 1")) == ["B0CAP00001"]
    assert asins(await people(store, "us", narrator="Reader 1")) == ["B0CAP00001"]
    assert (await titles(store, "us", "Capped Title")).skipped is None


async def test_a_title_reads_people_and_caps_them_on_their_own_rows(store, monkeypatch):
    """One book with five authors and five narrators and no series: only the
    people reads hold more rows than the cap."""
    async with store.write() as s:
        s.add(_unsold("B0CAP00003", "Crowded Credits", region="de"))
        s.add_all([_author(i, f"Writer Number {i}", region="de") for i in range(1, 6)])
        s.add_all([Narrator(name=f"Reader {i}", created_at=STAMP, updated_at=STAMP, fetched_description=False)
                   for i in range(5)])
        await s.flush()
        await _link(s, "B0CAP00003", "de", authors=[1, 2, 3, 4, 5], narrators=[f"Reader {i}" for i in range(5)])
    monkeypatch.setattr(search, "FILL_SQLITE_MAX_ROWS", 3)
    assert (await titles(store, "de", "Crowded Credits")).skipped is None
    assert (await titles(store, "de", "Crowded Credits", author="Writer Number 1")) == search.FillScan([], "too_many")
    assert (await titles(store, "de", "Crowded Credits", narrator="Reader 1")) == search.FillScan([], "too_many")
    monkeypatch.setattr(search, "FILL_SQLITE_MAX_ROWS", 5)
    assert asins(await titles(store, "de", "Crowded Credits", author="Writer Number 1")) == ["B0CAP00003"]
    assert asins(await titles(store, "de", "Crowded Credits", narrator="Reader 1")) == ["B0CAP00003"]


async def test_the_statements_select_only_what_scoring_needs_and_carry_the_cap(stocked):
    seen = []

    @event.listens_for(stocked._engine.sync_engine, "before_cursor_execute")
    def capture(conn, cursor, statement, parameters, context, executemany):
        seen.append((statement, parameters))

    await titles(stocked, "us", "Atlantis Complex", author="J. R. R. Tolkien")
    await people(stocked, "us", author="J. R. R. Tolkien")
    reads = [s for s, _ in seen if s.lstrip().upper().startswith("SELECT") and "FROM books" in s]
    assert reads
    for statement, parameters in seen:
        assert "description" not in statement and "summary" not in statement
        assert "LIKE" not in statement.upper()
        assert "J. R. R." not in statement and "Atlantis" not in statement
    first = next((s, p) for s, p in seen if "FROM books" in s and "book_series" not in s)
    assert "LIMIT" in first[0] and (search.FILL_SQLITE_MAX_ROWS + 1) in tuple(first[1])
    assert UNSOLD_PRODUCT_STATE in tuple(first[1]) and "us" in tuple(first[1])


async def test_hostile_text_is_never_part_of_any_statement(stocked):
    seen = []

    @event.listens_for(stocked._engine.sync_engine, "before_cursor_execute")
    def capture(conn, cursor, statement, parameters, context, executemany):
        seen.append(statement)

    await titles(stocked, "us", HOSTILE + " title", author=HOSTILE, narrator=HOSTILE)
    await people(stocked, "us", author=HOSTILE)
    assert seen and all("DROP TABLE" not in s for s in seen)


async def test_scoring_past_the_deadline_skips_the_read_with_a_timeout(stocked):
    assert (await titles(stocked, "us", "Atlantis Complex", seconds=-1)) == search.FillScan([], "timeout")
    assert (await titles(stocked, "us", "魔法使いの弟子", seconds=-1)) == search.FillScan([], "timeout")
    assert (await people(stocked, "us", author="J. R. R. Tolkien", seconds=-1)) == search.FillScan([], "timeout")
    # The same reads, given time, answer.
    assert (await titles(stocked, "us", "Atlantis Complex", seconds=60)).candidates
    assert (await people(stocked, "us", author="J. R. R. Tolkien", seconds=60)).candidates


async def test_the_clock_is_read_about_every_256_rows_and_a_late_one_discards_everything(store, monkeypatch):
    async with store.write() as s:
        await s.execute(insert(Book), _bulk(1000))
    reads = []
    real = _fill_sqlite.monotonic

    def counting():
        reads.append(1)
        return real()

    monkeypatch.setattr(_fill_sqlite, "monotonic", counting)
    await titles(store, "us", "魔法使い", seconds=60)
    # One for the deadline, then one at rows 0, 256, 512 and 768.
    assert len(reads) == 5

    reads.clear()
    start = real()

    def late():
        reads.append(1)
        return start if len(reads) < 3 else start + 100

    # The deadline is the first look and row 0 the second; row 256 is past it.
    monkeypatch.setattr(_fill_sqlite, "monotonic", late)
    assert await titles(store, "us", "魔法使い", seconds=10) == search.FillScan([], "timeout")
    assert len(reads) == 3


async def test_scoring_runs_off_the_event_loop(stocked, monkeypatch):
    where = {}

    def slow(*args, **kwargs):
        where["thread"] = threading.current_thread()
        time.sleep(0.4)
        return []

    monkeypatch.setattr(_fill_sqlite, "_score_latin", slow)
    lag = []

    async def watch():
        end = time.monotonic() + 0.4
        while time.monotonic() < end:
            before = time.monotonic()
            await asyncio.sleep(0.01)
            lag.append(time.monotonic() - before)

    scan, _ = await asyncio.gather(titles(stocked, "us", "Atlantis Complex", seconds=60), watch())
    assert scan.candidates == [] and where["thread"] is not threading.main_thread()
    # The loop kept turning while the scoring slept: a held loop would show one long gap.
    assert max(lag) < 0.2 and len(lag) > 5


async def test_the_query_is_split_into_trigrams_once_and_no_pattern_is_compiled_per_row(store, monkeypatch):
    async with store.write() as s:
        await s.execute(insert(Book), _bulk(300))
    calls = []
    real = _trigram.trigrams
    monkeypatch.setattr(_trigram, "trigrams", lambda text: calls.append(text) or real(text))
    await titles(store, "us", "Filler 7", seconds=60)
    assert len(calls) == 2  # the title text and the series text, however many rows
    misses = _trigram._word_pattern.cache_info().misses
    await titles(store, "us", "Filler 8", seconds=60)
    assert _trigram._word_pattern.cache_info().misses == misses


async def test_a_read_through_the_stores_own_read_returns_the_same_scan(stocked):
    direct = await titles(stocked, "us", "Atlantis Complex")
    through = await _store._read(
        stocked, "fill", lambda s: search.fill_title_candidates(s, "us", "Atlantis Complex"), None)
    assert through == direct and through.candidates


async def test_a_failed_read_is_the_stores_default_and_not_a_scan(stocked, monkeypatch):
    async def boom(*a, **k):
        raise RuntimeError("scoring failed")

    monkeypatch.setattr(_fill_sqlite, "title_candidates", boom)
    default = object()
    assert await _store._read(
        stocked, "fill", lambda s: search.fill_title_candidates(s, "us", "Atlantis Complex"), default) is default


# ============================================================
# BACKENDS
# ============================================================

async def test_postgres_keeps_its_own_path_and_never_reaches_the_sqlite_one(stocked, monkeypatch):
    async def never(*a, **k):
        raise AssertionError("the SQLite read ran for a Postgres session")

    monkeypatch.setattr(_fill_sqlite, "title_candidates", never)
    monkeypatch.setattr(_fill_sqlite, "person_candidates", never)
    monkeypatch.setattr(search, "dialect_name", lambda session: "postgresql")
    reached = []

    async def prepare(session):
        reached.append(1)
        raise NotImplementedError

    monkeypatch.setattr(search, "_prepare_fill", prepare)
    for call in (lambda s: search.fill_title_candidates(s, "us", "Atlantis"),
                 lambda s: search.fill_person_candidates(s, "us", author="Eoin Colfer")):
        with pytest.raises(NotImplementedError):
            await read(stocked, call)
    assert len(reached) == 2


def test_the_fold_the_fill_uses_is_the_ports_and_the_bounds_are_20000_rows_and_two_seconds():
    assert search.FILL_SQLITE_MAX_ROWS == 20000 and search.FILL_SQLITE_SECONDS == 2.0
    assert fold("Œuvre") == "oeuvre"


# ============================================================
# ORDER, REGIONS AND SCORES THE FIRST CASES LEFT OPEN
# ============================================================

async def test_coverage_comes_before_word_similarity_in_the_order(stocked):
    scan = await titles(stocked, "us", "Quill Brook")
    by = {c.asin: c for c in scan.candidates}
    long, short = by["B0ORDLONG0"], by["B0ORDSHORT"]
    assert long.ws > short.ws and short.cov > long.cov
    assert asins(scan).index("B0ORDSHORT") < asins(scan).index("B0ORDLONG0")


async def test_an_author_row_of_another_region_does_not_make_the_book_that_authors(stocked):
    assert await people(stocked, "us", author="Uk Only Author") == search.FillScan([], None)
    assert asins(await people(stocked, "uk", author="Uk Only Author")) == []


async def test_a_cjk_title_is_scored_on_the_shorter_of_the_fields_that_hold_it(stocked):
    row = next(c for c in (await titles(stocked, "us", "魔法の鍵")).candidates if c.asin == "B0CJKBOTH0")
    assert row.ws == row.cov == 1.0


async def test_a_series_linked_in_two_regions_with_a_position_in_one_is_scored_once_and_never_raises(stocked):
    row = next(c for c in (await titles(stocked, "us", "Twice Linked", series="Twice Series")).candidates
               if c.asin == "B0SAMESER0")
    assert row.series_title == "Twice Series" and row.series_ws == 1.0


def test_a_release_date_with_no_zone_is_taken_as_utc_and_sorts_with_the_zoned_ones():
    naive = datetime(2020, 1, 1)
    aware = datetime(2021, 1, 1, tzinfo=timezone.utc)
    assert _fill_sqlite._newest_first(naive) == _fill_sqlite._newest_first(naive.replace(tzinfo=timezone.utc))
    assert _fill_sqlite._newest_first(aware) < _fill_sqlite._newest_first(naive) < _fill_sqlite._newest_first(None)


async def test_the_fills_on_a_page_are_hydrated_into_full_records_on_sqlite(stocked):
    scan = await people(stocked, "us", author="Eoin Colfer")
    records = await read(stocked, lambda s: search.hydrate_fill_books(s, scan.candidates))
    assert [r["asin"] for r in records] == ["B0COLFER01"]
    assert records[0]["title"] == "Colfer Novel" and records[0]["region"] == "us"
    assert await read(stocked, lambda s: search.hydrate_fill_books(s, [])) == []


async def test_a_cjk_title_is_scored_on_the_subtitle_when_that_is_the_shorter_field(stocked):
    row = next(c for c in (await titles(stocked, "us", "魔法の鍵")).candidates if c.asin == "B0CJKSUB00")
    assert row.ws == row.cov == len("魔法の鍵") / len("魔法の鍵と短い")


async def test_a_person_book_in_two_series_takes_the_first_by_name_in_series_and_order(stocked):
    scan = await people(stocked, "us", author="Two Series Author")
    assert asins(scan) == ["B0TWOSER00", "B0TWOEXTRA"]
    first = scan.candidates[0]
    assert (first.series_title, first.series_position) == ("The Wheel Cycle", "7")


class _Rows:
    def __init__(self, rows):
        self.rows = rows

    async def execute(self, statement):
        return self

    def all(self):
        return self.rows


@pytest.mark.parametrize("rows", [
    [("B1", "S2", "Same Name", "2"), ("B1", "S1", "Same Name", "1")],
    [("B1", "S1", "Same Name", "1"), ("B1", "S2", "Same Name", "2")],
], ids=["higher asin read first", "lower asin read first"])
async def test_series_of_equal_name_are_told_apart_by_asin_whatever_order_they_are_read(rows):
    first = await _fill_sqlite._first_series(_Rows(rows), "us", ["B1"], float("inf"))
    assert first["B1"] == ("S1", "Same Name", "1")


async def test_the_lower_titled_series_wins_whatever_order_they_are_read():
    rows = [("B1", "S1", "Zeta", "9"), ("B1", "S2", "Alpha", "3")]
    first = await _fill_sqlite._first_series(_Rows(rows), "us", ["B1"], float("inf"))
    assert first["B1"] == ("S2", "Alpha", "3")


@pytest.mark.parametrize("flip", [False, True], ids=["asin order", "reverse order"])
def test_equally_scored_series_of_a_title_book_are_told_apart_by_asin_whatever_order_they_come(flip):
    links = [("B1", "2", "S2", "us", "Same Name"), ("B1", "1", "S1", "us", "Same Name")]
    found = _fill_sqlite._score_latin(
        [("B1", "us", "Tie Break Volume", None)], links[::-1] if flip else links,
        "Tie Break Volume", "Same Name", "us", None, float("inf"))
    assert (found[0].series_title, found[0].series_position) == ("Same Name", "1")


async def test_a_title_book_in_two_equal_series_reports_one_of_them(stocked):
    row = next(c for c in (await titles(stocked, "us", "Tie Break Volume", series="Same Name")).candidates
               if c.asin == "B0TIEBOOK0")
    assert row.series_ws == row.series_cov == 1.0 and row.series_position == "1"
