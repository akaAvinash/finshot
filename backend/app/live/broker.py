"""The order-broker interface the live order service calls.

One implementation exists today, the simulated broker in `simulated.py`. A
Kite adapter will implement the same protocol in a later change, so the
service, its gates, the database writes and the timings are the code that runs
live. Money is integer paise and quantities are whole shares.

A definitive refusal raises `BrokerRejected`: no order exists. Anything that
leaves it unclear whether the broker took the order (a timeout, a dropped
connection, a malformed reply, a reply without an order ID) raises
`BrokerUnknown`: the caller records an unknown outcome and never resends."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Literal, Protocol

Side = Literal["BUY", "SELL"]
Product = Literal["CNC", "MIS"]
Validity = Literal["DAY", "IOC"]
ExchangeStatus = Literal["open", "complete", "cancelled", "rejected"]

TERMINAL_STATUSES: frozenset[str] = frozenset({"complete", "cancelled", "rejected"})


class BrokerRejected(Exception):
    """The broker definitively refused the request: no order was created."""


class BrokerUnknown(Exception):
    """The outcome is unclear. Never resend; look the order up instead."""


@dataclass(frozen=True)
class BrokerOrder:
    tag: str
    instrument_id: str
    side: Side
    quantity: int
    limit_price_paise: int
    product: Product
    validity: Validity


@dataclass(frozen=True)
class Placed:
    broker_order_id: str


@dataclass(frozen=True)
class ExchangeState:
    broker_order_id: str
    status: ExchangeStatus
    filled_quantity: int
    average_price_paise: int | None
    updated_at: datetime


@dataclass(frozen=True)
class BrokerOrderRecord:
    """One row of the broker order book, for reconciliation by tag."""

    broker_order_id: str
    tag: str
    instrument_id: str
    side: Side
    quantity: int
    limit_price_paise: int
    product: Product
    placed_at: datetime
    state: ExchangeState


@dataclass(frozen=True)
class Quote:
    bid_paise: int
    ask_paise: int
    as_of: datetime


class OrderBroker(Protocol):
    async def place(self, order: BrokerOrder) -> Placed: ...

    async def cancel(self, broker_order_id: str) -> None: ...

    async def order_state(self, broker_order_id: str) -> ExchangeState | None: ...

    async def find_by_tag(self, tag: str) -> list[BrokerOrderRecord]: ...

    async def quote(self, instrument_id: str) -> Quote: ...

    async def net_position(self, instrument_id: str, product: Product) -> int: ...
