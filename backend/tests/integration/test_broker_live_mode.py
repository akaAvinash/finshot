# ruff: noqa: F811  (pytest fixtures imported from test_broker_connections)
"""Live (Kite) and demo broker connections side by side: each mode sees only
its own rows, credentials are stored only for accepted grants, and live mode
is owner-only with the legacy preview routes switched off."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Callable, Sequence
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.brokers.adapter import (
    AccountGrant,
    BrokerAuthInvalidError,
    BrokerMalformedResponseError,
    BrokerUnavailableError,
    ProviderSpec,
)
from tests.integration.test_broker_connections import (  # noqa: F401
    BASE,
    FlakyAdapter,
    action,
    callback,
    client,
    code,
    connect,
    contract,
    db,
    make_app,
    open_step_up,
    start,
    state_and_params,
    user,
)
from tests.integration.test_paper import check
from tests.support import Browser, FakeClock, db_rows

pytestmark = pytest.mark.integration


class SwitchableAdapter(FlakyAdapter):
    """Demo behaviour until `live` is set, then one owner-style live provider."""

    live = False
    live_account = "AB1234"

    def __init__(self) -> None:
        super().__init__()
        self.published: list[str] = []
        self.fail_publish = False
        self.token_ok = True
        self.checks = 0
        self.check_delay = 0.0

    def providers(self) -> Sequence[ProviderSpec]:
        if not self.live:
            return super().providers()
        return (
            ProviderSpec("zerodha", "Zerodha", ("holdings_read",), environment="LIVE_READONLY"),
        )

    async def exchange(self, provider: str, params: Any, now: datetime) -> AccountGrant:
        if not self.live:
            grant: AccountGrant = await super().exchange(provider, params, now)
            return grant
        return AccountGrant(
            masked_account_id="•••• 0042",
            scopes=("holdings_read",),
            expires_at=now + timedelta(hours=8),
            account_ref=self.live_account,
            credential=f"token-{self.live_account}",
        )

    async def check(self, provider: str, account_ref: str) -> None:
        self.checks += 1
        if self.check_delay:
            await asyncio.sleep(self.check_delay)
        if self.live and not self.token_ok:
            raise BrokerAuthInvalidError("the broker ended the token")

    async def publish(self, provider: str, grant: AccountGrant) -> None:
        if self.fail_publish:
            raise OSError("token file is read-only")
        if grant.credential:
            self.published.append(grant.credential)


@pytest.fixture
def adapter() -> SwitchableAdapter:
    return SwitchableAdapter()


def test_existing_demo_row_is_kept_hidden_and_not_counted(
    user: Browser,
    adapter: SwitchableAdapter,
    contract: Any,
) -> None:
    demo_id = connect(user, contract)
    demo_before = db_rows(db(), "SELECT * FROM broker_connections")
    assert len(demo_before) == 1 and demo_before[0]["account_ref"] == "•••• 4821"

    adapter.live = True
    snapshot = user.get(BASE).json()
    check(contract, "BrokerConnectionsSnapshot", snapshot)
    assert (snapshot["source"], snapshot["environment"]) == ("broker", "LIVE_READONLY")
    assert snapshot["connections"] == [] and snapshot["events"] == []
    assert user.get(f"{BASE}/{demo_id}/portfolio").status_code == 404
    assert action(user, demo_id, "sync").status_code == 404
    assert action(user, demo_id, "disconnect").status_code == 404

    # The owner can start a new live connection: the demo row is not counted.
    started = start(user, providerId="zerodha")
    assert started.status_code == 201, started.text
    state, params = state_and_params(started.json())
    done = callback(user, state, params)
    assert done.status_code == 200, done.text
    live = done.json()["snapshot"]
    check(contract, "BrokerConnectionsSnapshot", live)
    (conn,) = live["connections"]
    assert conn["connectionId"] != demo_id and conn["maskedAccountId"] == "•••• 0042"
    assert [e["connectionId"] for e in live["events"]] == [conn["connectionId"]]
    portfolio = user.get(f"{BASE}/{conn['connectionId']}/portfolio").json()
    check(contract, "BrokerPortfolio", portfolio)
    assert (portfolio["source"], portfolio["environment"]) == ("broker", "LIVE_READONLY")

    # The live row now counts: a second live connection hits the limit.
    again = start(user, providerId="zerodha")
    assert again.status_code == 409 and code(again) == "BROKER_CONNECTION_LIMIT"

    # The demo row is untouched.
    rows = {r["account_ref"]: r for r in db_rows(db(), "SELECT * FROM broker_connections")}
    assert set(rows) == {"•••• 4821", "AB1234"}
    assert str(rows["•••• 4821"]["id"]) == demo_id
    assert rows["•••• 4821"]["connected_at"] == demo_before[0]["connected_at"]
    assert uuid.UUID(demo_id)


def _live_connect(user: Browser, contract: Any, **body: Any) -> Any:
    started = start(user, **body)
    assert started.status_code == 201, started.text
    state, params = state_and_params(started.json())
    return callback(user, state, params)


def test_rejected_reconnect_publishes_no_credential(
    user: Browser,
    adapter: SwitchableAdapter,
    contract: Any,
) -> None:
    adapter.live = True
    done = _live_connect(user, contract, providerId="zerodha")
    assert done.status_code == 200, done.text
    connection_id = done.json()["connectionId"]
    assert adapter.published == ["token-AB1234"]

    # Reconnecting the same connection but logging into another account is
    # refused, and the other account's token is never stored.
    adapter.live_account = "ZZ9999"
    refused = _live_connect(user, contract, connectionId=connection_id)
    assert refused.status_code == 409, refused.text
    assert adapter.published == ["token-AB1234"]
    rows = db_rows(db(), "SELECT account_ref, environment FROM broker_connections")
    assert rows == [{"account_ref": "AB1234", "environment": "LIVE_READONLY"}]


def test_live_rows_are_hidden_again_in_demo_mode(
    user: Browser,
    adapter: SwitchableAdapter,
    contract: Any,
) -> None:
    adapter.live = True
    done = _live_connect(user, contract, providerId="zerodha")
    live_id = done.json()["connectionId"]

    adapter.live = False
    snapshot = user.get(BASE).json()
    check(contract, "BrokerConnectionsSnapshot", snapshot)
    assert snapshot["source"] == "demo" and snapshot["connections"] == []
    assert snapshot["events"] == []
    assert user.get(f"{BASE}/{live_id}/portfolio").status_code == 404
    assert action(user, live_id, "sync").status_code == 404
    rows = db_rows(db(), "SELECT environment FROM broker_connections")
    assert rows == [{"environment": "LIVE_READONLY"}]


def test_kite_mode_is_owner_only_and_legacy_preview_is_off(
    make_app: Callable[..., TestClient],
    clock: FakeClock,
    tmp_path: Path,
    contract: Any,
) -> None:
    client = make_app(
        broker_provider="kite",
        kite_api_key="k",
        kite_api_secret="s",
        kite_access_token_file=str(tmp_path / "token"),
        market_stream_owner_user_id=str(uuid.uuid4()),
    )
    other = Browser(client)
    other.login_ready()
    open_step_up(clock)

    # The deprecated one-step routes never see or delete rows in live mode.
    assert other.get("/api/v1/brokers/preview").status_code == 503

    snapshot = other.get(BASE).json()
    check(contract, "BrokerConnectionsSnapshot", snapshot)
    (provider,) = snapshot["providers"]
    assert provider["environment"] == "LIVE_READONLY" and provider["available"] is False
    refused = start(other, providerId="zerodha")
    assert refused.status_code == 400 and code(refused) == "BROKER_PROVIDER_UNAVAILABLE"


def test_failed_credential_publication_connects_nothing(
    user: Browser,
    adapter: SwitchableAdapter,
    contract: Any,
) -> None:
    adapter.live = True
    adapter.fail_publish = True
    refused = _live_connect(user, contract, providerId="zerodha")
    assert refused.status_code == 503, refused.text
    assert db_rows(db(), "SELECT id FROM broker_connections") == []
    assert db_rows(db(), "SELECT id FROM broker_events") == []
    assert db_rows(db(), "SELECT id FROM audit_events WHERE action LIKE 'broker.%'") == []
    snapshot = user.get(BASE).json()
    assert snapshot["connections"] == [] and snapshot["events"] == []

    # Once publication works again the same user can connect.
    adapter.fail_publish = False
    assert _live_connect(user, contract, providerId="zerodha").status_code == 200


def test_disconnected_live_history_stays_in_its_own_mode(
    user: Browser,
    adapter: SwitchableAdapter,
    contract: Any,
) -> None:
    adapter.live = True
    live_id = _live_connect(user, contract, providerId="zerodha").json()["connectionId"]
    assert action(user, live_id, "disconnect").status_code == 200
    assert db_rows(db(), "SELECT id FROM broker_connections") == []
    live_events = user.get(BASE).json()["events"]
    assert [e["action"] for e in live_events] == ["connect", "disconnect"]

    # After a mode switch, the deleted live connection's history is not shown.
    adapter.live = False
    demo = user.get(BASE).json()
    assert demo["source"] == "demo" and demo["events"] == []
    rows = db_rows(db(), "SELECT DISTINCT environment FROM broker_events")
    assert rows == [{"environment": "LIVE_READONLY"}]


def test_a_token_the_broker_ended_shows_the_connection_as_expired(
    user: Browser, adapter: SwitchableAdapter, contract: Any, clock: FakeClock
) -> None:
    adapter.live = True
    connection_id = _live_connect(user, contract, providerId="zerodha").json()["connectionId"]
    first = user.get(BASE).json()
    assert first["connections"][0]["status"] == "connected"
    assert adapter.checks == 1

    # Within a minute the provider is not asked again, even if it would refuse.
    adapter.token_ok = False
    assert user.get(BASE).json()["connections"][0]["status"] == "connected"
    assert adapter.checks == 1

    clock.advance(61)
    ended = user.get(BASE).json()
    check(contract, "BrokerConnectionsSnapshot", ended)
    (conn,) = ended["connections"]
    assert (conn["status"], conn["statusReason"]) == ("expired", "AUTH_INVALIDATED")
    assert [e["action"] for e in ended["events"]] == ["connect", "expire"]
    alerts = db_rows(db(), "SELECT kind FROM alerts WHERE kind = 'BROKER_CONNECTION_EXPIRED'")
    assert len(alerts) == 1

    # An expired connection is not checked again, and a sync is refused as expired.
    checks = adapter.checks
    clock.advance(61)
    user.get(BASE)
    assert adapter.checks == checks
    assert action(user, connection_id, "sync").status_code == 409


def test_a_provider_that_is_down_does_not_expire_the_connection(
    user: Browser, adapter: SwitchableAdapter, contract: Any, clock: FakeClock
) -> None:
    adapter.live = True
    _live_connect(user, contract, providerId="zerodha")
    user.get(BASE)

    async def down(provider: str, account_ref: str) -> None:
        raise BrokerUnavailableError("down")

    async def malformed(provider: str, account_ref: str) -> None:
        raise BrokerMalformedResponseError("profile without a user id")

    for failing in (down, malformed):
        adapter.check = failing  # type: ignore[method-assign]
        clock.advance(61)
        assert user.get(BASE).json()["connections"][0]["status"] == "connected"
    assert db_rows(db(), "SELECT kind FROM alerts WHERE kind = 'BROKER_CONNECTION_EXPIRED'") == []


def test_concurrent_snapshots_check_the_provider_once(
    user: Browser, client: TestClient, adapter: SwitchableAdapter, contract: Any
) -> None:
    adapter.live = True
    _live_connect(user, contract, providerId="zerodha")
    adapter.check_delay = 0.05
    owner_id = db_rows(db(), "SELECT user_id FROM broker_connections")[0]["user_id"]
    service = client.app.state.broker_connections  # type: ignore[attr-defined]

    async def three_page_loads() -> None:
        await asyncio.gather(*(service.snapshot(owner_id) for _ in range(3)))

    before = adapter.checks
    client.portal.call(three_page_loads)  # type: ignore[union-attr]
    assert adapter.checks - before == 1
