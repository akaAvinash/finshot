"""/api/v1/market/owner/*: owner-only, read-only live market reads, as
specified in contracts/openapi.yaml (0.15.0).

Checks run in this order and fail in the shared error shape: 403
TESTER_ACCESS_DENIED for a tester session, 404 NOT_FOUND while the owner
market feed is disabled, 401 UNAUTHENTICATED, 403 MARKET_OWNER_FORBIDDEN for
another account or one with authenticator setup pending, 400 INVALID_REQUEST
for bad parameters, and 503 MARKET_DATA_UNAVAILABLE when the source fails."""

from __future__ import annotations

import re
from typing import Annotated

import structlog
from fastapi import APIRouter, Depends, Query, Request

from app.api.routes.auth import OptionalSession, tester_denied
from app.auth.service import SessionInfo
from app.core.errors import ApiError
from app.market.owner import MAX_QUOTE_IDS, MAX_SEARCH_RESULTS, OwnerMarketSource
from app.market.schemas import (
    INSTRUMENT_ID_PATTERN,
    SEARCH_QUERY_MAX_LENGTH,
    OwnerInstrumentList,
    OwnerQuotes,
)
from app.market.stream.source import SourceUnavailableError

router = APIRouter(prefix="/api/v1/market/owner", tags=["market"])
logger = structlog.get_logger(__name__)

_INSTRUMENT = re.compile(INSTRUMENT_ID_PATTERN)

_ERRORS: dict[int | str, dict[str, str]] = {
    400: {"description": "The request parameters are invalid."},
    401: {"description": "There is no valid session."},
    403: {"description": "Not the market owner, or a tester session."},
    404: {"description": "The owner market feed is not enabled."},
    503: {"description": "The upstream market source cannot serve the request."},
}


def _invalid(message: str) -> ApiError:
    return ApiError(400, "INVALID_REQUEST", message)


async def owner_session(request: Request, session: OptionalSession) -> SessionInfo:
    if session is not None and session.access == "tester":
        raise tester_denied()
    if request.app.state.market_stream is None:  # the owner market feed is off
        raise ApiError(404, "NOT_FOUND", "Not found.")
    if session is None:
        raise ApiError(401, "UNAUTHENTICATED", "Sign in to continue.")
    owner = request.app.state.settings.market_stream_owner_user_id
    if not (session.totp_enabled and session.user_id == owner):
        raise ApiError(
            403, "MARKET_OWNER_FORBIDDEN", "Live market data is limited to the account owner."
        )
    return session


OwnerSession = Annotated[SessionInfo, Depends(owner_session)]


def _source(request: Request) -> OwnerMarketSource:
    source = request.app.state.market_stream.source
    if not isinstance(source, OwnerMarketSource):
        # A source with no live reads (the mock feed) cannot serve these.
        raise ApiError(
            503,
            "MARKET_DATA_UNAVAILABLE",
            "Market data is temporarily unavailable. Try again shortly.",
        )
    return source


def _unavailable() -> ApiError:
    return ApiError(
        503, "MARKET_DATA_UNAVAILABLE", "Market data is temporarily unavailable. Try again shortly."
    )


@router.get(
    "/quotes",
    response_model=OwnerQuotes,
    operation_id="getOwnerMarketQuotes",
    responses=_ERRORS,
)
async def get_quotes(
    request: Request,
    _: OwnerSession,
    instrument_ids: Annotated[str | None, Query(alias="instrumentIds")] = None,
) -> OwnerQuotes:
    if not instrument_ids:
        raise _invalid("instrumentIds is required.")
    ids = instrument_ids.split(",")
    if not 1 <= len(ids) <= MAX_QUOTE_IDS:
        raise _invalid(f"instrumentIds takes 1 to {MAX_QUOTE_IDS} ids.")
    if len(set(ids)) != len(ids):
        raise _invalid("instrumentIds must not repeat an id.")
    if not all(_INSTRUMENT.match(value) for value in ids):
        raise _invalid("instrumentIds holds a malformed instrument id.")
    source = _source(request)
    try:
        return await source.owner_quotes(ids)
    except SourceUnavailableError:
        logger.warning("owner_quotes_unavailable")
        raise _unavailable() from None


@router.get(
    "/instruments",
    response_model=OwnerInstrumentList,
    operation_id="searchOwnerInstruments",
    responses=_ERRORS,
)
async def search_instruments(
    request: Request,
    _: OwnerSession,
    query: Annotated[str, Query(min_length=1, max_length=SEARCH_QUERY_MAX_LENGTH)],
    limit: Annotated[int, Query(ge=1, le=MAX_SEARCH_RESULTS)] = 20,
) -> OwnerInstrumentList:
    source = _source(request)
    try:
        instruments, truncated = await source.search_instruments(query, limit)
    except SourceUnavailableError:
        logger.warning("owner_search_unavailable")
        raise _unavailable() from None
    return OwnerInstrumentList(instruments=instruments, truncated=truncated)
