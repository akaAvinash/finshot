"use client";

import { useEffect, useMemo, useState } from "react";
import { checkMarketStreamSession, marketStreamCloseAction, marketStreamRetryDelay, marketStreamTimeout, marketStreamUrl, type MarketConnection } from "@/lib/api/market-stream";
import { applyOwnerQuoteFrame, parseOwnerQuoteFrame, type OwnerQuoteStreamState } from "@/lib/api/owner-quote-stream";

type View = OwnerQuoteStreamState & { connection: MarketConnection; now: number; generation: number };
const connecting: View = { connection: "connecting", now: 0, generation: 0 };

export function useOwnerQuoteStream(batch: string) {
  const selection = useMemo(() => ({ batch }), [batch]);
  const [settled, setSettled] = useState<{ selection: typeof selection; revision: number; view: View }>();
  const [revision, setRevision] = useState(0);

  useEffect(() => {
    const { batch } = selection;
    if (!batch) return;
    const abort = new AbortController();
    const requested = new Set(batch.split(","));
    let socket: WebSocket | undefined;
    let retryTimer: ReturnType<typeof setTimeout> | undefined;
    let renderFrame: number | undefined;
    let lastFrameAt = 0;
    let connectedAt = 0;
    let attempts = 0;
    let generation = 0;
    let state: OwnerQuoteStreamState = {};

    function publish(connection: MarketConnection) {
      setSettled({ selection, revision, view: { ...state, connection, now: Date.now(), generation } });
    }

    function scheduleReconnect() {
      const delay = marketStreamRetryDelay(attempts++);
      if (delay === undefined) return publish("disconnected");
      retryTimer = setTimeout(connect, delay);
    }

    async function revalidateSession(attempt = 0) {
      const session = await checkMarketStreamSession(AbortSignal.any([abort.signal, AbortSignal.timeout(8000)]));
      if (abort.signal.aborted) return;
      if (session === "signed-out" || session === "forbidden") return publish(session);
      if (session === "eligible") return scheduleReconnect();
      const delay = marketStreamRetryDelay(attempt);
      if (delay === undefined) return publish("disconnected");
      retryTimer = setTimeout(() => void revalidateSession(attempt + 1), delay);
    }

    function disconnect(connection: WebSocket, code: number) {
      if (socket !== connection || abort.signal.aborted) return;
      socket = undefined;
      connection.close();
      if (renderFrame !== undefined) cancelAnimationFrame(renderFrame);
      renderFrame = undefined;
      state = {};
      generation += 1;
      const action = marketStreamCloseAction(code);
      if (action === "signed-out" || action === "forbidden" || action === "disconnected") return publish(action);
      publish("reconnecting");
      if (action === "check-session") void revalidateSession();
      else scheduleReconnect();
    }

    function connect() {
      lastFrameAt = Date.now();
      let connection: WebSocket;
      try {
        connection = new WebSocket(marketStreamUrl(window.location.origin, { instrumentIds: batch }));
      } catch {
        publish("disconnected");
        return;
      }
      socket = connection;
      let receivedSnapshot = false;
      connection.onopen = () => {
        if (socket !== connection || abort.signal.aborted) return;
        connectedAt = lastFrameAt = Date.now();
      };
      connection.onclose = ({ code }) => disconnect(connection, code);
      connection.onmessage = ({ data }) => {
        if (socket !== connection || abort.signal.aborted) return;
        const frame = parseOwnerQuoteFrame(data, requested);
        if (!frame || (frame.type === "quotes" && !state.data)) return;
        lastFrameAt = Date.now();
        if (lastFrameAt - connectedAt >= marketStreamTimeout) attempts = 0;
        if (receivedSnapshot && state.status?.state === "unavailable" && frame.type === "status" &&
          frame.state !== "unavailable") {
          // The server resumes deltas on this socket. A new subscription gets a fresh snapshot.
          disconnect(connection, 1013);
          return;
        }
        if (frame.type === "snapshot") receivedSnapshot = true;
        const next = applyOwnerQuoteFrame(state, frame);
        if (next === state) return;
        state = next;
        if ((state.data || state.status?.state === "unavailable") && renderFrame === undefined) renderFrame = requestAnimationFrame(() => {
          renderFrame = undefined;
          publish("connected");
        });
      };
    }

    connect();
    const clock = setInterval(() => {
      if (!socket) return;
      if (Date.now() - lastFrameAt >= marketStreamTimeout) disconnect(socket, 1006);
      else if (state.data && renderFrame === undefined) publish("connected");
    }, 5000);

    return () => {
      abort.abort();
      clearTimeout(retryTimer);
      clearInterval(clock);
      if (renderFrame !== undefined) cancelAnimationFrame(renderFrame);
      if (socket) {
        socket.onclose = null;
        socket.onmessage = null;
        socket.onopen = null;
        socket.close();
      }
    };
  }, [selection, revision]);

  const view = settled?.selection === selection && settled.revision === revision ? settled.view : connecting;
  const generation = useMemo(() => ({ selection, revision, disconnects: view.generation }), [selection, revision, view.generation]);
  return { ...view, generation, retry: () => setRevision((current) => current + 1) };
}
