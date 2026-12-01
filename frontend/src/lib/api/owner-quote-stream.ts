import { isMarketSession, isOwnerQuoteBatch, parseOwnerMarketQuotes } from "./market-client";
import { marketFrameObject, parseMarketStatus, type MarketConnection, type MarketStreamStatus } from "./market-stream";
import type { MarketSession, OwnerMarketQuotes, OwnerQuote } from "./market-types";

type QuoteSnapshot = { type: "snapshot"; data: OwnerMarketQuotes };
type QuoteUpdate = { type: "quotes"; session: MarketSession; quotes: OwnerQuote[] };
type OwnerQuoteFrame = QuoteSnapshot | QuoteUpdate | MarketStreamStatus;

export type OwnerQuoteStreamState = { data?: OwnerMarketQuotes; status?: MarketStreamStatus };

export function parseOwnerQuoteFrame(raw: unknown, requested: ReadonlySet<string>): OwnerQuoteFrame | undefined {
  const frame = marketFrameObject(raw);
  if (!frame) return;
  if (frame.type === "status") return parseMarketStatus(frame);
  if (frame.type === "snapshot") {
    const data = parseOwnerMarketQuotes(frame, requested);
    if (data) return { type: "snapshot", data };
  }
  if (frame.type === "quotes" && isMarketSession(frame.session) && isOwnerQuoteBatch(frame.quotes, requested) && frame.quotes.length) {
    return { type: "quotes", session: frame.session, quotes: frame.quotes };
  }
}

export function applyOwnerQuoteFrame(state: OwnerQuoteStreamState, frame: OwnerQuoteFrame): OwnerQuoteStreamState {
  if (frame.type === "status") {
    if (state.status?.state === frame.state && state.status.reason === frame.reason) return state;
    return frame.state === "unavailable" ? { status: frame } : { ...state, status: frame };
  }
  if (frame.type === "snapshot") {
    return { data: frame.data, status: state.status?.state === "unavailable" ? undefined : state.status };
  }
  if (!state.data || state.status?.state === "unavailable") return state;

  const { data } = state;
  const quotes = new Map(data.quotes.map((quote) => [quote.instrumentId, quote]));
  const unknown = new Set(data.unknown);
  let updated = false;
  for (const quote of frame.quotes) {
    if (unknown.has(quote.instrumentId)) continue;
    const previous = quotes.get(quote.instrumentId);
    if (previous && Date.parse(previous.asOf) > Date.parse(quote.asOf)) continue;
    quotes.set(quote.instrumentId, quote);
    updated = true;
  }
  const session = frame.session;
  if (!updated && data.session.status === session.status && data.session.opensAt === session.opensAt &&
    data.session.closesAt === session.closesAt) return state;
  return { ...state, data: { ...data, session, quotes: [...quotes.values()] } };
}

export function shouldPollOwnerQuotes(connection: MarketConnection) {
  return connection === "reconnecting" || connection === "disconnected";
}
