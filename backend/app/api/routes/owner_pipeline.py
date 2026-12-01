"""The owner's advisory agent pipeline, as specified in contracts/openapi.yaml
(0.17.0, "Agent pipeline"): GET /api/v1/market/owner/pipeline and
GET /api/v1/market/owner/scanner/shortlist.

Read-only GETs with the checks of the scanner routes, in the same order:
403 TESTER_ACCESS_DENIED for a tester session, 404 NOT_FOUND while the owner
market feed, the scanner or its options universe is disabled, 401
UNAUTHENTICATED, then 403 MARKET_OWNER_FORBIDDEN for another account or one
with authenticator setup pending. Feed problems never fail a call."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Request

from app.api.routes.auth import OptionalSession, tester_denied
from app.core.errors import ApiError
from app.market.pipeline.schemas import OwnerAgentPipeline, OwnerScannerShortlist
from app.market.pipeline.service import OptionsPipeline

router = APIRouter(prefix="/api/v1/market/owner", tags=["market"])

_ERRORS: dict[int | str, dict[str, str]] = {
    401: {"description": "There is no valid session."},
    403: {"description": "Not the market owner, or a tester session."},
    404: {"description": "The owner market feed, the scanner or its options universe is off."},
}


async def owner_pipeline(request: Request, session: OptionalSession) -> OptionsPipeline:
    if session is not None and session.access == "tester":
        raise tester_denied()
    pipeline: OptionsPipeline | None = getattr(request.app.state, "market_pipeline", None)
    if (
        request.app.state.market_stream is None
        or getattr(request.app.state, "market_scanner", None) is None
        or pipeline is None
    ):
        raise ApiError(404, "NOT_FOUND", "Not found.")
    if session is None:
        raise ApiError(401, "UNAUTHENTICATED", "Sign in to continue.")
    owner = request.app.state.settings.market_stream_owner_user_id
    if not (session.totp_enabled and session.user_id == owner):
        raise ApiError(
            403, "MARKET_OWNER_FORBIDDEN", "Live market data is limited to the account owner."
        )
    return pipeline


Pipeline = Annotated[OptionsPipeline, Depends(owner_pipeline)]


@router.get(
    "/pipeline",
    response_model=OwnerAgentPipeline,
    operation_id="getOwnerAgentPipeline",
    responses=_ERRORS,
)
async def get_agent_pipeline(pipeline: Pipeline) -> OwnerAgentPipeline:
    return pipeline.pipeline()


@router.get(
    "/scanner/shortlist",
    response_model=OwnerScannerShortlist,
    operation_id="getOwnerScannerShortlist",
    responses=_ERRORS,
)
async def get_scanner_shortlist(pipeline: Pipeline) -> OwnerScannerShortlist:
    return pipeline.shortlist()
