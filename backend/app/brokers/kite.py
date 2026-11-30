"""Zerodha Kite Connect broker adapter. Read-only by construction.

Owner-only pilot design (see docs/BROKER_DAY1_STATUS.md, TRAD-13):

* The adapter has no order methods; a unit test enforces it. It calls only
  GET endpoints for profile, holdings, positions, orders and margins, and the
  one POST that exchanges a login `request_token` for an access token.
* The daily access token lives in the server-side file named by
  KITE_ACCESS_TOKEN_FILE (mode 0600), the same file the market stream reads.
  Nothing secret is stored in the database, sent to a client or logged.
* The connection's `account_ref` is Kite's permanent `user_id`. Every sync
  re-reads the profile and refuses to return data if the token belongs to a
  different account, so a swapped token can never leak into another
  connection.
* `revoke` does not call Kite's DELETE /session/token: the token is shared
  with the market stream and expires at about 06:00 IST anyway.

Not wired into the app yet: the contract fixes `source: demo` and
`environment: DEMO`, so exposing real data needs a separate contract PR."""

from __future__ import annotations

import hashlib
import re
import uuid
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

import httpx
import structlog

from app.brokers.adapter import (
    AccountData,
    AccountGrant,
    BrokerAuthInvalidError,
    BrokerAuthorizationFailedError,
    BrokerCapabilityUnsupportedError,
    BrokerId,
    BrokerMalformedResponseError,
    BrokerRateLimitedError,
    BrokerUnavailableError,
    Capability,
    PortfolioData,
    ProviderSpec,
)
from app.market.stream.kite import API_ROOT, KITE_SYMBOLS
from app.market.stream.kite_session import write_token_file
from app.market.stream.ticks import IST

logger = structlog.get_logger(__name__)

LOGIN_URL = "https://kite.zerodha.com/connect/login"
KITE_CAPABILITIES: tuple[Capability, ...] = (
    "profile_read",
    "holdings_read",
    "positions_read",
    "orders_read",
    "funds_read",
)
_DECIMAL = re.compile(r"-?[0-9]{1,15}(\.[0-9]{1,6})?")
_BY_SYMBOL = {symbol: instrument for instrument, symbol in KITE_SYMBOLS.items()}
_ORDER_TYPES = {"MARKET": "market", "LIMIT": "limit", "SL-M": "stop", "SL": "stop_limit"}
_OPEN_STATUSES = {
    "OPEN",
    "TRIGGER PENDING",
    "PUT ORDER REQ RECEIVED",
    "VALIDATION PENDING",
    "MODIFY VALIDATION PENDING",
    "MODIFY PENDING",
    "AMO REQ RECEIVED",
}


def decimal_string(value: Any) -> str:
    """A contract `DecimalString`: at most six decimals, no exponent."""
    if isinstance(value, bool):
        raise BrokerMalformedResponseError("bad number")
    try:
        number = Decimal(str(value))
        if not number.is_finite():
            raise BrokerMalformedResponseError("bad number")
        number = number.quantize(Decimal("0.000001"))
    except (InvalidOperation, ValueError):
        raise BrokerMalformedResponseError("bad number") from None
    text = format(number, "f")
    text = text.rstrip("0").rstrip(".") if "." in text else text
    text = "0" if text in {"-0", ""} else text
    if not _DECIMAL.fullmatch(text):
        raise BrokerMalformedResponseError("number out of range")
    return text


def next_expiry(now: datetime) -> datetime:
    """Kite tokens end at about 06:00 IST."""
    local = now.astimezone(IST)
    expiry = local.replace(hour=6, minute=0, second=0, microsecond=0)
    if expiry <= local:
        expiry += timedelta(days=1)
    return expiry.astimezone(UTC)


def mask(user_id: str) -> str:
    """The contract's display mask is four digits; Kite ids are alphanumeric."""
    tail = user_id[-4:]
    if len(tail) == 4 and tail.isdigit():
        return f"•••• {tail}"
    return f"•••• {int(hashlib.sha256(user_id.encode()).hexdigest(), 16) % 10000:04d}"


def instrument_ref(item: Mapping[str, Any]) -> dict[str, Any]:
    symbol = str(item.get("tradingsymbol") or "")
    if not symbol:
        raise BrokerMalformedResponseError("missing symbol")
    exchange = str(item.get("exchange") or "NSE")
    return {
        "instrumentId": _BY_SYMBOL.get(symbol) if exchange == "NSE" else None,
        "providerSymbol": f"{exchange}:{symbol}"[:64],
    }


def map_holding(item: Mapping[str, Any]) -> dict[str, Any]:
    last = item.get("last_price")
    return {
        "instrument": instrument_ref(item),
        "quantity": decimal_string(item.get("quantity", 0)),
        "averagePrice": decimal_string(item.get("average_price", 0)),
        "lastPrice": decimal_string(last) if last not in (None, 0, "0") else None,
    }


def map_position(item: Mapping[str, Any]) -> dict[str, Any]:
    product = {"MIS": "intraday", "CNC": "delivery"}.get(str(item.get("product")), "other")
    unrealised = item.get("unrealised")
    if unrealised is None:
        unrealised = item.get("pnl", 0)
    return {
        "instrument": instrument_ref(item),
        "product": product,
        "quantity": decimal_string(item.get("quantity", 0)),
        "averagePrice": decimal_string(item.get("average_price", 0)),
        "realisedPnl": decimal_string(item.get("realised", 0)),
        "unrealisedPnl": decimal_string(unrealised),
    }


def map_order(item: Mapping[str, Any]) -> dict[str, Any]:
    status = str(item.get("status") or "").upper()
    mapped = (
        "filled"
        if status == "COMPLETE"
        else "cancelled"
        if status == "CANCELLED"
        else "rejected"
        if status == "REJECTED"
        else "open"
        if status in _OPEN_STATUSES
        else "other"
    )
    side = {"BUY": "buy", "SELL": "sell"}.get(str(item.get("transaction_type")))
    order_id = str(item.get("order_id") or "")
    if side is None or not order_id:
        raise BrokerMalformedResponseError("bad order")
    price = item.get("price")
    try:
        placed = datetime.strptime(str(item.get("order_timestamp")), "%Y-%m-%d %H:%M:%S")
    except ValueError:
        raise BrokerMalformedResponseError("bad order time") from None
    return {
        "providerOrderId": order_id[:64],
        "instrument": instrument_ref(item),
        "side": side,
        "orderType": _ORDER_TYPES.get(str(item.get("order_type")), "other"),
        "quantity": decimal_string(item.get("quantity", 0)),
        "filledQuantity": decimal_string(item.get("filled_quantity", 0)),
        "price": decimal_string(price) if price not in (None, 0, "0") else None,
        "status": mapped,
        "placedAt": placed.replace(tzinfo=IST).astimezone(UTC).isoformat().replace("+00:00", "Z"),
    }


def map_funds(data: Mapping[str, Any]) -> dict[str, Any]:
    try:
        available = Decimal(str(data["available"]["live_balance"]))
        used = Decimal(str(data["utilised"]["debits"]))
    except (KeyError, TypeError, InvalidOperation):
        raise BrokerMalformedResponseError("bad margins") from None
    return {
        "available": decimal_string(available),
        "used": decimal_string(used),
        "total": decimal_string(available + used),
    }


class KiteBrokerAdapter:
    """Read-only Zerodha adapter. Holds the API key and secret only in memory."""

    def __init__(
        self,
        *,
        api_key: str,
        api_secret: str,
        token_file: str,
        owner_user_id: uuid.UUID,
        client_factory: Callable[[], httpx.AsyncClient] | None = None,
    ) -> None:
        self._key = api_key
        self._secret = api_secret
        self._token_file = Path(token_file)
        self._owner = owner_user_id
        self._client_factory = client_factory or (lambda: httpx.AsyncClient(timeout=10.0))

    def providers(self) -> Sequence[ProviderSpec]:
        return (
            ProviderSpec(
                "zerodha",
                "Zerodha",
                KITE_CAPABILITIES,
                max_connections=1,
                environment="LIVE_READONLY",
                allowed_user_ids=frozenset({self._owner}),
            ),
        )

    def authorize_url(self, provider: str, state: str, callback_path: str) -> str:
        if provider != "zerodha":
            raise BrokerAuthorizationFailedError("unknown provider")
        # Kite hands `redirect_params` back untouched, so `state` returns to the callback.
        query = {"v": "3", "api_key": self._key, "redirect_params": urlencode({"state": state})}
        return f"{LOGIN_URL}?{urlencode(query)}"

    async def exchange(
        self, provider: str, params: Mapping[str, str], now: datetime
    ) -> AccountGrant:
        request_token = params.get("request_token", "").strip()
        if provider != "zerodha" or params.get("status") != "success" or not request_token:
            raise BrokerAuthorizationFailedError("the login was not completed")
        checksum = hashlib.sha256(f"{self._key}{request_token}{self._secret}".encode()).hexdigest()
        body = _mapping(
            await self._request(
                "POST",
                "/session/token",
                data={"api_key": self._key, "request_token": request_token, "checksum": checksum},
                token=None,
                login=True,
            )
        )
        try:
            token = body["access_token"]
            user_id = str(body["user_id"])
        except (KeyError, TypeError):
            raise BrokerMalformedResponseError("bad session") from None
        if not isinstance(token, str) or not token or not user_id:
            raise BrokerMalformedResponseError("bad session")
        # Not written yet: the service publishes it only after it accepts the
        # account, so a rejected reconnect leaves the current token in place.
        return AccountGrant(
            masked_account_id=mask(user_id),
            scopes=KITE_CAPABILITIES,
            expires_at=next_expiry(now),
            account_ref=user_id,
            credential=token,
        )

    async def publish(self, provider: str, grant: AccountGrant) -> None:
        if provider != "zerodha" or not grant.credential:
            raise BrokerMalformedResponseError("nothing to publish")
        write_token_file(self._token_file, grant.credential)

    async def fetch_portfolio(
        self,
        provider: str,
        account_ref: str,
        capabilities: Sequence[Capability],
        now: datetime,
    ) -> PortfolioData:
        if provider != "zerodha":
            raise BrokerCapabilityUnsupportedError("unknown provider")
        # One token for the whole fetch: a login that replaces the file midway
        # cannot mix another account's sections into this one.
        token = self._token()
        profile = _mapping(await self._request("GET", "/user/profile", token=token))
        if _profile_user(profile) != account_ref:
            # The shared token now belongs to another account.
            raise BrokerAuthInvalidError("account mismatch")
        holdings = positions = orders = funds = None
        if "holdings_read" in capabilities:
            holdings = [map_holding(i) for i in await self._list("/portfolio/holdings", token)]
        if "positions_read" in capabilities:
            body = _mapping(await self._request("GET", "/portfolio/positions", token=token))
            positions = [map_position(i) for i in _items(body.get("net"))]
        if "orders_read" in capabilities:
            orders = [map_order(i) for i in await self._list("/orders", token)]
        if "funds_read" in capabilities:
            funds = map_funds(
                _mapping(await self._request("GET", "/user/margins/equity", token=token))
            )
        return PortfolioData(
            account_ref=account_ref,
            holdings=holdings,
            positions=positions,
            orders=orders,
            funds=funds,
        )

    async def revoke(self, provider: str, account_ref: str) -> None:
        return None

    async def check(self, provider: str, account_ref: str) -> None:
        if provider != "zerodha":
            raise BrokerCapabilityUnsupportedError("unknown provider")
        profile = _mapping(await self._request("GET", "/user/profile", token=self._token()))
        if _profile_user(profile) != account_ref:
            raise BrokerAuthInvalidError("account mismatch")

    async def authorize(self, provider: BrokerId, now: datetime) -> AccountGrant:
        raise BrokerCapabilityUnsupportedError("the one-step demo flow does not exist here")

    async def fetch_account(self, provider: BrokerId, masked_account_id: str) -> AccountData:
        raise BrokerCapabilityUnsupportedError("the one-step demo flow does not exist here")

    async def _list(self, path: str, token: str) -> list[Mapping[str, Any]]:
        return _items(await self._request("GET", path, token=token))

    def _token(self) -> str:
        try:
            token = self._token_file.read_text().strip()
        except OSError:
            raise BrokerAuthInvalidError("no access token") from None
        if not token:
            raise BrokerAuthInvalidError("no access token")
        return token

    async def _request(
        self,
        method: str,
        path: str,
        *,
        data: Mapping[str, str] | None = None,
        token: str | None,
        login: bool = False,
    ) -> Any:
        if method not in {"GET", "POST"} or (method == "POST" and path != "/session/token"):
            raise BrokerCapabilityUnsupportedError("read-only adapter")
        headers = {"X-Kite-Version": "3"}
        if token is not None:
            headers["Authorization"] = f"token {self._key}:{token}"
        try:
            async with self._client_factory() as client:
                response = await client.request(
                    method, f"{API_ROOT}{path}", headers=headers, data=data
                )
        except httpx.HTTPError as exc:
            logger.warning("kite_broker_http_error", error=type(exc).__name__)
            raise BrokerUnavailableError("kite unreachable") from None
        status = response.status_code
        if status != 200:
            logger.warning("kite_broker_http_status", status=status, path=path)
            if status == 429:
                raise BrokerRateLimitedError()
            if login and status in {400, 401, 403}:
                raise BrokerAuthorizationFailedError("kite refused the login")
            if status in {401, 403}:
                raise BrokerAuthInvalidError("token rejected")
            raise BrokerUnavailableError(f"kite status {status}")
        try:
            return response.json()["data"]
        except (ValueError, KeyError, TypeError):
            raise BrokerMalformedResponseError("bad body") from None


def _mapping(value: Any) -> Mapping[str, Any]:
    if not isinstance(value, dict):
        raise BrokerMalformedResponseError("bad object")
    return value


def _profile_user(profile: Mapping[str, Any]) -> str:
    """The account id of a profile. A profile without one is malformed, which
    must not read as another account having signed in."""
    user = profile.get("user_id")
    if not isinstance(user, str) or not user:
        raise BrokerMalformedResponseError("profile without a user id")
    return user


def _items(value: Any) -> list[Mapping[str, Any]]:
    if not isinstance(value, list) or not all(isinstance(i, dict) for i in value):
        raise BrokerMalformedResponseError("bad list")
    return value
