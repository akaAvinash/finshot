import { AuthError, requestAccount } from "@/lib/auth/browser-client";
import { isMarketCandle, isMarketObject, isMarketQuote, isMarketTimestamp, parseMarketCandles } from "./market-client";
import type { InstrumentQuote, MarketCandle, MarketCandles, MarketTimeframe } from "./market-types";

export type MarketStreamMode = "kite" | "mock";
export type FeedState = "live" | "closed" | "stale" | "unavailable";
export type MarketConnection = "connecting" | "connected" | "reconnecting" | "disconnected" | "signed-out" | "forbidden";
export type MarketStreamStatus = { type: "status"; state: FeedState; reason?: "brokerSessionEnded" };
export type StreamSelection = { instrumentId: string; timeframe: MarketTimeframe };
export type MarketStreamFrame =
  | { type: "snapshot"; asOf: string; quote: InstrumentQuote; history: MarketCandles }
  | { type: "update"; asOf: string; quote: InstrumentQuote; candle: MarketCandle }
  | MarketStreamStatus;

export const marketStreamTimeout = 45_000;
const retryDelays = [1500, 3500, 7000];
export const marketStreamRetryDelay = (attempt: number): number | undefined => retryDelays[attempt];

export function marketStreamCloseAction(code: number): "signed-out" | "forbidden" | "check-session" | "retry" | "disconnected" {
  if (code === 4401) return "signed-out";
  if (code === 4403) return "forbidden";
  if (code === 1006) return "check-session";
  if (code === 1012 || code === 1013) return "retry";
  return "disconnected";
}

export function marketStreamUrl(origin: string, selection: StreamSelection | { instrumentIds: string }) {
  const url = new URL("/api/v1/market/stream", origin);
  url.protocol = url.protocol === "https:" ? "wss:" : "ws:";
  url.search = new URLSearchParams(selection).toString();
  return url.href;
}

export function marketFrameObject(raw: unknown): Record<string, unknown> | undefined {
  if (typeof raw !== "string") return;
  let value: unknown;
  try {
    value = JSON.parse(raw);
  } catch {
    return;
  }
  if (isMarketObject(value)) return value;
}

export function parseMarketStatus({ state, sentAt, reason }: Record<string, unknown>): MarketStreamStatus | undefined {
  if (!isMarketTimestamp(sentAt) || (state !== "live" && state !== "closed" && state !== "stale" && state !== "unavailable")) return;
  if (reason === undefined) return { type: "status", state };
  if (state === "unavailable" && reason === "brokerSessionEnded") return { type: "status", state, reason };
}

export function parseMarketFrame(raw: unknown, { instrumentId, timeframe }: StreamSelection): MarketStreamFrame | undefined {
  const value = marketFrameObject(raw);
  if (!value) return;
  if (value.type === "status") return parseMarketStatus(value);

  const { asOf, quote } = value;
  if (!isMarketTimestamp(asOf) || !isMarketQuote(quote) || quote.instrumentId !== instrumentId) return;
  if (value.type === "snapshot") {
    const history = parseMarketCandles(value.history, instrumentId, timeframe);
    if (history?.source === "market") return { type: "snapshot", asOf, quote, history };
  }
  if (value.type === "update" && value.timeframe === timeframe && isMarketCandle(value.candle)) {
    return { type: "update", asOf, quote, candle: value.candle };
  }
}

export async function checkMarketStreamSession(signal: AbortSignal): Promise<"eligible" | "signed-out" | "forbidden" | "unknown"> {
  try {
    const data = await (await requestAccount("/api/v1/auth/me", { signal })).json();
    if (typeof data?.user?.id !== "string" || typeof data?.session?.expiresAt !== "string") return "unknown";
    return data.user.totpEnabled === true && data.session.access === undefined ? "eligible" : "forbidden";
  } catch (error) {
    if (error instanceof AuthError && error.status === 401) return "signed-out";
    if (error instanceof AuthError && error.status === 403) return "forbidden";
    return "unknown";
  }
}
