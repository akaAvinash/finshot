import { expect, test, type WebSocketRoute } from "@playwright/test";
import type { InstrumentQuote, MarketCandle } from "../../src/lib/api/market-types";
import { signInStaging } from "./staging-helpers";

const fixture = "http://127.0.0.1:3102/__fixture";
const ownerPhone = "98765 43227";
const chartStream = /\/api\/v1\/market\/stream\?instrumentId=/;
const quoteStream = /\/api\/v1\/market\/stream\?instrumentIds=/;

test.beforeEach(async ({ page, request }) => {
  expect((await request.post(`${fixture}/reset`)).status()).toBe(204);
  await page.routeWebSocket(quoteStream, (socket) => socket.close({ code: 1000 }));
});

test("keeps the Zerodha chart disabled for other FinShot accounts", async ({ page }) => {
  const sockets: string[] = [];
  await page.routeWebSocket(chartStream, (socket) => { sockets.push(socket.url()); });
  const quotes = "/api/v1/market/owner/quotes?instrumentIds=NSE%3ANIFTY50";
  const search = "/api/v1/market/owner/instruments?query=NIFTY&limit=20";
  for (const path of [quotes, search]) expect((await page.request.get(path)).status()).toBe(401);
  await signInStaging(page, "/markets");
  for (const path of [quotes, search]) {
    const response = await page.request.get(path);
    expect(response.status()).toBe(403);
    expect(await response.json()).toMatchObject({ code: "MARKET_OWNER_FORBIDDEN" });
  }
  await page.goto("/markets");
  await expect(page.getByRole("group", { name: "Demo 15m candlestick chart" }).locator("canvas").first()).toBeVisible();
  await expect(page.getByText("Zerodha stream", { exact: true })).toHaveCount(0);
  expect(sockets).toEqual([]);
});

test("checks the FinShot session after a failed WebSocket upgrade and stops if signed out", async ({ page }) => {
  const sockets: WebSocketRoute[] = [];
  let sessionChecks = 0;
  await page.routeWebSocket(chartStream, (socket) => { sockets.push(socket); });
  await page.route("**/api/v1/auth/me", (route) => {
    sessionChecks += 1;
    return route.fulfill({ status: 401, json: { code: "UNAUTHENTICATED", message: "Session ended" } });
  });
  await signInStaging(page, "/markets", ownerPhone);
  await page.goto("/markets");
  await expect.poll(() => sockets.length).toBe(1);
  await sockets[0].close({ code: 1006 });
  const chart = page.getByRole("region", { name: "NIFTY 50", exact: true });
  await expect(chart.getByText("Your session ended. Sign in again to view this chart.")).toBeVisible();
  expect(sessionChecks).toBe(1);
  await expect(chart.getByRole("group", { name: /candlestick chart/ })).toHaveCount(0);
  await expect(chart.getByRole("button", { name: "Retry stream" })).toHaveCount(0);
});

test("retries session validation after a transport failure before reopening the stream", async ({ page }) => {
  const sockets: WebSocketRoute[] = [];
  let sessionChecks = 0;
  await page.routeWebSocket(chartStream, (socket) => { sockets.push(socket); });
  await page.route("**/api/v1/auth/me", async (route) => {
    sessionChecks += 1;
    if (sessionChecks === 1) await route.abort("internetdisconnected");
    else await route.continue();
  });
  await signInStaging(page, "/markets", ownerPhone);
  await page.goto("/markets");
  await expect.poll(() => sockets.length).toBe(1);
  await sockets[0].close({ code: 1006 });
  await expect.poll(() => sessionChecks).toBe(1);
  expect(sockets).toHaveLength(1);
  await expect(page.getByText("Market stream interrupted. Reconnecting…")).toBeVisible();
  await expect.poll(() => sockets.length).toBe(2);
  expect(sessionChecks).toBe(2);
});

test("clears the last chart if its session ends after the socket retry budget is used", async ({ page }) => {
  const sockets: WebSocketRoute[] = [];
  await page.routeWebSocket(chartStream, (socket) => { sockets.push(socket); });
  await page.route("**/api/v1/auth/me", (route) => route.fulfill({ status: 401, json: { code: "UNAUTHENTICATED" } }));
  await signInStaging(page, "/markets", ownerPhone);
  await page.clock.install();
  await page.goto("/markets");
  const chart = page.getByRole("region", { name: "NIFTY 50", exact: true });
  const canvas = chart.getByRole("group", { name: "Market 15m candlestick chart" }).locator("canvas").first();
  await expect.poll(() => sockets.length).toBe(1);
  const instrumentId = "NSE:NIFTY50";
  const asOf = await page.evaluate(() => new Date().toISOString());
  const candle: MarketCandle = { time: asOf, open: 23110, high: 23800, low: 23100, close: 23450, volume: null };
  const snapshot = JSON.stringify({ type: "snapshot", asOf,
    quote: { instrumentId, price: candle.close, open: candle.open, high: candle.high, low: candle.low, previousClose: 23105,
      change: 345, changePercent: 1.49, volume: null, trend: "up" },
    history: { instrumentId, timeframe: "15m", source: "market", asOf, freshness: "fresh", candles: [candle] },
  });
  const status = JSON.stringify({ type: "status", state: "live", sentAt: asOf });
  for (const [index, delay] of [1500, 3500, 7000].entries()) {
    sockets[index].send(snapshot);
    sockets[index].send(status);
    await expect(chart.getByText("Live quotes")).toBeVisible();
    await sockets[index].close({ code: 1012 });
    await expect(chart.getByText("Market stream interrupted. Reconnecting…")).toBeVisible();
    await page.clock.runFor(delay);
    await expect.poll(() => sockets.length).toBe(index + 2);
  }
  sockets[3].send(snapshot);
  sockets[3].send(status);
  await expect(chart.getByText("Live quotes")).toBeVisible();
  await expect(canvas).toBeVisible();
  await sockets[3].close({ code: 1006 });
  await expect(chart.getByText("Your session ended. Sign in again to view this chart.")).toBeVisible();
  await expect(canvas).toHaveCount(0);
  expect(sockets).toHaveLength(4);
});

test("wires owner quotes and search independently of the chart stream and demo data", async ({ page, request }) => {
  const sockets: WebSocketRoute[] = [];
  const cancelled: WebSocketRoute[] = [];
  const restCandles: string[] = [];
  const publicMarketRequests: string[] = [];
  const batches: string[][] = [];
  await signInStaging(page, "/markets", ownerPhone);
  await expect(page.getByRole("region", { name: "Zerodha market indices" })).toContainText("23,200.00");

  page.on("request", (request) => {
    const url = new URL(request.url());
    if (url.pathname.endsWith("/candles")) restCandles.push(request.url());
    if (["/api/v1/market/overview", "/api/v1/market/instruments"].includes(url.pathname)) publicMarketRequests.push(url.pathname);
    if (url.pathname === "/api/v1/market/owner/quotes") batches.push(url.searchParams.get("instrumentIds")?.split(",") ?? []);
  });
  await page.routeWebSocket(chartStream, (socket) => {
    sockets.push(socket);
    socket.onClose(() => { cancelled.push(socket); });
  });

  const candleTime = Math.floor(Date.now() / 60_000) * 60_000;
  const candle = (close: number, time = candleTime): MarketCandle => ({
    time: new Date(time).toISOString(), open: 23110, high: 23800, low: 23100, close, volume: 2100,
  });
  const quote = (instrumentId: string, price: number): InstrumentQuote => ({
    instrumentId, price, open: 23110, high: 23800, low: 23100, previousClose: 23105, change: price - 23105,
    changePercent: (price / 23105 - 1) * 100, volume: 2100, trend: "up",
  });
  function sendSnapshot(socket: WebSocketRoute, price: number, asOf = new Date().toISOString()) {
    const params = new URL(socket.url()).searchParams;
    const instrumentId = params.get("instrumentId")!;
    const timeframe = params.get("timeframe")!;
    socket.send(JSON.stringify({ type: "snapshot", asOf, quote: quote(instrumentId, price),
      history: { instrumentId, timeframe, source: "market", asOf, freshness: "fresh", candles: [candle(price)] } }));
    socket.send(JSON.stringify({ type: "status", state: "live", sentAt: new Date().toISOString() }));
  }

  expect((await request.post(`${fixture}/market/unavailable`)).status()).toBe(204);
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto("/markets");
  const chart = page.getByRole("region", { name: "NIFTY 50", exact: true });
  const details = page.getByRole("region", { name: "Instrument details" });
  const watchlist = page.getByRole("region", { name: /^Watchlist/ });
  const overview = page.getByRole("region", { name: "Market overview" });
  await expect(chart.getByText("Connecting to the market stream…")).toBeVisible();
  await expect(page.getByRole("main").getByText("₹23,123.45", { exact: true })).toHaveCount(0);
  await expect(page.getByRole("heading", { name: "Market quotes could not load" })).toBeVisible();
  await expect(page.getByRole("button", { name: "Find instrument" })).toBeEnabled();
  await expect(details.getByText("Waiting for quote")).toBeVisible();
  await expect.poll(() => sockets.length).toBe(1);
  const [first] = sockets;
  sendSnapshot(first, 23450);
  await expect(chart.getByText("Live quotes")).toBeVisible();
  await expect(chart.getByText("₹23,450.00", { exact: true }).first()).toBeVisible();
  await expect(details.getByText("Live exchange quote")).toBeVisible();
  await expect(details.getByRole("definition").filter({ hasText: "₹23,105.00" })).toBeVisible();
  const niftyOverview = overview.getByRole("button", { name: "View NIFTY 50 market overview" });
  await expect(niftyOverview).toContainText("Quote unavailable");
  const watchedNifty = watchlist.getByRole("button", { name: "View NIFTY 50 from watchlist" });
  await expect(watchedNifty).toContainText("Quote unavailable");
  expect(batches[0]).toEqual(["NSE:NIFTY50", "NSE:BANKNIFTY", "NSE:FINNIFTY", "NSE:RELIANCE", "NSE:HDFCBANK", "NSE:SBIN"]);
  await page.getByRole("button", { name: "Find instrument" }).click();
  await page.getByRole("searchbox", { name: "Search instruments" }).fill("mahindra");
  await expect(page.getByRole("alert").filter({ hasText: "Instrument search is temporarily unavailable." })).toBeVisible();
  await page.keyboard.press("Escape");
  expect((await request.post(`${fixture}/market/ready`)).status()).toBe(204);
  await page.route("**/api/v1/market/owner/quotes?*", async (route) => {
    const response = await route.fetch();
    await route.fulfill({ response, json: { ...await response.json(), source: "demo" } });
  }, { times: 1 });
  await page.getByRole("button", { name: "Retry market quotes" }).click();
  await expect(page.getByRole("heading", { name: "Market quotes could not load" })).toBeVisible();
  await expect(niftyOverview).toContainText("Quote unavailable");
  await page.getByRole("button", { name: "Retry market quotes" }).click();
  await expect(niftyOverview).toContainText("₹23,200.00");
  await expect(watchedNifty).toContainText("₹23,200.00");
  await expect(watchlist.getByRole("button", { name: "View SBIN from watchlist" })).toContainText("Stale quote");
  await expect(watchlist.getByRole("button", { name: "View BANKNIFTY from watchlist" })).toContainText("Quote unavailable");
  expect(sockets).toHaveLength(1);
  const canvas = chart.getByRole("group", { name: "Market 15m candlestick chart" }).locator("canvas").first();
  await expect(canvas).toBeVisible();
  await canvas.evaluate((element) => element.setAttribute("data-original-canvas", "true"));
  first.send(JSON.stringify({ type: "update", timeframe: "15m", asOf: new Date().toISOString(),
    quote: { ...quote("NSE:NIFTY50", 23510), high: 23900 }, candle: candle(23510) }));
  await expect(chart.getByText("₹23,510.00", { exact: true }).first()).toBeVisible();
  await expect(chart.getByRole("definition").filter({ hasText: "₹23,510.00" })).toBeVisible();
  await expect(details.getByRole("definition").filter({ hasText: "₹23,900.00" })).toBeVisible();
  await expect(watchedNifty).toContainText("₹23,200.00");
  await expect(niftyOverview).toContainText("₹23,200.00");
  // The component suite also checks the data sent to the candlestick series.
  await expect(canvas).toHaveAttribute("data-original-canvas", "true");

  first.send(JSON.stringify({ type: "update", timeframe: "15m", asOf: new Date(candleTime - 60_000).toISOString(),
    quote: quote("NSE:NIFTY50", 23700), candle: candle(23700) }));
  first.send(JSON.stringify({ type: "status", state: "stale", sentAt: new Date().toISOString() }));
  await expect(chart.getByText("Showing stale quotes and candles.")).toBeVisible();
  await expect(details.getByText("Stale quote")).toBeVisible();
  await expect(chart.getByText("₹23,700.00", { exact: true })).toHaveCount(0);
  await first.close({ code: 1012 });
  await expect(chart.getByText("Market stream interrupted. Reconnecting…")).toBeVisible();
  await expect.poll(() => sockets.length).toBe(2);
  sendSnapshot(sockets[1], 23480);
  await expect(chart.getByText("Live quotes")).toBeVisible();

  await chart.getByRole("button", { name: "5m", exact: true }).click();
  await expect(chart.getByText("₹23,480.00", { exact: true })).toHaveCount(0);
  await expect.poll(() => sockets.length).toBe(3);
  await expect.poll(() => cancelled.includes(sockets[1])).toBe(true);
  expect(new URL(sockets[2].url()).searchParams.get("timeframe")).toBe("5m");
  sendSnapshot(sockets[2], 23460, new Date(Date.now() - 90_000).toISOString());
  await expect(chart.getByText("Showing stale quotes and candles.")).toBeVisible();
  await expect(chart.getByRole("group", { name: "Market 5m candlestick chart" }).locator("canvas").first()).toBeVisible();

  await page.getByRole("button", { name: "Find instrument" }).click();
  await page.getByRole("searchbox", { name: "Search instruments" }).fill("mahindra");
  await page.getByRole("button", { name: "Add M&M to watchlist" }).click();
  await page.getByRole("button", { name: "Select M&M", exact: true }).click();
  await expect(watchlist.getByRole("button", { name: "View M&M from watchlist" })).toContainText("₹250.00");
  expect(batches.at(-1)).toContain("NSE:M&M");
  await expect.poll(() => sockets.length).toBe(4);
  expect(new URL(sockets[3].url()).searchParams.get("instrumentId")).toBe("NSE:M&M");
  const selected = page.getByRole("region", { name: "M&M", exact: true });
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(390);
  sendSnapshot(sockets[3], 23470);
  await expect(selected.getByText("Live quotes")).toBeVisible();
  await sockets[3].close({ code: 4401 });
  await expect(selected.getByText("Your session ended. Sign in again to view this chart.")).toBeVisible();
  await expect(selected.getByRole("group", { name: "Market 5m candlestick chart" })).toHaveCount(0);
  await expect(details.getByText("Quote unavailable", { exact: true })).toBeVisible();
  await expect(details.getByRole("definition")).toHaveCount(0);
  await expect(niftyOverview).toContainText("Quote unavailable");
  expect(restCandles).toEqual([]);
  expect(publicMarketRequests).toEqual([]);
});

test("shows backend quotes and paper figures and keeps their failures independent", async ({ page, request }) => {
  const ownerRequests: string[] = [];
  page.on("request", (request) => {
    if (new URL(request.url()).pathname.startsWith("/api/v1/market/owner/")) ownerRequests.push(request.url());
  });
  await signInStaging(page);
  await expect(page.getByRole("heading", { name: "Trading overview" })).toBeVisible();
  await expect(page.getByRole("region", { name: "Backend demo market indices" })).toContainText("23,123.45");
  await expect(page.getByText("₹25,064.00", { exact: true })).toBeVisible();
  await expect(page.getByText("100.0%", { exact: true })).toBeVisible();
  const recent = page.getByRole("region", { name: "Recent trades table" });
  await expect(recent.getByRole("rowheader", { name: "SBIN" })).toHaveCount(2);
  await expect(recent.getByText("+₹64.00")).toBeVisible();
  await expect(page.getByRole("group", { name: "Cumulative realised paper P&L chart" }).locator("canvas").first()).toBeVisible();
  await expect(page.getByText("Sample net equity")).toHaveCount(0);

  expect((await request.post(`${fixture}/market/unavailable`)).status()).toBe(204);
  await page.getByRole("button", { name: "Refresh dashboard" }).click();
  await expect(page.getByRole("heading", { name: "Market snapshot could not load" })).toBeVisible();
  await expect(recent.getByText("+₹64.00")).toBeVisible();
  await expect(page.getByRole("region", { name: "Backend demo market indices" })).toHaveCount(0);

  expect((await request.post(`${fixture}/market/ready`)).status()).toBe(204);
  await page.getByRole("button", { name: "Retry market data" }).click();
  await expect(page.getByRole("region", { name: "Backend demo market indices" })).toBeVisible();
  expect((await request.post(`${fixture}/report/mismatch`)).status()).toBe(204);
  await page.getByRole("button", { name: "Refresh dashboard" }).click();
  await expect(page.getByRole("heading", { name: "Paper ledger could not reconcile" })).toBeVisible();
  await expect(recent).toHaveCount(0);
  await expect(page.getByText("₹25,064.00", { exact: true })).toBeVisible();

  expect((await request.post(`${fixture}/report/unavailable`)).status()).toBe(204);
  await page.getByRole("button", { name: "Retry paper data" }).click();
  await expect(page.getByRole("heading", { name: "Paper ledger could not load" })).toBeVisible();
  await expect(page.getByRole("region", { name: "Backend demo market indices" })).toBeVisible();

  expect((await request.post(`${fixture}/report/empty`)).status()).toBe(204);
  await page.getByRole("button", { name: "Retry paper data" }).click();
  await expect(page.getByRole("heading", { name: "No paper activity yet" })).toBeVisible();
  await expect(page.getByText("₹25,064.00", { exact: true })).toHaveCount(0);
  await expect(page.getByText("100.0%", { exact: true })).toHaveCount(0);
  await expect(page.getByRole("region", { name: "Backend demo market indices" })).toBeVisible();
  expect(ownerRequests).toEqual([]);
});

test("refreshes the owner's Dashboard with delayed quotes when the stream disconnects", async ({ page, request }) => {
  const publicReads: string[] = [];
  const batches: string[][] = [];
  let priceIncrease = 0;
  page.on("request", (request) => {
    const path = new URL(request.url()).pathname;
    if (path === "/api/v1/market/overview" || path === "/api/v1/market/instruments") publicReads.push(path);
  });
  await page.route("**/api/v1/market/owner/quotes?*", async (route) => {
    const ids = new URL(route.request().url()).searchParams.get("instrumentIds")!.split(",");
    batches.push(ids);
    const response = await route.fetch();
    if (!response.ok() || priceIncrease === 0) return route.fulfill({ response });
    const data = await response.json();
    await route.fulfill({ response, json: { ...data, quotes: data.quotes.map((quote: InstrumentQuote) => ({
      ...quote, price: quote.price + priceIncrease, high: quote.high + priceIncrease, change: quote.change + priceIncrease,
      changePercent: (quote.change + priceIncrease) / quote.previousClose * 100,
    })) } });
  });

  await page.clock.install();
  await signInStaging(page, "/dashboard", ownerPhone);
  const indices = page.getByRole("region", { name: "Zerodha market indices" });
  const watchlist = page.getByRole("region", { name: "Watchlist" });
  const paper = page.getByRole("region", { name: "Paper performance" });
  await expect(indices).toContainText("23,200.00");
  await expect(page.getByText(/Delayed quotes/)).toBeVisible();
  await expect(indices).toContainText("NIFTY 50");
  await expect(watchlist.getByRole("listitem").filter({ hasText: "SBIN" })).toContainText("Stale quote");
  await expect(watchlist.getByRole("listitem").filter({ hasText: "HDFCBANK" })).toContainText("Quote unavailable");
  await expect(paper).toContainText("₹25,064.00");
  expect(batches).toEqual([["NSE:NIFTY50", "NSE:BANKNIFTY", "NSE:FINNIFTY", "NSE:RELIANCE", "NSE:HDFCBANK", "NSE:SBIN"]]);
  const canvas = page.getByRole("group", { name: "Cumulative realised paper P&L chart" }).locator("canvas").first();
  await canvas.evaluate((element) => element.setAttribute("data-original-canvas", "true"));

  priceIncrease = 10;
  await page.clock.fastForward(16_000);
  await expect(indices).toContainText("23,210.00");
  await expect(watchlist).toContainText("585.00");
  await expect(canvas).toHaveAttribute("data-original-canvas", "true");
  expect(batches).toHaveLength(2);

  expect((await request.post(`${fixture}/market/unavailable`)).status()).toBe(204);
  await page.getByRole("button", { name: "Refresh dashboard" }).click();
  await expect(page.getByRole("heading", { name: "Market quotes could not load" })).toBeVisible();
  await expect(indices).toContainText("Quote unavailable");
  await expect(indices).not.toContainText("23,210.00");
  await expect(watchlist).not.toContainText("585.00");
  await expect(paper).toContainText("₹25,064.00");

  expect((await request.post(`${fixture}/market/ready`)).status()).toBe(204);
  await page.getByRole("button", { name: "Retry market data" }).click();
  await expect(indices).toContainText("23,210.00");
  await expect(watchlist).toContainText("585.00");
  expect(publicReads).toEqual([]);
});

test("streams owner quotes across the Dashboard and Markets, recovers and stops delayed polling", async ({ page }) => {
  const sockets: WebSocketRoute[] = [];
  const closed: WebSocketRoute[] = [];
  const chartSockets: WebSocketRoute[] = [];
  const httpQuotes: string[] = [];
  const publicReads: string[] = [];
  page.on("request", (request) => {
    const path = new URL(request.url()).pathname;
    if (path === "/api/v1/market/owner/quotes") httpQuotes.push(request.url());
    if (path === "/api/v1/market/overview" || path === "/api/v1/market/instruments") publicReads.push(path);
  });
  await page.routeWebSocket(quoteStream, (socket) => {
    sockets.push(socket);
    socket.onClose(() => { closed.push(socket); });
  });
  await page.routeWebSocket(chartStream, (socket) => { chartSockets.push(socket); });
  await page.clock.install();
  await signInStaging(page, "/dashboard", ownerPhone);
  await expect.poll(() => sockets.length).toBe(1);

  const session = {
    exchange: "NSE", timezone: "Asia/Kolkata", status: "open",
    opensAt: "2026-11-30T03:45:00Z", closesAt: "2026-11-30T10:00:00Z",
  };
  const asOf = await page.evaluate(() => new Date().toISOString());
  const nifty = "NSE:NIFTY50";
  const sbin = "NSE:SBIN";
  const quote = (instrumentId: string, price: number, time = asOf) => ({
    instrumentId, price, asOf: time, previousClose: price - 10, change: 10, changePercent: 1,
    open: price - 1, low: price - 2, high: price + 3, volume: null, trend: "up",
  });
  const snapshot = (price: number) => JSON.stringify({
    type: "snapshot", source: "market", session, quotes: [quote(nifty, price), quote(sbin, 675)], unknown: ["NSE:HDFCBANK"],
  });
  const status = (state: string, reason?: string) => JSON.stringify({ type: "status", sentAt: asOf, state, reason });
  const prices = (socket: WebSocketRoute, ...quotes: ReturnType<typeof quote>[]) =>
    socket.send(JSON.stringify({ type: "quotes", session, quotes }));
  const ids = (socket: WebSocketRoute) => new URL(socket.url()).searchParams.get("instrumentIds")?.split(",");

  expect(ids(sockets[0])).toEqual(["NSE:NIFTY50", "NSE:BANKNIFTY", "NSE:FINNIFTY", "NSE:RELIANCE", "NSE:HDFCBANK", "NSE:SBIN"]);
  expect(new URL(sockets[0].url()).searchParams.size).toBe(1);
  prices(sockets[0], quote(nifty, 25000));
  const indices = page.getByRole("region", { name: "Zerodha market indices" });
  const watchlist = page.getByRole("region", { name: /^Watchlist/ });
  await expect(indices).toContainText("Waiting for quote");
  sockets[0].send(status("unavailable", "brokerSessionEnded"));
  await expect(page.getByRole("link", { name: "Reconnect in Brokers" })).toHaveAttribute("href", "/brokers");
  expect(httpQuotes).toEqual([]);
  sockets[0].send(snapshot(25100));
  await expect(page.getByText("Live quotes", { exact: true })).toBeVisible();
  await expect(indices).toContainText("25,100.00");
  await expect(watchlist).toContainText("675.00");
  prices(sockets[0], quote(nifty, 25105), quote(sbin, 676));
  await expect(indices).toContainText("25,105.00");
  await expect(watchlist).toContainText("676.00");
  prices(sockets[0], quote(nifty, 25000, new Date(Date.parse(asOf) - 1000).toISOString()));
  sockets[0].send(status("stale"));
  await expect(indices).toContainText("Stale quote");
  await expect(indices).toContainText("25,105.00");
  await page.clock.fastForward(16_000);
  expect(httpQuotes).toEqual([]);

  await sockets[0].close({ code: 1013 });
  await expect(page.getByText(/Delayed quotes/)).toBeVisible();
  await expect(indices).toContainText("23,200.00");
  expect(httpQuotes).toHaveLength(1);
  await page.clock.fastForward(1600);
  await expect.poll(() => sockets.length).toBe(2);
  sockets[1].send(status("live"));
  await page.clock.fastForward(1000);
  await expect(page.getByText(/Delayed quotes/)).toBeVisible();
  await expect(indices).toContainText("23,200.00");
  sockets[1].send(snapshot(25115));
  await expect(indices).toContainText("25,115.00");
  await expect(page.getByText(/Delayed quotes/)).toHaveCount(0);
  await page.clock.fastForward(16_000);
  expect(httpQuotes).toHaveLength(1);
  expect(chartSockets).toHaveLength(0);

  await page.goto("/markets");
  await expect.poll(() => sockets.length).toBe(3);
  await expect.poll(() => chartSockets.length).toBe(1);
  await expect.poll(() => closed.includes(sockets[1])).toBe(true);
  const marketsOverview = page.getByRole("region", { name: "Market overview" });
  const marketSnapshot = await page.evaluate(() => new Date().toISOString());
  sockets[2].send(snapshot(25300));
  prices(sockets[2], quote(nifty, 25330, marketSnapshot), quote(sbin, 685, marketSnapshot));
  const niftyOverview = marketsOverview.getByRole("button", { name: "View NIFTY 50 market overview" });
  await expect(niftyOverview).toContainText("₹25,330.00");
  await expect(niftyOverview).not.toContainText(/23,123\.45|24,481\.10/);
  await expect(page.getByText(/Demo snapshot|Backend demo data/)).toHaveCount(0);
  await expect(watchlist).toContainText("₹685.00");

  await page.getByRole("button", { name: "Find instrument" }).click();
  await page.getByRole("searchbox", { name: "Search instruments" }).fill("mahindra");
  await page.getByRole("button", { name: "Add M&M to watchlist" }).click();
  await expect.poll(() => sockets.length).toBe(4);
  await expect.poll(() => closed.includes(sockets[2])).toBe(true);
  expect(ids(sockets[3])).toContain("NSE:M&M");
  expect(chartSockets).toHaveLength(1);
  await page.keyboard.press("Escape");
  sockets[3].send(JSON.stringify({
    type: "snapshot", source: "market", session, quotes: [quote("NSE:M&M", 2880, marketSnapshot)], unknown: [],
  }));
  await expect(watchlist).toContainText("₹2,880.00");

  await sockets[3].close({ code: 1000 });
  await expect(page.getByText(/Delayed quotes/)).toBeVisible();
  await expect(watchlist).toContainText("₹250.00");
  expect(httpQuotes).toHaveLength(2);
  await page.getByRole("button", { name: "Retry live prices" }).click();
  await expect.poll(() => sockets.length).toBe(5);
  expect(ids(sockets[4])).toEqual(ids(sockets[3]));
  sockets[4].send(JSON.stringify({
    type: "snapshot", source: "market", session, quotes: [quote("NSE:M&M", 2885, marketSnapshot)], unknown: [],
  }));
  await expect(watchlist).toContainText("₹2,885.00");
  await expect(page.getByText(/Delayed quotes/)).toHaveCount(0);

  sockets[4].send(status("unavailable", "brokerSessionEnded"));
  await expect(page.getByRole("link", { name: "Reconnect in Brokers" })).toBeVisible();
  await expect(watchlist).not.toContainText("₹2,885.00");
  expect(httpQuotes).toHaveLength(2);
  sockets[4].send(status("live"));
  prices(sockets[4], quote("NSE:M&M", 2886, marketSnapshot));
  await expect.poll(() => closed.includes(sockets[4])).toBe(true);
  await expect(page.getByText(/Delayed quotes/)).toBeVisible();
  await expect(watchlist).toContainText("₹250.00");
  await expect(watchlist).not.toContainText("₹2,886.00");
  await page.clock.fastForward(1600);
  await expect.poll(() => sockets.length).toBe(6);
  sockets[5].send(JSON.stringify({
    type: "snapshot", source: "market", session, quotes: [quote("NSE:M&M", 2887, marketSnapshot)], unknown: [],
  }));
  await expect(watchlist).toContainText("₹2,887.00");
  await expect(page.getByText(/Delayed quotes/)).toHaveCount(0);

  await sockets[5].close({ code: 4401 });
  await expect(page.getByRole("heading", { name: "Your session ended" })).toBeVisible();
  await expect(watchlist).not.toContainText("₹2,887.00");
  expect(httpQuotes).toHaveLength(3);
  expect(publicReads).toEqual([]);
});

test("uses the staged instrument catalog and handles candle state changes without samples", async ({ page, request }) => {
  await signInStaging(page, "/markets");
  await page.goto("/markets");
  await expect(page.getByText("Backend demo data", { exact: true })).toBeVisible();
  await expect(page.getByRole("group", { name: "Demo 15m candlestick chart" }).locator("canvas").first()).toBeVisible();
  await expect(page.getByRole("button", { name: "View NIFTY 50 market overview" })).toContainText("23,123.45");
  await expect(page.getByRole("button", { name: "Chart demo data" })).toHaveCount(0);
  await page.getByRole("button", { name: "Find instrument" }).click();
  await page.getByRole("searchbox", { name: "Search instruments" }).fill("mahindra");
  await page.getByRole("button", { name: "Select M&M", exact: true }).click();
  await expect(page.getByRole("heading", { name: "M&M", exact: true })).toBeVisible();

  expect((await request.post(`${fixture}/market/stale`)).status()).toBe(204);
  await page.getByRole("button", { name: "1D", exact: true }).click();
  await expect(page.getByText("Showing stale demo candles.")).toBeVisible();
  expect((await request.post(`${fixture}/market/empty`)).status()).toBe(204);
  await page.getByRole("button", { name: "Load latest candles" }).click();
  await expect(page.getByText("No candles available")).toBeVisible();
  await expect(page.locator("canvas")).toHaveCount(0);

  expect((await request.post(`${fixture}/market/bad-candles`)).status()).toBe(204);
  await page.getByRole("button", { name: "Retry chart" }).click();
  await expect(page.getByText("Chart could not load")).toBeVisible();
  expect((await request.post(`${fixture}/market/ready`)).status()).toBe(204);
  await page.getByRole("button", { name: "Retry chart" }).click();
  await expect(page.getByRole("group", { name: "Demo 1D candlestick chart" }).locator("canvas").first()).toBeVisible();

  await page.getByRole("button", { name: "Add M&M to watchlist" }).first().click();
  await page.goto("/dashboard");
  await expect(page.getByRole("region", { name: "Watchlist" })).toContainText("M&M");
  await page.setViewportSize({ width: 390, height: 844 });
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(390);

  expect((await request.post(`${fixture}/market/no-quotes`)).status()).toBe(204);
  await page.goto("/markets");
  await expect(page.getByRole("heading", { name: "No quotes available" })).toBeVisible();
  await expect(page.locator("canvas")).toHaveCount(0);
});

test("refreshes market quotes and candles for the selected instrument and timeframe", async ({ page, request }) => {
  await signInStaging(page);
  let price = 503;
  await page.route("**/api/v1/market/overview", async (route) => {
    const response = await route.fetch();
    const overview = await response.json();
    const quotes = overview.quotes.map((quote: InstrumentQuote) => quote.instrumentId === "NSE:SBIN"
      ? { ...quote, price, high: Math.max(price, quote.high), change: price - quote.previousClose,
        changePercent: (price / quote.previousClose - 1) * 100 }
      : quote);
    await route.fulfill({ response, json: { ...overview, quotes, source: "market" } });
  });
  await page.route("**/api/v1/market/instruments/*/candles?*", async (route) => {
    const response = await route.fetch();
    await route.fulfill({ response, json: { ...await response.json(), source: "market" } });
  });
  await page.goto("/markets");
  await page.getByRole("button", { name: "Find instrument" }).click();
  await page.getByRole("button", { name: "Select SBIN", exact: true }).click();
  await page.getByRole("button", { name: "5m", exact: true }).click();
  const chart = page.getByRole("region", { name: "SBIN", exact: true });
  await expect(chart.getByText("₹503.00", { exact: true })).toBeVisible();
  await expect(chart.getByRole("group", { name: "Market 5m candlestick chart" }).locator("canvas").first()).toBeVisible();

  price = 518;
  expect((await request.post(`${fixture}/market/stale`)).status()).toBe(204);
  await page.getByRole("button", { name: "Refresh market data" }).click();
  await expect(chart.getByText("₹518.00", { exact: true })).toBeVisible();
  await expect(chart.getByText("Showing stale market candles.")).toBeVisible();
  await expect(chart.getByRole("button", { name: "5m", exact: true })).toHaveAttribute("aria-pressed", "true");
});
