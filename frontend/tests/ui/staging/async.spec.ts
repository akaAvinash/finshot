import type { Page, Route } from "@playwright/test";
import { byCategory, byId, title, type CatalogCase } from "../helpers/catalog";
import { expect, test } from "../helpers/guard";
import { resetFixture, signInStaging } from "../helpers/staging";
import { notRun, note } from "../helpers/status";

const cases = Object.fromEntries(byCategory("Async and resilience").map((c) => [c.id, c]));
const T = (id: string) => title(cases[id] as CatalogCase);
const T0 = (id: string) => title(byId(id));
const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));

// Read-heavy screens that call the API in staging mode, with the control that re-fetches and a heading to assert.
const targets = [
  { slug: "alerts", h1: "Alerts" }, { slug: "reports", h1: "Reports" }, { slug: "dashboard", h1: "Trading overview" },
  { slug: "markets", h1: "Markets" }, { slug: "brokers", h1: "Brokers" }, { slug: "strategies", h1: "Strategies" },
  { slug: "agents", h1: "Agents" }, { slug: "auto-trading", h1: "Auto Trading" }, { slug: "settings", h1: "Settings" },
] as const;

const isRead = (route: Route) => {
  const u = new URL(route.request().url());
  return route.request().method() === "GET" && u.pathname.startsWith("/api/v1/") && !u.pathname.startsWith("/api/v1/auth");
};
const pick = (n: number) => [targets[n % targets.length], targets[(n * 3 + 2) % targets.length], targets[(n * 7 + 5) % targets.length]];

test.beforeEach(async ({ request, page }) => { await resetFixture(request); await signInStaging(page); });

interface Fault { handle(route: Route): Promise<void>; expect(page: Page): Promise<void>; allow?: RegExp; maxReadsPerUrl?: number }

async function runFault(page: Page, guardAllow: (re: RegExp) => void, n: number, fault: Fault, opts: { navigate?: boolean } = {}) {
  if (fault.allow) guardAllow(fault.allow);
  let ran = 0;
  for (const t of pick(n)) {
    const reads = new Map<string, number>();
    await page.route("**/api/v1/**", async (route) => {
      if (!isRead(route)) return route.continue();
      const key = new URL(route.request().url()).pathname;
      reads.set(key, (reads.get(key) ?? 0) + 1);
      await fault.handle(route);
    });
    await page.goto(`/${t.slug}`, { waitUntil: "commit" }).catch(() => undefined);
    await sleep(opts.navigate === false ? 0 : 250);
    if (!reads.size) { await page.unroute("**/api/v1/**"); continue; }
    ran++;
    note("screen", t.slug);
    await fault.expect(page);
    for (const [path, count] of reads) expect(count, `request storm on ${path}`).toBeLessThanOrEqual(fault.maxReadsPerUrl ?? 8);
    await page.unroute("**/api/v1/**");
    // recovery: with the fault removed, a reload renders the screen again
    await page.goto(`/${t.slug}`);
    await expect(page.getByRole("heading", { level: 1, name: t.h1 })).toBeVisible();
  }
  if (!ran) notRun("na", "none of the sampled screens issued a read");
}

const explicitFailure = async (page: Page) => {
  await expect(page.locator('[role="alert"], [data-error], :text-matches("could not|unavailable|try again|denied|not available", "i")').first(), "explicit error state").toBeVisible({ timeout: 10_000 });
};

for (const [id, ms] of [["UI-0219", 100], ["UI-0220", 1000], ["UI-0221", 5000], ["UI-0222", 30_000]] as const) {
  test(T(id), async ({ page, guard }) => {
    test.setTimeout(ms + 120_000);
    await runFault(page, guard.allow, Number(id.slice(3)), {
      handle: async (route) => { await sleep(ms); await route.continue().catch(() => undefined); },
      expect: async (p) => {
        if (ms >= 1000) {
          await sleep(900);
          const indicator = await p.locator('[role="status"], [aria-busy="true"], .animate-pulse, :text-matches("loading", "i")').count();
          note("loadingIndicators", String(indicator));
          expect(indicator, "a loading indicator must appear promptly while a slow read is pending").toBeGreaterThan(0);
        }
        await expect(p.getByRole("heading", { level: 1 })).toBeVisible({ timeout: ms + 20_000 });
        await sleep(ms + 500);
        await expect(p.locator('main [role="status"][aria-label^="Loading"]')).toHaveCount(0, { timeout: 20_000 });
      },
      maxReadsPerUrl: 4,
    });
  });
}

test(T("UI-0223"), async ({ page }) => {
  await page.goto("/alerts");
  const source = page.getByRole("combobox", { name: "Filter alerts by source" });
  await expect(source).toBeVisible();
  const options = await source.locator("option").evaluateAll((o) => (o as HTMLOptionElement[]).map((x) => x.value));
  const [a, b] = [options.find((v) => v === "paper") ?? options[1], options.find((v) => v !== "paper" && v !== options[0]) ?? options[0]];
  // baseline for B alone
  await source.selectOption(b);
  const headings = () => page.getByRole("region", { name: "Alert inbox" }).getByRole("heading", { level: 3 }).allTextContents();
  await sleep(600);
  const expected = await headings();
  await source.selectOption(options[0]);
  await sleep(600);
  // race: A's response is held back until B has completed
  let first = true;
  await page.route("**/api/v1/alerts?**", async (route) => {
    if (first && route.request().url().includes(`source=${a}`)) { first = false; await sleep(2000); }
    await route.continue().catch(() => undefined);
  });
  await source.selectOption(a);
  await source.selectOption(b);
  await sleep(3500);
  expect(await source.inputValue()).toBe(b);
  expect(await headings(), "stale response for the earlier selection overwrote the latest one").toEqual(expected);
});

test(T("UI-0224"), async ({ page }) => {
  await page.goto("/dashboard");
  const refresh = page.getByRole("button", { name: "Refresh dashboard" });
  await expect(refresh).toBeVisible();
  const rows = () => page.getByRole("region", { name: "Recent trades table" }).getByRole("rowheader").count();
  await expect(page.getByRole("region", { name: "Recent trades table" }).getByRole("rowheader").first()).toBeVisible();
  const before = await rows();
  await Promise.all([refresh.click(), refresh.click(), refresh.click()]);
  await sleep(1200);
  expect(await rows(), "repeated identical responses must not duplicate rows").toBe(before);
});

const malformed = (status = 200, body = "{not json") => async (route: Route) => { await route.fulfill({ status, contentType: "application/json", body }); };
const statusFault = (status: number, headers: Record<string, string> = {}) => async (route: Route) => {
  await route.fulfill({ status, headers: { "content-type": "application/json", ...headers }, body: JSON.stringify({ code: `HTTP_${status}`, message: "Injected failure." }) });
};

test(T("UI-0225"), async ({ page, guard }) => runFault(page, guard.allow, 225, { handle: malformed(), allow: /./, expect: explicitFailure }));
test(T("UI-0226"), async ({ page, guard }) => runFault(page, guard.allow, 226, {
  handle: statusFault(401), allow: /./,
  expect: async (p) => { await expect.poll(async () => /\/login/.test(p.url()) || (await p.locator('[role="alert"], :text-matches("sign in|session|expired|denied", "i")').count()) > 0, { timeout: 10_000 }).toBe(true); },
}));
test(T("UI-0227"), async ({ page, guard }) => runFault(page, guard.allow, 227, { handle: statusFault(403), allow: /./, expect: explicitFailure }));
test(T("UI-0228"), async ({ page, guard }) => runFault(page, guard.allow, 228, { handle: statusFault(429, { "Retry-After": "3" }), allow: /./, expect: explicitFailure, maxReadsPerUrl: 4 }));
test(T("UI-0229"), async ({ page, guard }) => runFault(page, guard.allow, 229, { handle: statusFault(500), allow: /./, expect: explicitFailure, maxReadsPerUrl: 4 }));
test(T("UI-0230"), async ({ page, guard }) => runFault(page, guard.allow, 230, { handle: statusFault(503, { "Retry-After": "2" }), allow: /./, expect: explicitFailure, maxReadsPerUrl: 4 }));

test(T("UI-0231"), async ({ page, guard }) => {
  guard.allow(/./);
  await page.goto("/dashboard");
  await expect(page.getByRole("heading", { level: 1, name: "Trading overview" })).toBeVisible();
  await page.context().setOffline(true);
  await page.getByRole("button", { name: "Refresh dashboard" }).click();
  await explicitFailure(page);
  await page.context().setOffline(false);
});

test(T("UI-0232"), async ({ page, guard }) => {
  guard.allow(/./);
  await page.goto("/dashboard");
  await expect(page.getByRole("heading", { level: 1, name: "Trading overview" })).toBeVisible();
  await page.context().setOffline(true);
  await page.getByRole("button", { name: "Refresh dashboard" }).click();
  await explicitFailure(page);
  await page.context().setOffline(false);
  const retry = page.getByRole("button", { name: /^Retry/ }).first();
  if (await retry.count()) await retry.click(); else await page.getByRole("button", { name: "Refresh dashboard" }).click();
  await expect(page.getByRole("region", { name: "Backend demo market indices" })).toBeVisible({ timeout: 10_000 });
});

test(T("UI-0233"), async () => notRun("na", "the product has no WebSocket: market and paper data are fetched over HTTP (no WebSocket/EventSource in frontend/src)"));

test(T("UI-0234"), async ({ page }) => {
  await page.route("**/api/v1/market/**", async (route) => {
    const r = await route.fetch();
    const ct = r.headers()["content-type"] ?? "";
    if (!ct.includes("json")) return route.fulfill({ response: r });
    const body = await r.json();
    const stale = (v: unknown): unknown => Array.isArray(v) ? v.map(stale) : v && typeof v === "object" ? Object.fromEntries(Object.entries(v).map(([k, x]) => [k, k === "freshness" ? "stale" : stale(x)])) : v;
    await route.fulfill({ response: r, json: stale(body) });
  });
  await page.goto("/markets");
  await expect(page.getByRole("heading", { level: 1, name: "Markets" })).toBeVisible();
  await expect(page.getByText(/stale/i).first(), "stale quotes must be labelled, never shown as fresh").toBeVisible({ timeout: 10_000 });
});

test(T("UI-0235"), async () => notRun("na", "no streaming tick feed exists; quotes come from request/response snapshots"));
test(T("UI-0236"), async () => notRun("na", "no streaming tick feed exists; the 1000-tick burst cannot be delivered to this product"));

test(T("UI-0237"), async ({ page, guard }) => {
  guard.allow(/ERR_ABORTED|aborted|cancel/i);
  await page.route("**/api/v1/**", async (route) => {
    if (!isRead(route)) return route.continue();
    await sleep(3000);
    await route.continue().catch(() => undefined);
  });
  await page.goto("/alerts", { waitUntil: "commit" });
  await sleep(300);
  await page.goto("/reports", { waitUntil: "commit" });
  await sleep(4500);
  await expect(page).toHaveURL(/\/reports$/);
  await expect(page.getByRole("heading", { level: 1, name: "Reports" })).toBeVisible();
  await expect(page.getByRole("region", { name: "Alert inbox" })).toHaveCount(0);
});

test(T("UI-0238"), async ({ page, guard }) => {
  guard.allow(/./);
  await page.goto("/settings");
  const name = page.locator('main input:is([type="text"], :not([type]))').first();
  await expect(name).toBeVisible();
  await name.fill("Timeout Retry QA");
  // the server applies the PUT, then the response is lost
  let puts = 0;
  await page.route("**/api/v1/settings/profile", async (route) => {
    if (route.request().method() === "GET") return route.continue();
    puts++;
    if (puts === 1) { await route.fetch(); return route.abort(); }
    await route.continue();
  });
  await page.getByRole("button", { name: "Save profile" }).click();
  await sleep(1200);
  const stored = await (await page.context().request.get("/api/v1/settings/profile")).json();
  note("storedAfterLostResponse", JSON.stringify(stored).slice(0, 120));
  // unknown outcome: whatever the UI does next must leave exactly the requested value stored once
  const save = page.getByRole("button", { name: "Save profile" });
  if (await save.isEnabled()) await save.click();
  await sleep(1200);
  const after = await (await page.context().request.get("/api/v1/settings/profile")).json();
  expect(JSON.stringify(after)).toContain("Timeout Retry QA");
  await expect(page.getByRole("heading", { level: 1, name: "Settings" })).toBeVisible();
});

test(T0("UI-0168"), async ({ page, guard }) => {
  guard.allow(/ERR_ABORTED|aborted|cancel/i);
  await page.route("**/api/v1/**", async (route) => { if (!isRead(route)) return route.continue(); await sleep(2500); await route.continue().catch(() => undefined); });
  await page.goto("/reports", { waitUntil: "commit" });
  await sleep(500);
  await page.goto("/alerts", { waitUntil: "commit" });
  await sleep(3500);
  await expect(page).toHaveURL(/\/alerts$/);
  await expect(page.getByRole("heading", { level: 1, name: "Alerts" })).toBeVisible();
});

test(T0("UI-0169"), async ({ page, guard }) => {
  guard.allow(/./);
  await page.goto("/settings");
  const name = page.locator('main input:is([type="text"], :not([type]))').first();
  await name.fill("Navigate During Mutation");
  let puts = 0;
  await page.route("**/api/v1/settings/profile", async (route) => {
    if (route.request().method() === "GET") return route.continue();
    puts++;
    await sleep(1500);
    await route.continue().catch(() => undefined);
  });
  await page.getByRole("button", { name: "Save profile" }).click({ noWaitAfter: true });
  await page.goto("/dashboard", { waitUntil: "commit" });
  await sleep(3000);
  const stored = JSON.stringify(await (await page.context().request.get("/api/v1/settings/profile")).json());
  note("putsSent", String(puts));
  expect(puts, "navigating away must not replay the mutation").toBeLessThanOrEqual(1);
  note("storedAfterNavigateAway", stored.includes("Navigate During Mutation") ? "applied once" : "not applied (request abandoned)");
  await expect(page.getByRole("heading", { level: 1, name: "Trading overview" })).toBeVisible();
});
