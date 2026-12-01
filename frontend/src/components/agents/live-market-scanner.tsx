"use client";

import { Radar } from "lucide-react";
import { useEffect, useState } from "react";
import { OwnerQuoteNotice, OwnerQuoteProvider, useOwnerQuoteFeed } from "@/components/markets/owner-quote-feed";
import { Card } from "@/components/ui/card";
import { Status } from "@/components/ui/status";
import { formatAgentTime } from "@/lib/agents";
import { ownerInstrument, ownerMarketIndexIds } from "@/lib/market/owner-instruments";

const referenceInstrument = ownerMarketIndexIds[0];

// UI model for server advisories. The existing paper event API does not supply these.
export type MarketScannerSignal = {
  id: string;
  instrumentId: string;
  reason: string;
  dataAsOf: string;
  flaggedAt: string;
};

function dataAge(dataAsOf: string, now: number) {
  const seconds = Math.max(0, Math.floor((now - Date.parse(dataAsOf)) / 1000));
  if (seconds < 60) return `${seconds} s ago`;
  if (seconds < 3600) return `${Math.floor(seconds / 60)} min ago`;
  if (seconds < 86400) return `${Math.floor(seconds / 3600)} hr ago`;
  return `${Math.floor(seconds / 86400)} d ago`;
}

function ScannerSignalList({ signals }: { signals: readonly MarketScannerSignal[] }) {
  const [now, setNow] = useState<number>();
  useEffect(() => {
    const update = () => setNow(Date.now());
    const initial = window.requestAnimationFrame(update);
    const clock = window.setInterval(update, 1000);
    return () => {
      window.cancelAnimationFrame(initial);
      window.clearInterval(clock);
    };
  }, []);

  return <ul className="space-y-2">
    {signals.map((signal) => <li key={signal.id} className="space-y-2 rounded-lg border border-border p-3 wrap-anywhere">
      <div className="flex flex-wrap items-baseline gap-x-2">
        <h4 className="text-sm font-semibold">{ownerInstrument(signal.instrumentId).symbol}</h4>
        <span className="text-xs text-muted-foreground">{signal.instrumentId}</span>
      </div>
      <p className="text-sm">{signal.reason}</p>
      <dl className="flex flex-wrap gap-x-5 gap-y-1 text-xs text-muted-foreground">
        <div className="flex items-baseline gap-1.5">
          <dt>Data age</dt>
          <dd className="tabular-nums"><time dateTime={signal.dataAsOf} title={formatAgentTime(signal.dataAsOf)}>
            {now === undefined ? formatAgentTime(signal.dataAsOf) : dataAge(signal.dataAsOf, now)}
          </time></dd>
        </div>
        <div className="flex items-baseline gap-1.5">
          <dt>Flagged</dt>
          <dd><time dateTime={signal.flaggedAt}>{formatAgentTime(signal.flaggedAt)}</time></dd>
        </div>
      </dl>
    </li>)}
  </ul>;
}

function ScannerQuoteStatus() {
  const feed = useOwnerQuoteFeed();
  if (feed?.phase === "live" && !feed.quotes.has(referenceInstrument)) {
    return <p role="status" className="text-sm text-muted-foreground">Reference quote unavailable.</p>;
  }
  return <OwnerQuoteNotice />;
}

export function LiveMarketScanner({ signals }: { signals?: readonly MarketScannerSignal[] }) {
  return <Card aria-labelledby="live-market-scanner" className="space-y-4 p-4 sm:p-5">
    <header className="flex flex-wrap items-center justify-between gap-2">
      <h2 id="live-market-scanner" className="flex items-center gap-2 font-semibold">
        <Radar aria-hidden className="size-4 text-accent-foreground" /> Live Market Scanner
      </h2>
      <Status tone="accent">Advisory only</Status>
    </header>
    <div className="space-y-2 rounded-lg border border-border bg-surface-raised/35 p-3">
      <h3 className="text-sm font-medium">Zerodha quote feed · NIFTY 50 reference</h3>
      <OwnerQuoteProvider batch={referenceInstrument}>
        <ScannerQuoteStatus />
      </OwnerQuoteProvider>
    </div>
    <section aria-labelledby="live-scanner-signals" className="space-y-2">
      <h3 id="live-scanner-signals" className="text-sm font-semibold">Scanner signals</h3>
      {signals?.length
        ? <ScannerSignalList signals={signals} />
        : <p className="text-sm text-muted-foreground">
          {signals ? "No signals in the current view." : "Awaiting live signals from the scanner service."}
        </p>}
    </section>
  </Card>;
}
