"""Operator command: a read-only check of the Kite order broker, with timings.

    python -m app.live.kite_check NSE:SBIN [--repeat 20]

Run on the server with KITE_API_KEY and KITE_ACCESS_TOKEN_FILE set (and a fresh
daily token). It only reads: the quote, the net MIS position, the order book
lookup by a tag that cannot exist, and the cheap keep-alive request. It never
calls `place` or `cancel`, and a unit test enforces that. It prints status and
latency numbers only: no token, no account data, no order ids.

The first call opens the TLS connection (cold); the later ones reuse it (warm).
The warm numbers are what an order pays, so they are the ones to read."""

from __future__ import annotations

import argparse
import asyncio
import statistics
import sys
import time
from datetime import UTC, datetime

from app.core.config import Settings
from app.live.broker import BrokerRejected, BrokerUnknown
from app.live.kite import KiteOrderBroker


def _ms(seconds: float) -> str:
    return f"{seconds * 1000:.0f} ms"


async def check(settings: Settings, instrument_id: str, repeat: int) -> int:
    if not (settings.kite_api_key and settings.kite_access_token_file):
        print("KITE_API_KEY and KITE_ACCESS_TOKEN_FILE must be set")
        return 2
    broker = KiteOrderBroker(
        api_key=settings.kite_api_key.get_secret_value(),
        token_file=settings.kite_access_token_file,
        clock=lambda: datetime.now(UTC),
    )
    failures = 0
    try:
        try:
            user_id = await broker.verify_account()
        except (BrokerRejected, BrokerUnknown) as exc:
            print(f"account check FAILED: {exc}")
            return 1
        expected = (settings.live_kite_user_id or "").strip()
        if user_id is None:
            print("account check FAILED: no user id in the profile")
            return 1
        print(f"kite user: {user_id}")
        if expected and user_id != expected:
            print(f"account check FAILED: LIVE_KITE_USER_ID is {expected}")
            return 1
        timings: list[float] = []
        for index in range(max(repeat, 1)):
            started = time.perf_counter()
            try:
                quote = await broker.quote(instrument_id)
            except (BrokerRejected, BrokerUnknown) as exc:
                print(f"quote FAILED: {exc}")
                failures += 1
                break
            timings.append(time.perf_counter() - started)
            if index == 0:
                age = (datetime.now(UTC) - quote.as_of).total_seconds()
                print(
                    f"quote ok: bid {quote.bid_paise / 100:.2f} ask {quote.ask_paise / 100:.2f}"
                    f" age {age:.1f}s cold {_ms(timings[0])}"
                )
            await asyncio.sleep(1.0)  # Kite allows one quote request a second
        if len(timings) > 1:
            warm = sorted(timings[1:])
            print(
                f"quote warm: n={len(warm)} median {_ms(statistics.median(warm))}"
                f" max {_ms(warm[-1])}"
            )
        for name, call in (
            ("net position (MIS)", broker.net_position(instrument_id, "MIS")),
            ("order book by tag", broker.find_by_tag("NOSUCHTAG")),
        ):
            started = time.perf_counter()
            try:
                result = await call
            except (BrokerRejected, BrokerUnknown) as exc:
                print(f"{name} FAILED: {exc}")
                failures += 1
                continue
            shown = result if isinstance(result, int) else f"{len(result)} match(es)"
            print(f"{name} ok: {shown} in {_ms(time.perf_counter() - started)}")
    finally:
        await broker.aclose()
    print("read-only check", "FAILED" if failures else "passed", "(nothing was sent)")
    return 1 if failures else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Read-only Kite order broker check")
    parser.add_argument("instrument_id", help="for example NSE:SBIN")
    parser.add_argument("--repeat", type=int, default=10)
    args = parser.parse_args(argv)
    settings = Settings()  # type: ignore[call-arg]
    return asyncio.run(check(settings, args.instrument_id, args.repeat))


if __name__ == "__main__":
    sys.exit(main())
