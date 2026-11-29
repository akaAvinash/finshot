import { AuthError, requestAccount } from "@/lib/auth/browser-client";
import { isMarketCandle, isMarketObject, isMarketQuote, isMarketTimestamp, parseMarketCandles } from "./market-client";
import type { InstrumentQuote, MarketCandle, MarketCandles, MarketTimeframe } from "./market-types";

export type MarketStreamMode = "kite" | "mock";
export type FeedState = "live" | "closed" | "stale" | "unavailable";
export type StreamSelection = { instrumentId: string; timeframe: MarketTimeframe };
export type MarketStreamFrame =
  | { type: "snapshot"; asOf: string; quote: InstrumentQuote; history: MarketCandles }
  | { type: "update"; asOf: string; quote: InstrumentQuote; candle: MarketCandle }
  | { type: "status"; state: FeedState };

export function marketStreamUrl(origin: string, { instrumentId, timeframe }: StreamSelection) {
  const url = new URL("/api/v1/market/stream", origin);
  url.protocol = url.protocol === "https:" ? "wss:" : "ws:";
  url.search = new URLSearchParams({ instrumentId, timeframe }).toString();
  return url.href;
}

export function parseMarketFrame(raw: unknown, { instrumentId, timeframe }: StreamSelection): MarketStreamFrame | undefined {
  if (typeof raw !== "string") return;
  let value: unknown;
  try {
    value = JSON.parse(raw);
  } catch {
    return;
  }
  if (!isMarketObject(value)) return;

  if (value.type === "status") {
    const { state, sentAt } = value;
    if (isMarketTimestamp(sentAt) && (state === "live" || state === "closed" || state === "stale" || state === "unavailable")) {
      return { type: "status", state };
    }
    return;
  }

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
