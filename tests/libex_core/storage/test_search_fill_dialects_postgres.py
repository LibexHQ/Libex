"""
The fill's battery on both dialects: one small corpus, the same reads, and the
candidates, their components and their order are identical on SQLite and on a
real Postgres. Needs Docker, through the container fixture in conftest.
"""

# Third party
import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

# Local
from libex_core.storage.base import Base
from libex_core.storage.read import search
from libex_core.storage.store import LocalStore
from tests.libex_core.storage._support import core_tables, create_extensions
from tests.libex_core.storage.test_search_fill_postgres import _catalog
from tests.libex_core.storage.test_search_fill_sqlite import extras

pytestmark = pytest.mark.integration


@pytest_asyncio.fixture
async def both(postgres_url):
    """(a SQLite store, a Postgres engine) holding the same corpus."""
    engine = create_async_engine(postgres_url, poolclass=NullPool)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all, tables=core_tables())
        await create_extensions(conn)
        await conn.run_sync(Base.metadata.create_all, tables=core_tables())
    async with AsyncSession(engine, expire_on_commit=False) as session:
        await _catalog(session)
        await extras(session)
        await session.commit()
    store = LocalStore("sqlite+aiosqlite://")
    await store.upgrade()
    await store.open()
    async with store.write() as session:
        await _catalog(session)
        await extras(session)
    yield store, engine
    await store.close()
    await engine.dispose()


def _shape(scan):
    return scan.skipped, [
        (c.asin, c.region, c.title, c.subtitle, c.folded_title, c.ws, c.cov,
         c.series_title, c.series_position, c.series_ws, c.series_cov)
        for c in scan.candidates
    ]


async def _both(both, call):
    store, engine = both
    async with store.session() as lite:
        on_sqlite = _shape(await call(lite))
    async with AsyncSession(engine) as pg:
        on_postgres = _shape(await call(pg))
    return on_sqlite, on_postgres


TITLES = [
    ("us", "The Atlantis Complex", {}),
    ("us", "Atlantis Complex", {}),
    ("us", "Atlantis", {}),
    ("us", "Atlantis Complx", {}),
    ("us", "Artemis Fowl 7", {}),
    ("us", "Wheel Story", {}),
    ("us", "Wheel Cycle", {"series": "The Wheel Cycle"}),
    ("us", "Wheel Story Two", {"series": "Wheel Cycle Extras"}),
    ("us", "Twin Title Book", {}),
    ("us", "qqq unrelated", {"series": "Distant Cycle Name"}),
    ("us", "Unlinked Words", {}),
    ("us", "Tie Break Volume", {"series": "Same Name"}),
    ("us", "魔法の鍵", {}),
    ("us", "The Hobbit", {}),
    ("us", "The Hobbit", {"author": "J.R.R. Tolkien"}),
    ("us", "The Hobbit", {"author": "J. R. R. Tolkien", "narrator": "Rob Inglis"}),
    ("us", "The Hobbit", {"author": "Eoin Colfer"}),
    ("us", "The Hobbit", {"narrator": "Nina Voice"}),
    ("us", "cafe munchen oeuvre", {}),
    ("us", "CAFÉ MÜNCHËN ŒUVRE", {}),
    ("us", "zzzz qqqq", {}),
    ("us", "!!!", {}),
    ("uk", "The Atlantis Complex", {}),
    ("de", "The Atlantis Complex", {}),
    ("us", "魔法使いの弟子", {}),
    ("us", "魔法使い", {}),
    ("us", "使いX本", {}),
    ("us", "使い100％", {}),
    ("us", "使い100本", {}),
    ("us", "魔法＿弟子", {}),
    ("us", "魔法\\弟子", {}),
    ("us", "東野 圭吾", {}),
    ("us", "魔法使いの弟子 第一巻", {}),
    ("us", "ハリー・ポッターと賢者の石", {}),
    ("us", "ごうえんの魔法使い", {}),
    ("us", "魔法使いの弟子", {"author": "Eoin Colfer"}),
]

PEOPLE = [
    ("us", {"author": "J. R. R. Tolkien"}),
    ("us", {"author": "J.R.R. Tolkien"}),
    ("us", {"author": "JRR Tolkien"}),
    ("us", {"author": "Sebastien Fitzek"}),
    ("us", {"author": "Sébastien Fitzek"}),
    ("us", {"author": "Tolkien"}),
    ("us", {"author": "Eoin Colfe"}),
    ("us", {"author": "Eoin Colfer"}),
    ("uk", {"author": "J. R. R. Tolkien"}),
    ("de", {"author": "J. R. R. Tolkien"}),
    ("us", {"narrator": "R. C. Bray"}),
    ("us", {"narrator": "RC Bray"}),
    ("us", {"narrator": "R. Bray"}),
    ("us", {"narrator": "R. C. Bray", "author": "Eoin Colfer"}),
    ("us", {"narrator": "Rob Inglis", "author": "Eoin Colfer"}),
    ("us", {"author": "J. R. R. Tolkien", "limit": 2}),
    ("us", {"author": "Order Author"}),
    ("us", {"author": "Two Series Author"}),
    ("us", {"author": "Tie Author"}),
    ("us", {"author": "Order Author", "limit": 3}),
    ("us", {"author": "..."}),
]


@pytest.mark.parametrize("region,text,extra", TITLES, ids=[f"{r}:{t}:{sorted(e)}" for r, t, e in TITLES])
async def test_a_title_read_is_identical_on_both_dialects(both, region, text, extra):
    lite, pg = await _both(both, lambda s: search.fill_title_candidates(s, region, text, **extra))
    assert lite == pg


@pytest.mark.parametrize("region,who", PEOPLE, ids=[f"{r}:{sorted(w.items())}" for r, w in PEOPLE])
async def test_a_person_read_is_identical_on_both_dialects(both, region, who):
    lite, pg = await _both(both, lambda s: search.fill_person_candidates(s, region, **who))
    assert lite == pg


async def test_the_battery_is_not_vacuous(both):
    """Most of the reads above find something, and in more than one order."""
    found = 0
    for region, text, extra in TITLES:
        lite, _ = await _both(both, lambda s: search.fill_title_candidates(s, region, text, **extra))
        found += bool(lite[1])
    assert found >= 20


async def test_a_two_character_cjk_text_is_where_the_dialects_differ_on_purpose(both):
    lite, pg = await _both(both, lambda s: search.fill_title_candidates(s, "us", "魔法"))
    assert pg == ("cjk_unindexed", []) and lite[0] is None and lite[1]
