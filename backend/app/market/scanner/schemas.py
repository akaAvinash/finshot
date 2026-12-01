"""Wire models for /api/v1/market/owner/scanner, camelCase as in
contracts/openapi.yaml (0.16.0, "Market scanner")."""

from __future__ import annotations

from typing import Literal

from pydantic import Field

from app.market.schemas import MarketSession, OwnerQuote, UtcDateTime, _Wire

FeedStatus = Literal["live", "closed", "stale", "tokenExpired", "disconnected"]
QuoteRuleId = Literal["PRICE_MOVE", "FAST_MOVE", "DAY_RANGE_BREAK", "WIDE_SPREAD"]
RuleId = Literal[
    "PRICE_MOVE", "FAST_MOVE", "DAY_RANGE_BREAK", "WIDE_SPREAD", "FEED_DEGRADED", "FEED_RESTORED"
]
Direction = Literal["up", "down"]
Severity = Literal["info", "warning"]
Unit = Literal["percent", "bps"]
QuoteState = Literal["fresh", "stale", "noData", "unknown"]

DEFAULT_LIMIT = 25
MAX_LIMIT = 100


class ScannerFeed(_Wire):
    status: FeedStatus
    since: UtcDateTime | None
    last_message_at: UtcDateTime | None


class ScannerRule(_Wire):
    id: QuoteRuleId
    description: str = Field(min_length=1)
    threshold: float = Field(ge=0)
    unit: Unit
    window_seconds: int | None
    cooldown_seconds: int | None


class ScannerInstrument(_Wire):
    instrument_id: str
    quote_state: QuoteState
    quote_timestamp: UtcDateTime | None
    data_age_ms: int | None = Field(ge=0)
    last_signal_at: UtcDateTime | None


class ScannerStatus(_Wire):
    source: Literal["market"] = "market"
    role: Literal["advisory"] = "advisory"
    run_id: str
    started_at: UtcDateTime
    as_of: UtcDateTime
    session: MarketSession
    feed: ScannerFeed
    evaluating: bool
    stale_after_seconds: int
    rules: list[ScannerRule]
    instruments: list[ScannerInstrument]


class ScannerSignal(_Wire):
    id: str
    seq: int = Field(ge=1)
    kind: Literal["rule", "feed"]
    rule_id: RuleId
    instrument_id: str | None
    direction: Direction | None
    severity: Severity
    reason: str = Field(min_length=1, max_length=300)
    value: float | None
    threshold: float | None
    unit: Unit | None
    window_seconds: int | None
    quote: OwnerQuote | None
    quote_timestamp: UtcDateTime | None
    observed_at: UtcDateTime
    data_age_ms: int | None
    feed_status: FeedStatus


class ScannerSignalPage(_Wire):
    source: Literal["market"] = "market"
    run_id: str
    items: list[ScannerSignal]
    next_cursor: str | None
