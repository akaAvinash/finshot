"use client";

import Link from "next/link";
import { createContext, useContext, useMemo, type ReactNode } from "react";
import { DataState } from "@/components/data-state";
import { Button } from "@/components/ui/button";
import { Status } from "@/components/ui/status";
import type { OwnerMarketQuotes, OwnerQuote } from "@/lib/api/market-types";
import { shouldPollOwnerQuotes } from "@/lib/api/owner-quote-stream";
import { MarketSession } from "./market-summary";
import { latestOwnerQuoteAt, ownerQuoteStatus, useOwnerMarketQuotes } from "./use-owner-market-quotes";
import { useOwnerQuoteStream } from "./use-owner-quote-stream";

type Denied = "signed-out" | "forbidden";
type OwnerQuoteFeed = {
  data?: OwnerMarketQuotes;
  requested: ReadonlySet<string>;
  quotes: ReadonlyMap<string, OwnerQuote>;
  phase: "connecting" | "delayed" | "live" | "stale" | "closed" | "preopen" | "unavailable" | Denied;
  brokerSessionEnded: boolean;
  error?: string;
  now: number;
  retry: () => void;
  retryLive?: () => void;
};

const QuoteFeedContext = createContext<OwnerQuoteFeed | undefined>(undefined);
export const useOwnerQuoteFeed = () => useContext(QuoteFeedContext);

export function OwnerQuoteProvider({ batch, denied, children }: { batch: string; denied?: Denied; children: ReactNode }) {
  const requested = useMemo(() => new Set(batch.split(",")), [batch]);
  const stream = useOwnerQuoteStream(denied ? "" : batch);
  const polling = !denied && shouldPollOwnerQuotes(stream.connection);
  const fallback = useOwnerMarketQuotes(polling ? batch : "", stream.generation);
  if (!batch) return children;

  const reason = stream.status?.reason;
  const state = stream.status?.state;
  const { connection } = stream;
  const source = polling ? (fallback.result.status === "ready" ? fallback.result.data : undefined) :
    connection === "connected" && state !== "unavailable" ? stream.data : undefined;
  const data = source && state === "closed" && source.session.status !== "closed"
    ? { ...source, session: { ...source.session, status: "closed" as const } }
    : source;
  const now = polling ? fallback.now : stream.now;
  const latestAt = data && latestOwnerQuoteAt(data.quotes);
  const stale = state === "stale" || Boolean(latestAt && now - Date.parse(latestAt) >= 30_000);
  let phase: OwnerQuoteFeed["phase"] = "connecting";
  if (denied || connection === "signed-out" || connection === "forbidden") {
    phase = denied ?? (connection === "signed-out" ? "signed-out" : "forbidden");
  } else if (polling) phase = "delayed";
  else if (state === "unavailable") phase = "unavailable";
  else if (state === "closed" || data?.session.status === "closed") phase = "closed";
  else if (data?.session.status === "preopen") phase = "preopen";
  else if (stale) phase = "stale";
  else if (data) phase = "live";

  const value: OwnerQuoteFeed = {
    data, requested, quotes: new Map(data?.quotes.map((quote) => [quote.instrumentId, quote])),
    phase, brokerSessionEnded: reason === "brokerSessionEnded",
    error: polling && fallback.result.status === "error" ? fallback.result.message : undefined,
    now, retry: polling ? fallback.retry : stream.retry,
    retryLive: !denied && connection === "disconnected" ? stream.retry : undefined,
  };
  return <QuoteFeedContext.Provider value={value}>{children}</QuoteFeedContext.Provider>;
}

export function ownerQuoteRowStatus(feed: OwnerQuoteFeed, id: string): string | undefined {
  if (!feed.requested.has(id)) return "Quote unavailable";
  const quote = feed.quotes.get(id);
  if (quote && feed.data) {
    const status = ownerQuoteStatus(quote, feed.data.session, feed.now, feed.phase === "stale");
    return status === "Stale quote" ? status : undefined;
  }
  if (feed.phase === "connecting" || (feed.phase === "live" && !feed.data?.unknown.includes(id))) return "Waiting for quote";
  return "Quote unavailable";
}

export function OwnerQuoteNotice({ retryLabel = "Retry market quotes" }: { retryLabel?: string }) {
  const feed = useOwnerQuoteFeed();
  if (!feed) return null;

  if (feed.phase === "signed-out") return <DataState error title="Your session ended"
    description="Sign in to see Zerodha quotes."
    action={<Button asChild variant="outline"><Link href="/login">Sign in again</Link></Button>} />;
  if (feed.phase === "forbidden") return <DataState error title="Market quotes unavailable"
    description="This session cannot access the owner quote stream." />;
  const retryLive = feed.retryLive && <Button variant="outline" size="sm" onClick={feed.retryLive}>Retry live prices</Button>;
  if (feed.error) return <DataState error title="Market quotes could not load" description={feed.error}
    action={<div className="flex flex-wrap justify-center gap-2">
      <Button variant="outline" size="sm" onClick={feed.retry}>{retryLabel}</Button>
      {retryLive}
    </div>} />;

  const labels = {
    connecting: "Connecting to live prices…",
    delayed: "Delayed quotes · Refresh about every 15 seconds",
    live: "Live quotes",
    stale: "Stale quotes",
    closed: "Closing quotes",
    preopen: "Pre-open quotes",
    unavailable: feed.brokerSessionEnded ? "Zerodha session ended." : "Live prices unavailable",
  };
  return <div className="space-y-2">
    <div className="flex flex-wrap items-center gap-2 text-xs text-muted-foreground" role="status">
      <Status tone={feed.phase === "live" ? "positive" : "neutral"} dot>{labels[feed.phase]}</Status>
      {feed.brokerSessionEnded && <Link href="/brokers" className="font-medium underline underline-offset-2">Reconnect in Brokers</Link>}
      {retryLive}
    </div>
    {feed.data && <MarketSession session={feed.data.session} source={feed.data.source} asOf={latestOwnerQuoteAt(feed.data.quotes)} />}
  </div>;
}
