"""
The hosted revision that adds books.description_html, books.summary_html and
series.description_html, on real Postgres: three nullable text columns with no
default, existing rows kept and left NULL, and a downgrade that removes only
them.
"""

# Third party
import pytest
from sqlalchemy import create_engine, text

# Local
from tests.integration._scratch import build_template, clone, drop_database, run_alembic

BEFORE = "d9b4f2a67c15"
HEAD = "a7c3e91d5b24"


@pytest.fixture(scope="module")
def template():
    name = build_template(BEFORE)
    yield name
    drop_database(name)


@pytest.fixture
def db(template):
    name, sync_url, async_url = clone(template)
    yield sync_url, async_url
    drop_database(name)


def _sql(sync_url, sql):
    eng = create_engine(sync_url, isolation_level="AUTOCOMMIT")
    try:
        with eng.connect() as c:
            result = c.execute(text(sql))
            return result.all() if result.returns_rows else None
    finally:
        eng.dispose()


def _present(sync_url):
    rows = _sql(
        sync_url,
        "SELECT table_name, column_name, data_type, is_nullable, column_default "
        "FROM information_schema.columns WHERE table_schema = 'public' "
        "AND column_name IN ('description_html', 'summary_html') ORDER BY 1, 2",
    )
    return rows


def _seed(sync_url):
    _sql(sync_url, (
        "INSERT INTO books (asin, title, region, description, explicit, whisper_sync, has_pdf, "
        "is_listenable, is_buyable, is_vvab, created_at, updated_at) "
        "VALUES ('B0HTMLMIG1', 'one', 'us', 'plain', false, false, false, true, true, false, now(), now())"
    ))
    _sql(sync_url, (
        "INSERT INTO series (asin, title, region, description, fetched_description, created_at, updated_at) "
        "VALUES ('B0HTMLSER1', 's', 'us', 'plain', false, now(), now())"
    ))


@pytest.mark.integration
@pytest.mark.timeout(600)
def test_the_upgrade_adds_three_nullable_text_columns_and_keeps_every_row_null(db):
    sync_url, async_url = db
    assert _present(sync_url) == []
    _seed(sync_url)

    run_alembic(async_url, "upgrade", HEAD)

    assert _present(sync_url) == [
        ("books", "description_html", "text", "YES", None),
        ("books", "summary_html", "text", "YES", None),
        ("series", "description_html", "text", "YES", None),
    ]
    assert _sql(sync_url, "SELECT description, description_html, summary_html FROM books") == [("plain", None, None)]
    assert _sql(sync_url, "SELECT description, description_html FROM series") == [("plain", None)]
    assert _sql(sync_url, "SELECT version_num FROM alembic_version") == [(HEAD,)]


@pytest.mark.integration
@pytest.mark.timeout(600)
def test_the_downgrade_drops_only_those_columns_and_keeps_the_rows(db):
    sync_url, async_url = db
    run_alembic(async_url, "upgrade", HEAD)
    _seed(sync_url)
    _sql(sync_url, "UPDATE books SET description_html = '<p>x</p>', summary_html = '<p>y</p>'")
    _sql(sync_url, "UPDATE series SET description_html = '<p>x</p>'")

    run_alembic(async_url, "downgrade", BEFORE)

    assert _present(sync_url) == []
    assert _sql(sync_url, "SELECT asin, title, description FROM books") == [("B0HTMLMIG1", "one", "plain")]
    assert _sql(sync_url, "SELECT asin, description FROM series") == [("B0HTMLSER1", "plain")]
    assert _sql(sync_url, "SELECT version_num FROM alembic_version") == [(BEFORE,)]


@pytest.mark.integration
@pytest.mark.timeout(600)
def test_a_rerun_after_the_stamp_is_rewound_is_harmless_and_keeps_stored_html(db):
    sync_url, async_url = db
    run_alembic(async_url, "upgrade", HEAD)
    _seed(sync_url)
    _sql(sync_url, "UPDATE books SET description_html = '<p>kept</p>'")
    _sql(sync_url, f"UPDATE alembic_version SET version_num = '{BEFORE}'")

    run_alembic(async_url, "upgrade", HEAD)

    assert [(t, c) for t, c, *_ in _present(sync_url)] == [
        ("books", "description_html"), ("books", "summary_html"), ("series", "description_html"),
    ]
    assert _sql(sync_url, "SELECT description_html FROM books") == [("<p>kept</p>",)]
    assert _sql(sync_url, "SELECT version_num FROM alembic_version") == [(HEAD,)]
