"use client";

import Link from "next/link";
import { useEffect, useMemo, useState } from "react";
import { ChartNoAxesColumnIncreasing, Crosshair, RefreshCw, TrendingUp, Wallet } from "lucide-react";
import { DashboardSkeleton, DataState } from "@/components/data-state";
import { PageHeading } from "@/components/page-heading";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { Status } from "@/components/ui/status";
import { getDashboardEquity, getDashboardReport, type DashboardPaperData, type PaperEquity } from "@/lib/api/dashboard-client";
import { isInstrumentId } from "@/lib/api/market-client";
import type { PaperReport } from "@/lib/api/paper-report-types";
import { dashboardDate, dashboardLedger } from "@/lib/dashboard-ledger";
import { formatInr, formatSnapshotDate } from "@/lib/format";
import { ownerInstrument, ownerMarketIndexIds } from "@/lib/market/owner-instruments";
import { useWatchlist } from "@/lib/market/watchlist";
import { MarketSession } from "../markets/market-summary";
import { useMarketSnapshot } from "../markets/use-market-data";
import { latestOwnerQuoteAt, ownerQuoteBatch, ownerQuoteStatus, useOwnerMarketQuotes } from "../markets/use-owner-market-quotes";
import { PortfolioChart } from "./portfolio-chart";
import { MarketStrip, MetricGrid, RecentActivity, Watchlist, type DashboardQuote } from "./snapshot-cards";

type PaperLoad<T> = DashboardPaperData<T> | { status: "loading" };

export function StagingDashboard({ today: initialDate, ownerQuotes }: { today: string; ownerQuotes: boolean }) {
  const { snapshot, retry } = useMarketSnapshot("staging", !ownerQuotes);
  const [report, setReport] = useState<PaperLoad<PaperReport>>({ status: "loading" });
  const [equity, setEquity] = useState<PaperLoad<PaperEquity>>({ status: "loading" });
  const [revision, setRevision] = useState(0);
  const [today, setToday] = useState(initialDate);
  const watchlist = useWatchlist();
  const ownerMarket = useOwnerMarketQuotes(ownerQuotes ? ownerQuoteBatch([...ownerMarketIndexIds, ...watchlist]) : "");
  const marketStatus = ownerQuotes ? ownerMarket.result.status : snapshot.status;
  const retryMarket = ownerQuotes ? ownerMarket.retry : retry;

  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    void getDashboardReport(signal).then((result) => {
      if (!signal.aborted) setReport(result);
    });
    void getDashboardEquity(signal).then((result) => {
      if (!signal.aborted) setEquity(result);
    });
    return () => controller.abort();
  }, [revision]);

  function reloadPaper() {
    setReport({ status: "loading" });
    setEquity({ status: "loading" });
    setRevision((value) => value + 1);
    setToday(dashboardDate(new Date()));
  }

  const market = !ownerQuotes && snapshot.status === "ready" ? snapshot.data : null;
  const exchange = ownerQuotes && ownerMarket.result.status === "ready" ? ownerMarket.result.data : undefined;
  const ownerById = new Map(exchange?.quotes.map((quote) => [quote.instrumentId, quote]));

  function ownerRow(id: string): DashboardQuote {
    const { symbol, name } = ownerInstrument(id);
    const quote = ownerById.get(id);
    if (!quote || !exchange) return { symbol, name, status: marketStatus === "loading" ? "Loading quote…" : "Quote unavailable" };

    const status = ownerQuoteStatus(quote, exchange.session, ownerMarket.now);
    return { symbol, name, price: quote.price, changePercent: quote.changePercent, status: status === "Stale quote" ? status : undefined };
  }

  const instruments = market?.instruments;
  const byId = new Map(market?.overview.quotes.map((quote) => [quote.instrumentId, quote]));
  const quotes = (instruments ?? []).flatMap(({ id, symbol, name, kind }) => {
    const quote = byId.get(id);
    return quote ? [{ id, symbol, name, kind, price: quote.price, changePercent: quote.changePercent }] : [];
  });
  const indices = ownerQuotes ? ownerMarketIndexIds.map(ownerRow) : quotes.filter(({ kind }) => kind === "index");
  const savedQuotes = ownerQuotes ? watchlist.filter(isInstrumentId).map(ownerRow) : watchlist.flatMap((id) => {
    const quote = quotes.find((item) => item.id === id);
    return quote ? [quote] : [];
  });
  const paperReport = report.status === "ready" && report.data.reconciliation?.status !== "mismatch" ? report.data : null;
  const ledger = useMemo(() => {
    if (!paperReport) return null;
    const symbols = new Map(instruments?.map(({ id, symbol }) => [id, symbol]));
    if (ownerQuotes) {
      for (const { instrument } of paperReport.journal) {
        if (isInstrumentId(instrument) && !symbols.has(instrument)) symbols.set(instrument, ownerInstrument(instrument).symbol);
      }
    }
    return dashboardLedger(paperReport, today, symbols);
  }, [instruments, ownerQuotes, paperReport, today]);
  const dayPnl = ledger?.dayPnl ?? null;
  const monthPnl = ledger?.monthPnl ?? null;
  const closedTrades = paperReport?.summary.closedTrades ?? 0;
  const winningTrades = paperReport?.summary.winningTrades ?? 0;
  const loading = marketStatus === "loading" || report.status === "loading" || equity.status === "loading";
  const missingSession = report.status === "unauthenticated" || equity.status === "unauthenticated";
  const mismatch = report.status === "ready" && report.data.reconciliation?.status === "mismatch";
  const reportFailed = report.status === "error" || mismatch;

  return (
    <div className="space-y-4 sm:space-y-5">
      <PageHeading title="Trading overview" description="Paper performance and Indian market activity from the staging API."
        actions={<>
          <Status tone="accent" dot>Paper demo</Status>
          <Button variant="outline" disabled={loading} onClick={() => { retryMarket(); reloadPaper(); }}>
            <RefreshCw aria-hidden /> Refresh dashboard
          </Button>
        </>} />

      {marketStatus === "loading" && <p role="status" className="text-sm text-muted-foreground">{ownerQuotes ? "Loading market quotes…" : "Loading market snapshot…"}</p>}
      {marketStatus === "error" && <DataState error title={ownerQuotes ? "Market quotes could not load" : "Market snapshot could not load"}
        description={ownerQuotes && ownerMarket.result.status === "error" ? ownerMarket.result.message : "The market API is unavailable. Paper data can still load."}
        action={<Button variant="outline" onClick={retryMarket}>Retry market data</Button>} />}
      {ownerQuotes && <div className="space-y-3">
        <p className="text-xs text-muted-foreground">Zerodha quotes · Refresh about every 15 seconds</p>
        {exchange && <MarketSession session={exchange.session} source={exchange.source} asOf={latestOwnerQuoteAt(exchange.quotes)} />}
        <MarketStrip indices={indices} label="Zerodha market indices" />
      </div>}
      {market && <div className="space-y-3">
        <MarketSession {...market.overview} />
        {indices.length > 0 ? <MarketStrip indices={indices} label={market.overview.source === "demo" ? "Backend demo market indices" : "Market indices"} />
          : <p className="text-sm text-muted-foreground">No index quotes in this market snapshot.</p>}
      </div>}

      {missingSession && <DataState error title="Paper data requires sign-in" description="Your staging session ended."
        action={<Button asChild variant="outline"><Link href="/login">Sign in again</Link></Button>} />}
      {reportFailed && <DataState error title={mismatch ? "Paper ledger could not reconcile" : "Paper ledger could not load"}
        description={mismatch ? "Ledger-derived metrics are unavailable while the balances disagree." : "The paper report API did not return an available report."}
        action={<Button variant="outline" onClick={reloadPaper}>Retry paper data</Button>} />}
      {report.status === "loading" && <DashboardSkeleton label="Loading paper ledger" />}

      <section aria-label="Paper performance" className="space-y-3">
        {paperReport && <p className="text-xs text-muted-foreground">Backend paper ledger · <time dateTime={paperReport.asOf}>{formatSnapshotDate(paperReport.asOf)}</time></p>}
        <MetricGrid metrics={[
          { label: "Paper equity", value: equity.status === "ready" ? formatInr(equity.data.equityPaise / 100) : "—", icon: Wallet,
            detail: equity.status === "ready" ? `Replay mark · ${formatSnapshotDate(equity.data.asOf)}`
              : { empty: "No paper replay yet", loading: "Loading paper account…", unauthenticated: "Sign-in required", error: "Paper account unavailable" }[equity.status] },
          { label: "Day realised P&L", value: dayPnl === null ? "—" : formatInr(dayPnl, true), pnl: dayPnl, detail: `${today} IST`, icon: TrendingUp },
          { label: "Month realised P&L", value: monthPnl === null ? "—" : formatInr(monthPnl, true), pnl: monthPnl, detail: `${today.slice(0, 7)} IST`, icon: ChartNoAxesColumnIncreasing },
          { label: "Win rate", value: closedTrades > 0 ? `${(winningTrades / closedTrades * 100).toFixed(1)}%` : "—",
            detail: closedTrades > 0 ? `${winningTrades} of ${closedTrades} closed trades` : "No closed-trade ratio available", icon: Crosshair },
        ]} />
        {equity.status === "error" && !reportFailed && <Button variant="outline" size="sm" onClick={reloadPaper}>Retry paper data</Button>}
        {report.status === "empty" && <DataState title="No paper activity yet"
          description="No paper replay or fills are available for this account."
          action={<Button asChild variant="outline"><Link href="/reports">Open Paper Reports</Link></Button>} />}
      </section>

      <div className="grid gap-4 min-[800px]:grid-cols-[minmax(0,1.8fr)_minmax(17.5rem,1fr)] sm:gap-5">
        <Card aria-labelledby="realised-pnl-heading" className="p-4 sm:p-5">
          <h2 id="realised-pnl-heading" className="font-semibold tracking-tight">Cumulative realised P&amp;L</h2>
          <p className="mt-1 text-xs text-muted-foreground">Paper fills by replay date · INR</p>
          {ledger && ledger.points.length > 0 ? <>
            <p className="mt-3 text-xl font-semibold tabular-nums">{formatInr(ledger.points.at(-1)!.value, true)}</p>
            <div className="relative mt-2 min-h-49 sm:min-h-51">
              <PortfolioChart points={ledger.points} label="Cumulative realised paper P&L chart" />
            </div>
          </> : <p className="mt-5 text-sm text-muted-foreground">No realised P&amp;L history to display.</p>}
        </Card>
        {(ownerQuotes || market) && <Watchlist quotes={savedQuotes}
          description={ownerQuotes ? "Saved in this browser · Zerodha quotes" : "Saved in this browser · Market API quotes"}
          empty={ownerQuotes ? "Your watchlist is empty. Add an instrument in Markets." : "No saved instruments have quotes in this snapshot."} />}
      </div>
      {ledger && <RecentActivity trades={ledger.recentTrades} paper />}
    </div>
  );
}
