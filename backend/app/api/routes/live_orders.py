"""/api/v1/live/*: owner-only order submission, cancel, arming and the live
kill switch, as specified in contracts/live-orders.openapi.yaml (0.2.0-draft).

Checks run in this order: 403 TESTER_ACCESS_DENIED, 401 UNAUTHENTICATED,
403 LIVE_ORDERS_ACCESS_DENIED (not the owner, or authenticator setup pending),
then for writes 403 CSRF_FAILED and 403 STEP_UP_REQUIRED (not needed to
disarm or engage the kill switch), then 503 LIVE_ORDERS_UNAVAILABLE while the
feature is off. Every response is no-store."""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Header, Path, Request, Response

from app.api.routes.auth import Auth, OptionalSession, ensure_stepped_up, tester_denied
from app.auth.service import SessionInfo
from app.core.errors import ApiError
from app.live.probe import LiveProbeService
from app.live.schemas import (
    ArmingOut,
    ArmRequestIn,
    KillSwitchIn,
    KillSwitchOut,
    LatencyProbeIn,
    LatencyProbeOut,
    LimitOrderIn,
    SubmissionOut,
)
from app.live.service import LiveOrderService

router = APIRouter(prefix="/api/v1/live", tags=["live orders"])

_ERRORS: dict[int | str, dict[str, str]] = {
    400: {"description": "The request is invalid."},
    401: {"description": "There is no valid session."},
    403: {"description": "Denied: not the owner, or a gate refused the order."},
    404: {"description": "No such order."},
    409: {"description": "Conflict."},
    503: {"description": "Live orders are unavailable."},
}


async def live_session(session: OptionalSession, request: Request) -> SessionInfo:
    if session is not None and session.access == "tester":
        raise tester_denied()
    if session is None:
        raise ApiError(401, "UNAUTHENTICATED", "Sign in to continue.")
    owner = request.app.state.settings.live_orders_owner_user_id
    if not (session.totp_enabled and owner is not None and session.user_id == owner):
        raise ApiError(
            403, "LIVE_ORDERS_ACCESS_DENIED", "Live orders are limited to the account owner."
        )
    return session


async def live_csrf_session(
    request: Request, auth: Auth, session: Annotated[SessionInfo, Depends(live_session)]
) -> SessionInfo:
    auth.enforce_csrf(request, session)
    return session


async def live_stepped_up_session(
    auth: Auth, session: Annotated[SessionInfo, Depends(live_csrf_session)]
) -> SessionInfo:
    ensure_stepped_up(auth, session)
    return session


Viewer = Annotated[SessionInfo, Depends(live_session)]
Writer = Annotated[SessionInfo, Depends(live_csrf_session)]
SteppedUp = Annotated[SessionInfo, Depends(live_stepped_up_session)]


def _service(request: Request) -> LiveOrderService:
    service = request.app.state.live_orders
    if service is None:
        raise ApiError(503, "LIVE_ORDERS_UNAVAILABLE", "Live orders are not available.")
    return service  # type: ignore[no-any-return]


Service = Annotated[LiveOrderService, Depends(_service)]


def _probes(request: Request) -> LiveProbeService:
    probes = request.app.state.live_probes
    if probes is None:
        raise ApiError(503, "LIVE_ORDERS_UNAVAILABLE", "Live orders are not available.")
    return probes  # type: ignore[no-any-return]


Probes = Annotated[LiveProbeService, Depends(_probes)]


def _key(value: str) -> uuid.UUID:
    try:
        return uuid.UUID(value)
    except ValueError:
        raise ApiError(400, "INVALID_REQUEST", "Idempotency-Key must be a UUID.") from None


def _timing(app_ms: float, broker_ms: float) -> str:
    return f"app;dur={app_ms:.3f}, broker;dur={broker_ms:.3f}"


@router.post(
    "/orders",
    response_model=SubmissionOut,
    operation_id="submitLiveOrder",
    responses=_ERRORS,
    response_model_exclude_none=True,
)
async def submit_live_order(
    session: SteppedUp,
    service: Service,
    response: Response,
    body: LimitOrderIn,
    idempotency_key: Annotated[str, Header(alias="Idempotency-Key")],
) -> SubmissionOut:
    service.require_enabled()
    result = await service.submit(session.user_id, _key(idempotency_key), body)
    response.status_code = result.status_code
    if result.app_ms is not None and result.broker_ms is not None:
        response.headers["Server-Timing"] = _timing(result.app_ms, result.broker_ms)
    return result.submission


@router.get(
    "/orders/{clientOrderId}",
    response_model=SubmissionOut,
    operation_id="getLiveOrderSubmission",
    responses=_ERRORS,
    response_model_exclude_none=True,
)
async def get_live_order(
    session: Viewer, service: Service, client_order_id: Annotated[str, Path(alias="clientOrderId")]
) -> SubmissionOut:
    return await service.get_submission(session.user_id, _key(client_order_id))


@router.post(
    "/orders/{clientOrderId}/cancel",
    response_model=SubmissionOut,
    status_code=202,
    operation_id="cancelLiveOrder",
    responses=_ERRORS,
    response_model_exclude_none=True,
)
async def cancel_live_order(
    session: SteppedUp,
    service: Service,
    client_order_id: Annotated[str, Path(alias="clientOrderId")],
) -> SubmissionOut:
    return await service.cancel(session.user_id, _key(client_order_id))


@router.get(
    "/arming",
    response_model=ArmingOut,
    operation_id="getLiveArming",
    responses=_ERRORS,
    response_model_exclude_none=True,
)
async def get_arming(session: Viewer, service: Service) -> ArmingOut:
    return await service.get_arming(session.user_id)


@router.put(
    "/arming",
    response_model=ArmingOut,
    operation_id="armLiveOrders",
    responses=_ERRORS,
    response_model_exclude_none=True,
)
async def arm(session: SteppedUp, service: Service, body: ArmRequestIn) -> ArmingOut:
    service.require_enabled()
    return await service.arm(
        session.user_id,
        instrument_id=body.instrument_id,
        duration_seconds=body.duration_seconds,
        max_orders=body.max_orders,
    )


@router.delete(
    "/arming",
    response_model=ArmingOut,
    operation_id="disarmLiveOrders",
    responses=_ERRORS,
    response_model_exclude_none=True,
)
async def disarm(session: Writer, service: Service) -> ArmingOut:
    return await service.disarm(session.user_id)


@router.get(
    "/kill-switch",
    response_model=KillSwitchOut,
    operation_id="getLiveKillSwitch",
    responses=_ERRORS,
    response_model_exclude_none=True,
)
async def get_kill_switch(session: Viewer, service: Service) -> KillSwitchOut:
    return await service.get_kill_switch(session.user_id)


@router.put(
    "/kill-switch",
    response_model=KillSwitchOut,
    operation_id="setLiveKillSwitch",
    responses=_ERRORS,
    response_model_exclude_none=True,
)
async def set_kill_switch(
    session: Writer, auth: Auth, service: Service, body: KillSwitchIn
) -> KillSwitchOut:
    # Engaging is never slowed down; releasing needs a recent step-up.
    if not body.engaged:
        ensure_stepped_up(auth, session)
    return await service.set_kill_switch(
        session.user_id, engaged=body.engaged, revision=body.revision
    )


@router.post(
    "/latency-probes",
    response_model=LatencyProbeOut,
    status_code=202,
    operation_id="startLatencyProbe",
    responses=_ERRORS,
    response_model_exclude_none=True,
)
async def start_latency_probe(
    session: SteppedUp,
    service: Service,
    probes: Probes,
    response: Response,
    body: LatencyProbeIn,
    idempotency_key: Annotated[str, Header(alias="Idempotency-Key")],
) -> LatencyProbeOut:
    service.require_enabled()
    started = await probes.start(session.user_id, _key(idempotency_key), body)
    response.status_code = started.status_code
    return started.probe


@router.get(
    "/latency-probes/{probeId}",
    response_model=LatencyProbeOut,
    operation_id="getLatencyProbe",
    responses=_ERRORS,
    response_model_exclude_none=True,
)
async def get_latency_probe(
    session: Viewer, probes: Probes, probe_id: Annotated[str, Path(alias="probeId")]
) -> LatencyProbeOut:
    return await probes.get(session.user_id, _key(probe_id))
