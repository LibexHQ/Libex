"""
The relational schema for Libex's stored catalog.

Backend-neutral: the same table definitions create on Postgres, where they are
the hosted schema exactly, and on SQLite. Where a column type needs a different
spelling per backend it is written once with a variant (see `types`), so the
Postgres DDL is untouched. The hosted app's alembic chain owns the Postgres
schema; this module must keep describing it byte for byte.
"""

# Standard library
from datetime import datetime, timezone

# Third party
from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Column,
    DDL,
    Double,
    Enum,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    Table,
    Text,
    UniqueConstraint,
    event,
    func,
    literal_column,
    text,
    true,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

# Local
from libex_core.storage.base import Base
from libex_core.storage.types import JSONDocument, UTCDateTime


# The product_state of a book Audible still lists but no longer sells. The
# stored-fill reader and the partial index below both spell it from here, and
# the index predicate has to match the reader's text exactly for the planner to
# use it.
UNSOLD_PRODUCT_STATE = "NOT_AVAILABLE_FOR_PURCHASE"

REGION_ENUM = Enum(
    "us", "ca", "uk", "au", "fr", "de", "jp", "it", "in", "es", "br",
    name="region_enum",
)


# ============================================================
# BOOKS
# ============================================================

class Book(Base):
    __tablename__ = "books"

    # A book is identified by (asin, region): the same ASIN can be a different
    # marketplace's record, and each region keeps its own row.
    asin: Mapped[str] = mapped_column(String(12), primary_key=True)
    title: Mapped[str] = mapped_column(Text, nullable=False)
    subtitle: Mapped[str | None] = mapped_column(Text, nullable=True)
    region: Mapped[str] = mapped_column(REGION_ENUM, primary_key=True)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    publisher: Mapped[str | None] = mapped_column(Text, nullable=True)
    copyright: Mapped[str | None] = mapped_column(Text, nullable=True)
    isbn: Mapped[str | None] = mapped_column(String(16), nullable=True)
    language: Mapped[str | None] = mapped_column(String(50), nullable=True)
    rating: Mapped[float | None] = mapped_column(Double, nullable=True)
    release_date: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    length_minutes: Mapped[int | None] = mapped_column(Integer, nullable=True)
    explicit: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    whisper_sync: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    has_pdf: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    image: Mapped[str | None] = mapped_column(Text, nullable=True)
    book_format: Mapped[str | None] = mapped_column(String(50), nullable=True)
    content_type: Mapped[str | None] = mapped_column(String(100), nullable=True)
    content_delivery_type: Mapped[str | None] = mapped_column(String(100), nullable=True)
    episode_number: Mapped[str | None] = mapped_column(String(20), nullable=True)
    episode_type: Mapped[str | None] = mapped_column(String(50), nullable=True)
    sku: Mapped[str | None] = mapped_column(String(20), nullable=True)
    sku_group: Mapped[str | None] = mapped_column(String(20), nullable=True)
    is_listenable: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    is_buyable: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    is_vvab: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    plans: Mapped[list | None] = mapped_column(JSONDocument, nullable=True)
    num_ratings: Mapped[int | None] = mapped_column(Integer, nullable=True)
    num_reviews: Mapped[int | None] = mapped_column(Integer, nullable=True)
    publication_name: Mapped[str | None] = mapped_column(Text, nullable=True)
    publication_datetime: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    extended_product_description: Mapped[str | None] = mapped_column(Text, nullable=True)
    # The markup Audible sent for description and summary, kept beside the
    # stripped text those columns hold. NULL means no answer carried it.
    description_html: Mapped[str | None] = mapped_column(Text, nullable=True)
    summary_html: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Goodreads' rating as Audible sends it ({count, rating, rating_num}, us
    # only), the sample's URL, and whether the preview plays. NULL means no
    # answer carried it; is_preview_enabled is on every product Audible
    # returns, so it is also what marks a row as fetched since these existed.
    goodreads_ratings: Mapped[dict | None] = mapped_column(JSONDocument, nullable=True)
    sample_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    is_preview_enabled: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    # Text rather than a Postgres ENUM or a varchar(n), and the difference is
    # what happens on a value nobody anticipated. An enum needs ALTER TYPE ADD
    # VALUE before it will accept one, so until that migration ships the whole
    # book write fails; varchar(n) raises 22001 and fails the row the same way.
    # Text and varchar(n) store identically here, so a cap would buy nothing
    # but the failure mode. Three values seen so far -- AVAILABLE,
    # AVAILABLE_FOR_PREORDER, NOT_AVAILABLE_FOR_PURCHASE -- and Audible is
    # free to invent a fourth without telling anyone.
    product_state: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Three states, and all three are meaningful. NULL means no response has
    # written this column since the migration added it, '{}' means every
    # response that has written it sent nothing beyond the fields reproduced
    # above it, and a populated object holds Audible's own keys verbatim,
    # under Audible's own names. The first of those doubles as the progress
    # signal an operator reads as the corpus fills in over a refresh pass --
    # nothing selects on it automatically -- which is why the column has no
    # default: any default at all, DEFAULT '{}'::jsonb included, would stamp
    # every existing row as "asked and answered empty" before anything had
    # asked.
    #
    # A populated blob is an accumulation rather than one response's
    # remainder. Each write unions its keys in, so the blob spans every
    # response that has written the row. Keys are never removed either. So a
    # key sitting here was not necessarily sent by the most recent response,
    # and the blob is not a snapshot of what Audible would say now. libex_core.storage.merge.extras_union carries why it is merged that way,
    # and the limits of that merge.
    #
    # The blob is large enough to be toasted, so reading it is a detoast per
    # row -- about 61 microseconds, which is the intrinsic cost of carrying
    # the field rather than anything a query can avoid. It is invisible on a
    # single book and decisive across the table: an aggregate over this
    # column at 1.8M rows measures around 110 seconds, well past the 30s
    # statement_timeout every request connection carries. Anything that has
    # to walk this column walks it in cursor-sized chunks.
    audible_extras: Mapped[dict | None] = mapped_column(JSONDocument, nullable=True)
    # What has been left out of audible_extras, in Libex's own vocabulary
    # rather than Audible's. Kept out of the blob itself so it cannot collide
    # with an upstream key of the same name.
    #
    # One entry per kind of withholding, each holding what the most recent
    # response to hit that kind left behind -- unless that response's account
    # was already contained in the stored one, which stands instead, so a
    # fuller entry is not traded for a thinner later one. Unioned across every
    # response that has withheld anything from this row. Never one response's
    # account, and never cleared by a response that withheld nothing. It also merges
    # on its own terms rather than in step with the blob beside it: a
    # response whose extras were dropped whole records the drop here while
    # the stored blob stands untouched, so a record does not imply the blob
    # changed on the same write. Nor is it an inventory of what is missing
    # from the blob as it stands -- an entry outlives a later response
    # supplying the key it names. Read it as evidence that something was
    # dropped at some point. The extras_withheld merge in
    # libex_core.storage.write.statements sets out why the column has that
    # shape.
    extras_withheld: Mapped[dict | None] = mapped_column(JSONDocument, nullable=True)
    chapters_checked_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    # True on the one row of an ASIN that a reader asked for no region answers
    # with: the first stored. Set when the row is inserted and never changed
    # after, so every ASIN stored before regions were part of the key (all of
    # them, one row each) is primary, and only a row inserted for an ASIN that
    # another region already holds is not. The writer serializes the insert
    # per ASIN, which is what keeps two regions from both claiming it.
    is_primary: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default=true(), nullable=False
    )
    # When Audible last confirmed this record, and its chapter listing (a
    # stored listing or a legitimate empty answer alike). NULL means never
    # confirmed.
    confirmed_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    chapters_confirmed_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    # Set on insert for a row that started as a manual entry; never updated, never cleared.
    manual_entry_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        UTCDateTime(),
        default=lambda: datetime.now(timezone.utc),
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime(),
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
        nullable=False,
    )

    # Relationships
    # Served in credit order. Links written before position existed are NULL
    # and follow the positioned ones, tie-broken by the link's own key so the
    # order is still deterministic.
    authors: Mapped[list["Author"]] = relationship(
        "Author", secondary="author_book", back_populates="books",
        order_by=lambda: (author_book.c.position.asc().nulls_last(), author_book.c.author_id),
    )
    narrators: Mapped[list["Narrator"]] = relationship(
        "Narrator", secondary="book_narrator", back_populates="books",
        order_by=lambda: (book_narrator.c.position.asc().nulls_last(), book_narrator.c.narrator_name),
    )
    genres: Mapped[list["Genre"]] = relationship(
        "Genre", secondary="book_genre", back_populates="books",
        order_by=lambda: (book_genre.c.position.asc().nulls_last(), book_genre.c.genre_asin),
    )
    series: Mapped[list["Series"]] = relationship(
        "Series", secondary="book_series", back_populates="books"
    )
    track: Mapped["Track | None"] = relationship("Track", back_populates="book", uselist=False)

    __table_args__ = (
        # Covering index for region-scoped stats: booksWithChapters joins
        # tracks to books on asin under a region filter, and a bare
        # books(region) still forces a heap fetch for that join. Leading
        # with region and including asin makes both the region count and
        # the join index-only -- but only while the visibility map marks
        # the scanned pages all-visible. Postgres will not run an
        # index-only scan it cannot trust, so with the map stale it stops
        # choosing this index and reads the whole heap instead.
        #
        # That was this table's steady state, not its cold start, which is
        # the part worth knowing here. Only VACUUM sets visibility-map
        # bits -- ANALYZE never does, at any frequency -- and books takes
        # both insert and update traffic: the writer upserts with
        # on_conflict_do_update, so every re-seen ASIN leaves a dead
        # tuple, and the chapters backfill stamps chapters_checked_at one
        # book at a time. Neither autovacuum rule came near its default
        # threshold between passes.
        #
        # That those defaults are why the map went stale is an inference,
        # not a measurement: the statistics that would have evidenced it
        # were discarded on a postmaster restart. What was measured is the
        # cost, on a 1.8M-row rebuild of this table with the production
        # 30s statement_timeout -- one count(*) took 31.9s and was killed
        # by the timeout with the map stale, and 0.8s with it current.
        # c7a4e9f13b02 lowers autovacuum's vacuum scale factors here, and
        # on tracks, to keep the map current; it is what makes this index
        # worth having.
        Index("books_region_asin_index", "region", "asin"),
        # The preview refresh walk: keyset over (asin, region) of the books
        # not fetched since is_preview_enabled existed. Starts the size of
        # the table and shrinks as the walk proceeds.
        Index(
            "ix_books_preview_unfetched",
            "asin",
            "region",
            postgresql_where=text("is_preview_enabled IS NULL"),
            sqlite_where=text("is_preview_enabled IS NULL"),
        ),
    )

    def __repr__(self) -> str:
        return f"<Book asin={self.asin} title={self.title}>"


# Serves the manual-entry list: newest entry first, a stable tiebreak after it.
# Partial, so it holds only the hand-entered rows and costs the catalog nothing.
Index(
    "ix_books_manual_entry",
    Book.manual_entry_at.desc(),
    Book.asin,
    Book.region,
    postgresql_where=Book.manual_entry_at.is_not(None),
    sqlite_where=Book.manual_entry_at.is_not(None),
)


# ============================================================
# AUTHORS
# ============================================================

class Author(Base):
    __tablename__ = "authors"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    asin: Mapped[str | None] = mapped_column(String(12), nullable=True)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    region: Mapped[str] = mapped_column(REGION_ENUM, nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    image: Mapped[str | None] = mapped_column(Text, nullable=True)
    fetched_description: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    last_seeded_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    # When Audible last confirmed this record. NULL means never confirmed.
    confirmed_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    # When the author's own profile was last fetched from Audible. NULL means
    # never fetched, which a NULL description cannot tell from "Audible has
    # none". Internal; never served.
    profile_checked_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        UTCDateTime(),
        default=lambda: datetime.now(timezone.utc),
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime(),
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
        nullable=False,
    )

    # Relationships
    books: Mapped[list["Book"]] = relationship(
        "Book", secondary="author_book", back_populates="authors"
    )
    genres: Mapped[list["Genre"]] = relationship(
        "Genre", secondary="author_genre", back_populates="authors"
    )

    series: Mapped[list["Series"]] = relationship(
        "Series", secondary="series_author", back_populates="authors"
    )

    __table_args__ = (
        UniqueConstraint("asin", "region", "name", name="authors_asin_region_name_unique"),
        Index("authors_asin_region_name_index", "asin", "region", "name"),
        Index("authors_region_name_index", "region", "name"),
        # The author refresh walk: distinct (asin, region) where the stamp is
        # NULL or older than the cutoff. The cutoff moves, so the stamp leads
        # a plain index rather than being a partial predicate.
        Index(
            "ix_authors_profile_check",
            "profile_checked_at",
            "asin",
            "region",
            postgresql_where=text("asin IS NOT NULL"),
            sqlite_where=text("asin IS NOT NULL"),
        ),
        # Partial unique index: at most one null-asin row per (name, region).
        # Postgres treats NULLs as distinct in a plain unique constraint, so
        # this can't be a UniqueConstraint — it has to be a filtered index.
        # SQLite needs its own sqlite_where: without it the index compiles as a
        # plain unique over (name, region) and widens the rule to every row.
        Index(
            "uq_authors_name_region_null_asin",
            "name",
            "region",
            unique=True,
            postgresql_where=text("asin IS NULL"),
            sqlite_where=text("asin IS NULL"),
        ),
    )

    def __repr__(self) -> str:
        return f"<Author id={self.id} name={self.name}>"


# ============================================================
# SERIES
# ============================================================

class Series(Base):
    __tablename__ = "series"

    # Identified by (asin, region), like a book: a series ASIN seen in two
    # marketplaces is two records.
    asin: Mapped[str] = mapped_column(String(12), primary_key=True)
    title: Mapped[str] = mapped_column(Text, nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    # The series description as Audible sent it, markup intact.
    description_html: Mapped[str | None] = mapped_column(Text, nullable=True)
    region: Mapped[str] = mapped_column(REGION_ENUM, primary_key=True)
    fetched_description: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    last_seeded_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    # When Audible last confirmed this record. NULL means never confirmed.
    confirmed_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    # The row an ASIN is answered with when no region is asked for; see
    # Book.is_primary.
    is_primary: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default=true(), nullable=False
    )
    # The series product's keys beyond asin, title and publisher_summary, and
    # the record of anything left out of them. Same meaning, NULL semantics and
    # merge as the books columns of the same names; libex_core.storage.merge.extras_union
    # carries why. NULL means no profile fetch has written this row since the
    # columns landed.
    audible_extras: Mapped[dict | None] = mapped_column(JSONDocument, nullable=True)
    extras_withheld: Mapped[dict | None] = mapped_column(JSONDocument, nullable=True)
    # The series' own contributors, genres and ratings as its profile carried
    # them. NULL means no profile fetch has answered; names_union carries the
    # list merge.
    # The column is `authors`; the attribute is not, because `authors` is
    # already the relationship through series_author.
    profile_authors: Mapped[list | None] = mapped_column("authors", JSONDocument, nullable=True)
    narrators: Mapped[list | None] = mapped_column(JSONDocument, nullable=True)
    genres: Mapped[list | None] = mapped_column(JSONDocument, nullable=True)
    rating: Mapped[float | None] = mapped_column(Double, nullable=True)
    num_ratings: Mapped[int | None] = mapped_column(Integer, nullable=True)
    num_reviews: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # When the series' own record was last fetched from Audible. NULL means
    # never fetched. Internal; never served.
    profile_checked_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        UTCDateTime(),
        default=lambda: datetime.now(timezone.utc),
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime(),
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
        nullable=False,
    )

    # Relationships
    books: Mapped[list["Book"]] = relationship(
        "Book", secondary="book_series", back_populates="series"
    )

    authors: Mapped[list["Author"]] = relationship(
        "Author", secondary="series_author", back_populates="series"
    )

    __table_args__ = (
        # Region-scoped series count. The primary key leads with asin, so a
        # region-only filter needs its own index.
        Index("series_region_index", "region"),
        # The series refresh walk: keyset over (asin, region) of the series
        # never fetched. Shrinks as the walk proceeds.
        Index(
            "ix_series_unfetched",
            "asin",
            "region",
            postgresql_where=text("profile_checked_at IS NULL"),
            sqlite_where=text("profile_checked_at IS NULL"),
        ),
    )

    def __repr__(self) -> str:
        return f"<Series asin={self.asin} title={self.title}>"


# ============================================================
# NARRATORS
# ============================================================

class Narrator(Base):
    __tablename__ = "narrators"

    name: Mapped[str] = mapped_column(Text, primary_key=True)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    image: Mapped[str | None] = mapped_column(Text, nullable=True)
    website: Mapped[str | None] = mapped_column(Text, nullable=True)
    wikipedia_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    languages: Mapped[dict | None] = mapped_column(JSONDocument, nullable=True)
    accents: Mapped[dict | None] = mapped_column(JSONDocument, nullable=True)
    gender: Mapped[str | None] = mapped_column(String(20), nullable=True)
    genres_narrated: Mapped[list | None] = mapped_column(JSONDocument, nullable=True)
    audiobooks_produced: Mapped[str | None] = mapped_column(String(50), nullable=True)
    cultural_heritage: Mapped[str | None] = mapped_column(Text, nullable=True)
    publishers: Mapped[list | None] = mapped_column(JSONDocument, nullable=True)
    social_links: Mapped[dict | None] = mapped_column(JSONDocument, nullable=True)
    audio_samples: Mapped[list | None] = mapped_column(JSONDocument, nullable=True)
    source: Mapped[str | None] = mapped_column(Text, nullable=True)
    source_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    source_updated_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    fetched_description: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    last_seeded_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        UTCDateTime(),
        default=lambda: datetime.now(timezone.utc),
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime(),
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
        nullable=False,
    )

    # Relationships
    books: Mapped[list["Book"]] = relationship(
        "Book", secondary="book_narrator", back_populates="narrators"
    )

    def __repr__(self) -> str:
        return f"<Narrator name={self.name}>"


# Trigram indexes behind the ILIKE '%term%' filters. Postgres only, and the
# names and columns match the migrations' (a8c3e51f7d29 hosted, b5e9c3a7f184
# here). The operator class is spelled public.gin_trgm_ops because that is where
# the migrations put the extension.
for _name, _column in (
    ("ix_books_title_trgm", Book.title),
    ("ix_books_subtitle_trgm", Book.subtitle),
    ("ix_books_publisher_trgm", Book.publisher),
    ("ix_books_isbn_trgm", Book.isbn),
    ("ix_authors_name_trgm", Author.name),
    ("ix_series_title_trgm", Series.title),
    ("ix_narrators_name_trgm", Narrator.name),
):
    Index(
        _name,
        _column,
        postgresql_using="gin",
        postgresql_ops={_column.key: "public.gin_trgm_ops"},
    ).ddl_if(dialect="postgresql")


# ============================================================
# SORT INDEXES
# ============================================================
# One btree per sortable books column so ORDER BY can walk an index and stop at
# the page size. A region-scoped request filters on region and a request without
# one filters on is_primary, so each column gets both shapes: (region, col, asin)
# and a partial (col, asin) WHERE is_primary. A NOT NULL column has no NULLs and
# one index serves both directions; a nullable column sorts NULLS LAST both ways,
# so it also gets a DESC NULLS LAST twin. The columns and their nullability must
# match apply_sort's allow-list. Postgres only; the migrations (d9b4f2a67c15
# hosted, e4a9c7d25b81 here) build the same set under the same names.
SORT_INDEX_COLUMNS = (
    (Book.title, False),
    (Book.updated_at, False),
    (Book.release_date, True),
    (Book.rating, True),
    (Book.length_minutes, True),
    (Book.language, True),
    (Book.publisher, True),
)
SORT_INDEXES: dict[str, Index] = {}
for _column, _nullable in SORT_INDEX_COLUMNS:
    for _suffix, _key in (("", _column), ("_desc", _column.desc().nulls_last())):
        if _suffix and not _nullable:
            continue
        _region_name = f"ix_books_region_{_column.key}{_suffix}"
        _primary_name = f"ix_books_primary_{_column.key}{_suffix}"
        SORT_INDEXES[_region_name] = Index(_region_name, Book.region, _key, Book.asin).ddl_if(dialect="postgresql")
        SORT_INDEXES[_primary_name] = Index(
            _primary_name, _key, Book.asin, postgresql_where=text("is_primary")
        ).ddl_if(dialect="postgresql")


# ============================================================
# FOLDED SEARCH INDEXES
# ============================================================
# What the ranked /db search reads: the same text lowercased and with accents
# removed by public.libex_fold, indexed for trigram matching, plus the btrees
# behind exact matching and the popularity order. Postgres only; the migrations
# (e6a1d4f93b27 hosted, c8d2a5e71f39 here) build the same set under the same
# names. The separators in the title expression are SQL literals, not bound
# values: a bound separator makes the expression something a generic plan cannot
# match to the index. concat_ws is avoided because it is STABLE and cannot be
# indexed.

# The text of public.libex_fold. Each migration keeps its own copy, and a test
# holds them identical: an existing function's body is compared character for
# character, so it must not drift.
FOLD_FUNCTION_BODY = "SELECT pg_catalog.lower(public.unaccent('public.unaccent'::regdictionary, $1))"
FOLD_FUNCTION_DDL = (
    "CREATE FUNCTION public.libex_fold(text) RETURNS text LANGUAGE sql "
    f"IMMUTABLE STRICT PARALLEL SAFE AS $${FOLD_FUNCTION_BODY}$$"
)

# Every index this section declares. include_object_for keeps them out of a
# compare with a database: alembic cannot compare an expression index, and the
# migrations own them.
FOLDED_INDEX_NAMES = frozenset({
    "ix_books_fold_title_gin",
    "ix_authors_fold_name_gin",
    "ix_series_fold_title_gin",
    "ix_narrators_fold_name_gin",
    "ix_authors_fold_name_bt",
    "ix_series_fold_title_bt",
    "ix_books_fold_pop",
    "ix_books_fold_region_pop",
    "ix_book_narrator_fold_narrator_name",
})


def _fold(expression):
    return func.public.libex_fold(expression)


_BOOK_FOLDED_TEXT = _fold(
    Book.title + literal_column("' '") + func.coalesce(Book.subtitle, literal_column("''"))
)

for _name, _expression in (
    ("ix_books_fold_title_gin", _BOOK_FOLDED_TEXT),
    ("ix_authors_fold_name_gin", _fold(Author.name)),
    ("ix_series_fold_title_gin", _fold(Series.title)),
    ("ix_narrators_fold_name_gin", _fold(Narrator.name)),
):
    Index(
        _name,
        _expression,
        postgresql_using="gin",
        postgresql_ops={_expression.key: "public.gin_trgm_ops"},
    ).ddl_if(dialect="postgresql")

Index("ix_authors_fold_name_bt", _fold(Author.name)).ddl_if(dialect="postgresql")
Index("ix_series_fold_title_bt", _fold(Series.title)).ddl_if(dialect="postgresql")

# The unsold books' title trigrams, for the stored fill. Partial, so it holds
# only the unsold rows (about 4% of the catalog) at a fraction of the full fold
# index's size, and over the title and subtitle after NFKC so that a stored
# full-width, half-width or decomposed spelling is found by what a caller types.
# The hosted chain builds it CONCURRENTLY (in 0f6d3b8c2a54), this package's
# chain with a plain CREATE INDEX.
UNSOLD_TITLE_INDEX_NAME = "ix_books_unsold_fold_title_gin"
_UNSOLD_FOLDED_TEXT = _fold(
    func.normalize(
        Book.title + literal_column("' '") + func.coalesce(Book.subtitle, literal_column("''")),
        text("NFKC"),
    )
)
Index(
    UNSOLD_TITLE_INDEX_NAME,
    _UNSOLD_FOLDED_TEXT,
    postgresql_using="gin",
    postgresql_ops={_UNSOLD_FOLDED_TEXT.key: "public.gin_trgm_ops"},
    postgresql_where=text(f"product_state = '{UNSOLD_PRODUCT_STATE}'"),
).ddl_if(dialect="postgresql")

# The folded set above and this one are expression indexes alembic cannot
# compare; include_object_for keeps them out of a compare on both sides.
EXPRESSION_INDEX_NAMES = FOLDED_INDEX_NAMES | {UNSOLD_TITLE_INDEX_NAME}

# The popularity order, for the shortcut that takes the most popular matches
# first: one index for a search over every region's primary rows, one for a
# search inside a region.
Index(
    "ix_books_fold_pop",
    Book.num_ratings.desc().nulls_last(),
    Book.asin,
    Book.region,
    postgresql_where=text("is_primary"),
).ddl_if(dialect="postgresql")
Index(
    "ix_books_fold_region_pop",
    Book.region,
    Book.num_ratings.desc().nulls_last(),
    Book.asin,
).ddl_if(dialect="postgresql")

# The indexes call the function, so it has to exist before they are built. It
# needs the unaccent extension, which this module does not create: whatever
# provides pg_trgm provides that too.
_ENSURE_FOLD_FUNCTION = DDL(
    "DO $do$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_catalog.pg_proc p "
    "WHERE p.proname = 'libex_fold' AND p.pronamespace = 'public'::regnamespace "
    "AND p.proargtypes::text = '25') THEN "
    f"{FOLD_FUNCTION_DDL}; END IF; END $do$"
).execute_if(dialect="postgresql")

# Skipped rather than failed while something still uses the function, so a drop
# of only some of the tables does not abort on the indexes left behind.
_DROP_FOLD_FUNCTION = DDL(
    "DO $do$ BEGIN DROP FUNCTION IF EXISTS public.libex_fold(text); "
    "EXCEPTION WHEN dependent_objects_still_exist THEN NULL; END $do$"
).execute_if(dialect="postgresql")

event.listen(Base.metadata, "before_create", _ENSURE_FOLD_FUNCTION)
event.listen(Base.metadata, "after_drop", _DROP_FOLD_FUNCTION)


# ============================================================
# GENRES
# ============================================================

class Genre(Base):
    __tablename__ = "genres"

    asin: Mapped[str] = mapped_column(String(12), primary_key=True)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    type: Mapped[str] = mapped_column(Enum("Genres", "Tags", name="genre_type_enum"), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        UTCDateTime(),
        default=lambda: datetime.now(timezone.utc),
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime(),
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
        nullable=False,
    )

    # Relationships
    books: Mapped[list["Book"]] = relationship(
        "Book", secondary="book_genre", back_populates="genres"
    )
    authors: Mapped[list["Author"]] = relationship(
        "Author", secondary="author_genre", back_populates="genres"
    )

    def __repr__(self) -> str:
        return f"<Genre asin={self.asin} name={self.name}>"


# ============================================================
# TRACKS (CHAPTERS)
# ============================================================

class Track(Base):
    __tablename__ = "tracks"

    # tracks_pkey on (asin, region) is what lets the booksWithChapters join
    # run index-only, and as on books that holds only while the visibility map
    # marks the scanned pages all-visible. c7a4e9f13b02 lowers this table's
    # autovacuum vacuum scale factors for that reason; the reasoning lives
    # on Book.__table_args__. The pair is also the foreign key to the book:
    # a chapter listing belongs to one marketplace's record.
    asin: Mapped[str] = mapped_column(String(12), primary_key=True)
    region: Mapped[str] = mapped_column(REGION_ENUM, primary_key=True)
    chapters: Mapped[dict] = mapped_column(JSONDocument, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        UTCDateTime(),
        default=lambda: datetime.now(timezone.utc),
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime(),
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
        nullable=False,
    )

    # Relationships
    book: Mapped["Book"] = relationship("Book", back_populates="track")

    __table_args__ = (
        ForeignKeyConstraint(
            ["asin", "region"], ["books.asin", "books.region"], ondelete="CASCADE"
        ),
    )

    def __repr__(self) -> str:
        return f"<Track asin={self.asin}>"

# ============================================================
# PIVOT TABLES
# ============================================================

author_book = Table(
    "author_book",
    Base.metadata,
    Column("author_id", Integer, ForeignKey("authors.id", ondelete="CASCADE"), nullable=False),
    Column("book_asin", String(12), nullable=False),
    Column("book_region", REGION_ENUM, nullable=False),
    Column("position", Integer, nullable=True),
    ForeignKeyConstraint(
        ["book_asin", "book_region"], ["books.asin", "books.region"], ondelete="CASCADE"
    ),
    Index("book_author_index", "book_asin", "author_id"),
    UniqueConstraint("author_id", "book_asin", "book_region", name="uq_author_book"),
)

book_narrator = Table(
    "book_narrator",
    Base.metadata,
    Column("narrator_name", Text, ForeignKey("narrators.name", ondelete="CASCADE"), nullable=False),
    Column("book_asin", String(12), nullable=False),
    Column("book_region", REGION_ENUM, nullable=False),
    Column("position", Integer, nullable=True),
    ForeignKeyConstraint(
        ["book_asin", "book_region"], ["books.asin", "books.region"], ondelete="CASCADE"
    ),
    UniqueConstraint("book_asin", "book_region", "narrator_name", name="uq_book_narrator"),
)

# Serves the narrator search, which finds the matching narrators first and then
# their books by narrator_name.
Index(
    "ix_book_narrator_fold_narrator_name", book_narrator.c.narrator_name
).ddl_if(dialect="postgresql")

book_series = Table(
    "book_series",
    Base.metadata,
    Column("book_asin", String(12), nullable=False),
    Column("book_region", REGION_ENUM, nullable=False),
    Column("series_asin", String(12), nullable=False),
    Column("series_region", REGION_ENUM, nullable=False),
    Column("position", String(100), nullable=True),
    ForeignKeyConstraint(
        ["book_asin", "book_region"], ["books.asin", "books.region"], ondelete="CASCADE"
    ),
    ForeignKeyConstraint(
        ["series_asin", "series_region"], ["series.asin", "series.region"], ondelete="CASCADE"
    ),
    UniqueConstraint(
        "book_asin", "book_region", "series_asin", "series_region", name="uq_book_series"
    ),
    # The unique key leads with the book, so the books of a series and the
    # cascade from series would otherwise read the whole table.
    Index("book_series_series_index", "series_asin", "series_region"),
)

book_genre = Table(
    "book_genre",
    Base.metadata,
    Column("book_asin", String(12), nullable=False),
    Column("book_region", REGION_ENUM, nullable=False),
    Column("genre_asin", String(12), ForeignKey("genres.asin", ondelete="CASCADE"), nullable=False),
    Column("position", Integer, nullable=True),
    ForeignKeyConstraint(
        ["book_asin", "book_region"], ["books.asin", "books.region"], ondelete="CASCADE"
    ),
    # Carries book_region because the genre and category filters read the
    # (asin, region) of every linked book: without it each probe has to visit
    # the table for the region, and past a few thousand links the planner
    # prefers reading the whole of it.
    Index("genre_book_index", "genre_asin", "book_asin", "book_region"),
    UniqueConstraint("book_asin", "book_region", "genre_asin", name="uq_book_genre"),
)

author_genre = Table(
    "author_genre",
    Base.metadata,
    Column("author_id", Integer, ForeignKey("authors.id", ondelete="CASCADE"), nullable=False),
    Column("genre_asin", String(12), ForeignKey("genres.asin", ondelete="CASCADE"), nullable=False),
    Index("author_genre_index", "genre_asin", "author_id"),
    Index("genre_author_index", "author_id", "genre_asin"),
    UniqueConstraint("author_id", "genre_asin", name="uq_author_genre"),
)

series_author = Table(
    "series_author",
    Base.metadata,
    Column("series_asin", String(12), nullable=False),
    Column("series_region", REGION_ENUM, nullable=False),
    Column("author_id", Integer, ForeignKey("authors.id", ondelete="CASCADE"), nullable=False),
    ForeignKeyConstraint(
        ["series_asin", "series_region"], ["series.asin", "series.region"], ondelete="CASCADE"
    ),
    UniqueConstraint("series_asin", "series_region", "author_id", name="uq_series_author"),
    Index("author_series_index", "author_id", "series_asin"),
)


# ============================================================
# WALK RESULTS
# ============================================================

class WalkResult(Base):
    """What one author or series walk returned, kept apart from the catalog.

    An author's catalog is per marketplace and the author ASIN is not, so the
    key carries the region as well as the ASIN. There is no foreign key: a
    walk keys by the author's or series' own ASIN, which may name a record
    this store does not hold.
    """

    __tablename__ = "walk_results"

    kind: Mapped[str] = mapped_column(String(20), primary_key=True)
    asin: Mapped[str] = mapped_column(String(12), primary_key=True)
    region: Mapped[str] = mapped_column(REGION_ENUM, primary_key=True)
    complete: Mapped[bool] = mapped_column(Boolean, nullable=False)
    incomplete_reasons: Mapped[list] = mapped_column(JSONDocument, nullable=False)
    book_asins: Mapped[list] = mapped_column(JSONDocument, nullable=False)
    confirmed_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)

    __table_args__ = (
        CheckConstraint(
            "kind IN ('author_books', 'series_books')", name="ck_walk_results_kind"
        ),
    )

    def __repr__(self) -> str:
        return f"<WalkResult kind={self.kind} asin={self.asin} region={self.region}>"


# The tables this module defines, which are the ones the package's own
# migrations create. The hosted app registers more on the same metadata, so
# the metadata alone cannot say which tables are the core's.
CORE_TABLES = frozenset({
    "books", "authors", "series", "narrators", "genres", "tracks",
    "author_book", "book_narrator", "book_series", "book_genre",
    "author_genre", "series_author", "walk_results",
})
