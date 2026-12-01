"""The Zerodha Kite Connect order broker for live orders.

It implements the `OrderBroker` protocol, so the live order service, its gates,
the database writes and the timings are exactly the code the simulated broker
exercises. It is only built when LIVE_BROKER=kite and a second, separate
acknowledgement flag are set (see `Settings`), and it is refused in tests unless
an `httpx.MockTransport` is injected.

Speed: one `httpx.AsyncClient` is kept for the life of the process so each call
reuses an open TLS connection; `keep_warm` sends a cheap request every few
seconds so the connection is never cold when an order goes out.

Safety:

* Only a definite refusal by Kite (HTTP 400/403/429 with a JSON error body)
  raises `BrokerRejected`. Everything else that leaves the outcome unclear
  (timeouts, dropped connections, 5xx, a reply without an order id) raises
  `BrokerUnknown`: the caller records an unknown outcome and never resends.
* Orders are always `regular` variety, `LIMIT`, with a tag the service chose.
  There is no market order, no modify and no other variety in this class.
* The access token is read from the server-side token file on each call (it is
  replaced daily) and is never logged or put in an error message.

Field names follow Kite Connect v3 as documented at kite.trade/docs/connect/v3.
The read paths (quote, positions, order book) are verified against the real API
in staging before any order is sent; the write paths are covered by mock-transport
tests only."""

from __future__ import annotations

import asyncio
import contextlib
import csv
import io
import time
from collections.abc import Callable
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import httpx
import structlog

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

logger = structlog.get_logger(__name__)

API_ROOT = "https://api.kite.trade"
IST = ZoneInfo("Asia/Kolkata")
_DEFINITE_REFUSALS = frozenset({400, 403, 429})
_PAISE = Decimal(100)
READ_INTERVAL_SECONDS = 0.15  # about 6 reads a second, under Kite's 10
QUOTE_INTERVAL_SECONDS = 1.05  # Kite allows one quote request a second
RATE_LIMIT_COOLDOWN_SECONDS = 1.0
ACCOUNT_CHECK_MAX_AGE_SECONDS = 30.0  # keep-warm checks the account every 10 s
TICK_TABLE_MAX_AGE_SECONDS = 6 * 3600.0  # the instrument dump changes once a day
TICK_TABLE_RETRY_SECONDS = 60.0
TICK_DOWNLOAD_DEADLINE_SECONDS = 5.0


class _Refused(BrokerRejected):
    """Kite answered with a 4xx error body. Carries the HTTP status."""

    def __init__(self, status_code: int) -> None:
        super().__init__(f"kite refused ({status_code})")
        self.status_code = status_code


class _NotSent(BrokerRejected):
    """Nothing was sent (no usable token), so no order exists."""


def _paise(value: Any) -> int:
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError):
        raise BrokerUnknown("bad number") from None
    if not number.is_finite() or number < 0:
        raise BrokerUnknown("bad number")
    return int((number * _PAISE).quantize(Decimal(1), rounding=ROUND_HALF_UP))


def _rupees(paise: int) -> str:
    return format((Decimal(paise) / _PAISE).quantize(Decimal("0.01")), "f")


def _ist_time(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=IST)
    try:
        return datetime.strptime(str(value), "%Y-%m-%d %H:%M:%S").replace(tzinfo=IST)
    except ValueError:
        return None


def _status(raw: Any) -> str:
    text = str(raw or "").upper()
    if text == "COMPLETE":
        return "complete"
    if text == "CANCELLED":
        return "cancelled"
    if text == "REJECTED":
        return "rejected"
    return "open"  # OPEN, TRIGGER PENDING, VALIDATION PENDING and the other pending states


def _tradingsymbol(instrument_id: str) -> tuple[str, str]:
    exchange, _, symbol = instrument_id.partition(":")
    if exchange != "NSE" or not symbol or not symbol.replace("-", "").replace("&", "").isalnum():
        raise BrokerRejected("unsupported instrument")
    return exchange, symbol


class KiteOrderBroker:
    def __init__(
        self,
        *,
        api_key: str,
        token_file: str,
        clock: Callable[[], datetime],
        transport: httpx.AsyncBaseTransport | None = None,
        timeout_seconds: float = 3.0,
        read_interval_seconds: float = READ_INTERVAL_SECONDS,
        quote_interval_seconds: float = QUOTE_INTERVAL_SECONDS,
        expected_user_id: str | None = None,
    ) -> None:
        self._api_key = api_key
        # When set, orders are sent only while a recent /user/profile check showed the
        # token belongs to this Kite user (so a wrong account's token is never used).
        self._expected_user_id = expected_user_id
        self._account_ok_at: float | None = None
        self._verified_token: str | None = None
        self._account_wrong = False
        self._token_file = Path(token_file)
        self._clock = clock
        self._http = httpx.AsyncClient(
            base_url=API_ROOT,
            transport=transport,
            timeout=httpx.Timeout(timeout_seconds, connect=2.0),
            limits=httpx.Limits(
                max_connections=8, max_keepalive_connections=4, keepalive_expiry=60
            ),
        )
        self._keep_warm_task: asyncio.Task[None] | None = None
        # Kite allows 10 reads a second and 1 quote a second. Reads are spaced so the
        # probe's polling stays under that, and a 429 pauses reads for a while. Orders
        # and cancels are never delayed by this.
        self._read_interval = read_interval_seconds
        self._quote_interval = quote_interval_seconds
        self._pace_lock = asyncio.Lock()
        self._next_read = 0.0
        self._next_quote = 0.0
        self._cooldown_until = 0.0
        # Tick size per trading symbol, in paise, from Kite's NSE instrument dump. Read
        # only by the keep-warm loop; tick_paise() is a plain lookup so an order never
        # waits for a download.
        self._ticks: dict[str, int] = {}
        self._ticks_loaded_at: float | None = None
        self._ticks_tried_at: float | None = None

    # --- lifecycle -----------------------------------------------------------
    def start_keep_warm(self, interval_seconds: float = 10.0) -> None:
        if self._keep_warm_task is None:
            self._keep_warm_task = asyncio.create_task(self._keep_warm(interval_seconds))

    async def aclose(self) -> None:
        task, self._keep_warm_task = self._keep_warm_task, None
        if task is not None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        await self._http.aclose()

    async def _keep_warm(self, interval_seconds: float) -> None:
        while True:
            with contextlib.suppress(Exception):
                await self.verify_account()
            # Own deadline: a slow instrument download must not hold up the next
            # account check (orders fail closed when the check goes stale).
            with contextlib.suppress(Exception):
                await asyncio.wait_for(self.refresh_ticks(), TICK_DOWNLOAD_DEADLINE_SECONDS)
            await asyncio.sleep(interval_seconds)

    def tick_paise(self, instrument_id: str) -> int | None:
        """The instrument's tick size in paise from the last instrument dump, or None
        when it is unknown (not downloaded yet, or not in the dump)."""
        _, _, symbol = instrument_id.partition(":")
        return self._ticks.get(symbol)

    async def refresh_ticks(self) -> None:
        """Download the NSE instrument dump when the table is missing or old. A failed
        attempt is retried after a minute; the old table stays in use meanwhile."""
        now = time.monotonic()
        if self._ticks_loaded_at is not None and now - self._ticks_loaded_at < (
            TICK_TABLE_MAX_AGE_SECONDS
        ):
            return
        if self._ticks_tried_at is not None and now - self._ticks_tried_at < (
            TICK_TABLE_RETRY_SECONDS
        ):
            return
        self._ticks_tried_at = now
        response = await self._request("GET", "/instruments/NSE")
        if response.status_code == 429:
            self._cooldown_until = time.monotonic() + RATE_LIMIT_COOLDOWN_SECONDS
        if response.status_code != 200:
            raise BrokerUnknown(f"kite http {response.status_code}")
        table: dict[str, int] = {}
        for row in csv.DictReader(io.StringIO(response.text)):
            symbol = (row.get("tradingsymbol") or "").strip()
            try:
                tick = _paise(row.get("tick_size"))
            except BrokerUnknown:
                continue
            if symbol and tick > 0:
                table[symbol] = tick
        if table:
            self._ticks = table
            self._ticks_loaded_at = time.monotonic()

    async def verify_account(self) -> str | None:
        """Read /user/profile; remember whether it is the expected Kite user. Returns the
        user id (None when unreadable). A wrong id blocks orders until a later check
        shows the right one."""
        token = self._read_token()  # the check and the later order use this exact token
        body = await self._send("GET", "/user/profile", token=token)
        data = body.get("data") if isinstance(body, dict) else None
        user_id = data.get("user_id") if isinstance(data, dict) else None
        if not isinstance(user_id, str) or not user_id:
            return None
        if self._expected_user_id is None:
            return user_id
        if user_id == self._expected_user_id:
            self._account_wrong = False
            self._account_ok_at = time.monotonic()
            self._verified_token = token
        else:
            self._account_wrong = True
            self._account_ok_at = None
            self._verified_token = None
        return user_id

    def _require_account(self, token: str) -> None:
        if self._expected_user_id is None:
            return
        fresh = (
            self._account_ok_at is not None
            and time.monotonic() - self._account_ok_at <= ACCOUNT_CHECK_MAX_AGE_SECONDS
        )
        if self._account_wrong or not fresh or token != self._verified_token:
            raise BrokerRejected("the Kite account is not verified")

    # --- OrderBroker ---------------------------------------------------------
    async def place(self, order: BrokerOrder) -> Placed:
        if order.product != "MIS" or order.validity != "IOC":
            raise BrokerRejected("the Kite adapter sends MIS IOC orders only")
        exchange, symbol = _tradingsymbol(order.instrument_id)
        try:
            token = self._read_token()
        except _NotSent:
            raise BrokerRejected("no usable access token") from None
        self._require_account(token)
        form = {
            "exchange": exchange,
            "tradingsymbol": symbol,
            "transaction_type": order.side,
            "order_type": "LIMIT",
            "quantity": str(order.quantity),
            "price": _rupees(order.limit_price_paise),
            "product": order.product,
            "validity": order.validity,
            "tag": order.tag,
        }
        body = await self._send(
            "POST", "/orders/regular", data=form, definite_on_4xx=True, token=token
        )
        order_id = (body.get("data") or {}).get("order_id") if isinstance(body, dict) else None
        if not isinstance(order_id, str) or not order_id:
            raise BrokerUnknown("no usable order id")
        return Placed(broker_order_id=order_id)

    async def cancel(self, broker_order_id: str) -> None:
        await self._send("DELETE", f"/orders/regular/{broker_order_id}", definite_on_4xx=True)

    async def order_state(self, broker_order_id: str) -> ExchangeState | None:
        try:
            body = await self._send("GET", f"/orders/{broker_order_id}", definite_on_4xx=True)
        except _Refused as exc:
            if exc.status_code == 400:
                return None  # Kite answers 400 for an order id it does not know
            raise BrokerUnknown(f"kite http {exc.status_code}") from None
        except _NotSent:
            raise BrokerUnknown("no usable token") from None
        history = body.get("data") if isinstance(body, dict) else None
        if not isinstance(history, list) or not history:
            raise BrokerUnknown("bad order history")
        return self._state(history[-1])

    async def find_by_tag(self, tag: str) -> list[BrokerOrderRecord]:
        body = await self._send("GET", "/orders")
        rows = body.get("data") if isinstance(body, dict) else None
        if not isinstance(rows, list):
            raise BrokerUnknown("bad order book")
        records: list[BrokerOrderRecord] = []
        for row in rows:
            tags = row.get("tags") or []
            if row.get("tag") != tag and tag not in tags:
                continue
            records.append(self._record(row))
        return records

    async def quote(self, instrument_id: str) -> Quote:
        exchange, symbol = _tradingsymbol(instrument_id)
        key = f"{exchange}:{symbol}"
        body = await self._send("GET", "/quote", params={"i": key})
        data = (body.get("data") or {}).get(key) if isinstance(body, dict) else None
        if not isinstance(data, dict):
            raise BrokerUnknown("no quote")
        depth = data.get("depth") or {}
        try:
            bid = _paise(depth["buy"][0]["price"])
            ask = _paise(depth["sell"][0]["price"])
        except (KeyError, IndexError, TypeError):
            raise BrokerUnknown("no depth") from None
        if bid <= 0 or ask <= 0 or bid > ask:
            raise BrokerUnknown("unusable quote")
        as_of = _ist_time(data.get("timestamp")) or _ist_time(data.get("last_trade_time"))
        if as_of is None:
            raise BrokerUnknown("no quote time")
        return Quote(bid_paise=bid, ask_paise=ask, as_of=as_of)

    async def net_position(self, instrument_id: str, product: Product) -> int:
        exchange, symbol = _tradingsymbol(instrument_id)
        body = await self._send("GET", "/portfolio/positions")
        net = (body.get("data") or {}).get("net") if isinstance(body, dict) else None
        if not isinstance(net, list):
            raise BrokerUnknown("bad positions")
        total = 0
        for row in net:
            if (
                row.get("exchange") == exchange
                and row.get("tradingsymbol") == symbol
                and row.get("product") == product
            ):
                quantity = row.get("quantity")
                if isinstance(quantity, bool) or not isinstance(quantity, int):
                    raise BrokerUnknown("bad position quantity")
                total += quantity
        return total

    # --- mapping -------------------------------------------------------------
    def _state(self, row: dict[str, Any]) -> ExchangeState:
        order_id = str(row.get("order_id") or "")
        if not order_id:
            raise BrokerUnknown("bad order")
        filled = row.get("filled_quantity")
        if isinstance(filled, bool) or not isinstance(filled, int) or filled < 0:
            raise BrokerUnknown("bad filled quantity")
        average = row.get("average_price")
        updated = (
            _ist_time(row.get("exchange_update_timestamp"))
            or _ist_time(row.get("exchange_timestamp"))
            or _ist_time(row.get("order_timestamp"))
            or self._clock()
        )
        return ExchangeState(
            broker_order_id=order_id,
            status=_status(row.get("status")),  # type: ignore[arg-type]
            filled_quantity=filled,
            average_price_paise=_paise(average) if filled and average else None,
            updated_at=updated,
        )

    def _record(self, row: dict[str, Any]) -> BrokerOrderRecord:
        state = self._state(row)
        side = row.get("transaction_type")
        product = row.get("product")
        if side not in ("BUY", "SELL") or product not in ("CNC", "MIS"):
            raise BrokerUnknown("bad order row")
        quantity = row.get("quantity")
        if isinstance(quantity, bool) or not isinstance(quantity, int):
            raise BrokerUnknown("bad order quantity")
        return BrokerOrderRecord(
            broker_order_id=state.broker_order_id,
            tag=str(row.get("tag") or ""),
            instrument_id=f"{row.get('exchange')}:{row.get('tradingsymbol')}",
            side=side,
            quantity=quantity,
            limit_price_paise=_paise(row.get("price") or 0),
            product=product,
            placed_at=_ist_time(row.get("order_timestamp")) or state.updated_at,
            state=state,
        )

    # --- transport -----------------------------------------------------------
    def _read_token(self) -> str:
        try:
            token = self._token_file.read_text().strip()
        except OSError:
            raise _NotSent("access token file unreadable") from None
        if not token:
            raise _NotSent("access token file empty")
        return token

    def _headers(self, token: str | None = None) -> dict[str, str]:
        token = token if token is not None else self._read_token()
        return {"X-Kite-Version": "3", "Authorization": f"token {self._api_key}:{token}"}

    async def _send(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, str] | None = None,
        data: dict[str, str] | None = None,
        definite_on_4xx: bool = False,
        token: str | None = None,
    ) -> dict[str, Any]:
        """One request. Reads never produce a definite refusal; for writes and
        order lookups a 4xx JSON error means Kite did not take the request."""
        try:
            response = await self._request(method, path, params=params, data=data, token=token)
        except (httpx.HTTPError, OSError):
            raise BrokerUnknown("transport error") from None
        if response.status_code == 429:
            self._cooldown_until = time.monotonic() + RATE_LIMIT_COOLDOWN_SECONDS
        if response.status_code in _DEFINITE_REFUSALS and definite_on_4xx:
            # A refusal is definite only with Kite's own JSON error body. An HTML page
            # from a proxy, or a body that does not parse, leaves the outcome unclear.
            try:
                error = response.json()
            except ValueError:
                error = None
            if not isinstance(error, dict) or error.get("status") != "error":
                raise BrokerUnknown(f"kite http {response.status_code} without error body")
            logger.warning("kite_order_refused", status=response.status_code, method=method)
            raise _Refused(response.status_code)
        if response.status_code != 200:
            logger.warning("kite_order_http", status=response.status_code, method=method)
            raise BrokerUnknown(f"kite http {response.status_code}")
        try:
            body = response.json()
        except ValueError:
            raise BrokerUnknown("malformed reply") from None
        if not isinstance(body, dict) or body.get("status") != "success":
            raise BrokerUnknown("unexpected reply")
        return body

    async def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, str] | None = None,
        data: dict[str, str] | None = None,
        token: str | None = None,
    ) -> httpx.Response:
        if token is None and self._expected_user_id is not None:
            # Cancels, lookups and position reads must use the token that was checked
            # as the expected Kite user too, not whatever is on disk now.
            current = self._read_token()
            if self._account_wrong or current != self._verified_token:
                raise _NotSent("the Kite account is not verified")
            token = current
        headers = self._headers(token)
        if method == "GET":
            await self._pace(path)
        return await self._http.request(method, path, params=params, data=data, headers=headers)

    async def _pace(self, path: str) -> None:
        """Space reads (and quotes more widely) and honour a recent 429, including one
        that arrives while this read is waiting."""
        async with self._pace_lock:
            while True:
                now = time.monotonic()
                gate = max(self._next_read, self._cooldown_until)
                if path == "/quote":
                    gate = max(gate, self._next_quote)
                if gate <= now:
                    break
                await asyncio.sleep(gate - now)
            self._next_read = now + self._read_interval
            if path == "/quote":
                self._next_quote = now + self._quote_interval
