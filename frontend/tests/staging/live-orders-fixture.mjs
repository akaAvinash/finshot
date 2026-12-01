const armingPath = "/api/v1/live/arming";
const killPath = "/api/v1/live/kill-switch";
const probesPath = "/api/v1/live/latency-probes";
const uuid = /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i;
const error = (status, code, message = code) => [status, { code, message }];
const now = () => new Date().toISOString();
const instruments = [
  { id: "NSE:NIFTY50", symbol: "NIFTY 50", name: "NSE Nifty 50", kind: "index", aliases: ["nifty"] },
  { id: "NSE:SBIN", symbol: "SBIN", name: "State Bank of India", aliases: ["sbi"] },
  { id: "NSE:M&M", symbol: "M&M", name: "Mahindra & Mahindra", aliases: ["mahindra"] },
  { id: "NSE:ETERNAL", symbol: "ETERNAL", name: "Eternal Limited", aliases: [] },
].map((item) => ({ kind: "equity", ...item, exchange: "NSE", currency: "INR" }));
const prices = new Map([["NSE:M&M", 250], ["NSE:ETERNAL", 100.05]]);
const quotePrices = new Map([...prices, ["NSE:NIFTY50", 23200], ["NSE:SBIN", 575]]);

export function probeInstruments(query, limit) {
  const term = query?.trim().toLowerCase();
  if (!term || limit !== "20") return error(400, "INVALID_REQUEST");
  const matching = instruments.filter(({ id, symbol, name, aliases }) =>
    [id, symbol, name, ...aliases].some((candidate) => candidate.toLowerCase().includes(term)));
  return [200, { source: "market", instruments: matching, truncated: false }];
}

export function probeQuotes(instrumentIds, mode) {
  const ids = instrumentIds?.split(",") ?? [];
  if (!ids.length || ids.length > 100 || new Set(ids).size !== ids.length ||
      ids.some((id) => !/^NSE:[A-Z0-9_.&-]+$/.test(id))) return error(400, "INVALID_REQUEST");
  if (mode === "unavailable") return error(503, "MARKET_DATA_UNAVAILABLE");
  const currentTime = Date.now();
  const quotes = ids.flatMap((instrumentId) => {
    const lastPrice = quotePrices.get(instrumentId);
    if (lastPrice === undefined) return [];
    const price = lastPrice + (mode === "moving" && instrumentId === "NSE:ETERNAL" ? 1.25 : 0);
    const ageMs = instrumentId === "NSE:SBIN" ? 60_000 : mode === "stale" ? 30_000 : 0;
    return [{ instrumentId, price, previousClose: price - 1, change: 1, changePercent: 100 / (price - 1),
      open: price - 1, high: price + 1, low: price - 1, volume: instrumentId === "NSE:NIFTY50" ? null : 100,
      trend: "up", asOf: new Date(currentTime - ageMs).toISOString() }];
  });
  return [200, {
    source: "market", unknown: ids.filter((id) => !quotePrices.has(id)),
    session: {
      exchange: "NSE", timezone: "Asia/Kolkata", status: mode === "closed" ? "closed" : "open",
      opensAt: new Date(currentTime - 3_600_000).toISOString(),
      closesAt: new Date(currentTime + (mode === "closed" ? -60_000 : 3_600_000)).toISOString(),
    },
    quotes,
  }];
}

export function createLiveOrdersFixture() {
  let mode = "disabled";
  let arming = { armed: false };
  let killSwitch = { engaged: false, revision: 0, updatedBy: "owner", updatedAt: now() };
  const probes = new Map();
  let starts = 0;
  let postAttempts = 0;

  function setKillSwitch(engaged, updatedBy, reason) {
    killSwitch = { engaged, revision: killSwitch.revision + 1, updatedBy, updatedAt: now(), reason };
    if (engaged) arming = { armed: false };
  }

  function handle({ path, method, body, key, steppedUp }) {
    const needsStepUp = method === "POST" || (method === "PUT" && (path === armingPath || body?.engaged === false));
    if (needsStepUp && !steppedUp) return error(403, "STEP_UP_REQUIRED");
    if (mode === "disabled" && (method === "POST" || (method === "PUT" && path === armingPath))) {
      return error(503, "LIVE_ORDERS_UNAVAILABLE");
    }

    if (path === armingPath) {
      if (method === "GET") return [200, arming];
      if (method === "DELETE" && body === undefined) {
        arming = { armed: false };
        return [200, arming];
      }
      if (killSwitch.engaged) return error(403, "LIVE_KILL_SWITCH_ENGAGED");
      if (method !== "PUT" || body?.maxOrders !== 2 || body.durationSeconds !== 600) {
        return error(400, "INVALID_REQUEST");
      }
      if (!prices.has(body.instrumentId) || (mode === "restricted" && body.instrumentId !== "NSE:M&M")) {
        return error(404, "NOT_FOUND", "That instrument is not enabled for live orders.");
      }
      arming = { armed: true, instrumentId: body.instrumentId, ordersRemaining: 2, armedAt: now(),
        expiresAt: new Date(Date.now() + body.durationSeconds * 1000).toISOString() };
      return [200, arming];
    }

    if (path === killPath) {
      if (method === "GET") return [200, killSwitch];
      if (method !== "PUT" || typeof body?.engaged !== "boolean") return error(400, "INVALID_REQUEST");
      if (body.revision !== killSwitch.revision) return error(409, "REVISION_CONFLICT", "The kill switch changed.");
      setKillSwitch(body.engaged, "owner");
      return [200, killSwitch];
    }

    if (path === probesPath && method === "POST") {
      postAttempts += 1;
      if (!uuid.test(key ?? "")) return error(400, "INVALID_REQUEST");
      if (probes.has(key)) return [200, probes.get(key).probe];
      if (killSwitch.engaged) return error(403, "LIVE_KILL_SWITCH_ENGAGED");
      if (!arming.armed) return error(403, "LIVE_ORDERS_NOT_ARMED");
      if (body?.instrumentId !== arming.instrumentId || body.quantity !== 1 || body.product !== "MIS" ||
          body.holdSeconds !== 300 || !Number.isInteger(body.maxBuyPricePaise) || body.maxBuyPricePaise <= 0) {
        return error(400, "INVALID_REQUEST");
      }
      if (body.maxBuyPricePaise > 50_000) return error(403, "LIVE_LIMIT_EXCEEDED", "The order value is above the live limit.");
      if (body.maxBuyPricePaise < Math.round(prices.get(body.instrumentId) * 100)) {
        return error(403, "RISK_BLOCKED", "The best ask is above the maximum buy price.");
      }

      const { instrumentId, quantity, holdSeconds } = body;
      const probe = { probeId: key, state: "buying", instrumentId, quantity, holdSeconds,
        createdAt: now(), updatedAt: now(), timings: {} };
      starts += 1;
      probes.set(key, { probe, reads: 0 });
      arming = { armed: false };
      if (mode === "response-lost") return error(503, "API_UNAVAILABLE");
      return [202, probe];
    }

    if (method === "GET" && path.startsWith(`${probesPath}/`)) {
      const row = probes.get(path.slice(probesPath.length + 1));
      if (!row) return error(404, "NOT_FOUND");
      row.reads += 1;
      const { probe } = row;
      if (row.reads === 1) {
        probe.state = "holding";
        probe.timings = { reservationUs: 0, appUs: 240, buyAckUs: 1210, buyFillUs: 980, connectionReused: false };
      } else if (row.reads === 2 && mode === "exit-failed") {
        probe.state = "exit_failed";
        probe.failureCode = "SELL_NOT_FILLED";
        setKillSwitch(true, "system", "PROBE_EXIT_FAILED");
      } else if (row.reads === 2) {
        probe.state = "completed";
        probe.timings.sellTotalUs = 860;
        probe.timings.kiteBuyExchangeTimestamp = "2026-11-30T10:00:00+05:30";
        probe.realizedPnlPaise = -4;
      }
      return [200, probe];
    }
    return error(404, "NOT_FOUND");
  }

  return {
    handle,
    setMode: (nextMode) => { mode = nextMode; },
    advanceRevision: () => setKillSwitch(killSwitch.engaged, "owner"),
    startCounts: () => ({ starts, postAttempts }),
  };
}
