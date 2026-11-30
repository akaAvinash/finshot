"use client";

import { useEffect, useState } from "react";
import { isInstrumentId, ownerMarketClient } from "@/lib/api/market-client";
import type { MarketSession, OwnerMarketQuotes, OwnerQuote } from "@/lib/api/market-types";
import { stagingError } from "@/lib/api/staging-client";

type QuoteResult =
  | { status: "loading" }
  | { status: "error"; message: string }
  | { status: "ready"; data: OwnerMarketQuotes };

export function ownerQuoteBatch(ids: string[]) {
  const batch: string[] = [];
  for (const id of new Set(ids)) {
    if (!isInstrumentId(id)) continue;
    // Keep the encoded query within the API proxy's query length limit.
    const query = new URLSearchParams({ instrumentIds: [...batch, id].join(",") });
    if (query.toString().length < 2048) batch.push(id);
    if (batch.length === 100) break;
  }
  return batch.join(",");
}

export function ownerQuoteStatus(quote: OwnerQuote, session: MarketSession, now: number, stale = false) {
  if (session.status === "closed") return "Market closed";
  if (session.status === "preopen") return "Pre-open";
  return stale || now - Date.parse(quote.asOf) >= 30_000 ? "Stale quote" : "Latest exchange quote";
}

export function latestOwnerQuoteAt(quotes: OwnerQuote[]) {
  return quotes.reduce<string | undefined>((latest, { asOf }) =>
    !latest || Date.parse(asOf) > Date.parse(latest) ? asOf : latest, undefined);
}

export function useOwnerMarketQuotes(batch: string, generation: object) {
  const [revision, setRevision] = useState(0);
  const [now, setNow] = useState(0);
  const [settled, setSettled] = useState<{ batch: string; generation: object; revision: number; result: QuoteResult }>();

  useEffect(() => {
    if (!batch) return;
    const controller = new AbortController();
    let poll: ReturnType<typeof setTimeout> | undefined;

    async function refresh() {
      try {
        const data = await ownerMarketClient.getQuotes(batch, controller.signal);
        if (controller.signal.aborted) return;
        setNow(Date.now());
        setSettled({ batch, generation, revision, result: { status: "ready", data } });
      } catch (error) {
        if (controller.signal.aborted) return;
        setSettled({ batch, generation, revision, result: { status: "error", message: stagingError(error, "Market quotes are temporarily unavailable.") } });
      } finally {
        if (!controller.signal.aborted) poll = setTimeout(refresh, 15_000);
      }
    }

    void refresh();
    const clock = setInterval(() => setNow(Date.now()), 5_000);
    return () => {
      controller.abort();
      clearTimeout(poll);
      clearInterval(clock);
    };
  }, [batch, generation, revision]);

  const result: QuoteResult = settled?.batch === batch && settled.generation === generation && settled.revision === revision
    ? settled.result : { status: "loading" };
  return { result, now, retry: () => setRevision((current) => current + 1) };
}
