"""/api/v1/market/owner/scanner/*: the owner-only, advisory market scanner,
as specified in contracts/openapi.yaml (0.16.0, "Market scanner").

Read-only GETs. Checks run in this order and fail in the shared error shape:
403 TESTER_ACCESS_DENIED for a tester session, 404 NOT_FOUND while the owner
market feed or the scanner is disabled, 401 UNAUTHENTICATED, 403
MARKET_OWNER_FORBIDDEN for another account or one with authenticator setup
pending, then 400 INVALID_REQUEST for bad parameters. Feed problems never
fail a call; they are reported in the body."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request

from app.api.routes.auth import OptionalSession, tester_denied
from app.core.errors import ApiError
from app.market.scanner.schemas import (
    DEFAULT_LIMIT,
    MAX_LIMIT,
    ScannerSignalPage,
    ScannerStatus,
)
from app.market.scanner.service import InvalidCursorError, MarketScanner
from app.market.schemas import INSTRUMENT_ID_PATTERN

router = APIRouter(prefix="/api/v1/market/owner/scanner", tags=["market"])

_ERRORS: dict[int | str, dict[str, str]] = {
    401: {"description": "There is no valid session."},
    403: {"description": "Not the market owner, or a tester session."},
    404: {"description": "The owner market feed or the scanner is not enabled."},
}


async def owner_scanner(request: Request, session: OptionalSession) -> MarketScanner:
    if session is not None and session.access == "tester":
        raise tester_denied()
    scanner: MarketScanner | None = getattr(request.app.state, "market_scanner", None)
    if request.app.state.market_stream is None or scanner is None:
        raise ApiError(404, "NOT_FOUND", "Not found.")
    if session is None:
        raise ApiError(401, "UNAUTHENTICATED", "Sign in to continue.")
    owner = request.app.state.settings.market_stream_owner_user_id
    if not (session.totp_enabled and session.user_id == owner):
        raise ApiError(
            403, "MARKET_OWNER_FORBIDDEN", "Live market data is limited to the account owner."
        )
    return scanner


Scanner = Annotated[MarketScanner, Depends(owner_scanner)]


@router.get(
    "",
    response_model=ScannerStatus,
    operation_id="getOwnerScannerStatus",
    responses=_ERRORS,
)
async def get_scanner_status(scanner: Scanner) -> ScannerStatus:
    return scanner.status()


@router.get(
    "/signals",
    response_model=ScannerSignalPage,
    operation_id="listOwnerScannerSignals",
    responses={400: {"description": "Invalid query parameters."}, **_ERRORS},
)
async def list_scanner_signals(
    scanner: Scanner,
    instrument_id: Annotated[
        str | None, Query(alias="instrumentId", pattern=INSTRUMENT_ID_PATTERN)
    ] = None,
    cursor: Annotated[str | None, Query(min_length=1, max_length=128)] = None,
    limit: Annotated[int, Query(ge=1, le=MAX_LIMIT)] = DEFAULT_LIMIT,
) -> ScannerSignalPage:
    try:
        return scanner.signals(limit=limit, cursor=cursor, instrument_id=instrument_id)
    except InvalidCursorError as exc:
        raise ApiError(400, "INVALID_REQUEST", str(exc)) from None
