import type { Page } from "@playwright/test";
import { byCategory, title, type CatalogCase } from "../helpers/catalog";
import { expect, gotoScreen, test } from "../helpers/guard";
import { isChromium, mouseDrag, pinch } from "../helpers/gestures";
import { assertHealthy, assertOperable } from "../helpers/invariants";
import { notRun, note } from "../helpers/status";

const cases = Object.fromEntries(byCategory("Feature-specific").map((c) => [c.id, c]));
const T = (id: string) => title(cases[id] as CatalogCase);
const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));
const timeframe = (page: Page, name: string) => page.getByRole("group", { name: "Chart timeframe" }).getByRole("button", { name, exact: true });

// ---------- Market and charts ----------
test(T("UI-0246"), async ({ page }) => {
  await gotoScreen(page, "markets", "Markets");
  const queries = ["N", "NI", "NIF", "nifty", "BANK", "bank", "REL", "RELIANCE", "SBI", "State Bank"];
  await page.getByRole("button", { name: "Find instrument" }).click();
  const dialog = page.getByRole("dialog", { name: "Find an instrument" });
  const box = dialog.getByRole("searchbox");
  for (const q of queries) { await box.fill(q); await sleep(20); }
  await dialog.getByRole("button", { name: "Select SBIN" }).click();
  await expect(page.getByRole("heading", { name: "SBIN", exact: true })).toBeVisible();
  await expect(dialog).toBeHidden();
  await assertHealthy(page, { path: "/markets" });
});
test(T("UI-0247"), async ({ page }) => {
  await gotoScreen(page, "markets", "Markets");
  await timeframe(page, "1h").click();
  await page.getByRole("button", { name: "View BANKNIFTY from watchlist" }).click();
  await timeframe(page, "5m").click();
  await page.getByRole("button", { name: "View RELIANCE from watchlist" }).click();
  await expect(page.getByRole("heading", { name: "RELIANCE", exact: true })).toBeVisible();
  await expect(timeframe(page, "5m")).toHaveAttribute("aria-pressed", "true");
  await expect(page.getByRole("group", { name: "Demo 5m candlestick chart" }).locator("canvas").first()).toBeVisible();
});
test(T("UI-0248"), async ({ page }) => {
  await gotoScreen(page, "markets", "Markets");
  const canvas = page.locator("canvas").first();
  const b = (await canvas.boundingBox())!;
  const y = b.y + b.height / 2;
  for (let i = 0; i < 6; i++) { await mouseDrag(page, { x: b.x + 40, y }, { x: b.x + b.width - 40, y }, 200); } // to the oldest candle
  for (let i = 0; i < 6; i++) { await mouseDrag(page, { x: b.x + b.width - 40, y }, { x: b.x + 40, y }, 200); } // and back to the newest
  await expect(canvas).toBeVisible();
  await assertHealthy(page, { path: "/markets" });
});
test(T("UI-0249"), async ({ page }) => {
  if (!isChromium(page)) notRun("blocked", "chart zoom is pinch-only (mouse wheel zoom is disabled by the product); pinch needs Chromium CDP touch");
  await gotoScreen(page, "markets", "Markets");
  const b = (await page.locator("canvas").first().boundingBox())!;
  const c = { x: Math.round(b.x + b.width / 2), y: Math.round(b.y + Math.min(b.height / 2, 200)) };
  for (let i = 0; i < 10; i++) { await pinch(page, c, 40, 260, 120); await pinch(page, c, 260, 30, 120); }
  await expect(page.locator("canvas").first()).toBeVisible();
  await assertHealthy(page, { path: "/markets" });
  await assertOperable(page);
});
test(T("UI-0250"), async () => notRun("na", "Markets exposes no indicator controls (controls: instrument search, demo-data scenario, six timeframes, watchlist)"));
test(T("UI-0251"), async ({ page }) => {
  // closest equivalent: add and remove the same instrument on the watchlist repeatedly
  await gotoScreen(page, "markets", "Markets");
  const watchlist = page.getByRole("region", { name: /^Watchlist/ });
  for (let i = 0; i < 8; i++) {
    await page.getByRole("button", { name: "Add instrument", exact: true }).click();
    const dialog = page.getByRole("dialog", { name: "Find an instrument" });
    await dialog.getByRole("searchbox").fill("finnifty");
    await dialog.getByRole("button", { name: "Add FINNIFTY to watchlist" }).click();
    await dialog.getByRole("button", { name: "Close dialog" }).click();
    await expect(watchlist.getByRole("button", { name: "View FINNIFTY from watchlist" })).toBeVisible();
    await watchlist.getByRole("button", { name: "Remove FINNIFTY from watchlist" }).click();
    await expect(watchlist.getByRole("button", { name: "View FINNIFTY from watchlist" })).toHaveCount(0);
  }
});
test(T("UI-0252"), async ({ page }) => {
  await gotoScreen(page, "markets", "Markets");
  const b = (await page.locator("canvas").first().boundingBox())!;
  const y = b.y + b.height / 2;
  for (const x of [b.x + 1, b.x + 2, b.x + b.width - 2, b.x + b.width - 1, b.x + b.width / 2]) { await page.mouse.move(x, y, { steps: 3 }); await page.mouse.move(x, b.y + 1); await page.mouse.move(x, b.y + b.height - 1); }
  await page.mouse.move(b.x - 30, y);
  await expect(page.locator("canvas").first()).toBeVisible();
  await assertHealthy(page, { path: "/markets" });
});
test(T("UI-0253"), async () => notRun("na", "no chart-type control exists and no tick stream exists in the product"));
test(T("UI-0254"), async ({ page }) => {
  await gotoScreen(page, "markets", "Markets");
  const names = ["NIFTY 50", "BANKNIFTY", "RELIANCE", "HDFCBANK", "SBIN"];
  await page.getByRole("button", { name: "Chart demo data" }).click();
  const dialog = page.getByRole("dialog", { name: "Chart demo data" });
  await dialog.getByRole("radio").first().check().catch(() => undefined);
  const radios = await dialog.getByRole("radio").count();
  note("scenarios", String(radios));
  await page.keyboard.press("Escape");
  for (let i = 0; i < 20; i++) await page.getByRole("button", { name: `View ${names[i % names.length]} from watchlist` }).click();
  await expect(page.getByRole("heading", { name: names[19 % names.length], exact: true })).toBeVisible();
  await assertHealthy(page, { path: "/markets" });
});

// ---------- Broker settings (demo) ----------
const fyers = (page: Page) => page.getByRole("region", { name: "Fyers" });
test(T("UI-0255"), async ({ page, guard }) => {
  await gotoScreen(page, "brokers", "Brokers");
  const f = fyers(page);
  for (let i = 0; i < 10; i++) {
    await f.getByRole("button", { name: "Disconnect" }).click();
    await page.getByRole("dialog", { name: "Disconnect Fyers demo?" }).getByRole("button", { name: "Disconnect demo account" }).click();
    await expect(f.getByText("Disconnected", { exact: true })).toBeVisible();
    await f.getByRole("button", { name: "Connect demo" }).click();
    await page.getByRole("dialog", { name: "Connect Fyers demo?" }).getByRole("button", { name: "Connect demo account" }).click();
    await expect(f.getByText("Connected", { exact: true })).toBeVisible();
  }
  expect(guard.mutations("/api/")).toBe(0);
});
test(T("UI-0256"), async ({ page }) => {
  await gotoScreen(page, "brokers", "Brokers");
  const f = fyers(page);
  await f.getByRole("button", { name: "Disconnect" }).click();
  await page.getByRole("dialog").getByRole("button", { name: "Disconnect demo account" }).click();
  for (let i = 0; i < 6; i++) {
    await f.getByRole("button", { name: "Connect demo" }).click();
    await expect(page.getByRole("dialog", { name: "Connect Fyers demo?" })).toBeVisible();
    await page.keyboard.press("Escape");
    await expect(page.getByRole("dialog")).toBeHidden();
  }
  await expect(f.getByText("Disconnected", { exact: true })).toBeVisible();
});
test(T("UI-0257"), async ({ page }) => {
  await gotoScreen(page, "brokers", "Brokers");
  const sync = page.getByRole("button", { name: "Sync demo account" });
  const filter = page.locator("main select").nth(1);
  for (let i = 0; i < 10; i++) { await filter.selectOption({ index: i % 3 }).catch(() => undefined); await sync.first().click({ timeout: 1500 }).catch(() => undefined); }
  await assertHealthy(page, { path: "/brokers" });
});
test(T("UI-0258"), async ({ page, guard }) => {
  await gotoScreen(page, "brokers", "Brokers");
  const sync = fyers(page).getByRole("button", { name: "Sync demo account" });
  for (let i = 0; i < 15; i++) await sync.click({ timeout: 400, noWaitAfter: true }).catch(() => undefined);
  await expect(page.getByText("Fyers demo account synced").first()).toBeVisible();
  expect(guard.mutations("/api/")).toBe(0);
  await assertHealthy(page, { path: "/brokers" });
});
test(T("UI-0259"), async ({ page }) => {
  await gotoScreen(page, "brokers", "Brokers");
  await page.locator("main select").nth(1).selectOption({ label: "Session expired" });
  await page.getByRole("link", { name: "Markets", exact: true }).first().click().catch(async () => { await page.goto("/markets"); });
  await page.goto("/brokers");
  await expect(page.getByRole("heading", { level: 1, name: "Brokers" })).toBeVisible();
  await assertHealthy(page, { path: "/brokers" });
});

// ---------- Strategy and backtest ----------
const runButton = (page: Page) => page.getByRole("button", { name: "Run demo backtest" });
const queue = (page: Page) => page.getByRole("region", { name: "Run queue" });
test(T("UI-0260"), async ({ page }) => {
  await gotoScreen(page, "backtesting", "Backtesting");
  const fees = page.getByLabel("Fees (bps)"), slip = page.getByLabel("Slippage (bps)"), cap = page.getByLabel(/^Capital/);
  for (let i = 0; i < 25; i++) { await fees.fill(String(i)); await slip.fill(String(i % 7)); if (await cap.count()) await cap.fill(String(100000 + i)); }
  await fees.fill("12");
  await runButton(page).click();
  await expect(queue(page).getByText("Queued", { exact: true }).or(queue(page).getByRole("button", { name: /Completed/ })).first()).toBeVisible();
  await expect(queue(page).getByRole("button", { name: /Completed/ }).first()).toBeVisible({ timeout: 15_000 });
});
test(T("UI-0261"), async ({ page }) => {
  await gotoScreen(page, "backtesting", "Backtesting");
  const before = await queue(page).getByRole("button").count();
  await runButton(page).dblclick({ delay: 0 });
  await expect(queue(page).getByRole("button", { name: /Completed/ }).first()).toBeVisible({ timeout: 15_000 });
  const created = (await queue(page).getByRole("button").count()) - before;
  note("runsCreatedByDoubleClick", String(created));
  expect(created, "a 0 ms double-click must create at most one run").toBeLessThanOrEqual(1);
});
test(T("UI-0262"), async () => notRun("na", "Backtesting has no cancel control for queued runs"));
test(T("UI-0263"), async () => notRun("na", "Backtesting has no cancel control for running runs"));
test(T("UI-0264"), async ({ page }) => {
  await gotoScreen(page, "backtesting", "Backtesting");
  const revision = page.getByRole("combobox", { name: "Strategy revision" });
  const opts = await revision.locator("option").evaluateAll((o) => (o as HTMLOptionElement[]).map((x) => x.label));
  await runButton(page).click();
  for (let i = 0; i < 8; i++) await revision.selectOption({ label: opts[i % opts.length] });
  await expect(queue(page).getByRole("button", { name: /Completed/ }).first()).toBeVisible({ timeout: 15_000 });
  await expect(revision.locator("option:checked")).toHaveText(opts[7 % opts.length]);
  await assertHealthy(page, { path: "/backtesting" });
});
test(T("UI-0265"), async ({ page }) => {
  test.setTimeout(120_000);
  await gotoScreen(page, "backtesting", "Backtesting");
  const from = page.getByLabel("From date"), to = page.getByLabel("To date");
  const before = await queue(page).getByRole("button").count();
  for (const [f, t] of [["2026-11-20", "2026-01-01"], ["1900-01-01", "1900-01-02"], ["2999-12-30", "2999-12-31"], ["2026-02-30", "2026-03-01"]]) {
    await from.fill(f).catch(() => undefined); await to.fill(t).catch(() => undefined);
    const valid = await page.locator("main form").first().evaluate((el) => (el as HTMLFormElement).checkValidity());
    if (await runButton(page).isEnabled()) await runButton(page).click();
    await sleep(300);
    note("range", `${f}..${t} valid=${valid} runs=${await queue(page).getByRole("button").count()}`);
  }
  const added = (await queue(page).getByRole("button").count()) - before;
  expect(added, "a run was created for an inverted or out-of-range window").toBe(0);
});
test(T("UI-0266"), async ({ page }) => {
  await gotoScreen(page, "backtesting", "Backtesting");
  await page.getByLabel("Fees (bps)").fill("5");
  await runButton(page).click();
  await expect(queue(page).getByRole("button", { name: /Completed/ }).first()).toBeVisible({ timeout: 15_000 });
  await page.getByLabel("Fees (bps)").fill("40");
  await runButton(page).click();
  await expect.poll(() => queue(page).getByRole("button", { name: /Completed/ }).count(), { timeout: 20_000 }).toBeGreaterThanOrEqual(2);
  const runs = queue(page).getByRole("button");
  const n = await runs.count();
  await runs.nth(n - 1).click(); // the older run
  const heading = await page.locator("main").getByText(/·/).first().textContent();
  note("shown", heading ?? "");
  await assertHealthy(page, { path: "/backtesting" });
});
test(T("UI-0267"), async ({ page }) => {
  await gotoScreen(page, "backtesting", "Backtesting");
  await runButton(page).click();
  await page.goto("/markets");
  await page.goto("/backtesting");
  await expect(page.getByRole("heading", { level: 1, name: "Backtesting" })).toBeVisible();
  await assertHealthy(page, { path: "/backtesting" });
  note("queueAfterReturn", String(await queue(page).getByRole("button").count()));
});

// ---------- Reports and alerts ----------
test(T("UI-0285"), async ({ page }) => {
  await gotoScreen(page, "reports", "Reports");
  const from = page.getByLabel("From date"), to = page.getByLabel("To date");
  for (let i = 0; i < 25; i++) { await from.fill(`2026-11-${String(1 + (i % 20)).padStart(2, "0")}`); await to.fill(`2026-11-${String(21 + (i % 9)).padStart(2, "0")}`); await page.getByRole("button", { name: "Apply dates" }).click(); }
  await from.fill("2026-11-02"); await to.fill("2026-11-25");
  await page.getByRole("button", { name: "Apply dates" }).click();
  await expect(from).toHaveValue("2026-11-02");
  await expect(to).toHaveValue("2026-11-25");
  await assertHealthy(page, { path: "/reports" });
});
test(T("UI-0286"), async ({ page }) => {
  await gotoScreen(page, "reports", "Reports");
  let downloads = 0;
  page.on("download", () => downloads++);
  const exp = page.getByRole("button", { name: "Export period CSV" });
  await Promise.all(Array.from({ length: 5 }, () => exp.click({ noWaitAfter: true, timeout: 3000 }).catch(() => undefined)));
  await sleep(1500);
  note("downloads", String(downloads));
  await assertHealthy(page, { path: "/reports" });
  await expect(exp).toBeEnabled();
});
test(T("UI-0287"), async ({ page, guard }) => {
  await gotoScreen(page, "alerts", "Alerts");
  const ack = page.getByRole("button", { name: /^Acknowledge Paper risk limit reached/ });
  const unread = async () => (await page.getByRole("button", { name: /^Acknowledge / }).count());
  const before = await unread();
  await ack.dblclick({ delay: 0, timeout: 3000 }).catch(() => undefined);
  await sleep(500);
  expect(await unread(), "acknowledging twice must acknowledge once").toBe(before - 1);
  expect(guard.mutations("/api/")).toBe(0);
});
test(T("UI-0288"), async ({ page }) => {
  await gotoScreen(page, "reports", "Reports");
  const exp = page.getByRole("button", { name: "Export period CSV" });
  await exp.click({ noWaitAfter: true });
  await page.getByRole("button", { name: /^Previous report month|^Next report month/ }).first().click({ timeout: 1500 }).catch(() => undefined);
  await page.getByLabel("From date").fill("2026-11-05");
  await page.getByRole("button", { name: "Apply dates" }).click();
  await assertHealthy(page, { path: "/reports" });
});
test(T("UI-0289"), async ({ page }) => {
  await gotoScreen(page, "dashboard", "Trading overview");
  const bell = page.getByRole("link", { name: "Open alerts" });
  for (let i = 0; i < 6; i++) {
    await Promise.all([bell.click({ noWaitAfter: true }), page.getByRole("navigation", { name: "Workspace" }).getByRole("link", { name: "Reports", exact: true }).click({ noWaitAfter: true, timeout: 1500 }).catch(() => undefined)]);
    await sleep(400);
    await page.goto("/dashboard");
  }
  await page.goto("/dashboard");
  await bell.click();
  await expect(page).toHaveURL(/\/alerts$/);
  await assertHealthy(page, { path: "/alerts" });
});

void mouseDrag;
