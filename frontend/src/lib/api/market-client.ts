import { createMarketMock, type MarketChartScenario } from "./market-mock";
import type { Instrument, InstrumentQuote, MarketCandle, MarketCandles, MarketDataClient, MarketOverview, MarketSession, MarketTimeframe, OwnerInstrumentSearch, OwnerMarketQuotes, OwnerQuote } from "./market-types";
import { stagingRequest } from "./staging-client";

export type MarketMode = "preview" | "staging";

export function isMarketObject(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

export function isMarketTimestamp(value: unknown): value is string {
  return typeof value === "string" && Number.isFinite(Date.parse(value));
}

export function isInstrumentId(value: unknown): value is string {
  return typeof value === "string" && /^NSE:[A-Z0-9_.&-]+$/.test(value);
}

function instrument(value: unknown): value is Instrument {
  return isMarketObject(value) && isInstrumentId(value.id) && typeof value.symbol === "string" && Boolean(value.symbol)
    && typeof value.name === "string" && value.exchange === "NSE" && value.currency === "INR"
    && (value.kind === "index" || value.kind === "equity")
    && Array.isArray(value.aliases) && value.aliases.every((alias) => typeof alias === "string");
}

function price(value: unknown): value is number {
  return typeof value === "number" && Number.isFinite(value) && value >= 0;
}

function volume(value: unknown) {
  return value === null || (price(value) && Number.isSafeInteger(value));
}

function ohlc(low: unknown, open: unknown, close: unknown, high: unknown) {
  return price(low) && price(open) && price(close) && price(high)
    && low <= Math.min(open, close) && high >= Math.max(open, close);
}

export function isMarketQuote(value: unknown): value is InstrumentQuote {
  return isMarketObject(value) && isInstrumentId(value.instrumentId)
    && ohlc(value.low, value.open, value.price, value.high)
    && price(value.previousClose) && Number.isFinite(value.change) && Number.isFinite(value.changePercent)
    && volume(value.volume) && (value.trend === "up" || value.trend === "down" || value.trend === "flat");
}

export function isMarketCandle(value: unknown): value is MarketCandle {
  return isMarketObject(value) && isMarketTimestamp(value.time) && ohlc(value.low, value.open, value.close, value.high) && volume(value.volume);
}

export function parseMarketCandles(data: unknown, id: string, timeframe: MarketTimeframe): MarketCandles | undefined {
  if (!isMarketObject(data) || data.instrumentId !== id || data.timeframe !== timeframe ||
    (data.source !== "demo" && data.source !== "market") || !isMarketTimestamp(data.asOf) ||
    (data.freshness !== "fresh" && data.freshness !== "stale") || !Array.isArray(data.candles) ||
    !data.candles.every(isMarketCandle) ||
    !data.candles.every(({ time }, index, candles) => index === 0 || Date.parse(candles[index - 1].time) < Date.parse(time))) return;

  return { instrumentId: id, timeframe, source: data.source, asOf: data.asOf, freshness: data.freshness, candles: data.candles };
}

export function isMarketSession(value: unknown): value is MarketSession {
  if (!isMarketObject(value)) return false;
  const { exchange, timezone, status, opensAt, closesAt } = value;
  return exchange === "NSE" && timezone === "Asia/Kolkata"
    && (status === "open" || status === "closed" || status === "preopen")
    && isMarketTimestamp(opensAt) && isMarketTimestamp(closesAt) && Date.parse(opensAt) < Date.parse(closesAt);
}

function overview(value: unknown): value is MarketOverview {
  return isMarketObject(value) && (value.source === "demo" || value.source === "market") && isMarketTimestamp(value.asOf)
    && Array.isArray(value.quotes) && value.quotes.every(isMarketQuote) && isMarketSession(value.session);
}

export function isOwnerQuote(value: unknown): value is OwnerQuote {
  return isMarketObject(value) && isMarketTimestamp(value.asOf) && isMarketQuote(value);
}

export function isOwnerQuoteBatch(value: unknown, requested: ReadonlySet<string>): value is OwnerQuote[] {
  return Array.isArray(value) && value.length <= requested.size && value.every(isOwnerQuote) &&
    value.every(({ instrumentId }) => requested.has(instrumentId)) &&
    new Set(value.map(({ instrumentId }) => instrumentId)).size === value.length;
}

export function parseOwnerMarketQuotes(data: unknown, requested: ReadonlySet<string>): OwnerMarketQuotes | undefined {
  if (!isMarketObject(data) || data.source !== "market" || !isMarketSession(data.session) ||
    !isOwnerQuoteBatch(data.quotes, requested) || !Array.isArray(data.unknown) ||
    data.unknown.length + data.quotes.length > requested.size || !data.unknown.every(isInstrumentId)) return;

  const returned = [...data.quotes.map(({ instrumentId }) => instrumentId), ...data.unknown];
  if (returned.some((id) => !requested.has(id)) || new Set(returned).size !== returned.length) return;
  return { source: data.source, session: data.session, quotes: data.quotes, unknown: data.unknown };
}

const ownerSearchLimit = 20;

export const ownerMarketClient = {
  getQuotes(instrumentIds: string, signal: AbortSignal) {
    const requested = new Set(instrumentIds.split(","));
    return stagingRequest(`market/owner/quotes?${new URLSearchParams({ instrumentIds })}`,
      (data) => parseOwnerMarketQuotes(data, requested), signal);
  },
  searchInstruments(query: string, signal: AbortSignal) {
    const params = new URLSearchParams({ query, limit: String(ownerSearchLimit) });
    return stagingRequest<OwnerInstrumentSearch>(`market/owner/instruments?${params}`, (data) => {
      if (!isMarketObject(data) || data.source !== "market" || typeof data.truncated !== "boolean" ||
        !Array.isArray(data.instruments) || data.instruments.length > ownerSearchLimit || !data.instruments.every(instrument) ||
        new Set(data.instruments.map(({ id }) => id)).size !== data.instruments.length) return;

      return { source: data.source, instruments: data.instruments, truncated: data.truncated };
    }, signal);
  },
};

async function read(path: string, signal: AbortSignal | undefined): Promise<unknown> {
  const response = await fetch(`/api/v1/market/${path}`, {
    headers: { Accept: "application/json" }, credentials: "omit", cache: "no-store", redirect: "error", signal,
  });
  if (!response.ok) throw new Error("Market data is unavailable.");
  return response.json();
}

const stagingMarketClient: MarketDataClient = {
  async getInstruments({ query, signal } = {}) {
    const search = query ? `?${new URLSearchParams({ query })}` : "";
    const data = await read(`instruments${search}`, signal);
    if (isMarketObject(data) && (data.source === "demo" || data.source === "market") && Array.isArray(data.instruments) &&
      data.instruments.every(instrument) && new Set(data.instruments.map(({ id }) => id)).size === data.instruments.length) {
      return { source: data.source, instruments: data.instruments };
    }
    throw new Error("The instrument catalog response was invalid.");
  },
  async getMarketOverview({ signal } = {}) {
    const data = await read("overview", signal);
    if (overview(data) && new Set(data.quotes.map(({ instrumentId }) => instrumentId)).size === data.quotes.length) return data;
    throw new Error("The market overview response was invalid.");
  },
  async getMarketCandles(id, timeframe, { signal } = {}) {
    const data = await read(`instruments/${encodeURIComponent(id)}/candles?${new URLSearchParams({ timeframe })}`, signal);
    const candles = parseMarketCandles(data, id, timeframe);
    if (candles) return candles;
    throw new Error("The candle response was invalid.");
  },
};

export function marketDataClient(mode: MarketMode, scenario?: MarketChartScenario) {
  return mode === "staging" ? stagingMarketClient : createMarketMock(scenario);
}
