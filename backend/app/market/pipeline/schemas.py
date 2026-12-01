"""Wire models for the owner's advisory agent pipeline, camelCase as in
contracts/openapi.yaml (0.17.0, "Agent pipeline")."""

from __future__ import annotations

from datetime import date
from typing import Literal

from pydantic import Field

from app.market.options import OPTION_ID_PATTERN
from app.market.scanner.schemas import FeedStatus
from app.market.schemas import INSTRUMENT_ID_PATTERN, UtcDateTime, _Wire

AgentId = Literal["market-scanner", "market-trend", "options-selector", "execution-signal"]
DecisionAgent = Literal[
    "market-scanner", "market-trend", "options-selector", "execution-signal", "controller"
]
HandoffStatus = Literal["ok", "stale", "blocked", "paused", "notBuilt"]
DecisionKind = Literal["published", "skipped", "statusChanged", "killSwitchOn", "killSwitchOff"]
ReasonCode = Literal["FAST_MOVE", "OI_CHANGE", "PRICE_MOVE"]


class AgentHandoff(_Wire):
    id: str | None = Field(min_length=1, max_length=64)
    agent: AgentId
    status: HandoffStatus
    produced_at: UtcDateTime | None
    data_as_of: UtcDateTime | None
    data_age_ms: int | None = Field(ge=0)
    feed_status: FeedStatus
    reasons: list[str] = Field(max_length=10)
    inputs: list[str] = Field(max_length=10)


class PipelineDecision(_Wire):
    at: UtcDateTime
    agent: DecisionAgent
    decision: DecisionKind
    handoff_id: str | None = Field(max_length=64)
    reason: str = Field(min_length=1, max_length=300)


class KillSwitch(_Wire):
    engaged: bool
    reason: str | None = Field(max_length=300)
    since: UtcDateTime | None


class PipelineController(_Wire):
    kill_switch: KillSwitch
    freshness_limit_seconds: int = Field(ge=1, le=600)
    cycle_seconds: int = Field(ge=1, le=300)
    decisions: list[PipelineDecision] = Field(max_length=50)


class OwnerAgentPipeline(_Wire):
    source: Literal["market"] = "market"
    role: Literal["advisory"] = "advisory"
    run_id: str = Field(min_length=1, max_length=64)
    as_of: UtcDateTime
    feed_status: FeedStatus
    agents: list[AgentHandoff] = Field(min_length=4, max_length=4)
    controller: PipelineController


class UniverseUnderlying(_Wire):
    instrument_id: str = Field(pattern=INSTRUMENT_ID_PATTERN)
    name: str = Field(min_length=1)
    last_price: float | None = Field(gt=0)
    atm_strike: float | None = Field(gt=0)
    expiries: list[date] = Field(max_length=4)


class OptionsUniverse(_Wire):
    expiries_per_underlying: int = Field(ge=1, le=4)
    strikes_each_side: int = Field(ge=1, le=50)
    contract_count: int = Field(ge=0, le=3000)
    underlyings: list[UniverseUnderlying] = Field(min_length=1, max_length=5)


class ShortlistReason(_Wire):
    code: ReasonCode
    text: str = Field(min_length=1, max_length=300)


class ShortlistItem(_Wire):
    rank: int = Field(ge=1)
    instrument_id: str = Field(pattern=OPTION_ID_PATTERN)
    underlying: str = Field(min_length=1)
    expiry: date
    strike: float = Field(gt=0)
    option_type: Literal["CE", "PE"]
    score: float = Field(gt=0, le=9)
    reasons: list[ShortlistReason] = Field(min_length=1)
    last_price: float = Field(gt=0)
    best_bid: float | None = Field(gt=0)
    best_ask: float | None = Field(gt=0)
    spread_bps: float | None = Field(ge=0)
    volume: int | None = Field(ge=0)
    oi: int | None = Field(ge=0)
    oi_change_percent: float | None
    oi_base_at: UtcDateTime | None
    change_percent: float
    move_percent: float
    quote_timestamp: UtcDateTime
    data_age_ms: int = Field(ge=0)


class ShortlistSettings(_Wire):
    cycle_seconds: int = Field(ge=1)
    shortlist_size: int = Field(ge=1, le=100)
    move_window_seconds: int = Field(ge=1)
    fast_move_percent: float = Field(gt=0)
    oi_step_percent: float = Field(gt=0)
    price_move_step_percent: float = Field(gt=0)
    max_spread_bps: float = Field(gt=0)
    freshness_limit_seconds: int = Field(ge=1)


class OwnerScannerShortlist(_Wire):
    source: Literal["market"] = "market"
    role: Literal["advisory"] = "advisory"
    run_id: str = Field(min_length=1, max_length=64)
    handoff: AgentHandoff
    settings: ShortlistSettings
    universe: OptionsUniverse
    items: list[ShortlistItem] = Field(max_length=100)
