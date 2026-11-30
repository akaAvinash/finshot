"""Conformance suite: every BrokerAdapter must give the same normalized read
semantics, honour capability grants and expose no write path. Run against two
deliberately different adapters: the in-memory demo and the Kite adapter on a
mocked HTTP transport."""

from __future__ import annotations

import inspect
import re
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest

from app.brokers.adapter import BrokerAdapter, DemoBrokerAdapter, PortfolioData
from app.brokers.kite import KiteBrokerAdapter
from tests.unit.test_kite_broker_adapter import FULL

NOW = datetime(2026, 12, 2, 4, 0, tzinfo=UTC)
DECIMAL = re.compile(r"^-?[0-9]{1,15}(\.[0-9]{1,6})?$")
WRITE_WORDS = ("place", "cancel", "modify", "submit", "order_write", "buy", "sell")


def demo(tmp_path: Path) -> tuple[BrokerAdapter, str]:
    return DemoBrokerAdapter(), "•••• 4821"


def kite(tmp_path: Path) -> tuple[BrokerAdapter, str]:
    token = tmp_path / "token"
    token.write_text("tok")

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method != "GET":
            return httpx.Response(405, json={})
        body = FULL.get((request.method, request.url.path))
        return httpx.Response(200 if body is not None else 404, json={"data": body})

    adapter = KiteBrokerAdapter(
        api_key="k",
        api_secret="s",
        token_file=str(token),
        owner_user_id=uuid.UUID(int=1),
        client_factory=lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )
    return adapter, "AB1234"


FACTORIES: list[Callable[[Path], tuple[BrokerAdapter, str]]] = [demo, kite]


@pytest.fixture(params=FACTORIES, ids=["demo", "kite"])
def subject(request: pytest.FixtureRequest, tmp_path: Path) -> tuple[BrokerAdapter, str]:
    return request.param(tmp_path)


def _numbers(value: object) -> list[str]:
    if isinstance(value, dict):
        return [n for v in value.values() for n in _numbers(v)]
    if isinstance(value, list):
        return [n for v in value for n in _numbers(v)]
    return []


async def test_registry_lists_read_capabilities_only(subject: tuple[BrokerAdapter, str]) -> None:
    adapter, _ = subject
    specs = adapter.providers()
    assert specs and all(s.max_connections >= 1 for s in specs)
    allowed = {"profile_read", "holdings_read", "positions_read", "orders_read", "funds_read"}
    assert all(set(s.capabilities) <= allowed for s in specs)


async def test_ungranted_sections_are_none(subject: tuple[BrokerAdapter, str]) -> None:
    adapter, ref = subject
    provider = adapter.providers()[0].id
    data = await adapter.fetch_portfolio(provider, ref, ["holdings_read"], NOW)
    assert isinstance(data, PortfolioData) and data.account_ref == ref
    assert data.holdings is not None
    assert data.positions is None and data.orders is None and data.funds is None


async def test_amounts_are_contract_decimal_strings(subject: tuple[BrokerAdapter, str]) -> None:
    adapter, ref = subject
    spec = adapter.providers()[0]
    data = await adapter.fetch_portfolio(spec.id, ref, spec.capabilities, NOW)
    for rows in (data.holdings, data.positions):
        for row in rows or []:
            for key in ("quantity", "averagePrice"):
                assert DECIMAL.match(row[key])
    if data.funds:
        assert all(DECIMAL.match(v) for v in data.funds.values())


async def test_instrument_refs_have_the_same_shape(subject: tuple[BrokerAdapter, str]) -> None:
    adapter, ref = subject
    spec = adapter.providers()[0]
    data = await adapter.fetch_portfolio(spec.id, ref, spec.capabilities, NOW)
    for row in [*(data.holdings or []), *(data.positions or []), *(data.orders or [])]:
        assert set(row["instrument"]) == {"instrumentId", "providerSymbol"}


def test_no_write_methods_exist(subject: tuple[BrokerAdapter, str]) -> None:
    adapter, _ = subject
    names = [n for n, _ in inspect.getmembers(adapter, inspect.ismethod)]
    assert not [n for n in names if any(w in n.lower() for w in WRITE_WORDS)]


async def test_unknown_provider_is_rejected(subject: tuple[BrokerAdapter, str]) -> None:
    adapter, ref = subject
    with pytest.raises(Exception) as caught:
        await adapter.fetch_portfolio("nope", ref, ["holdings_read"], NOW)
    assert type(caught.value).__name__.startswith("Broker") or isinstance(caught.value, KeyError)


async def test_revoke_never_raises_for_a_known_account(subject: tuple[BrokerAdapter, str]) -> None:
    adapter, ref = subject
    await adapter.revoke(adapter.providers()[0].id, ref)


async def test_check_passes_for_a_live_authorization(subject: tuple[BrokerAdapter, str]) -> None:
    adapter, ref = subject
    await adapter.check(adapter.providers()[0].id, ref)
