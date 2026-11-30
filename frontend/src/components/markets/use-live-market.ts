"use client";

import { useEffect, useState } from "react";
import { checkMarketStreamSession, marketStreamCloseAction, marketStreamRetryDelay, marketStreamTimeout, marketStreamUrl, parseMarketFrame, type FeedState, type MarketConnection, type MarketStreamFrame, type MarketStreamMode } from "@/lib/api/market-stream";
import type { ChartRequest } from "./use-market-data";

type Snapshot = Extract<MarketStreamFrame, { type: "snapshot" }>;
type Update = Extract<MarketStreamFrame, { type: "update" }>;
type Connection = MarketConnection;
type LiveMarket = { connection: Connection; feed?: FeedState; snapshot?: Snapshot };
export type LiveMarketView = LiveMarket & { retry: () => void };

const quoteStaleAfter = 30_000;
const connecting: LiveMarket = { connection: "connecting" };

function updateSnapshot(snapshot: Snapshot, update: Update): Snapshot {
  const last = snapshot.history.candles.at(-1);
  const candleTime = Date.parse(update.candle.time);
  const lastTime = last ? Date.parse(last.time) : -Infinity;
  if (Date.parse(update.asOf) < Date.parse(snapshot.asOf) || candleTime < lastTime) return snapshot;

  const candles = candleTime === lastTime ? snapshot.history.candles.slice(0, -1) : snapshot.history.candles.slice();
  candles.push(update.candle);
  return {
    type: "snapshot", asOf: update.asOf, quote: update.quote,
    history: { ...snapshot.history, asOf: update.asOf, freshness: "fresh", candles },
  };
}

export function streamQuoteStatus(market: LiveMarket, mode: MarketStreamMode) {
  const { connection, feed, snapshot } = market;
  if (!snapshot) return connection === "connecting" || connection === "reconnecting" ? "Waiting for quote" : "Quote unavailable";
  if (mode === "mock") return connection === "connected" && feed === "live" ? "Simulated quote" : "Last simulated quote";
  if (connection === "connected" && feed === "live") return "Live exchange quote";
  if (connection === "connected" && feed === "closed") return "Market closed";
  return "Stale quote";
}

export function useLiveMarket(enabled: boolean, instrumentId: string, request: ChartRequest): LiveMarketView {
  const [settled, setSettled] = useState<{ instrumentId: string; request: ChartRequest; revision: number; market: LiveMarket }>();
  const [revision, setRevision] = useState(0);
  const current = enabled && settled?.request === request && settled.instrumentId === instrumentId && settled.revision === revision;

  useEffect(() => {
    if (!enabled) return;
    const abort = new AbortController();
    const selection = { instrumentId, timeframe: request.timeframe };
    let socket: WebSocket | undefined;
    let retryTimer: ReturnType<typeof setTimeout> | undefined;
    let watchdog: ReturnType<typeof setTimeout> | undefined;
    let attempts = 0;
    let receivedSnapshot = false;
    let snapshot: Snapshot | undefined;
    let feed: FeedState | undefined;
    let lastFrameAt = 0;
    let snapshotReceivedAt = 0;
    let lastConnection: Connection = "connecting";

    function publish(connection: Connection) {
      const freshness = feed === "live" && snapshot && (snapshot.history.freshness === "stale" ||
        Date.now() - Date.parse(snapshot.asOf) >= quoteStaleAfter) ? "stale" : feed;
      lastConnection = connection;
      const next = { connection, snapshot, feed: freshness };
      setSettled((previous) => previous?.request === request && previous.instrumentId === instrumentId && previous.revision === revision &&
        previous.market.connection === next.connection && previous.market.snapshot === next.snapshot && previous.market.feed === next.feed
        ? previous : { instrumentId, request, revision, market: next });
    }

    function stop(connection: "signed-out" | "forbidden") {
      snapshot = undefined;
      feed = undefined;
      publish(connection);
    }

    async function revalidateSession(attempt = 0) {
      const session = await checkMarketStreamSession(AbortSignal.any([abort.signal, AbortSignal.timeout(8000)]));
      if (abort.signal.aborted) return;
      if (session === "signed-out" || session === "forbidden") return stop(session);
      if (session === "eligible") return scheduleReconnect();
      const delay = marketStreamRetryDelay(attempt);
      if (delay === undefined) return publish("disconnected");
      retryTimer = setTimeout(() => void revalidateSession(attempt + 1), delay);
    }

    function scheduleReconnect() {
      const delay = marketStreamRetryDelay(attempts++);
      if (delay === undefined) return publish("disconnected");
      retryTimer = setTimeout(connect, delay);
    }

    function reconnect(code: number) {
      const action = marketStreamCloseAction(code);
      if (action === "signed-out" || action === "forbidden") return stop(action);
      if (action === "disconnected") return publish(action);

      publish("reconnecting");
      if (action === "check-session") void revalidateSession();
      else scheduleReconnect();
    }

    function disconnect(connection: WebSocket, code: number) {
      if (socket !== connection || abort.signal.aborted) return;
      clearTimeout(watchdog);
      socket = undefined;
      connection.close();
      reconnect(code);
    }

    function connect() {
      receivedSnapshot = false;
      feed = undefined;
      lastFrameAt = Date.now();
      let connection: WebSocket;
      try {
        connection = new WebSocket(marketStreamUrl(window.location.origin, selection));
      } catch {
        publish("disconnected");
        return;
      }
      socket = connection;
      watchdog = setTimeout(() => disconnect(connection, 1006), marketStreamTimeout);

      connection.onclose = ({ code }) => disconnect(connection, code);
      connection.onmessage = ({ data }) => {
        if (socket !== connection || abort.signal.aborted) return;
        const frame = parseMarketFrame(data, selection);
        if (!frame) return;
        if (frame.type === "snapshot") {
          if (receivedSnapshot) return;
          receivedSnapshot = true;
          snapshotReceivedAt = Date.now();
          clearTimeout(watchdog);
          snapshot = frame;
        } else {
          if (!receivedSnapshot || !snapshot) return;
          if (frame.type === "status") feed = frame.state;
          else snapshot = updateSnapshot(snapshot, frame);
        }
        lastFrameAt = Date.now();
        if (lastFrameAt - snapshotReceivedAt >= marketStreamTimeout) attempts = 0;
        publish("connected");
      };
    }

    connect();
    const freshnessTimer = setInterval(() => {
      if (!socket || !receivedSnapshot) return;
      if (Date.now() - lastFrameAt >= marketStreamTimeout) disconnect(socket, 1006);
      else publish(lastConnection);
    }, 5000);

    return () => {
      abort.abort();
      clearTimeout(watchdog);
      clearTimeout(retryTimer);
      clearInterval(freshnessTimer);
      if (socket) {
        socket.onclose = null;
        socket.onmessage = null;
        socket.close();
      }
    };
  }, [enabled, instrumentId, request, revision]);

  function retry() {
    setRevision((current) => current + 1);
  }

  return { ...(current ? settled.market : connecting), retry };
}
