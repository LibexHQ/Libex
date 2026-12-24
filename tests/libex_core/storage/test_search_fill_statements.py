"""
The stored fill's statements without a database: the bounds are the measured
constants, every literal in the SQL text is a constant or an int, no caller
text is ever part of it, and the readers refuse a backend that is neither
Postgres nor SQLite before running anything.
"""

# Third party
import pytest

# Local
from libex_core.storage.models import UNSOLD_PRODUCT_STATE
from libex_core.storage.read import search

HOSTILE = "x'); DROP TABLE books; -- \\ % _"


def test_the_bounds_are_the_measured_ones():
    assert search.FILL_STATEMENT_TIMEOUT_MS == 300
    assert search.FILL_MAX_SCAN == 500
    assert search.FILL_PERSON_LIMIT == 500
    assert search.FILL_HYDRATE_LIMIT == search.MAX_LIMIT == 50


def test_the_title_statement_asks_for_one_row_past_the_scan_limit():
    statement, _ = search._fill_title_query("atlantis", "atlantis", False, "us", None, None, 500)
    assert statement.endswith("LIMIT 501")
    # A different limit is a different statement: the literal is the int given.
    other, _ = search._fill_title_query("atlantis", "atlantis", False, "us", None, None, 7)
    assert other.endswith("LIMIT 8")
    assert " ORDER BY cov DESC, ws DESC, b.asin LIMIT " in statement


def test_the_person_statement_is_cut_in_sql_in_its_own_order():
    statement, _ = search._fill_person_query("us", "Eoin Colfer", None, 500)
    assert statement.endswith("LIMIT 500")
    order = statement[statement.index("ORDER BY"):]
    assert order.index("series_title") < order.index("number") < order.index("release_date") < order.index("b.title") < order.index("b.asin")


def test_the_eligibility_literal_is_the_shared_constant_in_every_statement():
    for statement in (
        search._fill_title_query("atlantis", "atlantis", False, "us", None, None, 500)[0],
        search._fill_title_query("魔法使いの弟子", "魔法使いの弟子", True, "us", None, None, 500)[0],
        search._fill_person_query("us", "Eoin Colfer", None, 500)[0],
        search._fill_person_query("us", None, "R. C. Bray", 500)[0],
    ):
        assert f"product_state = '{UNSOLD_PRODUCT_STATE}'" in statement


@pytest.mark.parametrize("build", [
    lambda t: search._fill_title_query(t, t, False, "us", t, t, 500),
    lambda t: search._fill_title_query(t, t, True, "us", t, t, 500),
    lambda t: search._fill_person_query("us", t, t, 500),
    lambda t: search._fill_person_query("us", None, t, 500),
])
def test_no_caller_text_is_ever_part_of_the_sql(build):
    statement, params = build(HOSTILE)
    for fragment in ("DROP TABLE", "x')", HOSTILE):
        assert fragment not in statement
    assert any(HOSTILE in str(v) or HOSTILE.replace("\\", "\\\\") in str(v) for v in params.values())
    # The region is a bound value too.
    assert "us" in params.values() and "'us'" not in statement


def test_a_regex_in_the_sql_never_holds_input():
    statement, params = search._fill_person_query("us", "Tolkien", None, 500)
    # The only regexes are the two fixed ones: the squash and the numeric position.
    assert statement.count("regexp_replace(") == 2
    assert "Tolkien" not in statement and "Tolkien" in str(params.values())


@pytest.mark.parametrize("call", [
    lambda s: search.fill_title_candidates(s, "us", "Atlantis"),
    lambda s: search.fill_person_candidates(s, "us", author="Eoin Colfer"),
])
async def test_a_backend_that_is_neither_postgres_nor_sqlite_is_refused_before_any_statement(
    sqlite_session, call, monkeypatch,
):
    monkeypatch.setattr(search, "dialect_name", lambda session: "mysql")
    statements = []
    original = sqlite_session.execute

    async def record(statement, *args, **kwargs):
        statements.append(statement)
        return await original(statement, *args, **kwargs)

    sqlite_session.execute = record
    with pytest.raises(NotImplementedError):
        await call(sqlite_session)
    assert statements == []


async def test_a_fill_that_has_nothing_to_search_never_reaches_the_backend(sqlite_session, monkeypatch):
    # Skipped before the backend check: no statement and no error, on any backend.
    assert (await search.fill_title_candidates(sqlite_session, "us", "...")).skipped == "unmatchable"
    # Two CJK characters are skipped on Postgres, which has no index for them.
    monkeypatch.setattr(search, "dialect_name", lambda session: "postgresql")
    assert (await search.fill_title_candidates(sqlite_session, "us", "魔法")).skipped == "cjk_unindexed"


def test_the_narrator_read_is_pinned_to_the_asked_region_in_its_driver():
    """The books are filtered by region afterwards, so only the statement shows
    that the narrator's whole catalogue is not read first."""
    statement, params = search._fill_person_query("us", None, "R. C. Bray", 500)
    driver = statement[statement.index("FROM narrators nr"):statement.index(") d)")]
    assert "bn.book_region = CAST(" in driver and "AS region_enum)" in driver
    assert "us" in params.values()
    # The author driver is pinned the same way, through its own region column.
    authored, _ = search._fill_person_query("us", "Eoin Colfer", None, 500)
    assert "au.region = CAST(" in authored[authored.index("FROM authors au"):authored.index(") d)")]
