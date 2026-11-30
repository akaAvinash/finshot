"""A fake Kite Connect API for the order broker tests: an `httpx.MockTransport`
handler that keeps an order book and positions and answers the endpoints the
live Kite order broker calls, in the documented JSON shapes."""

from __future__ import annotations

import itertools
from collections.abc import Callable
from datetime import datetime
from typing import Any
from urllib.parse import parse_qs
from zoneinfo import ZoneInfo

import httpx

IST = ZoneInfo("Asia/Kolkata")


class FakeKite:
    def __init__(self, clock: Callable[[], datetime]) -> None:
        self.clock = clock
        self.ids = itertools.count(1)
        self.orders: dict[str, dict[str, Any]] = {}
        self.positions: dict[tuple[str, str], int] = {}
        self.quotes: dict[str, tuple[float, float]] = {}
        self.requests: list[tuple[str, str]] = []
        self.auth_headers: list[str] = []
        self.place_script: list[
            str
        ] = []  # reject | 429 | 500 | timeout | timeout_lost | no_id | no_fill
        self.error_status: int | None = None  # answers every request with this status

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handle)

    def _now(self) -> str:
        return self.clock().astimezone(IST).strftime("%Y-%m-%d %H:%M:%S")

    @staticmethod
    def _ok(data: Any) -> httpx.Response:
        return httpx.Response(200, json={"status": "success", "data": data})

    @staticmethod
    def _err(status: int, kind: str) -> httpx.Response:
        return httpx.Response(
            status, json={"status": "error", "message": "refused", "error_type": kind}
        )

    def handle(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        self.requests.append((request.method, path))
        self.auth_headers.append(request.headers.get("authorization", ""))
        if self.error_status:
            return self._err(self.error_status, "GeneralException")
        if request.method == "POST" and path == "/orders/regular":
            return self._place(parse_qs(request.content.decode()))
        if request.method == "DELETE" and path.startswith("/orders/regular/"):
            return self._cancel(path.rsplit("/", 1)[1])
        if request.method == "GET" and path == "/orders":
            return self._ok(list(self.orders.values()))
        if request.method == "GET" and path.startswith("/orders/"):
            row = self.orders.get(path.rsplit("/", 1)[1])
            return self._ok([row]) if row else self._err(400, "InputException")
        if request.method == "GET" and path == "/quote":
            return self._quote(request.url.params.get("i", ""))
        if request.method == "GET" and path == "/portfolio/positions":
            net = [
                {"exchange": "NSE", "tradingsymbol": sym, "product": prod, "quantity": qty}
                for (sym, prod), qty in self.positions.items()
            ]
            return self._ok({"net": net, "day": net})
        if request.method == "GET" and path == "/user/profile":
            return self._ok({"user_id": "AB1234"})
        return self._err(400, "InputException")

    def _place(self, form: dict[str, list[str]]) -> httpx.Response:
        behaviour = self.place_script.pop(0) if self.place_script else "ok"
        if behaviour == "reject":
            return self._err(400, "OrderException")
        if behaviour == "429":
            return self._err(429, "NetworkException")
        if behaviour == "500":
            return self._err(500, "GeneralException")
        if behaviour == "timeout_lost":
            raise httpx.ReadTimeout("timeout")
        one = {k: v[0] for k, v in form.items()}
        order_id = f"2611{next(self.ids):08d}"
        symbol, side, qty = one["tradingsymbol"], one["transaction_type"], int(one["quantity"])
        bid, ask = self.quotes.get(f"NSE:{symbol}", (0.0, 0.0))
        price = float(one["price"])
        marketable = (side == "BUY" and ask and price >= ask) or (
            side == "SELL" and bid and price <= bid
        )
        filled = qty if marketable and behaviour != "no_fill" else 0
        status = "COMPLETE" if filled else ("CANCELLED" if one["validity"] == "IOC" else "OPEN")
        fill_price = ask if side == "BUY" else bid
        self.orders[order_id] = {
            "order_id": order_id,
            "exchange": "NSE",
            "tradingsymbol": symbol,
            "transaction_type": side,
            "product": one["product"],
            "validity": one["validity"],
            "order_type": one["order_type"],
            "quantity": qty,
            "price": price,
            "tag": one.get("tag"),
            "status": status,
            "filled_quantity": filled,
            "average_price": fill_price if filled else 0,
            "order_timestamp": self._now(),
        }
        if filled:
            key = (symbol, one["product"])
            self.positions[key] = self.positions.get(key, 0) + (
                filled if side == "BUY" else -filled
            )
        if behaviour == "timeout":
            raise httpx.ReadTimeout("timeout")  # the order exists, the reply never arrives
        if behaviour == "no_id":
            return self._ok({})
        return self._ok({"order_id": order_id})

    def _cancel(self, order_id: str) -> httpx.Response:
        row = self.orders.get(order_id)
        if row is None or row["status"] != "OPEN":
            return self._err(400, "InputException")
        row["status"] = "CANCELLED"
        return self._ok({"order_id": order_id})

    def _quote(self, key: str) -> httpx.Response:
        if key not in self.quotes:
            return self._ok({})
        bid, ask = self.quotes[key]
        return self._ok(
            {
                key: {
                    "timestamp": self._now(),
                    "depth": {
                        "buy": [{"price": bid, "quantity": 100, "orders": 3}],
                        "sell": [{"price": ask, "quantity": 100, "orders": 3}],
                    },
                }
            }
        )
