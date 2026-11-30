"""The whole live-order path (service, gates, database, probe) with the real Kite
order broker class talking to a fake Kite API. This is the paper path for the
adapter: nothing leaves the process."""

from __future__ import annotations

import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from app.live.kite import KiteOrderBroker
from tests.fake_kite import FakeKite
from tests.integration.test_live_orders import (
    SBIN,
    arm,
    live,  # noqa: F401  (the fixture)
    submit,
)
from tests.integration.test_live_probes import finish, kill_state, start
from tests.support import Browser, FakeClock

pytestmark = pytest.mark.integration


def make_kite(tmp: Path) -> tuple[Callable[[FakeClock], KiteOrderBroker], list[FakeKite]]:
    token = tmp / "token"
    token.write_text("test-token")
    holder: list[FakeKite] = []

    def factory(clock: FakeClock) -> KiteOrderBroker:
        fake = FakeKite(clock)
        fake.quotes[SBIN] = (400.00, 400.50)
        holder.append(fake)
        return KiteOrderBroker(
            api_key="K",
            token_file=str(token),
            clock=clock,
            transport=fake.transport(),
            read_interval_seconds=0,
            quote_interval_seconds=0,
        )

    return factory, holder


def setup(live: Callable[..., Any]) -> tuple[Browser, FakeKite, Any]:  # noqa: F811
    tmp = Path(tempfile.mkdtemp())
    factory, holder = make_kite(tmp)
    browser, _, client = live(
        broker_factory=factory,
        live_broker="kite",
        kite_api_key="K",
        kite_access_token_file=str(tmp / "token"),
        live_kite_orders_acknowledged=True,
        live_kite_user_id="AB1234",
    )
    assert arm(browser).status_code == 200
    return browser, holder[0], client


def test_a_probe_buys_and_sells_through_the_kite_broker(live: Callable[..., Any]) -> None:  # noqa: F811
    browser, fake, _ = setup(live)
    response = start(browser)
    assert response.status_code == 202, response.text
    done = finish(browser, response.json()["probeId"])
    assert done["state"] == "completed"
    posts = [r for r in fake.requests if r[0] == "POST"]
    assert posts == [("POST", "/orders/regular")] * 2  # one buy, one sell
    sides = sorted(o["transaction_type"] for o in fake.orders.values())
    assert sides == ["BUY", "SELL"]
    assert all(o["validity"] == "IOC" and o["order_type"] == "LIMIT" for o in fake.orders.values())
    assert fake.positions[("SBIN", "MIS")] == 0
    assert kill_state(browser)["engaged"] is False


def test_a_buy_whose_reply_is_lost_is_reconciled_by_tag_and_exited(
    live: Callable[..., Any],  # noqa: F811
) -> None:
    browser, fake, _ = setup(live)
    fake.place_script.append("timeout")  # the buy reaches Kite, the reply never arrives
    response = start(browser)
    assert response.status_code == 202, response.text
    done = finish(browser, response.json()["probeId"])
    assert done["state"] == "completed"
    assert [r for r in fake.requests if r[0] == "POST"] == [("POST", "/orders/regular")] * 2
    assert fake.positions[("SBIN", "MIS")] == 0  # the filled buy was sold back


def test_a_definitely_refused_buy_ends_the_probe_with_nothing_held(
    live: Callable[..., Any],  # noqa: F811
) -> None:
    browser, fake, _ = setup(live)
    fake.place_script.append("reject")
    response = start(browser)
    assert response.status_code == 202, response.text
    done = finish(browser, response.json()["probeId"])
    assert done["state"] == "not_filled"
    assert len([r for r in fake.requests if r[0] == "POST"]) == 1  # no resend, no sell
    assert not fake.positions.get(("SBIN", "MIS"))


def test_a_sell_that_cannot_be_sent_engages_the_kill_switch(
    live: Callable[..., Any],  # noqa: F811
) -> None:
    browser, fake, _ = setup(live)
    fake.place_script.extend(["ok", "500", "500"])  # buy works, the sell outcome is unclear
    response = start(browser)
    assert response.status_code == 202, response.text
    done = finish(browser, response.json()["probeId"])
    assert done["state"] == "exit_failed"
    assert kill_state(browser)["engaged"] is True
    ordinary = submit(browser)
    assert ordinary.status_code == 403  # nothing else goes out until the owner clears it


def test_the_app_warms_the_connection_when_live_orders_are_on(
    live: Callable[..., Any],  # noqa: F811
) -> None:
    _, _, client = setup(live)
    broker = client.app.state.live_orders._broker
    assert broker._keep_warm_task is not None
