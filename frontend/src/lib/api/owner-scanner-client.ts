import { AuthError } from "@/lib/auth/browser-client";
import { isInstrumentId, isMarketSession, isOwnerQuote } from "./market-client";
import type { MarketSession, OwnerQuote } from "./market-types";
import { isOneOf, isRecord, isTimestamp, stagingRequest } from "./staging-client";

const feedStates = ["live", "closed", "stale", "tokenExpired", "disconnected"] as const;
const ruleIds = ["PRICE_MOVE", "FAST_MOVE", "DAY_RANGE_BREAK", "WIDE_SPREAD"] as const;
const feedRuleIds = ["FEED_DEGRADED", "FEED_RESTORED"] as const;
const quoteStates = ["fresh", "stale", "noData", "unknown"] as const;
const units = ["percent", "bps"] as const;
type RuleId = (typeof ruleIds)[number];
type FeedRuleId = (typeof feedRuleIds)[number];
type Unit = (typeof units)[number];
export type OwnerScannerFeedStatus = (typeof feedStates)[number];
export function isOwnerScannerFeedStatus(value: unknown): value is OwnerScannerFeedStatus {
  return isOneOf(value, feedStates);
}

type OwnerScannerRule = {
  id: RuleId;
  description: string;
  threshold: number;
  unit: Unit;
  windowSeconds: number | null;
  cooldownSeconds: number | null;
};
type OwnerScannerInstrument = {
  instrumentId: string;
  quoteState: (typeof quoteStates)[number];
  quoteTimestamp: string | null;
  dataAgeMs: number | null;
  lastSignalAt: string | null;
};
export type OwnerScannerStatus = {
  source: "market";
  role: "advisory";
  runId: string;
  startedAt: string;
  asOf: string;
  session: MarketSession;
  feed: { status: OwnerScannerFeedStatus; since: string | null; lastMessageAt: string | null };
  evaluating: boolean;
  staleAfterSeconds: number;
  rules: OwnerScannerRule[];
  instruments: OwnerScannerInstrument[];
};

type SignalBase = { id: string; seq: number; severity: "info" | "warning"; reason: string; observedAt: string };
export type OwnerScannerSignal = SignalBase & ({
  kind: "rule";
  ruleId: RuleId;
  instrumentId: string;
  direction: "up" | "down" | null;
  value: number | null;
  threshold: number | null;
  unit: Unit | null;
  windowSeconds: number | null;
  quote: OwnerQuote;
  quoteTimestamp: string;
  dataAgeMs: number;
  feedStatus: "live";
} | {
  kind: "feed";
  ruleId: FeedRuleId;
  instrumentId: null;
  direction: null;
  value: null;
  threshold: null;
  unit: null;
  windowSeconds: null;
  quote: null;
  quoteTimestamp: null;
  dataAgeMs: null;
  feedStatus: OwnerScannerFeedStatus;
});

export type OwnerScannerSignalPage = {
  source: "market";
  runId: string;
  items: OwnerScannerSignal[];
  nextCursor: string | null;
};

function textWithin(value: unknown, max: number) {
  return typeof value === "string" && value.length > 0 && value.length <= max;
}

function integerAtLeast(value: unknown, min: number): value is number {
  return typeof value === "number" && Number.isSafeInteger(value) && value >= min;
}

function finiteAtLeast(value: unknown, min: number) {
  return typeof value === "number" && Number.isFinite(value) && value >= min;
}

function nullableTime(value: unknown) {
  return value === null || isTimestamp(value);
}

function nullableSeconds(value: unknown) {
  return value === null || integerAtLeast(value, 1);
}

function isRule(value: unknown): value is OwnerScannerRule {
  return isRecord(value) && isOneOf(value.id, ruleIds) && typeof value.description === "string" &&
    value.description.length > 0 && finiteAtLeast(value.threshold, 0) && isOneOf(value.unit, units) &&
    nullableSeconds(value.windowSeconds) && nullableSeconds(value.cooldownSeconds);
}

function isWatchedInstrument(value: unknown): value is OwnerScannerInstrument {
  if (!isRecord(value) || !isInstrumentId(value.instrumentId) ||
      !isOneOf(value.quoteState, quoteStates) || !nullableTime(value.lastSignalAt)) return false;
  return value.quoteState === "fresh" || value.quoteState === "stale"
    ? isTimestamp(value.quoteTimestamp) && integerAtLeast(value.dataAgeMs, 0)
    : value.quoteTimestamp === null && value.dataAgeMs === null;
}

function parseStatus(value: unknown): OwnerScannerStatus | undefined {
  if (!isRecord(value) || value.source !== "market" || value.role !== "advisory" ||
      !textWithin(value.runId, 64) || !isTimestamp(value.startedAt) || !isTimestamp(value.asOf) ||
      !isMarketSession(value.session) || typeof value.evaluating !== "boolean" ||
      !integerAtLeast(value.staleAfterSeconds, 1) || value.staleAfterSeconds > 600 ||
      !Array.isArray(value.rules) || value.rules.length < 4 || !value.rules.every(isRule) ||
      !Array.isArray(value.instruments) || value.instruments.length < 1 || value.instruments.length > 50 ||
      !value.instruments.every(isWatchedInstrument)) return;
  const { feed } = value;
  if (!isRecord(feed) || !isOneOf(feed.status, feedStates) || !nullableTime(feed.since) ||
      !nullableTime(feed.lastMessageAt)) return;
  return value as OwnerScannerStatus;
}

function optionalDepth(value: unknown) {
  return value === undefined || value === null || (typeof value === "number" && Number.isFinite(value) && value > 0);
}

function isSignal(value: unknown): value is OwnerScannerSignal {
  if (!isRecord(value) || !textWithin(value.id, 64) || !integerAtLeast(value.seq, 1) ||
      !isOneOf(value.severity, ["info", "warning"]) || !textWithin(value.reason, 300) ||
      !isTimestamp(value.observedAt) || !isOneOf(value.feedStatus, feedStates)) return false;
  if (value.kind === "feed") {
    return isOneOf(value.ruleId, feedRuleIds) && value.instrumentId === null && value.direction === null &&
      value.value === null && value.threshold === null && value.unit === null && value.windowSeconds === null &&
      value.quote === null && value.quoteTimestamp === null && value.dataAgeMs === null;
  }
  return value.kind === "rule" && isOneOf(value.ruleId, ruleIds) && isInstrumentId(value.instrumentId) &&
    (value.direction === null || isOneOf(value.direction, ["up", "down"])) &&
    (value.value === null || Number.isFinite(value.value)) &&
    (value.threshold === null || finiteAtLeast(value.threshold, 0)) && (value.unit === null || isOneOf(value.unit, units)) &&
    nullableSeconds(value.windowSeconds) && isOwnerQuote(value.quote) &&
    optionalDepth(value.quote.bestBid) && optionalDepth(value.quote.bestAsk) &&
    value.quote.instrumentId === value.instrumentId && isTimestamp(value.quoteTimestamp) &&
    Date.parse(value.quoteTimestamp) === Date.parse(value.quote.asOf) && integerAtLeast(value.dataAgeMs, 0) &&
    value.feedStatus === "live";
}

function parseSignalPage(value: unknown): OwnerScannerSignalPage | undefined {
  if (!isRecord(value) || value.source !== "market" || !textWithin(value.runId, 64) ||
      !(value.nextCursor === null || textWithin(value.nextCursor, 128)) ||
      !Array.isArray(value.items) || value.items.length > 100 || !value.items.every(isSignal) ||
      !value.items.every((item, index, items) => index === 0 || item.seq < items[index - 1].seq) ||
      new Set(value.items.map(({ id }) => id)).size !== value.items.length) return;
  return value as OwnerScannerSignalPage;
}

const scannerPath = "market/owner/scanner";
export function getOwnerScannerStatus(signal: AbortSignal) {
  return stagingRequest(scannerPath, parseStatus, signal);
}

export function listOwnerScannerSignals(
  { cursor, instrumentId, limit = 100 }: { cursor?: string; instrumentId?: string; limit?: number },
  signal: AbortSignal,
) {
  const query = new URLSearchParams({ limit: String(limit) });
  if (cursor) query.set("cursor", cursor);
  if (instrumentId) query.set("instrumentId", instrumentId);
  return stagingRequest(`${scannerPath}/signals?${query}`, parseSignalPage, signal);
}

export type OwnerScannerSnapshot = { status: OwnerScannerStatus; signals: OwnerScannerSignal[] };
const maxHeldSignals = 1000;

class ScannerPageChanged extends Error {}

async function readScannerSnapshot(previous: OwnerScannerSnapshot | undefined, signal: AbortSignal): Promise<OwnerScannerSnapshot> {
  const [status, firstPage] = await Promise.all([getOwnerScannerStatus(signal), listOwnerScannerSignals({}, signal)]);
  const known = new Map(previous?.status.runId === status.runId ? previous.signals.map((item) => [item.id, item]) : []);
  const cursors = new Set<string>();
  const incoming = new Map<string, OwnerScannerSignal>();
  let page = firstPage;

  while (true) {
    if (page.runId !== status.runId) throw new ScannerPageChanged();
    for (const item of page.items) incoming.set(item.id, item);
    const cursor = page.nextCursor;
    if (!cursor || page.items.some(({ id }) => known.has(id)) || incoming.size >= maxHeldSignals) break;
    if (cursors.has(cursor) || cursors.size >= maxHeldSignals) throw new Error("Invalid scanner pagination");
    cursors.add(cursor);
    try {
      page = await listOwnerScannerSignals({ cursor }, signal);
    } catch (error) {
      if (error instanceof AuthError && error.status === 400) throw new ScannerPageChanged();
      throw error;
    }
  }
  for (const [id, item] of incoming) known.set(id, item);
  const signals = [...known.values()].sort((left, right) => right.seq - left.seq).slice(0, maxHeldSignals);
  return { status, signals };
}

export async function refreshOwnerScanner(previous: OwnerScannerSnapshot | undefined, signal: AbortSignal) {
  try {
    return await readScannerSnapshot(previous, signal);
  } catch (error) {
    if (!(error instanceof ScannerPageChanged) || signal.aborted) throw error;
    return readScannerSnapshot(previous, signal);
  }
}
