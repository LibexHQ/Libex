"""
Fetching and normalizing Audible series records, and the ordered list of a
series' book ASINs.

A series is a catalog product of its own on Audible; its members are the
relationships on that product. fetch_series returns the series product raw,
fetch_series_book_asins returns its member ASINs in series order, and
normalize_series turns a series product into the response shape Libex
serves, derived from AudiMeta's SeriesDto.
"""

# Standard library
import logging
from typing import Any

# Core
from libex_core.audible._product_fields import (
    _parse_authors,
    _parse_genres,
    _parse_narrators,
    _parse_rating,
)
from libex_core.audible.client import AudibleGet, validate_region, validated_asin
from libex_core.audible.extras import build_extras
from libex_core.exceptions import AudibleAPIException, NotFoundException
from libex_core.log_safety import safe_asin_for_log
from libex_core.text import is_unreadable_text, strip_html

logger = logging.getLogger("libex")

SERIES_PATH = "/1.0/catalog/products/{asin}"

SERIES_RESPONSE_GROUPS = (
    "product_attrs, product_desc, product_extended_attrs, "
    "contributors, category_ladders, rating"
)
SERIES_BOOKS_RESPONSE_GROUPS = "relationships"

SERIES_SEARCH_PATH = "/1.0/catalog/products"
SERIES_SEARCH_RESPONSE_GROUPS = "relationships"
SERIES_SEARCH_NUM_RESULTS = 10

# Keys of a series product that normalize_series consumes. Everything else the
# response groups return rides in audibleExtras, the same blob a book's
# unreproduced keys do. authors, narrators, category_ladders and rating are
# deliberately not here: their parsers drop what cannot be published, so the
# raw keys reach audibleExtras whole.
# publisher_name is not promoted to a field: series carry an internal
# series-advisor placeholder there, so it stays in audibleExtras.
_SERIES_CONSUMED = frozenset({"asin", "title", "publisher_summary"})

# Withheld from audibleExtras without being consumed. Three reasons: the live
# /series route never requests the group, so the blob would depend on which
# path wrote the row (extras_union never removes a key); the 64 KiB extras cap
# would withhold the whole blob for a long series; and the member books are
# already served in order by /series/{asin}/books, where only an entry carrying
# an asin as a product becomes a book.
_SERIES_NOT_EXTRAS = frozenset({"relationships"})


def normalize_series(product: dict, region: str) -> dict[str, Any]:
    """
    Normalizes raw Audible product data into Libex series format.

    Every key of the product beyond asin, title and publisher_summary, except
    relationships, is carried in audibleExtras, built the way a book's is (build_extras), with
    extrasWithheld recording anything that had to be left out of it. Both
    appear only when there is something to say, so a product that carries
    only the three consumed keys normalizes exactly as it did before. A
    publisher_summary that is truthy and not text is the one consumed key
    that is carried in audibleExtras as well: the description is then None
    and the raw value is kept, as sent, under its own key.
    """
    # A summary that is not text is published as no description and rides
    # into the blob under its own key, as sent. publisher_summary is withheld
    # from the blob only because description and descriptionHtml carry it, so
    # a well-formed response never writes that key there and no stored entry
    # can be overwritten; the description column is merged by longer_wins,
    # which leaves the stored text for an empty one.
    summary = product.get("publisher_summary")
    unreadable = is_unreadable_text(summary)
    if unreadable:
        logger.warning("Audible sent a text field that is not text", extra={
            "asin": safe_asin_for_log(product.get("asin") or ""),
            "region": region,
            "text_field": "publisher_summary",
        })
    series = {
        "asin": product.get("asin"),
        "name": product.get("title"),
        "description": None if unreadable else strip_html(summary),
        "descriptionHtml": None if unreadable else summary,
        "region": region,
        "position": None,
        "updatedAt": None,
        # None is "not fetched", a list (possibly empty) is what Audible said:
        # a relationships-only payload carries none of these keys.
        "authors": _parse_authors(product, region) if "authors" in product else None,
        "narrators": _parse_narrators(product) if "narrators" in product else None,
        "genres": _parse_genres(product) if "category_ladders" in product else None,
        **_parse_rating(product),
    }

    passthrough = {
        k: v for k, v in product.items()
        if k not in _SERIES_NOT_EXTRAS
        and (k not in _SERIES_CONSUMED or (k == "publisher_summary" and unreadable))
    }
    if passthrough:
        extras, withheld = build_extras(passthrough, product.get("asin") or "", region)
        series["audibleExtras"] = extras
        if withheld:
            series["extrasWithheld"] = withheld
    return series


async def fetch_series(
    get: AudibleGet, asin: str, region: str, *, with_relationships: bool = False
) -> dict[str, Any]:
    """
    Fetches a series' own product from Audible, through `get`, and returns it
    as Audible sent it.

    Raises NotFoundException when Audible answers with no series behind the
    ASIN: a response that names no response groups, or only one, or has no
    product key or an empty one, is Audible answering for something that is
    not a series record, and that answer is terminal.

    Raises AudibleAPIException when the response names its response groups and
    carries `"product": null`. Audible answers a missing ASIN with a
    placeholder product, never a null one, so a null product is a malformed
    answer and an outage, not an absence. Transient failures surface as
    AudibleAPIException from `get` and are the caller's to retry.

    with_relationships adds the relationships group to the one request, for a
    caller that wants the member list and the profile from a single answer.

    Raises RegionException for a region that is not one of the eleven, and
    ValueError for a value that is not an ASIN -- before anything is sent.
    """
    region = validate_region(region)
    asin = validated_asin(asin)
    path = SERIES_PATH.format(asin=asin)
    groups = SERIES_RESPONSE_GROUPS
    if with_relationships:
        groups = f"{groups}, {SERIES_BOOKS_RESPONSE_GROUPS}"
    params = {
        "response_groups": groups,
    }
    data = await get(region, path, params)

    if (
        not data
        or not data.get("response_groups")
        or len(data.get("response_groups", [])) == 1
    ):
        raise NotFoundException(f"Series not found: {asin}")

    if "product" in data and data["product"] is None:
        raise AudibleAPIException("Audible answered a series request with a null product")

    product = data.get("product")
    if not product:
        raise NotFoundException(f"Series not found: {asin}")

    return product


async def fetch_series_book_asins(get: AudibleGet, asin: str, region: str) -> list[str]:
    """
    Fetches the ASINs of a series' books, sorted by position, through `get`.

    Reads the relationships response group of the series product, keeping the
    entries that carry both an ASIN and a sort position. Raises
    NotFoundException when none do. Transient failures surface as
    AudibleAPIException from `get` and are the caller's to retry.

    Raises RegionException for a region that is not one of the eleven, and
    ValueError for a value that is not an ASIN -- before anything is sent.
    """
    region = validate_region(region)
    asin = validated_asin(asin)
    path = SERIES_PATH.format(asin=asin)
    params = {
        "response_groups": SERIES_BOOKS_RESPONSE_GROUPS,
    }
    data = await get(region, path, params)

    product = data.get("product", {})
    relationships = product.get("relationships", [])

    items = sorted(
        [r for r in relationships if r.get("asin") and r.get("sort")],
        key=lambda r: float(r.get("sort", 0)),
    )

    asins = [item["asin"] for item in items]
    if not asins:
        raise NotFoundException(f"No books found for series: {asin}")
    return asins


async def fetch_series_search_asins(get: AudibleGet, name: str, region: str) -> list[str]:
    """
    Searches Audible's catalog by title, through `get`, and returns the unique
    series ASINs found on the relationships of the matching products, in the
    order they were found.

    The name is the caller's text: it goes to Audible as the title parameter
    and nowhere else -- it is not logged, and no message raised from here
    carries it. An empty list is a search with no series behind it, which is
    the caller's to treat as a miss; this does not raise NotFoundException
    for it, because the caller may have other places to look. Transient
    failures surface as AudibleAPIException from `get` and are the caller's
    to handle.

    Raises RegionException for a region that is not one of the eleven, before
    anything is sent.
    """
    region = validate_region(region)
    params = {
        "title": name,
        "response_groups": SERIES_SEARCH_RESPONSE_GROUPS,
        "num_results": SERIES_SEARCH_NUM_RESULTS,
    }
    data = await get(region, SERIES_SEARCH_PATH, params)

    seen: set[str] = set()
    asins: list[str] = []
    for product in data.get("products", []):
        for rel in product.get("relationships", []):
            if rel.get("relationship_type") == "series":
                asin = rel.get("asin")
                if asin and asin not in seen:
                    seen.add(asin)
                    asins.append(asin)
    return asins
