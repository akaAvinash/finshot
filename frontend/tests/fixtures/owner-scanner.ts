import type {
  OwnerScannerFeedStatus, OwnerScannerSignal, OwnerScannerSignalPage, OwnerScannerStatus,
} from "@/lib/api/owner-scanner-client";

const quoteTimestamp = "2026-12-01T04:30:00Z";
const observedAt = "2026-12-01T04:30:02Z";
export const scannerFixtureNow = "2026-12-01T04:30:12Z";

export function scannerStatus(runId = "run-1", status: OwnerScannerFeedStatus = "live"): OwnerScannerStatus {
  return {
    source: "market", role: "advisory", runId, startedAt: "2026-12-01T03:45:00Z", asOf: observedAt,
    session: { status: "open", exchange: "NSE", timezone: "Asia/Kolkata", opensAt: "2026-12-01T03:45:00Z", closesAt: "2026-12-01T10:00:00Z" },
    feed: { status, since: observedAt, lastMessageAt: quoteTimestamp },
    evaluating: status === "live", staleAfterSeconds: 15,
    rules: [
      { id: "PRICE_MOVE", description: "Checks new 2% levels from the previous close.", threshold: 2, unit: "percent", windowSeconds: null, cooldownSeconds: null },
      { id: "FAST_MOVE", description: "Checks a 1% change in the last 60 seconds.", threshold: 1, unit: "percent", windowSeconds: 60, cooldownSeconds: 300 },
      { id: "DAY_RANGE_BREAK", description: "Checks for a new session high or low.", threshold: 0, unit: "percent", windowSeconds: null, cooldownSeconds: 900 },
      { id: "WIDE_SPREAD", description: "Checks spreads of at least 50 bps.", threshold: 50, unit: "bps", windowSeconds: null, cooldownSeconds: 600 },
    ],
    instruments: [
      { instrumentId: "NSE:SBIN", quoteState: "fresh", quoteTimestamp, dataAgeMs: 2000, lastSignalAt: observedAt },
      { instrumentId: "NSE:NIFTY50", quoteState: "noData", quoteTimestamp: null, dataAgeMs: null, lastSignalAt: null },
    ],
  };
}

export function ruleSignal(seq: number, runId = "run-1"): OwnerScannerSignal {
  return {
    id: `${runId}-${seq}`, seq, kind: "rule", ruleId: "FAST_MOVE", instrumentId: "NSE:SBIN",
    direction: "up", severity: "warning", reason: `SBIN rose 1.2% within 60 seconds (signal ${seq}, ${runId}).`,
    value: 1.2, threshold: 1, unit: "percent", windowSeconds: 60,
    quote: {
      instrumentId: "NSE:SBIN", asOf: quoteTimestamp, price: 576, previousClose: 573, change: 3, changePercent: 0.52,
      open: 572, low: 570, high: 580, volume: 10000, trend: "up", bestBid: 575.9, bestAsk: null,
    },
    quoteTimestamp, observedAt, dataAgeMs: 2000, feedStatus: "live",
  };
}

export function feedSignal(seq: number): OwnerScannerSignal {
  return {
    id: `run-1-feed-${seq}`, seq, kind: "feed", ruleId: "FEED_DEGRADED", instrumentId: null,
    direction: null, severity: "warning", reason: "No upstream tick or heartbeat arrived.",
    value: null, threshold: null, unit: null, windowSeconds: null, quote: null, quoteTimestamp: null,
    observedAt, dataAgeMs: null, feedStatus: "stale",
  };
}

export function scannerPage(items: OwnerScannerSignal[] = [], nextCursor: string | null = null, runId = "run-1"): OwnerScannerSignalPage {
  return { source: "market", runId, items, nextCursor };
}
