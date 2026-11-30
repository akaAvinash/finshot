"use client";

import { useRef, useState, type MouseEvent } from "react";
import { RefreshCw, Search } from "lucide-react";
import { DataState } from "@/components/data-state";
import { PageHeading } from "@/components/page-heading";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { useNotification } from "@/components/ui/notifications";
import { Status } from "@/components/ui/status";
import type { Instrument, InstrumentQuote, MarketTimeframe } from "@/lib/api/market-types";
import { isInstrumentId, type MarketMode } from "@/lib/api/market-client";
import { demoInstruments } from "@/lib/api/market-fixture";
import type { MarketStreamMode } from "@/lib/api/market-stream";
import type { MarketChartScenario } from "@/lib/api/market-mock";
import { updateWatchlist, useWatchlist } from "@/lib/market/watchlist";
import { InstrumentSearch } from "./instrument-search";
import { MarketChartPanel } from "./market-chart-panel";
import { MarketPreviewControls } from "./market-preview-controls";
import { InstrumentDetails, MarketOverviewCards, MarketSession } from "./market-summary";
import { MarketWatchlist } from "./market-watchlist";
import { streamQuoteStatus, useLiveMarket } from "./use-live-market";
import { useMarketSnapshot, useStreamDemoCatalog, type ChartRequest } from "./use-market-data";
import { ownerQuoteBatch, ownerQuoteStatus, useOwnerMarketQuotes } from "./use-owner-market-quotes";

const overviewIds = ["NSE:NIFTY50", "NSE:BANKNIFTY", "NSE:FINNIFTY", "NSE:RELIANCE"];
const defaultRequest: ChartRequest = { instrumentId: overviewIds[0], timeframe: "15m", scenario: "ready" };
const initialInstrument: Instrument = {
  id: defaultRequest.instrumentId, symbol: "NIFTY 50", name: "NSE Nifty 50", exchange: "NSE", currency: "INR", kind: "index", aliases: [],
};
const knownInstruments = new Map(demoInstruments.map((instrument) => [instrument.id, instrument]));

export function Markets({ mode = "preview", stream }: { mode?: MarketMode; stream?: MarketStreamMode }) {
  const { snapshot, retry } = useMarketSnapshot(mode, !stream);
  const owner = stream === "kite";
  const { catalog, retryCatalog } = useStreamDemoCatalog(stream === "mock");
  const [request, setRequest] = useState(defaultRequest);
  const [ownerInstruments, setOwnerInstruments] = useState<ReadonlyMap<string, Instrument>>(new Map());
  const [searchOpen, setSearchOpen] = useState(false);
  const searchOpener = useRef<HTMLButtonElement | null>(null);
  const watchlist = useWatchlist();
  const ownerIds = owner ? [...new Set([...overviewIds, ...watchlist, request.instrumentId])].filter(isInstrumentId) : [];
  const { result: batchResult, now, retry: retryBatch } = useOwnerMarketQuotes(owner ? ownerQuoteBatch([...overviewIds, ...watchlist]) : "");
  const notify = useNotification();

  function openSearch(event: MouseEvent<HTMLButtonElement>) {
    searchOpener.current = event.currentTarget;
    setSearchOpen(true);
  }

  function selectInstrument(instrumentId: string) {
    setRequest((current) => current.instrumentId === instrumentId ? current : { ...current, instrumentId });
  }

  function selectTimeframe(timeframe: MarketTimeframe) {
    setRequest((current) => current.timeframe === timeframe ? current : { ...current, timeframe });
  }

  function selectScenario(scenario: MarketChartScenario) {
    setRequest((current) => ({ ...current, scenario }));
  }

  function toggleWatchlist(instrument: Instrument, add: boolean) {
    if (add) rememberInstrument(instrument);
    updateWatchlist(instrument.id, add);
    notify(`${instrument.symbol} ${add ? "added to" : "removed from"} watchlist`);
  }

  function rememberInstrument(instrument: Instrument) {
    if (!owner) return;
    setOwnerInstruments((current) => new Map(current).set(instrument.id, instrument));
  }

  const snapshotData = snapshot.status === "ready" ? snapshot.data : undefined;
  const catalogData = catalog.status === "ready" ? catalog.data : undefined;
  const catalogSource = owner ? "market" : stream ? catalogData?.source : snapshotData?.catalogSource;
  const instruments = owner ? ownerIds.map((id): Instrument => {
    const symbol = id.slice("NSE:".length);
    return ownerInstruments.get(id) ?? knownInstruments.get(id) ??
      { id, symbol, name: symbol, exchange: "NSE", currency: "INR", kind: "equity", aliases: [] };
  }) : stream ? catalogData?.instruments ?? [initialInstrument] : snapshotData?.instruments ?? [];
  const snapshotQuotes = new Map(snapshotData?.overview.quotes.map((quote) => [quote.instrumentId, quote]));
  const instrument = instruments.find(({ id }) => id === request.instrumentId) ??
    (stream ? initialInstrument : instruments.find(({ id }) => snapshotQuotes.has(id)));
  const activeId = instrument?.id ?? request.instrumentId;
  const live = useLiveMarket(Boolean(stream), activeId, request);
  const streamSnapshot = stream ? live.snapshot : undefined;
  const quoteStatus = stream ? streamQuoteStatus(live, stream) : undefined;
  const selectedQuote = stream ? streamSnapshot?.quote : snapshotQuotes.get(activeId);
  const batchData = batchResult.status === "ready" && live.connection !== "signed-out" && live.connection !== "forbidden"
    ? batchResult.data : undefined;
  const quotes = stream ? new Map<string, InstrumentQuote>() : snapshotQuotes;
  const quoteStatuses = stream ? new Map<string, string>() : undefined;
  let latestQuoteAt: string | undefined;

  if (batchData) {
    for (const quote of batchData.quotes) {
      quotes.set(quote.instrumentId, quote);
      quoteStatuses?.set(quote.instrumentId, ownerQuoteStatus(quote, batchData.session, now));
      if (!latestQuoteAt || Date.parse(quote.asOf) > Date.parse(latestQuoteAt)) latestQuoteAt = quote.asOf;
    }
  }
  if (stream === "mock") {
    if (streamSnapshot) quotes.set(streamSnapshot.quote.instrumentId, streamSnapshot.quote);
    if (quoteStatus) quoteStatuses?.set(activeId, quoteStatus);
  }
  const eligibleIds = new Set(instruments.filter(({ id }) => stream || quotes.has(id)).map(({ id }) => id));
  const summaryIds = overviewIds.some((id) => eligibleIds.has(id)) ? overviewIds : [...eligibleIds].slice(0, 4);
  const overviewItems = summaryIds.flatMap((id) => {
    const item = instruments.find((candidate) => candidate.id === id);
    return item && eligibleIds.has(id) ? [{ instrument: item, quote: quotes.get(id), status: quoteStatuses?.get(id) }] : [];
  });
  const canFind = Boolean(catalogSource && instruments.length);
  const sourceLabel = stream === "kite" ? "Zerodha market data" : stream === "mock" ? "Simulated market data" :
    mode === "preview" ? "Demo data" : snapshotData?.overview.source === "demo" ? "Backend demo data" : "Market API";

  return (
    <div className="space-y-4 sm:space-y-5">
      <PageHeading title="Markets" description="Explore NSE instruments, price action and your watchlist." actions={
        <>
          <Status tone="accent" dot>{sourceLabel}</Status>
          <Button variant="outline" onClick={openSearch} disabled={!canFind}>
            <Search aria-hidden /> Find instrument
          </Button>
          {!stream && mode === "staging" && <Button variant="outline" onClick={retry} disabled={snapshot.status !== "ready"}>
            <RefreshCw aria-hidden /> Refresh market data
          </Button>}
          {mode === "preview" && <MarketPreviewControls scenario={request.scenario} onApply={selectScenario} />}
        </>
      } />
      {!stream && snapshot.status === "loading" && (
        <Card role="status" aria-label="Loading market overview" className="motion-safe:animate-pulse p-6 text-sm text-muted-foreground">
          {mode === "preview" ? "Loading sample market data…" : "Loading market data…"}
        </Card>
      )}
      {!stream && snapshot.status === "error" && (
        <DataState error title="Market overview could not load" description={mode === "preview" ? "Try loading the demo snapshot again." : "The market API did not return an available snapshot."}
          action={<Button variant="outline" onClick={retry}>Retry overview</Button>} />
      )}
      {stream === "mock" && catalog.status === "error" && (
        <DataState error title="Instrument list could not load" description="The chart can still use the market stream. Retry to search for other symbols."
          action={<Button variant="outline" onClick={retryCatalog}>Retry instrument list</Button>} />
      )}
      {owner && batchResult.status === "loading" && <p role="status" className="text-sm text-muted-foreground">Loading market quotes…</p>}
      {owner && batchResult.status === "error" && (
        <DataState error title="Market quotes could not load" description={batchResult.message}
          action={<Button variant="outline" onClick={retryBatch}>Retry market quotes</Button>} />
      )}
      {(stream || snapshotData) && (
        <>
          {snapshotData && !stream && <MarketSession {...snapshotData.overview} />}
          {batchData && <MarketSession session={batchData.session} source={batchData.source} asOf={latestQuoteAt} />}
          {overviewItems.length > 0 && <MarketOverviewCards items={overviewItems} activeId={activeId} onSelect={selectInstrument} />}
          <div className="grid items-start gap-4 min-[1160px]:grid-cols-[minmax(0,2.05fr)_minmax(18.5rem,1fr)] sm:gap-5">
            {instrument && (stream || selectedQuote) ? (
              <MarketChartPanel instrument={instrument} quote={selectedQuote} request={request} mode={mode}
                stream={stream ? { provider: stream, market: live } : undefined} watched={watchlist.includes(instrument.id)}
                onTimeframe={selectTimeframe} onToggle={toggleWatchlist} onRestore={() => selectScenario("ready")} />
            ) : (
              <DataState title="No quotes available" description={instrument ? "Select a different instrument to view its chart." : "The market snapshot has no instruments with quotes."}
                action={<Button variant="outline" onClick={retry}>Refresh overview</Button>} />
            )}
            <MarketWatchlist instruments={instruments} quotes={quotes} activeId={activeId} ids={watchlist}
              canFind={canFind} quoteStatuses={quoteStatuses}
              onSelect={selectInstrument} onToggle={toggleWatchlist} onFind={openSearch} />
          </div>
          {instrument && (stream || selectedQuote) && <InstrumentDetails instrument={instrument} quote={selectedQuote}
            demo={!stream && snapshotData?.overview.source === "demo"} quoteStatus={quoteStatus} asOf={streamSnapshot?.asOf} />}
          {catalogSource && <InstrumentSearch open={searchOpen} onOpenChange={setSearchOpen} instruments={instruments} source={catalogSource}
            ownerSearch={owner} watchlist={watchlist} onSelect={(instrument) => {
              rememberInstrument(instrument);
              selectInstrument(instrument.id);
            }} onToggle={toggleWatchlist} onClose={() => searchOpener.current?.focus()} />}
        </>
      )}
    </div>
  );
}
