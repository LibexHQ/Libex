"""
search and abs_search with stored_fill, against a real SQLite store and a
stand-in Audible: the stored books that are no longer sold are added where the
search names them, the first row stays Audible's, a page is a slice of one merged
list, and everything the fill does not apply to is the search as it always was.
The other lookups that run a search (the narrator search, the quick search and its
compound fallback, and the internal catalog search they share) never read the
store for it, and neither does a search made without the keyword or without a
store.
"""

# Standard library
import asyncio
import logging
import shutil

# Third party
import pytest
import pytest_asyncio
from sqlalchemy import func, select

# Local
from libex_core.exceptions import AudibleAPIException, NotFoundException
from libex_core.lookup import _fill, _store, abs_search, narrator_books, quick_search, search
from libex_core.lookup.search import ABS_MAX_MATCHES, ABS_SEARCH_LIMIT, STORED_FILL_TIMEOUT, _search_books
from libex_core.models import AbsSearchResponse
from libex_core.storage.models import UNSOLD_PRODUCT_STATE, Book, Narrator
from libex_core.storage.read import search as reader
from libex_core.storage.store import LocalStore, StoreClosed
from tests.libex_core.storage._support import STAMP, _book
from tests.libex_core.storage.test_search_fill_postgres import (
    _author,
    _link,
    _series,
    _unsold,
)

REGIONS = ("us", "uk", "ca", "au", "de", "fr", "it", "es", "jp", "in", "br")
ATLANTIS = "B0ATLANTIS"


def product(asin, title=None, **extra):
    return {
        "asin": asin,
        "title": title or f"Audible Result {asin}",
        "publication_datetime": "2020-01-01T00:00:00Z",
        **extra,
    }


def audible_books(n, prefix="B0AUD"):
    return [product(f"{prefix}{i:05d}") for i in range(n)]


class Audible:
    """A `get` that answers the catalog search from one list, page by page, and
    records every request."""

    def __init__(self, books, total="exact", fail=None):
        self.books = books
        self.total = total
        self.fail = fail
        self.calls = []

    async def __call__(self, region, path, params=None, extra_headers=None):
        self.calls.append((region, path, dict(params or {})))
        if self.fail is not None and (params or {}).get("page", 0) in self.fail:
            raise AudibleAPIException("down")
        limit, page = params["num_results"], params["page"]
        rows = self.books[page * limit:(page + 1) * limit]
        total = len(self.books) if self.total == "exact" else self.total
        return {"products": rows, "total_results": total}

    def searches(self):
        return [c for c in self.calls if "products" in c[1]]


async def stock(session):
    session.add_all([
        _unsold(ATLANTIS, "Artemis Fowl 7: The Atlantis Complex", subtitle="Artemis Fowl 7"),
        _unsold("B0ARTEMIS1", "Artemis Fowl"),
        _unsold("B0ARTEMIS2", "Artemis Fowl: The Arctic Incident"),
        _unsold("B0ATLCODE0", "Atlantis Code"),
        _unsold("B0ATLGENE0", "The Atlantis Gene Of Time"),
        _book("B0ATLSOLD0", "The Atlantis Complex", product_state="AVAILABLE"),
        _unsold("B0ATLUK000", "Artemis Fowl 7: The Atlantis Complex", region="uk"),
        _unsold("B0COLFER01", "Colfer Novel"),
        _unsold("B0COLFER02", "Another Colfer Novel"),
        _unsold("B0MARTIAN0", "The Martian"),
        _unsold("B0CJKBOOK0", "魔法使いの弟子"),
    ])
    session.add_all([
        _author(1, "Eoin Colfer"), _author(2, "Eoin Colfer", region="uk"), _author(3, "Andy Weir"),
        _series("S0ARTEMIS1", "Artemis Fowl"),
        Narrator(name="Nathaniel Parker", created_at=STAMP, updated_at=STAMP, fetched_description=False),
        Narrator(name="R. C. Bray", created_at=STAMP, updated_at=STAMP, fetched_description=False),
    ])
    await session.flush()
    await _link(session, ATLANTIS, authors=[1], narrators=["Nathaniel Parker"], series=[("S0ARTEMIS1", "7")])
    await _link(session, "B0ARTEMIS1", authors=[1], series=[("S0ARTEMIS1", "1")])
    await _link(session, "B0ARTEMIS2", authors=[1], series=[("S0ARTEMIS1", "2")])
    await _link(session, "B0COLFER01", authors=[1])
    await _link(session, "B0COLFER02", authors=[1])
    await _link(session, "B0MARTIAN0", authors=[3], narrators=["R. C. Bray"])
    await _link(session, "B0ATLUK000", "uk", authors=[2])
    await session.commit()


@pytest.fixture(scope="module")
def template(tmp_path_factory):
    """A stocked store, built once; each test gets its own copy, since a search
    writes the books Audible returned into it."""
    path = tmp_path_factory.mktemp("fill") / "library.db"

    async def build():
        built = LocalStore(f"sqlite+aiosqlite:///{path}")
        await built.upgrade()
        await built.open()
        async with built.write() as session:
            await stock(session)
        await built.close()

    asyncio.run(build())
    return path


@pytest_asyncio.fixture
async def make_store(template, tmp_path):
    """Each call is a new copy of the stocked store."""
    opened = []

    async def make():
        copy = tmp_path / f"library{len(opened)}.db"
        shutil.copy(template, copy)
        local = LocalStore(f"sqlite+aiosqlite:///{copy}")
        await local.open()
        opened.append(local)
        return local

    yield make
    for local in opened:
        await local.close()


@pytest_asyncio.fixture
async def store(make_store):
    return await make_store()


@pytest.fixture
def reads(monkeypatch):
    """Counts every candidate and hydrate read of the fill."""
    seen = []
    for name in ("fill_title_candidates", "fill_person_candidates", "hydrate_fill_books"):
        original = getattr(reader, name)

        async def spy(*args, _name=name, _original=original, **kwargs):
            seen.append(_name)
            return await _original(*args, **kwargs)

        monkeypatch.setattr(reader, name, spy)
    return seen


def stable(books):
    """The books as dicts without the timestamps a store stamps on a write."""
    def strip(value):
        if isinstance(value, dict):
            return {k: strip(v) for k, v in value.items() if not k.endswith("At")}
        if isinstance(value, list):
            return [strip(v) for v in value]
        return value

    return [strip(b.model_dump()) for b in books]


def asins(books):
    return [b.asin for b in books]


def unsold(books):
    return [b.asin for b in books if b.productState == UNSOLD_PRODUCT_STATE]


# ============================================================
# What the fill adds, and where
# ============================================================

async def test_the_seventh_book_of_a_series_is_slot_one_with_audibles_first_result_first(store, reads):
    get = Audible(audible_books(30))
    result = await search(get, title="Artemis Fowl 7", store=store, stored_fill=True)
    assert asins(result)[0] == "B0AUD00000"
    assert asins(result)[1] == ATLANTIS
    assert unsold(result) == [ATLANTIS]
    assert asins(result)[2:] == [f"B0AUD{i:05d}" for i in range(1, 9)]
    assert len(result) == 10
    assert reads.count("fill_title_candidates") == 1 and reads.count("hydrate_fill_books") == 1
    assert len(get.searches()) == 1


async def test_a_title_inside_the_stored_title_is_slot_two(store):
    result = await search(Audible(audible_books(30)), title="Atlantis Complex", store=store, stored_fill=True)
    assert asins(result)[:3] == ["B0AUD00000", "B0AUD00001", ATLANTIS]


@pytest.mark.parametrize("title", [
    "The Atlantis Complex", "Artemis Fowl and the Atlantis Complex", "Artemis Fowl Book 7", "Artemis Fowl #7",
    "Artemis Fowl 7: The Atlantis Complex",
])
async def test_the_stored_book_is_on_page_one_for_every_way_it_is_named(store, title):
    result = await search(Audible(audible_books(30)), title=title, store=store, stored_fill=True)
    assert ATLANTIS in asins(result)[:10]
    assert asins(result)[0] == "B0AUD00000"


@pytest.mark.parametrize("title", ["Artemis Fowl 1", "Artemis Fowl 8", "Artemis Fowl 17", "Atlantis Code Two"])
async def test_a_wrong_number_or_a_wrong_title_adds_nothing_wrong(store, title):
    result = await search(Audible(audible_books(30)), title=title, store=store, stored_fill=True)
    assert ATLANTIS not in asins(result)


async def test_a_series_name_adds_every_unsold_book_of_it_in_series_order_among_audibles(store):
    result = await search(Audible(audible_books(30)), title="Artemis Fowl", store=store, stored_fill=True)
    stored = [a for a in asins(result) if not a.startswith("B0AUD")]
    assert stored[:3] == ["B0ARTEMIS1", "B0ARTEMIS2", ATLANTIS]
    positions = [asins(result).index(a) for a in stored]
    assert positions[0] >= 1 and all(b - a >= 2 for a, b in zip(positions, positions[1:]))


async def test_a_one_word_title_adds_loose_matches_only_after_the_tenth_row(store):
    page_one = await search(Audible(audible_books(60)), title="Atlantis", store=store, stored_fill=True)
    assert not [a for a in asins(page_one) if not a.startswith("B0AUD")]
    page_two = await search(Audible(audible_books(60)), title="Atlantis", page=1, store=store, stored_fill=True)
    assert [a for a in asins(page_two) if not a.startswith("B0AUD")]


async def test_only_the_stored_books_of_the_asked_region_state_and_title_are_added(store):
    result = await search(Audible(audible_books(30)), title="Atlantis Complex", store=store, stored_fill=True)
    assert "B0ATLSOLD0" not in asins(result) and "B0ATLUK000" not in asins(result)
    uk = await search(Audible(audible_books(30)), title="Atlantis Complex", region="uk", store=store, stored_fill=True)
    assert unsold(uk) == ["B0ATLUK000"]


@pytest.mark.parametrize("region", REGIONS)
async def test_each_region_adds_its_own_books_and_no_other_regions(store, region):
    async with store.write() as session:
        session.add(_unsold(f"B0QUIET{region.upper()}0"[:10], "Quiet Harbour Chronicle", region=region))
        session.add(_unsold("B0QUIETOTH0", "Quiet Harbour Chronicle", region="us" if region != "us" else "uk"))
    result = await search(Audible(audible_books(30)), title="Quiet Harbour Chronicle", region=region,
                          store=store, stored_fill=True)
    assert unsold(result) == [f"B0QUIET{region.upper()}0"[:10]]


async def test_the_fill_rows_are_the_stored_books_as_every_lookup_returns_them(store):
    result = await search(Audible(audible_books(30)), title="Artemis Fowl 7", store=store, stored_fill=True)
    stored = result[1]
    assert (stored.productState, stored.region, stored.title) == (
        UNSOLD_PRODUCT_STATE, "us", "Artemis Fowl 7: The Atlantis Complex")
    assert stored.isAvailable is not None and stored.authors[0].name == "Eoin Colfer"
    assert [s.position for s in stored.series] == ["7"]


async def test_a_stored_book_is_never_written_back(store, monkeypatch):
    written = []
    persist = _store.persist_books

    async def spy(target, books, region, **kwargs):
        written.extend(b["asin"] for b in books)
        return await persist(target, books, region, **kwargs)

    monkeypatch.setattr(_store, "persist_books", spy)
    result = await search(Audible(audible_books(30)), title="Artemis Fowl 7", store=store, stored_fill=True)
    assert ATLANTIS in asins(result)
    assert written and all(a.startswith("B0AUD") for a in written)


async def test_a_planner_bug_gives_audibles_page_and_is_never_an_error_to_the_caller(store, monkeypatch):
    def broken(*args, **kwargs):
        raise _fill.FillPlanError("bug")

    monkeypatch.setattr(_fill, "plan_page", broken)
    result = await search(Audible(audible_books(30)), title="Artemis Fowl 7", store=store, stored_fill=True)
    assert asins(result) == [f"B0AUD{i:05d}" for i in range(10)]


def test_the_whole_fill_time_is_the_fills_own_plus_a_sqlite_stores_scoring_deadline():
    assert STORED_FILL_TIMEOUT == _fill.FILL_TIMEOUT_SECONDS + reader.FILL_SQLITE_SECONDS
    assert _fill.FILL_TIMEOUT_SECONDS == 1.0


def test_the_postgres_statement_limit_sits_below_the_fills_time_budget():
    assert reader.FILL_STATEMENT_TIMEOUT_MS / 1000 < _fill.FILL_TIMEOUT_SECONDS


async def test_only_audibles_books_are_written_to_the_store_and_the_stored_ones_are_left_as_they_are(store):
    await search(Audible(audible_books(5)), title="Artemis Fowl 7", store=store, stored_fill=True)
    async with store.session() as session:
        written = (await session.execute(select(func.count()).select_from(Book).where(Book.asin.like("B0AUD%")))).scalar()
        unchanged = (await session.execute(select(Book).where(Book.asin == ATLANTIS))).scalar_one()
    assert written == 5
    assert unchanged.product_state == UNSOLD_PRODUCT_STATE and unchanged.confirmed_at is None


async def test_a_japanese_title_is_found_by_the_share_of_it_the_search_is(store):
    whole = await search(Audible(audible_books(30)), title="魔法使いの弟子", store=store, stored_fill=True)
    assert asins(whole)[:2] == ["B0AUD00000", "B0CJKBOOK0"]
    part = await search(Audible(audible_books(30)), title="魔法使い", store=store, stored_fill=True)
    assert asins(part)[:3] == ["B0AUD00000", "B0AUD00001", "B0CJKBOOK0"]
    for too_little in ("魔法使", "魔法"):
        none = await search(Audible(audible_books(30)), title=too_little, store=store, stored_fill=True)
        assert unsold(none) == []


# ============================================================
# Person mode
# ============================================================

async def test_an_author_alone_adds_every_unsold_book_by_exactly_that_name(store, reads):
    audible = audible_books(30)
    first = await search(Audible(audible), author="Eoin Colfer", store=store, stored_fill=True)
    # The series first and in order, then the rest; a page holds a third of them.
    assert unsold(first) == ["B0ARTEMIS1", "B0ARTEMIS2", ATLANTIS]
    assert asins(first)[0] == "B0AUD00000"
    assert reads.count("fill_person_candidates") == 1
    second = await search(Audible(audible), author="Eoin Colfer", page=1, store=store, stored_fill=True)
    assert unsold(second) == ["B0COLFER02", "B0COLFER01"]


@pytest.mark.parametrize("name", ["Eoin Colfe", "E. Colfer", "Colfer", "Eoin Colfers"])
async def test_a_near_miss_of_a_name_adds_nothing(store, name):
    result = await search(Audible(audible_books(30)), author=name, store=store, stored_fill=True)
    assert unsold(result) == []


async def test_a_narrator_alone_and_an_author_with_a_title_both_match(store):
    by_narrator = await search(Audible(audible_books(30)), narrator="R.C. Bray", store=store, stored_fill=True)
    assert unsold(by_narrator) == ["B0MARTIAN0"]
    both = await search(Audible(audible_books(30)), title="The Martian", author="Andy Weir", store=store, stored_fill=True)
    assert "B0MARTIAN0" in asins(both)
    wrong_author = await search(Audible(audible_books(30)), title="The Martian", author="Eoin Colfer",
                                store=store, stored_fill=True)
    assert "B0MARTIAN0" not in asins(wrong_author)


# ============================================================
# Paging
# ============================================================

async def test_a_walk_with_the_fill_serves_every_audible_row_and_every_stored_book_once(store):
    audible = audible_books(40)
    served = []
    for page in range(4):
        served += asins(await search(Audible(audible), title="Artemis Fowl", limit=10, page=page,
                                     store=store, stored_fill=True))
    stored = [a for a in served if not a.startswith("B0AUD")]
    assert sorted(stored) == sorted([ATLANTIS, "B0ARTEMIS1", "B0ARTEMIS2"])
    rows = [a for a in served if a.startswith("B0AUD")]
    assert rows == [b["asin"] for b in audible[:len(rows)]]
    assert len(rows) == 37


async def test_audible_is_asked_at_the_callers_own_limit_and_never_past_its_edge(store):
    get = Audible(audible_books(500))
    await search(get, title="Artemis Fowl", limit=50, page=9, store=store, stored_fill=True)
    # The stored books before the page move its Audible rows back, onto page 8 as well.
    assert sorted((p["num_results"], p["page"]) for _, _, p in get.searches()) == [(50, 8), (50, 9)]
    assert all((p["page"] + 1) * p["num_results"] <= 500 for _, _, p in get.searches())
    get = Audible(audible_books(500))
    await search(get, title="Artemis Fowl", limit=10, page=3, store=store, stored_fill=True)
    assert {p["num_results"] for _, _, p in get.searches()} == {10}
    assert len(get.searches()) <= 2


async def test_a_page_past_audibles_end_and_the_fills_is_not_found(store):
    with pytest.raises(NotFoundException):
        await search(Audible(audible_books(5)), title="Artemis Fowl 7", page=3, store=store, stored_fill=True)


async def test_paging_bounds_are_the_same_as_without_the_fill(store):
    for kwargs in ({"limit": 0}, {"limit": 51}, {"page": -1}, {"page": 10}):
        with pytest.raises(ValueError):
            await search(Audible([]), title="Artemis Fowl 7", store=store, stored_fill=True, **kwargs)


# ============================================================
# When Audible has nothing, or fails
# ============================================================

async def test_a_search_audible_has_nothing_for_is_answered_with_the_stored_books_alone(store):
    result = await search(Audible([]), title="Artemis Fowl 7", store=store, stored_fill=True)
    assert asins(result) == [ATLANTIS]


async def test_no_audible_result_and_no_stored_match_is_still_not_found(store):
    with pytest.raises(NotFoundException):
        await search(Audible([]), title="Nothing Like This At All", store=store, stored_fill=True)


async def test_an_outage_is_an_outage_with_or_without_stored_books(store):
    for page in (0, 2):
        with pytest.raises(AudibleAPIException):
            await search(Audible(audible_books(60), fail={0, 1, 2}), title="Artemis Fowl", page=page,
                         store=store, stored_fill=True)


async def test_a_store_that_cannot_answer_gives_audibles_page(store, monkeypatch):
    async def broken(*args, **kwargs):
        raise RuntimeError("store down")

    monkeypatch.setattr(reader, "fill_title_candidates", broken)
    result = await search(Audible(audible_books(30)), title="Artemis Fowl 7", store=store, stored_fill=True)
    assert asins(result) == [f"B0AUD{i:05d}" for i in range(10)]


async def test_a_closed_store_is_the_callers_error_as_everywhere(store):
    await store.close()
    with pytest.raises(StoreClosed):
        await search(Audible(audible_books(5)), title="Artemis Fowl 7", store=store, stored_fill=True)


# ============================================================
# The searches the fill does not apply to
# ============================================================

@pytest.mark.parametrize("kwargs", [
    {"title": "Artemis Fowl 7", "publisher": "Puffin"},
    {"title": "Artemis Fowl 7", "products_sort_by": "-ReleaseDate"},
    {"title": "Artemis Fowl 7", "keywords": "fowl"},
    {"title": "A"},
    {"title": "A" * 201},
    {"title": "Artemis\x00Fowl"},
    {"title": "!!!"},
    {"title": "\ufdfa" * 12},
    {"author": "Eoin Colfer\x00"},
    {},
])
async def test_a_search_outside_the_rules_reads_nothing_and_answers_as_it_always_did(make_store, reads, kwargs):
    audible = audible_books(30)
    get_with, get_without = Audible(audible), Audible(audible)
    with_fill = await search(get_with, store=await make_store(), stored_fill=True, **kwargs)
    without = await search(get_without, store=await make_store(), **kwargs)
    assert reads == []
    assert stable(with_fill) == stable(without)
    assert get_with.calls == get_without.calls


async def test_the_fill_is_off_unless_it_is_asked_for_and_a_store_is_given(make_store, reads):
    audible = audible_books(30)
    gets = [Audible(audible) for _ in range(4)]
    plain = await search(gets[0], title="Artemis Fowl 7", store=await make_store())
    explicit = await search(gets[1], title="Artemis Fowl 7", store=await make_store(), stored_fill=False)
    no_store = await search(gets[2], title="Artemis Fowl 7", stored_fill=True)
    no_store_off = await search(gets[3], title="Artemis Fowl 7")
    assert reads == []
    assert stable(plain) == stable(explicit)
    assert stable(no_store) == stable(no_store_off)
    assert asins(plain) == asins(no_store) == [f"B0AUD{i:05d}" for i in range(10)]
    assert unsold(plain) == []
    assert all(g.calls == gets[0].calls for g in gets)


async def test_without_the_fill_a_search_makes_the_one_request_it_always_made(store):
    get = Audible(audible_books(30))
    await search(get, title="Artemis Fowl 7", store=store, page=2, limit=7)
    assert [(p["num_results"], p["page"]) for _, _, p in get.searches()] == [(7, 2)]


async def test_the_other_searches_never_read_the_store_for_a_catalog_result(store, reads, monkeypatch):
    audible = audible_books(30)
    calls = []

    async def forbidden(*args, **kwargs):
        calls.append(1)
        raise AssertionError("the fill ran")

    monkeypatch.setattr(_fill, "fill_page", forbidden)
    await narrator_books(Audible(audible), "Nathaniel Parker", store=store)
    await _search_books(Audible(audible), "us", title="Artemis Fowl 7", store=store)
    await _search_books(Audible(audible), "us", author="Eoin Colfer", store=store)

    async def suggest(region, path, params=None, extra_headers=None):
        if "searchsuggestions" in path:
            return {"model": {"items": []}}
        return {"products": audible[:3], "total_results": 3}

    result = await quick_search(suggest, "Eoin Colfer - Artemis Fowl 7", store=store)
    assert result
    with pytest.raises(NotFoundException):
        await quick_search(suggest, "Artemis Fowl 7", store=store)
    assert reads == [] and calls == []


# ============================================================
# The Audiobookshelf-shaped search
# ============================================================

async def test_the_limit_of_matches_is_its_own_constant_and_nine():
    assert ABS_MAX_MATCHES == 9
    assert ABS_SEARCH_LIMIT == 5
    assert ABS_MAX_MATCHES != ABS_SEARCH_LIMIT


async def test_abs_search_without_the_fill_is_five_at_most_as_before(store, reads):
    get = Audible(audible_books(30))
    result = await abs_search(get, title="Artemis Fowl", store=store)
    assert isinstance(result, AbsSearchResponse)
    assert [m.asin for m in result.matches] == [f"B0AUD{i:05d}" for i in range(5)]
    assert get.searches()[0][2]["num_results"] == 5
    assert reads == []


async def test_abs_search_with_the_fill_is_audibles_five_with_the_stored_books_among_them(store):
    get = Audible(audible_books(30))
    result = await abs_search(get, title="Artemis Fowl", store=store, stored_fill=True)
    got = [m.asin for m in result.matches]
    assert got[0] == "B0AUD00000"
    assert 5 < len(got) <= 9
    assert [a for a in got if not a.startswith("B0AUD")] == ["B0ARTEMIS1", "B0ARTEMIS2", ATLANTIS]
    assert [a for a in got if a.startswith("B0AUD")] == [f"B0AUD{i:05d}" for i in range(5)]
    assert len(get.searches()) == 1 and get.searches()[0][2]["page"] == 0


async def test_a_stored_book_is_never_the_first_match_while_audible_has_any(store):
    for query in ("Artemis Fowl 7", "Atlantis Complex", "Artemis Fowl"):
        result = await abs_search(Audible(audible_books(30)), query=query, store=store, stored_fill=True)
        assert result.matches[0].asin == "B0AUD00000"


async def test_abs_search_with_nothing_from_audible_is_the_stored_books_and_still_at_most_nine(store):
    async with store.write() as session:
        session.add_all([_unsold(f"B0MANY{i:05d}", f"Quiet Harbour Chronicle {i}") for i in range(30)])
    result = await abs_search(Audible([]), title="Quiet Harbour Chronicle", store=store, stored_fill=True)
    assert 0 < len(result.matches) <= 9


async def test_abs_search_with_the_fill_off_and_no_match_is_not_found(store):
    with pytest.raises(NotFoundException):
        await abs_search(Audible([]), title="Artemis Fowl 7", store=store)


async def test_abs_search_unknown_region_is_still_an_invalid_request(store):
    with pytest.raises(NotFoundException):
        await abs_search(Audible([]), title="x", region="xx", store=store, stored_fill=True)


# ============================================================
# Logs
# ============================================================

async def test_the_fill_logs_counts_and_never_the_query_or_an_asin(store, caplog):
    caplog.set_level(logging.DEBUG, logger="libex")
    await search(Audible(audible_books(30)), title="Artemis Fowl 7", store=store, stored_fill=True)
    await search(Audible(audible_books(30)), title="x" * 201, store=store, stored_fill=True)
    assert [r for r in caplog.records if r.getMessage() == "Search stored fill"]
    skipped = [r for r in caplog.records if r.getMessage() == "Search stored fill skipped"]
    assert skipped and skipped[0].reason == "ineligible"
    for record in caplog.records:
        if record.getMessage().startswith("Search stored fill"):
            text = " ".join(str(v) for k, v in vars(record).items() if k not in ("args", "msg"))
            assert "Artemis" not in text and ATLANTIS not in text and "B0AUD" not in text
