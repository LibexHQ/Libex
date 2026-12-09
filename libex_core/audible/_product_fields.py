"""
Field parsers shared by the normalizers of Audible products and series.

Each reads a list of objects, or a scalar, out of a raw Audible entity and
returns the published shape's form of it. They drop an entry that cannot be
published, so every one assumes the caller does not consume the key it reads:
the raw value then still reaches audibleExtras whole and a drop loses nothing.
"""

# Standard library
import logging
from typing import Any

# Core
from libex_core.asin import is_valid_asin
from libex_core.log_safety import is_safe_log_value, safe_asin_for_log

logger = logging.getLogger("libex")


def _entries(product: dict, key: str) -> list[dict]:
    """
    The dict entries of the upstream list at `key`, for the parsers below that
    read a list of objects out of a product.

    An entry that is not an object (a bare string, a number) has been seen
    alongside real ones and used to raise out of the parser and fail the
    whole book, so it is skipped and the entries around it are unaffected.
    The upstream list still reaches audibleExtras whole, so nothing is lost.

    The container itself is another matter. A key that is absent, or an
    empty string or object (which the loops this replaces iterated as
    nothing), is an empty list. A null or any other non-list raises TypeError
    and fails the book, as it always did. That raise is the less-data guard
    doing its job: audibleExtras carries the key as sent, a stored copy is
    merged by a shallow union, and a book that normalized would write the null
    over the arrays already stored. Failing here sends the caller to what it
    already holds.
    """
    value = product.get(key, [])
    if isinstance(value, list):
        return [e for e in value if isinstance(e, dict)]
    if not value and isinstance(value, (str, dict)):
        return []
    raise TypeError(f"{key} must be a list, got {type(value).__name__}")


def _log_value(value: str) -> str:
    """An upstream string for a log field: as-is if it passes
    is_safe_log_value, else the sentinel "REDACTED"."""
    return value if is_safe_log_value(value) else "REDACTED"


def _parse_authors(product: dict, region: str) -> list[dict]:
    """
    Extracts author objects shaped after AudiMeta's MinimalAuthorDto.

    An author entry's asin is checked for ASIN shape -- ten characters of
    A-Z0-9 -- and then written through unchanged whether it passes or not.
    The check only reports. That is deliberate, and the reason is what a
    consumer does with the value rather than the predicate.

    Audible's contributor entries are not always identifiers. Measured live
    2026-09-06 against /1.0/catalog/products, the authors array can carry
    the contributor's own name ({"asin": "Trinka Enell", "name": "Trinka
    Enell"}, us B0DKQBH3CR), a single stray character ({"asin": "v"}, jp
    B0H6ZCMBW5), or a fragment of a twice percent-encoded surname
    ({"asin": "25A7anha", "name": "Vitor Peçanha"} -- the tail of
    "Pe%25C3%25A7anha" -- us B09W33RNX7 and br B0CC8M5KXV).

    Nulling one here would cost more than it recovers. A consumer that
    already holds such a value as an identifier matches on it, so handing it
    a null instead -- or an uppercased form of a lowercased real ASIN, which
    is the same move -- resolves to a second identity for the same person
    rather than the one it already has, and the same contributor then
    appears twice for good.

    The warning is therefore the whole product of this pass. The affected
    population cannot be counted from stored data -- junk that is already ten
    uppercase characters is indistinguishable from a real ASIN, and only
    Audible sending it again reveals it -- so logging every rejected value
    with the product, the contributor name and the region is the only way to
    size it. Enforcement waits on that number and on a plan for the identities
    already recorded.

    A value longer than 12 characters is still nulled, as it was before any of
    this: the identifier column that stores it is 12 characters wide, and the
    ceiling keeps an over-long value from failing the insert. It is malformed
    by the same measure, so it is logged too.

    A non-object entry, a null or non-string name and a non-string asin do
    not fail the book. An entry with no usable name is
    dropped, as a blank one always was, and a non-string asin reads as no asin.
    The drop loses nothing only while the caller does not consume the
    "authors" key, so the raw list still reaches audibleExtras whole.
    """
    authors = []
    for author in _entries(product, "authors"):
        raw_name = author.get("name")
        name = raw_name.replace("\t", "").strip() if isinstance(raw_name, str) else ""
        raw_asin = author.get("asin")
        asin = raw_asin.replace("\t", "").strip() if raw_asin and isinstance(raw_asin, str) else None
        if asin and not is_valid_asin(asin):
            logger.warning("Audible sent a malformed author ASIN", extra={
                "asin": safe_asin_for_log(product.get("asin", "")),
                "malformed_author_asin": _log_value(asin),
                "author_name": _log_value(name),
                "region": region,
            })
        if asin and len(asin) > 12:
            asin = None
        if name:
            authors.append({
                "id": None,
                "asin": asin,
                "name": name,
                "region": region,
                "regions": [region],
                "image": None,
                "updatedAt": None,
            })
    return authors


def _parse_narrators(product: dict) -> list[dict]:
    """Extracts narrator objects matching AudiMeta's NarratorDto.

    The name is stripped before it is tested, so a whitespace-only name is
    dropped like an empty or null one instead of publishing as "". A nameless
    entry is dropped on purpose: NarratorDto carries only a name, so there is
    nothing in the entry a caller could use. The drop loses no data as long as the
    caller does not consume the "narrators" key: the upstream list then still
    reaches audibleExtras whole, nameless entries included.

    A non-object entry and a name that is not a string
    are dropped the same way, and for the same reason, instead of failing the
    book.
    """
    narrators = []
    for n in _entries(product, "narrators"):
        raw_name = n.get("name")
        name = raw_name.strip() if isinstance(raw_name, str) else ""
        if name:
            narrators.append({"name": name, "updatedAt": None})
    return narrators


def _text_or_none(value: Any) -> str | None:
    """
    A scalar the published shape carries as text, read as text or as nothing.

    A string is returned as sent. Anything else (a number, a boolean, a list)
    would fail the response model's validation and take the whole book with it,
    so it reads as absent instead. The value is not lost as long as the
    caller does not consume the key it came from: audibleExtras then carries
    it as sent.
    """
    return value if isinstance(value, str) else None


def _parse_genres(product: dict) -> list[dict]:
    """
    Extracts genre objects matching AudiMeta's GenreDto with type and betterType.

    A name that is only whitespace is dropped like an empty one instead of
    publishing as a blank genre. The name that is kept is published as sent,
    padding and all: only whether to keep it is decided on the stripped value.
    A null inner ladder, a non-object ladder or rung and a name
    that is not a string are dropped rather than failing the book, and a
    dropped rung still counts toward the position of the ones after it, so a
    later rung keeps its Genres or Tags type. A rung id that is not a string
    publishes as no asin. The caller must not
    consume category_ladders, so everything dropped here still reaches
    audibleExtras.
    """
    genres = []
    seen = set()
    for ladder in _entries(product, "category_ladders"):
        ladder_rungs = ladder.get("ladder")
        if not isinstance(ladder_rungs, list):
            continue
        for rung_index, rung in enumerate(ladder_rungs):
            if not isinstance(rung, dict):
                continue
            name = rung.get("name")
            asin = _text_or_none(rung.get("id"))
            if isinstance(name, str) and name.strip() and name not in seen:
                seen.add(name)
                genre_type = "Genres" if rung_index == 0 else "Tags"
                genres.append({
                    "asin": asin,
                    "name": name,
                    "type": genre_type,
                    "betterType": genre_type.lower().rstrip("s"),
                    "updatedAt": None,
                })
    return genres


def _parse_rating(product: dict) -> dict[str, Any]:
    """
    The rating, numRatings and numReviews of a product, each None when Audible
    sent no rating key or left that scalar out.

    A rating, or its overall_distribution, that is present and not an object
    raises TypeError, as a null or non-list container does in _entries: the
    raw key reaches audibleExtras as sent, a stored copy is merged by union,
    and a record that normalized would answer with Nones over the values
    already held. Failing here sends the caller to what it already holds.
    """
    rating = product.get("rating", {})
    if not isinstance(rating, dict):
        raise TypeError(f"rating must be an object, got {type(rating).__name__}")
    distribution = rating.get("overall_distribution", {})
    if not isinstance(distribution, dict):
        raise TypeError(
            f"overall_distribution must be an object, got {type(distribution).__name__}"
        )
    return {
        "rating": distribution.get("average_rating"),
        "numRatings": distribution.get("num_ratings"),
        "numReviews": rating.get("num_reviews"),
    }
