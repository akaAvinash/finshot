"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { Status } from "@/components/ui/status";
import { formatAgentTime, severityLabels } from "@/lib/agents";
import type { OwnerScannerFeedStatus, OwnerScannerSignal, OwnerScannerSnapshot } from "@/lib/api/owner-scanner-client";
import { ownerInstrument } from "@/lib/market/owner-instruments";
import type { ScannerView } from "./use-owner-scanner";

const feedLabels = {
  live: "Live",
  closed: "Market closed",
  stale: "Feed stale",
  tokenExpired: "Zerodha session ended",
  disconnected: "Reconnecting",
} satisfies Record<OwnerScannerFeedStatus, string>;

const ruleLabels = {
  PRICE_MOVE: "Price move",
  FAST_MOVE: "Fast move",
  DAY_RANGE_BREAK: "Day range break",
  WIDE_SPREAD: "Wide spread",
  FEED_DEGRADED: "Feed degraded",
  FEED_RESTORED: "Feed restored",
} satisfies Record<OwnerScannerSignal["ruleId"], string>;

const quoteLabels = { fresh: "Fresh", stale: "Stale", noData: "No quote yet", unknown: "Unknown instrument" };
const signalsPerPage = 25;

function DataAge({ at, now }: { at: string; now: number }) {
  const seconds = Math.max(0, Math.floor((now - Date.parse(at)) / 1000));
  let age = `${seconds} s ago`;
  if (seconds >= 86400) age = `${Math.floor(seconds / 86400)} d ago`;
  else if (seconds >= 3600) age = `${Math.floor(seconds / 3600)} hr ago`;
  else if (seconds >= 60) age = `${Math.floor(seconds / 60)} min ago`;
  return <time dateTime={at} title={formatAgentTime(at)} className="tabular-nums">{age}</time>;
}

function InstrumentLabel({ id }: { id: string }) {
  return <>
    <span className="font-semibold">{ownerInstrument(id).symbol}</span>
    <span className="text-xs text-muted-foreground">{id}</span>
  </>;
}

function SignalRow({ signal, now }: { signal: OwnerScannerSignal; now: number }) {
  return <li className="space-y-2 rounded-lg border border-border p-3 wrap-anywhere">
    <div className="flex flex-wrap items-baseline gap-x-2 gap-y-1 text-sm">
      {signal.kind === "rule" ? <InstrumentLabel id={signal.instrumentId} /> : <span className="font-semibold">Feed event</span>}
      <Status>{ruleLabels[signal.ruleId]}</Status>
      <Status tone={signal.severity === "warning" ? "accent" : "neutral"}>{severityLabels[signal.severity]}</Status>
    </div>
    <p className="text-sm">{signal.reason}</p>
    <dl className="flex flex-wrap gap-x-4 gap-y-1 text-xs text-muted-foreground [&>div]:flex [&>div]:gap-1.5">
      {signal.kind === "rule" && <div>
        <dt>Data age</dt>
        <dd><DataAge at={signal.quoteTimestamp} now={now} /></dd>
      </div>}
      <div>
        <dt>Flagged</dt>
        <dd><time dateTime={signal.observedAt}>{formatAgentTime(signal.observedAt)}</time></dd>
      </div>
      <div>
        <dt>Feed at observation</dt>
        <dd>{feedLabels[signal.feedStatus]}</dd>
      </div>
    </dl>
  </li>;
}

function ScannerReadout({ snapshot, now }: { snapshot: OwnerScannerSnapshot; now: number }) {
  const { status, signals } = snapshot;
  const [shown, setShown] = useState(signalsPerPage);

  return <>
    <section aria-label="Market scanner status" className="space-y-2 rounded-lg border border-border bg-surface-raised/35 p-3">
      <h3 className="text-sm font-medium">Zerodha feed</h3>
      <div className="flex flex-wrap items-center gap-2 text-xs text-muted-foreground" role="status">
        <Status tone={status.feed.status === "live" ? "positive" : "neutral"} dot>{feedLabels[status.feed.status]}</Status>
        {status.feed.status === "tokenExpired" && <Link href="/brokers" className="font-medium underline underline-offset-2">Reconnect in Brokers</Link>}
        <Status tone={status.evaluating ? "positive" : "neutral"}>{status.evaluating ? "Scanning" : "Paused"}</Status>
        <span>Quotes stale after {status.staleAfterSeconds} s</span>
      </div>
    </section>
    <section aria-labelledby="live-scanner-instruments" className="space-y-2">
      <h3 id="live-scanner-instruments" className="text-sm font-semibold">Watched instruments</h3>
      <ul className="divide-y divide-border rounded-lg border border-border">
        {status.instruments.map(({ instrumentId, quoteState, quoteTimestamp, lastSignalAt }) => {
          const freshness = quoteState === "fresh" && quoteTimestamp &&
            now - Date.parse(quoteTimestamp) > status.staleAfterSeconds * 1000 ? "stale" : quoteState;

          return <li key={instrumentId} className="flex flex-wrap items-center gap-x-4 gap-y-1 px-3 py-2 text-sm">
            <div className="flex grow flex-wrap items-baseline gap-x-2"><InstrumentLabel id={instrumentId} /></div>
            <Status tone={freshness === "fresh" ? "positive" : "neutral"}>{quoteLabels[freshness]}</Status>
            <span className="text-xs text-muted-foreground">
              Quote {quoteTimestamp ? <DataAge at={quoteTimestamp} now={now} /> : "unavailable"}
            </span>
            <span className="text-xs text-muted-foreground">
              Last signal {lastSignalAt ? <time dateTime={lastSignalAt}>{formatAgentTime(lastSignalAt)}</time> : "—"}
            </span>
          </li>;
        })}
      </ul>
    </section>
    <details className="rounded-lg border border-border px-3 py-2">
      <summary className="cursor-pointer text-sm font-semibold">Scanner rules</summary>
      <ul className="mt-2 list-disc space-y-1 pl-5 text-sm text-muted-foreground">
        {status.rules.map(({ id, description }) => <li key={id}>{description}</li>)}
      </ul>
    </details>
    <section aria-labelledby="live-scanner-signals" className="space-y-2">
      <h3 id="live-scanner-signals" className="text-sm font-semibold">Scanner signals</h3>
      {signals.length > 0 ? <ul className="space-y-2">
        {signals.slice(0, shown).map((signal) => <SignalRow key={signal.id} signal={signal} now={now} />)}
      </ul> : <p className="text-sm text-muted-foreground">No signals in this scanner run.</p>}
      {shown < signals.length && <Button type="button" size="sm" variant="outline"
        onClick={() => setShown((count) => count + signalsPerPage)}>Show older signals</Button>}
    </section>
  </>;
}

export function ScannerHistory({ view }: { view: ScannerView }) {
  const [now, setNow] = useState(() => Date.now());
  const ready = view.kind === "ready";
  useEffect(() => {
    if (!ready) return;
    const timer = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, [ready]);

  if (view.kind === "hidden") return null;
  return <Card aria-labelledby="live-market-scanner" className="space-y-4 p-4 sm:p-5">
    <h2 id="live-market-scanner" className="font-semibold">Scanner details</h2>
    {view.kind === "loading" && <p role="status" className="text-sm text-muted-foreground">Loading scanner…</p>}
    {view.kind === "disabled" && <p role="status" className="text-sm text-muted-foreground">Market scanner is not enabled.</p>}
    {view.kind === "error" && <p role="alert" className="text-sm text-negative">{view.message}</p>}
    {view.kind === "ready" && <ScannerReadout key={view.snapshot.status.runId} snapshot={view.snapshot} now={now} />}
  </Card>;
}
