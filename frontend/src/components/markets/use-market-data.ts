"use client";

import { useCallback, useEffect, useState } from "react";
import { marketDataClient, type MarketMode } from "@/lib/api/market-client";
import type { MarketChartScenario } from "@/lib/api/market-mock";
import type { Instrument, MarketCandles, MarketOverview, MarketSource, MarketTimeframe } from "@/lib/api/market-types";

type Result<T> = { status: "loading" } | { status: "error" } | { status: "ready"; data: T };
export type MarketSnapshot = { instruments: Instrument[]; catalogSource: MarketSource; overview: MarketOverview };

export type ChartRequest = { instrumentId: string; timeframe: MarketTimeframe; scenario: MarketChartScenario };

function useMarketRequest<T>(read: (signal: AbortSignal) => Promise<T>, enabled: boolean) {
  const [snapshot, setSnapshot] = useState<Result<T>>({ status: "loading" });
  const [revision, setRevision] = useState(0);

  useEffect(() => {
    if (!enabled) return;
    const controller = new AbortController();
    read(controller.signal)
      .then((data) => {
        if (!controller.signal.aborted) setSnapshot({ status: "ready", data });
      })
      .catch(() => {
        if (!controller.signal.aborted) setSnapshot({ status: "error" });
      });

    return () => controller.abort();
  }, [enabled, read, revision]);

  function retry() {
    setSnapshot({ status: "loading" });
    setRevision((current) => current + 1);
  }

  return { snapshot, retry };
}

export function useMarketSnapshot(mode: MarketMode, enabled = true) {
  const read = useCallback(async (signal: AbortSignal): Promise<MarketSnapshot> => {
    const client = marketDataClient(mode);
    const [{ instruments, source }, overview] = await Promise.all([
      client.getInstruments({ signal }), client.getMarketOverview({ signal }),
    ]);
    return { instruments, catalogSource: source, overview };
  }, [mode]);
  return useMarketRequest(read, enabled);
}

export function useStreamDemoCatalog(enabled: boolean) {
  const read = useCallback((signal: AbortSignal) => marketDataClient("staging").getInstruments({ signal }), []);
  const { snapshot, retry } = useMarketRequest(read, enabled);
  return { catalog: snapshot, retryCatalog: retry };
}

export function useMarketCandles(request: ChartRequest, mode: MarketMode, instrumentId: string, enabled = true): Result<MarketCandles> {
  const [settled, setSettled] = useState<{ request: ChartRequest; instrumentId: string; result: Result<MarketCandles> }>();

  useEffect(() => {
    if (!enabled) return;
    const controller = new AbortController();
    const client = marketDataClient(mode, request.scenario);

    client.getMarketCandles(instrumentId, request.timeframe, { signal: controller.signal })
      .then((data) => {
        if (!controller.signal.aborted) setSettled({ request, instrumentId, result: { status: "ready", data } });
      })
      .catch(() => {
        if (!controller.signal.aborted) setSettled({ request, instrumentId, result: { status: "error" } });
      });

    return () => controller.abort();
  }, [enabled, instrumentId, mode, request]);

  return settled?.request === request && settled.instrumentId === instrumentId ? settled.result : { status: "loading" };
}
