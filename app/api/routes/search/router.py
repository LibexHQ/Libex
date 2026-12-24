"""
Search router.
Endpoint structure is derived from AudiMeta's, with known differences.
"""

# Standard library
from typing import Annotated

# Third party
from fastapi import APIRouter, Query, Path, Depends, Response
from sqlalchemy.ext.asyncio import AsyncSession

# Database
from app.db.session import get_session

# Routes
from app.api.routes.errors import ERROR_RESPONSES
from app.api.routes.audible_outage import outage_as_unavailable
from app.api.routes.cache_param import CacheInertParam, CacheStandardParam, apply_cache_control

# Services
from app.services.audible.search import quick_search, search_with_stored_fill

# Core
from app.core.middleware import valid_region
from libex_core.audible.client import validate_region
from libex_core.exceptions import ErrorCode, NotFoundException, RegionException
from libex_core.models import AbsSearchResponse, BookResponse, to_abs_book

router = APIRouter(tags=["Search"])

# ============================================================
# ENDPOINTS
# ============================================================

@router.get("/search", response_model=list[BookResponse], responses=ERROR_RESPONSES)
async def search_books(
    response: Response,
    region: str = Depends(valid_region),
    title: Annotated[str | None, Query(description="Book title")] = None,
    author: Annotated[str | None, Query(description="Author name")] = None,
    narrator: Annotated[str | None, Query(description="Narrator name")] = None,
    publisher: Annotated[str | None, Query(description="Publisher name")] = None,
    keywords: Annotated[str | None, Query(description="Keywords")] = None,
    query: Annotated[str | None, Query(description="General query")] = None,
    products_sort_by: Annotated[str | None, Query(description="Sort order")] = None,
    limit: Annotated[int, Query(description="Maximum results", ge=1, le=50)] = 10,
    page: Annotated[int, Query(description="Page number", ge=0, le=9)] = 0,
    # Stays False by default and stays inert -- see cache_param.CacheInertParam.
    # This route has no cache to read from. It asks Audible live; with the
    # stored fill on, some rows come from the store instead.
    cache: CacheInertParam = False,
    session: AsyncSession = Depends(get_session),
) -> list[BookResponse]:
    """
    Search the Audible catalog. Returns 404 if nothing found, 503 if Audible can't be reached.

    When I've turned the stored fill on, a search by title, keywords, author or
    narrator can also return books Audible still lists but no longer sells,
    set among Audible's own results. Read productState to tell them apart:
    isAvailable is true for a stored book nothing has said otherwise about.
    A search Audible answers with nothing can then return 200 with those books
    instead of 404. With it off, the results are Audible's alone.
    """
    # query param maps to title if title not provided (AudiMeta behavior)
    effective_title = title or (query if not title else None)

    not_found_message = "No books found"
    books = await outage_as_unavailable(
        search_with_stored_fill(
            region, session, effective_title, author, keywords,
            limit, narrator, publisher, products_sort_by, page
        ),
        not_found_message,
    )
    if not books:
        raise NotFoundException(not_found_message)
    apply_cache_control(response, cache)
    return [BookResponse(**b) for b in books]


@router.get("/quick-search", response_model=list[BookResponse], responses=ERROR_RESPONSES)
async def quick_search_books(
    keywords: Annotated[str, Query(description="Search keywords")],
    response: Response,
    region: str = Depends(valid_region),
    # Standard, not inert: hydration of the ASIN list suggestions returns is
    # the one place in the search path a cached book saves an Audible
    # fetch -- see quick_search's own docstring in
    # app.services.audible.search.
    cache: CacheStandardParam = True,
    session: AsyncSession = Depends(get_session),
) -> list[BookResponse]:
    """Quick search using Audible suggestions. Returns 404 if nothing found, 503 if Audible can't be reached."""
    not_found_message = "No books found"
    books = await outage_as_unavailable(
        quick_search(keywords, region, session, cache), not_found_message
    )
    if not books:
        raise NotFoundException(not_found_message)
    apply_cache_control(response, cache)
    return [BookResponse(**b) for b in books]


@router.get("/{region}/search", response_model=AbsSearchResponse, responses=ERROR_RESPONSES)
async def abs_search(
    region: Annotated[str, Path(description="Audible region code")],
    title: Annotated[str | None, Query(description="Book title")] = None,
    query: Annotated[str | None, Query(description="General query")] = None,
    author: Annotated[str | None, Query(description="Author name")] = None,
    keywords: Annotated[str | None, Query(description="Keywords")] = None,
    session: AsyncSession = Depends(get_session),
) -> AbsSearchResponse:
    """
    Regional search for Audiobookshelf compatibility.
    Returns {"matches": [...]} with AbsBookDto format.

    When I've turned the stored fill on, up to nine matches come back instead
    of five: Audible's, with books it still lists but no longer sells set among
    them. productState marks those; isAvailable is true for a stored book
    nothing has said otherwise about, so it can't.
    A search Audible answers with nothing can then return 200 instead of 404.
    """
    try:
        validated_region = validate_region(region)
    except RegionException:
        raise NotFoundException(f"Invalid region: {region}", code=ErrorCode.INVALID_REQUEST)

    effective_title = title or query
    not_found_message = "No books found"
    books = await outage_as_unavailable(
        search_with_stored_fill(
            validated_region, session, effective_title, author, keywords, 5, unpaged_cap=9),
        not_found_message,
    )
    if not books:
        raise NotFoundException(not_found_message)
    return AbsSearchResponse(matches=[to_abs_book(b) for b in books])


@router.get("/{region}/quick-search/search", response_model=AbsSearchResponse, responses=ERROR_RESPONSES)
async def abs_quick_search(
    region: Annotated[str, Path(description="Audible region code")],
    response: Response,
    keywords: Annotated[str | None, Query(description="Keywords")] = None,
    query: Annotated[str | None, Query(description="Query")] = None,
    title: Annotated[str | None, Query(description="Title")] = None,
    # Same Standard variant and default as /quick-search above -- this is
    # its Audiobookshelf-compatible twin.
    cache: CacheStandardParam = True,
    session: AsyncSession = Depends(get_session),
) -> AbsSearchResponse:
    """
    Regional quick search for Audiobookshelf compatibility.
    Returns {"matches": [...]} with AbsBookDto format.
    """
    try:
        validated_region = validate_region(region)
    except RegionException:
        raise NotFoundException(f"Invalid region: {region}", code=ErrorCode.INVALID_REQUEST)

    effective_keywords = keywords or query or title
    if not effective_keywords:
        raise NotFoundException("No search terms provided", code=ErrorCode.INVALID_REQUEST)

    not_found_message = "No books found"
    books = await outage_as_unavailable(
        quick_search(effective_keywords, validated_region, session, cache), not_found_message
    )
    if not books:
        raise NotFoundException(not_found_message)
    apply_cache_control(response, cache)
    return AbsSearchResponse(matches=[to_abs_book(b) for b in books])
