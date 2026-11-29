"""A demo Zerodha connection that exists before the live provider is switched
on stays in the database, but is hidden from every live view and does not
count against the live connection limit."""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import Any

import pytest

from app.brokers.adapter import AccountGrant, ProviderSpec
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
    start,
    state_and_params,
    user,
)
from tests.integration.test_paper import check
from tests.support import Browser, db_rows

pytestmark = pytest.mark.integration


class SwitchableAdapter(FlakyAdapter):
    """Demo behaviour until `live` is set, then one owner-style live provider."""

    live = False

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
            account_ref="AB1234",
        )


@pytest.fixture
def adapter() -> SwitchableAdapter:
    return SwitchableAdapter()


def test_existing_demo_row_is_kept_hidden_and_not_counted(
    user: Browser,  # noqa: F811
    adapter: SwitchableAdapter,
    contract: Any,  # noqa: F811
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
