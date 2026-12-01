"""IOC limit buffers for the probe's buy and exit orders."""

from __future__ import annotations

from app.live.probe import _buy_limit, _sell_limit


def test_buy_limit_sits_a_little_above_the_ask_and_on_a_tick() -> None:
    assert _buy_limit(7881, 7917, 1) == 7917  # 7881 * 1.005 = 7920.4 -> 7921, capped at 7917
    assert _buy_limit(7881, 8000, 1) == 7921
    assert _buy_limit(7881, 8000, 5) == 7925  # rounded up to the 5-paise tick


def test_a_binding_maximum_that_is_not_a_tick_multiple_is_rounded_down_to_a_tick() -> None:
    assert _buy_limit(7875, 7899, 5) == 7895  # 7875 * 1.005 -> 7915 padded, cap 7899 -> 7895
    assert _buy_limit(7875, 7876, 5) == 7875  # the aligned ask survives a tight cap


def test_buy_limit_never_exceeds_the_maximum_buy_price_or_drops_below_the_ask() -> None:
    assert _buy_limit(7881, 7881, 1) == 7881
    assert _buy_limit(7881, 7890, 1) == 7890
    assert _buy_limit(100, 100_000, 1) >= 100


def test_sell_limit_sits_a_little_below_the_bid_and_on_a_tick() -> None:
    assert _sell_limit(7890, 1) == 7850  # 7890 * 0.995 = 7850.55 -> 7850
    assert _sell_limit(7890, 5) == 7850
    assert _sell_limit(7890, 10) == 7850


def test_sell_limit_stays_a_valid_positive_price() -> None:
    assert _sell_limit(1, 1) == 1
    assert _sell_limit(10, 1) >= 1
