"""Wire models for /api/v1/live/*, camelCase as in contracts/live-orders.openapi.yaml."""

from __future__ import annotations

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field
from pydantic.alias_generators import to_camel

from app.market.schemas import INSTRUMENT_ID_PATTERN


class _Wire(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, extra="forbid")


class LimitOrderIn(_Wire):
    instrument_id: str = Field(pattern=INSTRUMENT_ID_PATTERN)
    side: Literal["BUY", "SELL"]
    quantity: int = Field(ge=1)
    limit_price_paise: int = Field(ge=1)
    product: Literal["CNC", "MIS"] = "CNC"
    validity: Literal["DAY", "IOC"] = "DAY"


class SubmissionOut(_Wire):
    client_order_id: UUID
    state: Literal["pending", "acknowledged", "rejected", "unknown"]
    broker_order_id: str | None = None
    rejection_code: str | None = None
    exchange_status: Literal["open", "complete", "cancelled", "rejected"] | None = None
    cancel_state: Literal["requested", "confirmed", "unknown"] | None = None
    filled_quantity: int | None = None
    average_price_paise: int | None = None
    exchange_updated_at: datetime | None = None
    probe_id: UUID | None = None
    created_at: datetime
    updated_at: datetime


class ArmRequestIn(_Wire):
    instrument_id: str = Field(pattern=INSTRUMENT_ID_PATTERN)
    duration_seconds: int = Field(ge=60, le=900)
    max_orders: int = Field(ge=1, le=4)


class ArmingOut(_Wire):
    armed: bool
    instrument_id: str | None = None
    expires_at: datetime | None = None
    orders_remaining: int | None = None
    armed_at: datetime | None = None


class KillSwitchIn(_Wire):
    engaged: bool
    revision: int = Field(ge=0)


class KillSwitchOut(_Wire):
    engaged: bool
    revision: int
    updated_at: datetime
    updated_by: Literal["owner", "system"]
    reason: str | None = None
