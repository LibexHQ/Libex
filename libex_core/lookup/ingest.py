"""
Writing a Libex server's answers into a LocalStore.

A hosted or self-hosted Libex returns the published response models, already
settled for the wire, and these functions take those models, parsed, and write
them under the same merge rules the live lookups use: an existing value is
never replaced by less, and the relationship rows only ever grow. Nothing is
fetched, and nothing is stamped as confirmed: a server's answer may itself have
come from its cache, so confirmed_at and chapters_confirmed_at are left exactly
as they were and only a real Audible answer, through the lookups, moves them.

Region is required, with no default, and is the region of every record passed:
a record whose own region says otherwise is refused with ValueError before
anything is written, since filing it under the wrong marketplace would be
silent. A closed store raises StoreClosed first. A write that fails is logged
and reported through the return value, as it is for the lookups, and never
raised.

Settled values the writer must not take as facts. The writer needs the
tri-state flags as the normalizer produced them, where None means Audible said
nothing, and a response cannot carry that: settling turned every None into a
default, so the default is indistinguishable from an answer that happened to
agree with it. ingest_books therefore reads back only what a response can
still tell apart:

- explicit, hasPdf, whisperSync and isVvab settle to False. A False is
  therefore passed on as unknown (None); a True is an assertion and is kept.
- isListenable and isBuyable settle to True. A True is passed on as unknown;
  a False is an assertion and is kept. isAvailable is the same Audible value
  as isBuyable and the store keeps one column for both, so it is not read.
- plans settles to an empty list. An empty list is passed on as unknown (None),
  never as the fact that the book is in no plan; a non-empty list is kept.

A flag or plans the model was built without is unknown too, whatever default
the model fills in for it.

manualEntry is provenance, not a flag: True is kept in the writer dict so the
row is stamped as a manual entry, and anything else (False, None, absent) is
removed, so a book never arrives as a manual entry by default.

Unknown writes nothing over a stored value and takes the column's default on a
new row, which is what a first normalization of a silent product would have
stored. The cost is that a server's explicit False for the first four, or
True for the other two, cannot be recorded by a store that has none yet; the
direct lookups can.

Fields the response carries and the store derives or does not keep are not
written: a record's updatedAt and regions, an author's id, a series' position.
Chapter payloads are written with their null parts and the fields the model
was built without left out, so an explicit null contentReference or
contentUrl is stored as absent and a default is never stored as an answer. A
chapter listing is written only when the store holds none for the book: a
response confirms nothing, so it never replaces what is stored, and an empty
listing says nothing about the book, the absence of chapters being Audible's
to confirm.

An author or narrator the response names without a usable name is left
out of the book, since the writer cannot key it; the book itself is still
written.
"""

# Standard library
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

# Core
from libex_core.asin import is_valid_asin, normalise_asin
from libex_core.audible.client import validate_region
from libex_core.lookup import _store
from libex_core.models import AuthorResponse, BookResponse, ChapterResponse, SeriesResponse

if TYPE_CHECKING:
    from libex_core.storage.store import LocalStore

__all__ = [
    "ingest_author",
    "ingest_books",
    "ingest_chapters",
    "ingest_series",
    "unsettled_book",
]

# The flags whose settled default is the given value; see the module docstring.
_SETTLES_TO_TRUE = ("isListenable", "isBuyable")
_SETTLES_TO_FALSE = ("explicit", "hasPdf", "whisperSync", "isVvab")

# Carried by the response, derived or unused by the store.
_BOOK_DROPPED = ("regions", "updatedAt", "isAvailable")


def _check_region(records: Sequence[Any], region: str) -> str:
    """The validated region; ValueError when a record names another."""
    region = validate_region(region)
    if any(r.region != region for r in records):
        raise ValueError("a record's region is not the region it is ingested for")
    return region


def unsettled_book(book: BookResponse, region: str) -> dict[str, Any]:
    """The book as the writer takes it, with every settled default read back
    as unknown. manualEntry is kept only when it is True and removed otherwise."""
    data = book.model_dump()
    for key in _BOOK_DROPPED:
        data.pop(key, None)
    if data.get("manualEntry") is not True:
        data.pop("manualEntry", None)
    for key in _SETTLES_TO_TRUE:
        if key not in book.model_fields_set or data[key] is True:
            data[key] = None
    for key in _SETTLES_TO_FALSE:
        if key not in book.model_fields_set or data[key] is False:
            data[key] = None
    if "plans" not in book.model_fields_set or not data["plans"]:
        data["plans"] = None
    # A reference with no usable name cannot be keyed, and one of them would
    # fail the whole book's write.
    for key in ("authors", "narrators"):
        data[key] = [
            e for e in data[key] if isinstance(e.get("name"), str) and e["name"].strip()
        ]
    for author in data["authors"]:
        author["region"] = author.get("region") or region
    return data


async def ingest_books(
    store: "LocalStore", books: Sequence[BookResponse], *, region: str
) -> set[str]:
    """
    Writes the books, with their authors, narrators, genres and series, and
    returns the ASINs that were committed. A book whose ASIN is not ASIN-shaped
    cannot be stored and is left out. Writes are made in chunks; a chunk that
    fails is logged and replayed book by book, so only the books that still
    fail are missing from the result.
    """
    region = _check_region(books, region)
    await _store.check(store)
    prepared = []
    for book in books:
        if not is_valid_asin(book.asin):
            continue
        data = unsettled_book(book, region)
        data["asin"] = normalise_asin(book.asin)
        prepared.append(data)
    if not prepared:
        return set()
    written, _ = await _store.persist_books(store, prepared, region)
    return written


async def ingest_chapters(
    store: "LocalStore", asin: str, chapters: ChapterResponse, *, region: str
) -> bool:
    """
    Writes a book's chapter listing under the book's record for the region,
    when the store holds no listing for it yet. A stored listing is never
    replaced: the response confirms nothing, and its zeros, False and missing
    parts could otherwise stand in for what Audible said. False when nothing was
    written: the listing is empty, one is already stored or could not be read,
    the book is not stored for the region (ingest the book first), or the write
    failed.
    """
    region = validate_region(region)
    await _store.check(store)
    if not chapters.chapters or not isinstance(asin, str) or not is_valid_asin(asin):
        return False
    asin = normalise_asin(asin)
    held = await _store.stored_track(store, asin, region, default=_store._READ_FAILED)
    # A failed read is not an empty one: writing over a listing that could not
    # be read could replace a confirmed one.
    if held is _store._READ_FAILED:
        return False
    if held and held.get("chapters"):
        return False
    # Fields the model was built without are unknown, not the default it fills in.
    return await _store.persist_track(
        store,
        asin,
        chapters.model_dump(exclude_none=True, exclude_unset=True),
        region,
    )


async def ingest_series(
    store: "LocalStore", series: SeriesResponse, *, region: str
) -> bool:
    """Writes a series profile. False when the write failed or the series has no
    ASIN or name to key it by."""
    region = _check_region([series], region)
    await _store.check(store)
    if not is_valid_asin(series.asin):
        return False
    data = {
        "asin": normalise_asin(series.asin),
        "name": series.name,
        "description": series.description,
        "descriptionHtml": series.descriptionHtml,
        # Lists go in as plain dicts; None stays None so it never clears a stored one.
        **{
            key: None if value is None else [item.model_dump() for item in value]
            for key, value in (
                ("authors", series.authors),
                ("narrators", series.narrators),
                ("genres", series.genres),
            )
        },
        "rating": series.rating,
        "numRatings": series.numRatings,
        "numReviews": series.numReviews,
        "region": region,
        "audibleExtras": series.audibleExtras,
        "extrasWithheld": series.extrasWithheld,
    }
    return await _store.persist_series(store, data, region)


async def ingest_author(
    store: "LocalStore", author: AuthorResponse, *, region: str
) -> bool:
    """Writes an author profile: name, description, image and genres. The
    author's books are not part of it. False when the write failed."""
    region = _check_region([author], region)
    await _store.check(store)
    if not is_valid_asin(author.asin):
        return False
    data = {
        "asin": normalise_asin(author.asin),
        "name": author.name,
        "description": author.description,
        "image": author.image,
        "region": region,
        "genres": [g for g in author.genres if isinstance(g, dict)],
    }
    return await _store.persist_author(store, data, region)
