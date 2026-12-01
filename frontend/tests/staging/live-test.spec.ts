import { expect, test, type Page } from "@playwright/test";
import { signInStaging } from "./staging-helpers";

const fixture = "http://127.0.0.1:3102/__fixture";
const origin = "http://127.0.0.1:3101";
const api = "/api/v1/live";
const ownerPhone = "98765 43227";
const probeUrl = /\/live-test\?probe=[0-9a-f-]{36}$/;

class LiveTestPage {
  constructor(private readonly page: Page) {}

  open(probeId?: string) { return this.page.goto(probeId ? `/live-test?probe=${encodeURIComponent(probeId)}` : "/live-test"); }
  heading() { return this.page.getByRole("heading", { name: "Live order test" }); }
  startButton() { return this.page.getByRole("button", { name: "Buy", exact: true }); }
  searchInput() { return this.page.getByRole("searchbox", { name: "Search instruments" }); }
  quote() { return this.page.getByRole("region", { name: "Selected instrument quote" }); }
  maxPriceInput() { return this.page.getByLabel("Maximum buy price (paise)"); }
  killButton() { return this.page.getByRole("button", { name: "Engage kill switch" }); }
  releaseButton() { return this.page.getByRole("button", { name: "Release kill switch" }); }
  dismissProbeButton() { return this.page.getByRole("button", { name: "Dismiss missing probe" }); }
  refreshProbeButton() { return this.page.getByRole("button", { name: "Refresh probe" }); }
  status(section: string) { return this.page.getByRole("region", { name: section }).getByRole("status"); }
  alerts() { return this.page.getByRole("main").getByRole("alert"); }

  async verify(code = "645721") {
    await this.page.getByLabel("Authenticator code").fill(code);
    await this.page.getByRole("button", { name: "Verify code" }).click();
  }

  async selectInstrument(query = "mahindra", symbol = "M&M") {
    await this.searchInput().fill(query);
    await this.page.getByRole("button", { name: `Select ${symbol}`, exact: true }).click();
    await expect(this.page.getByLabel("NSE instrument ID")).toHaveValue(`NSE:${symbol}`);
  }

  async armFixture() {
    await expect(this.status("Authenticator verification")).toHaveText("Authenticator verified.");
    const { csrfToken } = await (await this.page.request.get("/api/v1/auth/csrf")).json();
    const response = await this.page.request.put(`${api}/arming`, {
      headers: { Origin: origin, "X-CSRF-Token": csrfToken },
      data: { instrumentId: "NSE:M&M", maxOrders: 2, durationSeconds: 600 },
    });
    expect(response.status()).toBe(200);
  }

  async setMaxPrice(paise: string) {
    await this.maxPriceInput().fill(paise);
  }
}

test.beforeEach(async ({ request }) => {
  expect((await request.post(`${fixture}/reset`)).status()).toBe(204);
});

test("requires the confirmed owner and keeps the kill switch available with the feature off", async ({ page, browser, context, request }) => {
  const live = new LiveTestPage(page);
  await live.open();
  await expect(page).toHaveURL(/\/login$/);
  expect((await request.get(`${api}/arming`)).status()).toBe(401);

  await signInStaging(page);
  expect((await live.open())?.status()).toBe(404);
  await expect(live.heading()).toHaveCount(0);
  const denied = await context.request.get(`${api}/kill-switch`);
  expect(denied.status()).toBe(403);
  expect(await denied.json()).toMatchObject({ code: "LIVE_ORDERS_ACCESS_DENIED" });
  for (const path of ["instruments?query=ETERNAL&limit=20", "quotes?instrumentIds=NSE%3AETERNAL"]) {
    const quoteDenied = await context.request.get(`/api/v1/market/owner/${path}`);
    expect(quoteDenied.status()).toBe(403);
    expect(await quoteDenied.json()).toMatchObject({ code: "MARKET_OWNER_FORBIDDEN" });
  }

  const owner = await browser.newPage({ baseURL: origin });
  try {
    await signInStaging(owner, "/login", ownerPhone);
    const ownerLive = new LiveTestPage(owner);
    await ownerLive.open();
    await expect(ownerLive.heading()).toBeVisible();
    await expect(owner.getByRole("banner").getByText("Live orders", { exact: true })).toBeVisible();
    await expect(owner.getByText("Paper session", { exact: true })).toHaveCount(0);
    await ownerLive.verify();
    await ownerLive.selectInstrument();
    await ownerLive.startButton().click();
    await expect(ownerLive.alerts()).toHaveText("Live orders are unavailable.");
    await expect(ownerLive.startButton()).toBeDisabled();
    await ownerLive.killButton().click();
    await expect(ownerLive.status("Live kill switch")).toHaveText("Engaged by owner");
  } finally {
    await owner.close();
  }
});

test("keeps a tester session out of live controls and the proxy", async ({ page, request }) => {
  expect((await request.post(`${fixture}/live/ready`)).status()).toBe(204);
  await page.goto("/login");
  await page.getByRole("button", { name: "Tester invite" }).click();
  await page.getByLabel("Mobile number").fill("98765 43216");
  await page.getByLabel("Invite code").fill("Fixture_Invite-1234567");
  await page.getByRole("button", { name: "Sign in", exact: true }).click();
  await expect(page).toHaveURL(/\/dashboard$/);

  const live = new LiveTestPage(page);
  await live.open();
  await expect(live.heading()).toHaveCount(0);
  const denied = await page.request.get(`${api}/arming`);
  expect(denied.status()).toBe(403);
  expect(await denied.json()).toMatchObject({ code: "TESTER_ACCESS_DENIED" });
});

test("verifies step-up, arms, handles a rejected price and reports server timings", async ({ page, request }) => {
  expect((await request.post(`${fixture}/live/ready`)).status()).toBe(204);
  await signInStaging(page, "/login", ownerPhone);
  const live = new LiveTestPage(page);
  await live.open();
  await expect(live.status("Arming")).toHaveText("Disarmed");
  await expect(live.startButton()).toBeDisabled();
  await live.verify("111111");
  await expect(live.alerts()).toContainText("Auth fixture error");
  await live.verify();
  await expect(live.status("Authenticator verification")).toHaveText("Authenticator verified.");
  await live.selectInstrument();
  await live.setMaxPrice("0");
  await expect(live.startButton()).toBeDisabled();
  await live.setMaxPrice("24999");
  await live.startButton().click();
  await expect(live.alerts()).toHaveText("The best ask is above the maximum buy price.");
  await expect(page).toHaveURL(/\/live-test$/);
  await live.setMaxPrice("25000");
  await live.startButton().click();

  await expect(page).toHaveURL(probeUrl);
  await expect(live.status("Latency probe")).toHaveText("Holding · NSE:M&M");
  await expect(live.dismissProbeButton()).toHaveCount(0);
  await expect(page.getByText("0 µs", { exact: true })).toBeVisible();
  await expect(page.getByText("No", { exact: true })).toBeVisible();
  await live.killButton().click();
  await expect(live.status("Live kill switch")).toHaveText("Engaged by owner");
  await expect(live.status("Latency probe")).toHaveText("Completed · NSE:M&M");
  await expect(page.getByText("860 µs", { exact: true })).toBeVisible();
  await expect(page.getByText("2026-11-30T10:00:00+05:30")).toBeVisible();
  await expect(page.getByText("Realized P&L before charges ₹-0.04")).toBeVisible();
  expect(await (await request.get(`${fixture}/live/starts`)).json()).toEqual({ starts: 1, postAttempts: 2 });
});

test("searches old and new symbols, previews a live limit and preserves edits before buying one MIS share", async ({ page, request }) => {
  expect((await request.post(`${fixture}/live/ready`)).status()).toBe(204);
  await signInStaging(page, "/login", ownerPhone);
  const live = new LiveTestPage(page);
  await live.open();
  await live.verify();
  await live.selectInstrument("ETERNAL", "ETERNAL");
  await live.selectInstrument("Zomato", "ETERNAL");
  await expect(live.quote()).toContainText("₹100.05");
  await expect(live.quote()).toContainText("Quote age");
  await expect(live.maxPriceInput()).toHaveValue("10056");
  await expect(page.getByText("= ₹100.56 per share", { exact: true })).toBeVisible();
  await live.setMaxPrice("50001");
  await expect(live.startButton()).toBeDisabled();
  await expect(live.alerts()).toHaveText("Maximum buy price exceeds the ₹500 order limit.");
  await live.setMaxPrice("10500");
  expect((await request.post(`${fixture}/market/moving`)).status()).toBe(204);
  await expect(live.quote()).toContainText("₹101.30");
  await expect(live.maxPriceInput()).toHaveValue("10500");

  const probePath = `${api}/latency-probes`;
  const actions: string[] = [];
  page.on("request", (sent) => {
    if (sent.url().endsWith(`${api}/arming`) && sent.method() === "PUT") actions.push("arm");
    if (sent.url().endsWith(probePath) && sent.method() === "POST") actions.push("probe");
  });
  const [started] = await Promise.all([
    page.waitForResponse((response) => response.url().endsWith(probePath) && response.request().method() === "POST"),
    live.startButton().click(),
  ]);
  expect(started.status()).toBe(202);
  expect(actions).toEqual(["arm", "probe"]);
  expect(started.request().postDataJSON()).toMatchObject({
    instrumentId: "NSE:ETERNAL", maxBuyPricePaise: 10500, quantity: 1, product: "MIS", holdSeconds: 300,
  });
  await expect(page).toHaveURL(probeUrl);
});

test("keeps Buy enabled and the suggested price when the quote is 2 to 15 seconds old", async ({ page, request }) => {
  expect((await request.post(`${fixture}/live/ready`)).status()).toBe(204);
  await page.clock.install();
  await signInStaging(page, "/login", ownerPhone);
  const live = new LiveTestPage(page);
  await live.open();
  await live.verify();
  await live.selectInstrument("ETERNAL", "ETERNAL");
  await expect(live.startButton()).toBeEnabled();
  await expect(live.maxPriceInput()).toHaveValue("10056");

  await page.clock.fastForward(8000);
  await expect(live.quote().locator("time")).toHaveText(/^(?:[3-9]|1[0-4])\.\d s$/);
  await expect(live.startButton()).toBeEnabled();
  await expect(live.maxPriceInput()).toHaveValue("10056");
  await expect(page.getByText("= ₹100.56 per share", { exact: true })).toBeVisible();
  expect(await (await request.get(`${fixture}/live/starts`)).json()).toEqual({ starts: 0, postAttempts: 0 });
});

test("blocks stale and closed quotes and shows the server's instrument rejection before any probe", async ({ page, request }) => {
  expect((await request.post(`${fixture}/live/restricted`)).status()).toBe(204);
  expect((await request.post(`${fixture}/market/stale`)).status()).toBe(204);
  await signInStaging(page, "/login", ownerPhone);
  const live = new LiveTestPage(page);
  await live.open();
  await live.verify();
  await live.selectInstrument("Zomato", "ETERNAL");
  await live.setMaxPrice("10500");
  await expect(live.quote()).toContainText("The market quote is stale.");
  await expect(live.startButton()).toBeDisabled();
  expect((await request.post(`${fixture}/market/closed`)).status()).toBe(204);
  await expect(live.quote()).toContainText("The NSE market is closed.");
  await expect(live.startButton()).toBeDisabled();

  expect((await request.post(`${fixture}/market/ready`)).status()).toBe(204);
  await live.startButton().click();
  await expect(live.alerts()).toHaveText("That instrument is not enabled for live orders.");
  await expect(page).toHaveURL(/\/live-test$/);
  expect(await (await request.get(`${fixture}/live/starts`)).json()).toEqual({ starts: 0, postAttempts: 0 });
});

test("checks the quote again if it expires during arming", async ({ page, request }) => {
  expect((await request.post(`${fixture}/live/ready`)).status()).toBe(204);
  await page.clock.install();
  await signInStaging(page, "/login", ownerPhone);
  const live = new LiveTestPage(page);
  await live.open();
  await live.verify();
  await live.selectInstrument("ETERNAL", "ETERNAL");
  await expect(live.startButton()).toBeEnabled();

  await page.route(`**${api}/arming`, async (route) => {
    const response = await route.fetch();
    if (route.request().method() === "PUT" && response.ok()) {
      expect((await request.post(`${fixture}/market/closed`)).status()).toBe(204);
      await page.clock.fastForward(16_000);
    }
    await route.fulfill({ response });
  });
  await live.startButton().click();
  await expect(live.alerts()).toHaveText("The NSE market is closed.");
  await expect(live.startButton()).toBeDisabled();
  expect(await (await request.get(`${fixture}/live/starts`)).json()).toEqual({ starts: 0, postAttempts: 0 });
});

test("engages with stale switch state and requires verification to release", async ({ page, request }) => {
  expect((await request.post(`${fixture}/live/ready`)).status()).toBe(204);
  await signInStaging(page, "/login", ownerPhone);
  const live = new LiveTestPage(page);
  await live.open();
  await live.verify();
  await live.armFixture();
  await page.reload();

  expect((await request.post(`${fixture}/expire-step-up`)).status()).toBe(204);
  expect((await request.post(`${fixture}/live/advance-revision`)).status()).toBe(204);
  await live.killButton().click();
  await expect(live.status("Live kill switch")).toHaveText("Engaged by owner");
  await expect(live.status("Arming")).toHaveText("Disarmed");
  await expect(live.releaseButton()).toBeDisabled();
  await live.verify();
  await expect(live.releaseButton()).toBeEnabled();

  const { csrfToken } = await (await page.request.get("/api/v1/auth/csrf")).json();
  const { revision } = await (await page.request.get(`${api}/kill-switch`)).json();
  const externalRelease = await page.request.put(`${api}/kill-switch`, {
    headers: { Origin: origin, "X-CSRF-Token": csrfToken },
    data: { engaged: false, revision },
  });
  expect(externalRelease.status()).toBe(200);
  await expect(live.status("Live kill switch")).toHaveText("Engaged by owner");
  const [reengaged] = await Promise.all([
    page.waitForResponse((response) => response.url().endsWith(`${api}/kill-switch`) && response.request().method() === "PUT"),
    live.killButton().click(),
  ]);
  expect(reengaged.ok()).toBe(true);
  expect(await reengaged.json()).toMatchObject({ engaged: true, revision: revision + 2 });

  await live.releaseButton().click();
  await expect(live.status("Live kill switch")).toHaveText("Released");
  await expect(live.status("Arming")).toHaveText("Disarmed");
});

test("dismisses a missing probe link and re-enables buying without posting a probe", async ({ page, request }) => {
  expect((await request.post(`${fixture}/live/ready`)).status()).toBe(204);
  await signInStaging(page, "/login", ownerPhone);
  const live = new LiveTestPage(page);
  await live.open("550e8400-e29b-41d4-a716-446655440000");
  await expect(live.alerts()).toHaveText("No probe was found for this ID.");
  await live.verify();
  await expect(live.status("Authenticator verification")).toHaveText("Authenticator verified.");
  await expect(live.searchInput()).toBeDisabled();
  await expect(live.startButton()).toBeDisabled();
  await live.refreshProbeButton().click();
  await expect(live.alerts()).toHaveText("No probe was found for this ID.");
  await live.dismissProbeButton().click();
  await expect(page).toHaveURL(/\/live-test$/);
  await expect(live.alerts()).toHaveCount(0);
  await live.selectInstrument();
  await expect(live.startButton()).toBeEnabled();
  expect(await (await request.get(`${fixture}/live/starts`)).json()).toEqual({ starts: 0, postAttempts: 0 });
});

test("keeps an ambiguous start locked through a missing lookup and reload, then recovers it by ID", async ({ page, request }) => {
  expect((await request.post(`${fixture}/live/response-lost`)).status()).toBe(204);
  await signInStaging(page, "/login", ownerPhone);
  const live = new LiveTestPage(page);
  await live.open();
  await live.verify();
  await live.selectInstrument();
  await live.setMaxPrice("25000");
  const lookupPath = `**${api}/latency-probes/*`;
  await page.route(lookupPath, (route) => route.fulfill({ status: 404, json: { code: "NOT_FOUND" } }));
  await live.startButton().click();
  await expect(live.alerts()).toHaveText("The probe start is unconfirmed. Refresh the lookup to check again.");
  await expect(live.dismissProbeButton()).toHaveCount(0);
  await expect(live.startButton()).toBeDisabled();
  await expect(page).toHaveURL(/\/live-test\?probe=[0-9a-f-]{36}&pendingStart=1$/);
  await page.reload();
  await expect(live.alerts()).toHaveText("The probe start is unconfirmed. Refresh the lookup to check again.");
  await expect(live.dismissProbeButton()).toHaveCount(0);
  await page.unroute(lookupPath);
  await live.refreshProbeButton().click();
  await expect(live.status("Latency probe")).toHaveText("Holding · NSE:M&M");
  await expect(page).toHaveURL(probeUrl);
  await page.reload();
  await expect(live.status("Latency probe")).toHaveText("Completed · NSE:M&M");
  expect(await (await request.get(`${fixture}/live/starts`)).json()).toEqual({ starts: 1, postAttempts: 1 });
});

test("surfaces an exit failure and the switch engaged by the server", async ({ page, request }) => {
  expect((await request.post(`${fixture}/live/exit-failed`)).status()).toBe(204);
  await signInStaging(page, "/login", ownerPhone);
  const live = new LiveTestPage(page);
  await live.open();
  await live.verify();
  await live.selectInstrument();
  await live.setMaxPrice("25000");
  await live.startButton().click();
  await expect(live.status("Latency probe")).toHaveText("Exit failed · NSE:M&M");
  await expect(live.alerts()).toHaveText("SELL_NOT_FILLED · Check the position in Kite.");
  await expect(live.status("Live kill switch")).toHaveText("Engaged by system · PROBE_EXIT_FAILED");
  await expect(live.startButton()).toBeDisabled();
});

test("restricts proxy methods, validates CSRF and idempotency, and forwards bodyless disarm", async ({ page, context, request }) => {
  expect((await request.post(`${fixture}/live/ready`)).status()).toBe(204);
  await signInStaging(page, "/login", ownerPhone);
  const client = context.request;
  const { csrfToken } = await (await client.get("/api/v1/auth/csrf")).json();
  const headers = { Origin: origin, "X-CSRF-Token": csrfToken };
  const probeId = "550e8400-e29b-41d4-a716-446655440000";
  const rejected = [
    { path: "orders", method: "POST", status: 404 },
    { path: "latency-probes/invalid", method: "GET", status: 404 },
    { path: `latency-probes/${probeId}/cancel`, method: "POST", status: 404 },
    { path: `latency-probes/${probeId}`, method: "DELETE", status: 405, allow: "GET" },
    { path: "kill-switch", method: "DELETE", status: 405, allow: "GET, PUT" },
    { path: "arming", method: "POST", status: 405, allow: "GET, PUT, DELETE" },
  ];
  for (const { path, method, status, allow } of rejected) {
    const result = await client.fetch(`${api}/${path}`, { method, headers });
    expect(result.status()).toBe(status);
    if (allow) expect(result.headers().allow).toBe(allow);
  }
  expect((await client.get(`${api}/arming?unsupported=true`)).status()).toBe(400);
  for (const invalidKeyHeaders of [headers, { ...headers, "Idempotency-Key": "not-a-uuid" }]) {
    const result = await client.post(`${api}/latency-probes`, { headers: invalidKeyHeaders, data: {} });
    expect(result.status()).toBe(400);
    expect(await result.json()).toMatchObject({ code: "INVALID_REQUEST" });
  }
  expect(await (await request.get(`${fixture}/live/starts`)).json()).toEqual({ starts: 0, postAttempts: 0 });
  const disarmWithoutCsrf = await client.delete(`${api}/arming`, { headers: { Origin: origin } });
  expect(await disarmWithoutCsrf.json()).toMatchObject({ code: "CSRF_FAILED" });
  const wrongOrigin = await client.delete(`${api}/arming`, { headers: { ...headers, Origin: "https://example.com" } });
  expect(wrongOrigin.status()).toBe(403);
  const disarmWithBody = await client.delete(`${api}/arming`, { headers, data: {} });
  expect(disarmWithBody.status()).toBe(400);

  const live = new LiveTestPage(page);
  await live.open();
  await live.verify();
  await live.armFixture();
  expect((await request.post(`${fixture}/expire-step-up`)).status()).toBe(204);
  const denied = await client.put(`${api}/arming`, { headers, data: { instrumentId: "NSE:M&M", maxOrders: 2, durationSeconds: 600 } });
  expect(denied.status()).toBe(403);
  expect(await denied.json()).toMatchObject({ code: "STEP_UP_REQUIRED" });

  const disarmed = await client.delete(`${api}/arming`, { headers });
  expect(disarmed.status()).toBe(200);
  expect(disarmed.headers()["cache-control"]).toContain("no-store");
  expect(await disarmed.json()).toEqual({ armed: false });
});
