"use client";

import { useEffect, useMemo, useState } from "react";
import { ownerMarketClient } from "@/lib/api/market-client";
import type { MarketSession, OwnerQuote } from "@/lib/api/market-types";
import { stagingError } from "@/lib/api/staging-client";

const maxQuoteAgeMs = 15000;
const refreshMs = 1000;
const tickPaise = 1;

type QuoteReading = { session: MarketSession; quote?: OwnerQuote };
type QuoteResult = { status: "loading" } | { status: "error"; message: string } | ({ status: "ready" } & QuoteReading);

export async function readProbeQuote(instrumentId: string, signal: AbortSignal): Promise<QuoteReading> {
  const { session, quotes } = await ownerMarketClient.getQuotes(instrumentId, signal);
  return { session, quote: quotes.find((quote) => quote.instrumentId === instrumentId) };
}

export function quoteAgeMs(quote: OwnerQuote, now: number) {
  return now - Date.parse(quote.asOf);
}

export function probeQuoteBlock(result: QuoteResult, now: number) {
  if (result.status === "loading") return "Waiting for the latest market quote.";
  if (result.status === "error") return result.message;
  if (result.session.status !== "open" ||
      now < Date.parse(result.session.opensAt) || now >= Date.parse(result.session.closesAt)) return "The NSE market is closed.";
  if (!result.quote || result.quote.price <= 0) return "A market quote is unavailable for this instrument.";
  const age = quoteAgeMs(result.quote, now);
  if (age < 0 || age > maxQuoteAgeMs) return "The market quote is stale. Wait for a fresh price.";
}

export function suggestedBuyPricePaise(price: number) {
  const lastPaise = Math.round(price * 100);
  if (!Number.isSafeInteger(lastPaise * 201) || lastPaise <= 0) return;
  return Math.ceil(lastPaise * 201 / (200 * tickPaise)) * tickPaise;
}

export function useProbeQuote(instrumentId: string) {
  const selection = useMemo(() => ({ instrumentId }), [instrumentId]);
  const [settled, setSettled] = useState<{ selection: typeof selection; result: QuoteResult }>();
  const [now, setNow] = useState(0);

  useEffect(() => {
    if (!selection.instrumentId) return;
    const controller = new AbortController();
    const { signal } = controller;
    let timer: ReturnType<typeof setTimeout> | undefined;

    async function refresh() {
      if (!document.hidden) {
        try {
          const data = await readProbeQuote(selection.instrumentId, AbortSignal.any([signal, AbortSignal.timeout(5000)]));
          if (!signal.aborted) {
            setNow(Date.now());
            setSettled({ selection, result: { status: "ready", ...data } });
          }
        } catch (error) {
          if (!signal.aborted) setSettled({ selection, result: { status: "error", message: stagingError(error, "Market quotes are unavailable.") } });
        }
      }
      if (!signal.aborted) timer = setTimeout(refresh, refreshMs);
    }

    void refresh();
    const clock = setInterval(() => setNow(Date.now()), 250);
    return () => {
      controller.abort();
      clearTimeout(timer);
      clearInterval(clock);
    };
  }, [selection]);

  const result: QuoteResult = settled?.selection === selection ? settled.result : { status: "loading" };
  return { result, now };
}
