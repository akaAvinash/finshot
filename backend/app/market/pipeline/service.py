"""The owner's advisory agent pipeline (contract 0.17.0, "Agent pipeline"):
the Market Scanner's index-options universe and shortlist, and the
controller that reports every agent's status, the kill switch and the
decision log.

Advisory only. Nothing here can place, change or suggest an order; it reads
ticks and keeps a shortlist and a log in memory (Kite terms restrict storing
their market data). Agents 2 to 4 are not built in this version."""

from __future__ import annotations

import asyncio
import contextlib
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta

import structlog

from app.market.options import OPTION_UNDERLYINGS, OptionContract, UnderlyingWindow, select_window
from app.market.pipeline.schemas import (
    AgentHandoff,
    AgentId,
    DecisionAgent,
    DecisionKind,
    HandoffStatus,
    KillSwitch,
    OptionsUniverse,
    OwnerAgentPipeline,
    OwnerScannerShortlist,
    PipelineController,
    PipelineDecision,
    ShortlistItem,
    ShortlistSettings,
    UniverseUnderlying,
)
from app.market.pipeline.shortlist import ContractState, RankConfig, rank
from app.market.scanner.schemas import FeedStatus
from app.market.scanner.service import MAX_FUTURE_SKEW, MarketScanner, regular_session
from app.market.stream.hub import MarketStreamHub
from app.market.stream.ticks import Tick, session_day

logger = structlog.get_logger(__name__)

Clock = Callable[[], datetime]
CHAIN_RETRY_SECONDS = 60.0
MAX_DECISIONS = 200
SHOWN_DECISIONS = 50
NOT_BUILT: tuple[AgentId, ...] = ("market-trend", "options-selector", "execution-signal")
_NOT_BUILT_REASON = "Not built in this version."


@dataclass(frozen=True)
class PipelineConfig:
    underlyings: tuple[str, ...]
    expiries: int
    strikes_each_side: int
    cycle_seconds: int
    rank: RankConfig
    kill_switch: bool
    kill_switch_reason: str | None


@dataclass(frozen=True)
class _Handoff:
    id: str
    produced_at: datetime
    data_as_of: datetime
    feed_status: FeedStatus
    reasons: tuple[str, ...]
    items: tuple[ShortlistItem, ...]


def _age_ms(later: datetime, earlier: datetime) -> int:
    return max(int((later - earlier) / timedelta(milliseconds=1)), 0)


class OptionsPipeline:
    def __init__(
        self,
        hub: MarketStreamHub,
        scanner: MarketScanner,
        config: PipelineConfig,
        *,
        clock: Clock,
    ) -> None:
        self._hub = hub
        self._scanner = scanner
        self._config = config
        self._clock = clock
        self.run_id = scanner.run_id
        self.started_at = clock()
        self._names = frozenset(OPTION_UNDERLYINGS[u] for u in config.underlyings)
        self._chains: dict[str, list[OptionContract]] = {}
        self._chain_day: date | None = None
        self._chain_version = 0
        self._windows: dict[str, UnderlyingWindow] = {}
        self._underlying_ticks: dict[str, Tick] = {}
        self._states: dict[str, ContractState] = {}
        self._handoff: _Handoff | None = None
        self._seq = 0
        self._decisions: deque[PipelineDecision] = deque(maxlen=MAX_DECISIONS)
        self._last_status: HandoffStatus | None = None
        self._last_skip: str | None = None
        self._task: asyncio.Task[None] | None = None
        if config.kill_switch:
            self._log(
                "controller",
                "killSwitchOn",
                None,
                config.kill_switch_reason or "Kill switch engaged in the server configuration.",
            )

    # -------------------------------------------------------------- lifecycle

    def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self._run())

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None

    async def _run(self) -> None:
        chains = asyncio.create_task(self._chain_loop())
        try:
            next_cycle = self._clock()
            while True:
                wanted = self.wanted_ids()
                version = self._chain_version
                async with self._hub.subscribe_quotes(wanted) as subscriber:
                    while self.wanted_ids() == wanted and self._chain_version == version:
                        wait = max((next_cycle - self._clock()).total_seconds(), 0.0)
                        with contextlib.suppress(TimeoutError):
                            async with asyncio.timeout(min(wait, 1.0)):
                                await subscriber.ready.wait()
                        try:
                            for tick in subscriber.take().values():
                                self.on_tick(tick)
                            if self._clock() >= next_cycle:
                                # Set before the cycle runs, so a failing cycle
                                # still waits a full cycle before the next try.
                                next_cycle = self._clock() + timedelta(
                                    seconds=self._config.cycle_seconds
                                )
                                self.cycle()
                        except Exception as exc:  # keep running; never log tick contents
                            logger.warning(
                                "market_pipeline_step_failed", error_type=type(exc).__name__
                            )
        finally:
            chains.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await chains

    async def _chain_loop(self) -> None:
        """Loads the option chain once a session day, on its own task so a
        slow download never delays the cycle."""
        while True:
            try:
                await self.refresh_chains()
            except Exception as exc:
                logger.warning("market_pipeline_chain_failed", error_type=type(exc).__name__)
            await asyncio.sleep(CHAIN_RETRY_SECONDS)

    async def refresh_chains(self) -> None:
        today = session_day(self._clock())
        if self._chain_day == today and self._chains:
            return
        contracts = await self._hub.source.option_chain(self._names)
        chains: dict[str, list[OptionContract]] = {u: [] for u in self._config.underlyings}
        by_name = {OPTION_UNDERLYINGS[u]: u for u in self._config.underlyings}
        for contract in contracts:
            underlying = by_name.get(contract.name)
            if underlying is not None:
                chains[underlying].append(contract)
        self._chains = chains
        # Complete means every underlying lists as many upcoming expiries
        # as configured; anything less is used but loaded again.
        missing = [
            u
            for u, listed in chains.items()
            if len({c.expiry for c in listed if c.expiry >= today}) < self._config.expiries
        ]
        if missing:
            # Keep what loaded, but try again on the next pass instead of
            # treating the day as done with an underlying uncovered.
            logger.warning("market_pipeline_chain_incomplete", underlyings=missing)
        else:
            self._chain_day = today
        # Expired contracts go; unexpired ones keep their open-interest base.
        self._states = {
            instrument_id: state
            for instrument_id, state in self._states.items()
            if state.contract.expiry >= today
        }
        for underlying in self._config.underlyings:
            self._windows.pop(underlying, None)  # a new chain always re-selects
            self._recentre(underlying)
        self._chain_version += 1

    # ------------------------------------------------------------- universe

    def wanted_ids(self) -> tuple[str, ...]:
        ids = set(self._config.underlyings)
        for window in self._windows.values():
            ids.update(c.instrument_id for c in window.contracts)
        return tuple(sorted(ids))

    def _recentre(self, underlying: str) -> None:
        tick = self._underlying_ticks.get(underlying)
        window = select_window(
            self._chains.get(underlying, []),
            tick.price if tick is not None else None,
            today=session_day(self._clock()),
            expiries=self._config.expiries,
            strikes_each_side=self._config.strikes_each_side,
        )
        held = self._windows.get(underlying)
        if held == window:
            return  # same contracts: keep the subscription as it is
        self._windows[underlying] = window
        for contract in window.contracts:
            self._states.setdefault(contract.instrument_id, ContractState(contract))

    def _watched_states(self) -> list[ContractState]:
        return [
            self._states[c.instrument_id]
            for window in self._windows.values()
            for c in window.contracts
        ]

    # ----------------------------------------------------------------- ticks

    def on_tick(self, tick: Tick) -> None:
        now = self._clock()
        if tick.exchange_time - now > MAX_FUTURE_SKEW:
            return  # a future timestamp must not become the ordering baseline
        if tick.instrument_id in self._config.underlyings:
            held = self._underlying_ticks.get(tick.instrument_id)
            if held is not None and tick.exchange_time < held.exchange_time:
                return
            self._underlying_ticks[tick.instrument_id] = tick
            self._recentre(tick.instrument_id)
            return
        state = self._states.get(tick.instrument_id)
        if state is None:
            return
        if state.latest is not None and tick.exchange_time < state.latest.exchange_time:
            return
        state.update(tick, timedelta(seconds=self._config.rank.move_window_seconds))

    # ----------------------------------------------------------------- cycle

    def _in_session(self, moment: datetime) -> bool:
        return self._hub.source.always_open or regular_session(moment)

    def _skip_reason(self, now: datetime, feed: FeedStatus) -> str | None:
        if self._config.kill_switch:
            return "Kill switch engaged: nothing is produced."
        if feed != "live":
            return f"The Zerodha feed is {feed}."
        if not self._in_session(now):
            return "Outside market hours (09:15 to 15:30 IST)."
        if not self._underlying_ticks:
            return "No underlying quote yet."
        if not any(w.contracts for w in self._windows.values()):
            return "The option chain is not loaded yet."
        return None

    def cycle(self) -> None:
        """One scanner cycle: publish a ranked handoff, or log why not."""
        now = self._clock()
        feed = self._scanner.feed_status()
        skip = self._skip_reason(now, feed)
        if skip is not None:
            if skip != self._last_skip:
                # Repeats of the same reason are not logged again, so a quiet
                # night cannot push the useful lines out of the 200-line log.
                self._log("market-scanner", "skipped", None, skip)
                self._last_skip = skip
        else:
            self._last_skip = None
            watched = self._watched_states()
            items = rank(watched, self._config.rank, produced_at=now)
            self._seq += 1
            handoff_id = f"ms-{self.run_id[:8]}-{self._seq}"
            data_as_of = max(t.exchange_time for t in self._underlying_ticks.values())
            reason = f"Ranked {len(items)} of {len(watched)} watched contracts."
            self._handoff = _Handoff(
                id=handoff_id,
                produced_at=now,
                data_as_of=data_as_of,
                feed_status=feed,
                reasons=(reason,),
                items=tuple(items),
            )
            self._log("market-scanner", "published", handoff_id, reason)
        status, reasons = self._status(now, feed)
        if status != self._last_status:
            previous = self._last_status or "none"
            text = f"{previous} to {status}" + (f": {reasons[0]}" if reasons else "")
            self._log("market-scanner", "statusChanged", None, text[:300])
            self._last_status = status

    # ------------------------------------------------------------ controller

    def _status(self, now: datetime, feed: FeedStatus) -> tuple[HandoffStatus, list[str]]:
        """The controller rules, first that applies wins (notBuilt does not
        apply to the scanner)."""
        if self._config.kill_switch:
            reason = self._config.kill_switch_reason or "Kill switch engaged."
            return "paused", [reason]
        if feed != "live":
            return "blocked", [f"The Zerodha feed is {feed}."]
        handoff = self._handoff
        if handoff is None:
            return "stale", ["No handoff produced yet."]
        limit = timedelta(seconds=self._config.rank.freshness_limit_seconds)
        if now - handoff.data_as_of > limit:
            return "stale", [f"Data is older than {limit.seconds} s."]
        if now - handoff.produced_at > 3 * timedelta(seconds=self._config.cycle_seconds):
            return "stale", ["No handoff in the last three cycles."]
        return "ok", list(handoff.reasons)

    def _log(
        self, agent: DecisionAgent, decision: DecisionKind, handoff_id: str | None, reason: str
    ) -> None:
        self._decisions.append(
            PipelineDecision(
                at=self._clock(),
                agent=agent,
                decision=decision,
                handoff_id=handoff_id,
                reason=reason[:300],
            )
        )

    def _scanner_handoff(self, now: datetime, feed: FeedStatus) -> AgentHandoff:
        status, reasons = self._status(now, feed)
        handoff = self._handoff
        if handoff is None:
            return AgentHandoff(
                id=None,
                agent="market-scanner",
                status=status,
                produced_at=None,
                data_as_of=None,
                data_age_ms=None,
                feed_status=feed,
                reasons=reasons,
                inputs=[],
            )
        return AgentHandoff(
            id=handoff.id,
            agent="market-scanner",
            status=status,
            produced_at=handoff.produced_at,
            data_as_of=handoff.data_as_of,
            data_age_ms=_age_ms(handoff.produced_at, handoff.data_as_of),
            feed_status=handoff.feed_status,
            reasons=reasons,
            inputs=[],
        )

    def pipeline(self) -> OwnerAgentPipeline:
        now = self._clock()
        feed = self._scanner.feed_status()
        agents = [self._scanner_handoff(now, feed)] + [
            AgentHandoff(
                id=None,
                agent=agent,
                status="notBuilt",
                produced_at=None,
                data_as_of=None,
                data_age_ms=None,
                feed_status=feed,
                reasons=[_NOT_BUILT_REASON],
                inputs=[],
            )
            for agent in NOT_BUILT
        ]
        return OwnerAgentPipeline(
            run_id=self.run_id,
            as_of=now,
            feed_status=feed,
            agents=agents,
            controller=PipelineController(
                kill_switch=KillSwitch(
                    engaged=self._config.kill_switch,
                    reason=self._config.kill_switch_reason if self._config.kill_switch else None,
                    since=self.started_at,
                ),
                freshness_limit_seconds=self._config.rank.freshness_limit_seconds,
                cycle_seconds=self._config.cycle_seconds,
                decisions=list(reversed(self._decisions))[:SHOWN_DECISIONS],
            ),
        )

    def shortlist(self) -> OwnerScannerShortlist:
        now = self._clock()
        feed = self._scanner.feed_status()
        rank_config = self._config.rank
        underlyings: list[UniverseUnderlying] = []
        count = 0
        for underlying in self._config.underlyings:
            window = self._windows.get(underlying)
            tick = self._underlying_ticks.get(underlying)
            count += len(window.contracts) if window is not None else 0
            underlyings.append(
                UniverseUnderlying(
                    instrument_id=underlying,
                    name=OPTION_UNDERLYINGS[underlying],
                    last_price=tick.price if tick is not None and tick.price > 0 else None,
                    atm_strike=window.atm_strike if window is not None else None,
                    expiries=list(window.expiries) if window is not None else [],
                )
            )
        return OwnerScannerShortlist(
            run_id=self.run_id,
            handoff=self._scanner_handoff(now, feed),
            settings=ShortlistSettings(
                cycle_seconds=self._config.cycle_seconds,
                shortlist_size=rank_config.shortlist_size,
                move_window_seconds=rank_config.move_window_seconds,
                fast_move_percent=rank_config.fast_move_percent,
                oi_step_percent=rank_config.oi_step_percent,
                price_move_step_percent=rank_config.price_move_step_percent,
                max_spread_bps=rank_config.max_spread_bps,
                freshness_limit_seconds=rank_config.freshness_limit_seconds,
            ),
            universe=OptionsUniverse(
                expiries_per_underlying=self._config.expiries,
                strikes_each_side=self._config.strikes_each_side,
                contract_count=count,
                underlyings=underlyings,
            ),
            items=list(self._handoff.items) if self._handoff is not None else [],
        )
