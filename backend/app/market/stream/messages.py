"""Frames sent on the owner market streams, matching the MarketSnapshot,
MarketUpdate, MarketStatus, QuotesSnapshot and QuotesUpdate payloads in
contracts/live-market-stream.asyncapi.yaml."""

from __future__ import annotations

from typing import Any, Literal, Self

from pydantic import Field, model_validator

from app.market.schemas import (
    InstrumentId,
    InstrumentQuote,
    MarketCandle,
    MarketCandles,
    MarketSession,
    OwnerQuote,
    Timeframe,
    UtcDateTime,
    _Wire,
)
from app.market.stream.hub import StatusReason
from app.market.stream.ticks import FeedState


class MarketSnapshotFrame(_Wire):
    type: Literal["snapshot"] = "snapshot"
    as_of: UtcDateTime
    quote: InstrumentQuote
    history: MarketCandles

    @model_validator(mode="after")
    def _market_history(self) -> Self:
        if self.history.source != "market":
            raise ValueError("stream history must have source market")
        if self.history.instrument_id != self.quote.instrument_id:
            raise ValueError("history must match the quote's instrument")
        return self


class MarketUpdateFrame(_Wire):
    type: Literal["update"] = "update"
    timeframe: Timeframe
    as_of: UtcDateTime
    quote: InstrumentQuote
    candle: MarketCandle


class MarketStatusFrame(_Wire):
    type: Literal["status"] = "status"
    state: FeedState
    sent_at: UtcDateTime
    reason: StatusReason | None = None

    @model_validator(mode="after")
    def _reason_only_when_unavailable(self) -> Self:
        if self.reason is not None and self.state != "unavailable":
            raise ValueError("a status reason goes with state unavailable only")
        return self


class QuotesSnapshotFrame(_Wire):
    type: Literal["snapshot"] = "snapshot"
    source: Literal["market"] = "market"
    session: MarketSession
    quotes: list[OwnerQuote] = Field(max_length=100)
    unknown: list[InstrumentId] = Field(max_length=100)


class QuotesUpdateFrame(_Wire):
    type: Literal["quotes"] = "quotes"
    session: MarketSession
    quotes: list[OwnerQuote] = Field(min_length=1, max_length=100)


def wire(frame: _Wire) -> dict[str, Any]:
    data: dict[str, Any] = frame.model_dump(mode="json", by_alias=True)
    if isinstance(frame, MarketStatusFrame) and frame.reason is None:
        del data["reason"]  # the contract leaves it out rather than null
    return data
