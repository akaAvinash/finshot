"""A broker that never leaves the process, for tests and paper mode.

It runs behind the same `OrderBroker` interface as a real adapter. Fills are
deterministic: a marketable limit order fills fully at the opposite quote, a
non-marketable DAY order rests as open, and a non-marketable IOC order is
cancelled with nothing filled. Behaviours for the next call can be scripted
to exercise the failure paths: a definite rejection, a timeout where the order
did or did not reach the broker, a malformed reply, a slow reply."""

from __future__ import annotations

import asyncio
import itertools
import secrets
from collections.abc import Callable
from dataclasses import replace
from datetime import datetime, timedelta

from app.live.broker import (
    BrokerOrder,
    BrokerOrderRecord,
    BrokerRejected,
    BrokerUnknown,
    ExchangeState,
    Placed,
    Product,
    Quote,
)


class SimulatedBroker:
    def __init__(self, clock: Callable[[], datetime]) -> None:
        self._clock = clock
        self._ids = itertools.count(1)
        self._run_id = secrets.token_hex(8).upper()  # unique per broker instance
        self._orders: dict[str, BrokerOrderRecord] = {}
        self._quotes: dict[str, tuple[int, int]] = {}
        self._positions: dict[tuple[str, str], int] = {}
        self._place_script: list[str] = []
        self._cancel_script: list[str] = []
        self.place_calls = 0
        self.cancel_calls = 0
        self.place_delay_seconds = 0.0
        self.quote_age_seconds = 0.0

    # --- test controls -----------------------------------------------------
    def set_quote(self, instrument_id: str, bid_paise: int, ask_paise: int) -> None:
        self._quotes[instrument_id] = (bid_paise, ask_paise)

    def set_position(self, instrument_id: str, product: Product, quantity: int) -> None:
        self._positions[(instrument_id, product)] = quantity

    def script_place(self, *behaviours: str) -> None:
        """Queue behaviours for the next place calls: reject, timeout (the
        order reached the broker), timeout_lost (it did not), malformed (the
        order exists but the reply has no usable ID), no_fill (an IOC order with no
        liquidity: cancelled, nothing filled), partial (an IOC order that fills all
        but one share and cancels the rest)."""
        self._place_script.extend(behaviours)

    def script_cancel(self, *behaviours: str) -> None:
        self._cancel_script.extend(behaviours)

    def orders(self) -> list[BrokerOrderRecord]:
        return list(self._orders.values())

    def complete_open_order(self, broker_order_id: str, *, price_paise: int, quantity: int) -> None:
        """Fill (part of) a resting order, as the exchange would."""
        record = self._orders[broker_order_id]
        filled = record.state.filled_quantity + quantity
        status = "complete" if filled >= record.quantity else "open"
        self._set_state(record, status, filled, price_paise)
        self._apply_position(record, quantity)

    def externally_adjust_position(self, instrument_id: str, product: Product, delta: int) -> None:
        key = (instrument_id, product)
        self._positions[key] = self._positions.get(key, 0) + delta

    # --- OrderBroker ---------------------------------------------------------
    async def place(self, order: BrokerOrder) -> Placed:
        self.place_calls += 1
        behaviour = self._place_script.pop(0) if self._place_script else "ok"
        if self.place_delay_seconds:
            await asyncio.sleep(self.place_delay_seconds)
        if behaviour == "reject":
            raise BrokerRejected("rejected")
        if behaviour == "timeout_lost":
            raise BrokerUnknown("timeout")
        record = self._create(order, behaviour)
        if behaviour == "timeout":
            raise BrokerUnknown("timeout")
        if behaviour == "malformed":
            raise BrokerUnknown("no usable order id")
        return Placed(broker_order_id=record.broker_order_id)

    async def cancel(self, broker_order_id: str) -> None:
        self.cancel_calls += 1
        behaviour = self._cancel_script.pop(0) if self._cancel_script else "ok"
        if behaviour == "reject":
            raise BrokerRejected("rejected")
        record = self._orders.get(broker_order_id)
        if record is None:
            raise BrokerRejected("unknown order")
        if behaviour == "timeout":
            raise BrokerUnknown("timeout")
        if record.state.status == "open":
            self._set_state(record, "cancelled", record.state.filled_quantity, None)
        else:
            raise BrokerRejected("order is not open")

    async def order_state(self, broker_order_id: str) -> ExchangeState | None:
        record = self._orders.get(broker_order_id)
        return record.state if record else None

    async def find_by_tag(self, tag: str) -> list[BrokerOrderRecord]:
        return [r for r in self._orders.values() if r.tag == tag]

    async def quote(self, instrument_id: str) -> Quote:
        if instrument_id not in self._quotes:
            raise BrokerUnknown("no quote")
        bid, ask = self._quotes[instrument_id]
        as_of = self._clock() - timedelta(seconds=self.quote_age_seconds)
        return Quote(bid_paise=bid, ask_paise=ask, as_of=as_of)

    async def net_position(self, instrument_id: str, product: Product) -> int:
        return self._positions.get((instrument_id, product), 0)

    # --- internals -----------------------------------------------------------
    def _create(self, order: BrokerOrder, behaviour: str = "ok") -> BrokerOrderRecord:
        now = self._clock()
        broker_order_id = f"SIM{self._run_id}{next(self._ids):06d}"
        bid, ask = self._quotes.get(order.instrument_id, (0, 0))
        marketable = (order.side == "BUY" and ask and order.limit_price_paise >= ask) or (
            order.side == "SELL" and bid and order.limit_price_paise <= bid
        )
        price = ask if order.side == "BUY" else bid
        if behaviour == "no_fill":
            state = ExchangeState(broker_order_id, "cancelled", 0, None, now)
        elif behaviour == "partial" and marketable and order.quantity > 1:
            state = ExchangeState(broker_order_id, "cancelled", order.quantity - 1, price, now)
        elif marketable:
            state = ExchangeState(broker_order_id, "complete", order.quantity, price, now)
        elif order.validity == "IOC":
            state = ExchangeState(broker_order_id, "cancelled", 0, None, now)
        else:
            state = ExchangeState(broker_order_id, "open", 0, None, now)
        record = BrokerOrderRecord(
            broker_order_id=broker_order_id,
            tag=order.tag,
            instrument_id=order.instrument_id,
            side=order.side,
            quantity=order.quantity,
            limit_price_paise=order.limit_price_paise,
            product=order.product,
            placed_at=now,
            state=state,
        )
        self._orders[broker_order_id] = record
        if state.filled_quantity:
            self._apply_position(record, state.filled_quantity)
        return record

    def _set_state(
        self, record: BrokerOrderRecord, status: str, filled: int, price: int | None
    ) -> None:
        state = replace(
            record.state,
            status=status,  # type: ignore[arg-type]
            filled_quantity=filled,
            average_price_paise=price if price is not None else record.state.average_price_paise,
            updated_at=self._clock(),
        )
        self._orders[record.broker_order_id] = replace(record, state=state)

    def _apply_position(self, record: BrokerOrderRecord, quantity: int) -> None:
        key = (record.instrument_id, record.product)
        delta = quantity if record.side == "BUY" else -quantity
        self._positions[key] = self._positions.get(key, 0) + delta
