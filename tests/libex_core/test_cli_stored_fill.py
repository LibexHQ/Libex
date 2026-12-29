"""
`--stored-fill` on `libex-core search` and `libex-core abs search`: off unless it
is given, it adds the stored books Audible no longer sells to what is printed,
and without a store it changes nothing. Every case also pins what it must not do.
"""

# Standard library
import asyncio
import json

# Third party
import pytest

# Local
from libex_core.cli.environment import STORAGE_VARIABLE
from libex_core.storage.models import UNSOLD_PRODUCT_STATE
from libex_core.storage.store import LocalStore
from tests.libex_core._cli_lookup_support import EGRESS, install_session
from tests.libex_core.storage._support import _book
from tests.libex_core.test_lookup_stored_fill import Audible, audible_books

TITLE = "Quiet Harbour Chronicle"


@pytest.fixture
def stocked(empty_store):
    async def stock():
        store = LocalStore(f"sqlite+aiosqlite:///{empty_store}")
        await store.open()
        async with store.write() as session:
            session.add(_book("B0QUIET001", TITLE, product_state=UNSOLD_PRODUCT_STATE, is_buyable=False))
        await store.close()

    asyncio.run(stock())
    return empty_store


def audible():
    return Audible(audible_books(20))


def printed(result):
    assert result.code == 0, result.err
    return json.loads(result.out)


def test_search_adds_the_stored_book_only_with_the_flag(run_cli, monkeypatch, stocked):
    env = {**EGRESS, STORAGE_VARIABLE: stocked}
    install_session(monkeypatch, audible())
    off = printed(run_cli(["search", "--title", TITLE], env=env))
    install_session(monkeypatch, audible())
    on = printed(run_cli(["search", "--title", TITLE, "--stored-fill"], env=env))
    assert [b["asin"] for b in off] == [f"B0AUD{i:05d}" for i in range(10)]
    assert on[0]["asin"] == "B0AUD00000"
    assert "B0QUIET001" in [b["asin"] for b in on]
    assert [b["asin"] for b in on].index("B0QUIET001") >= 1
    assert next(b for b in on if b["asin"] == "B0QUIET001")["productState"] == UNSOLD_PRODUCT_STATE
    assert "B0QUIET001" not in [b["asin"] for b in off]


def test_abs_search_adds_it_only_with_the_flag_and_keeps_audibles_first_match(run_cli, monkeypatch, stocked):
    env = {**EGRESS, STORAGE_VARIABLE: stocked}
    install_session(monkeypatch, audible())
    off = printed(run_cli(["abs", "search", "--title", TITLE], env=env))
    install_session(monkeypatch, audible())
    on = printed(run_cli(["abs", "search", "--title", TITLE, "--stored-fill"], env=env))
    assert [m["asin"] for m in off["matches"]] == [f"B0AUD{i:05d}" for i in range(5)]
    assert len(on["matches"]) == 6
    assert on["matches"][0]["asin"] == "B0AUD00000" and "B0QUIET001" in [m["asin"] for m in on["matches"]]


@pytest.mark.parametrize("argv", [["search", "--title", TITLE], ["abs", "search", "--title", TITLE]])
def test_the_flag_without_a_store_changes_nothing(run_cli, monkeypatch, argv):
    install_session(monkeypatch, audible())
    bare = run_cli(argv, env=EGRESS)
    install_session(monkeypatch, audible())
    flagged = run_cli([*argv, "--stored-fill"], env=EGRESS)
    assert bare.code == flagged.code == 0
    assert flagged.out == bare.out


@pytest.mark.parametrize("argv", [
    ["quick-search", "x", "--stored-fill"],
    ["abs", "quick-search", "--keywords", "x", "--stored-fill"],
    ["narrator", "books", "N", "--stored-fill"],
    ["search", "--title", "x", "--stored-fill=1"],
])
def test_the_flag_exists_only_on_the_two_searches_and_takes_no_value(run_cli, argv):
    assert run_cli(argv, env=EGRESS).code == 2


def test_the_help_of_each_search_names_the_flag(run_cli):
    for argv in (["search", "--help"], ["abs", "search", "--help"]):
        result = run_cli(argv)
        assert result.code == 0 and "--stored-fill" in result.out
