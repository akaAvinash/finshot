import { chromium, type Page } from "@playwright/test";
import { byId, title } from "../helpers/catalog";
import { expect, gotoScreen, test } from "../helpers/guard";
import { assertHealthy } from "../helpers/invariants";
import { isChromium } from "../helpers/gestures";
import { screens } from "../helpers/screens";
import { notRun, note } from "../helpers/status";

const t = (id: string) => title(byId(id));
const headingFor = (slug: string) => screens.find((s) => s.slug === slug)!.heading;

async function expectOn(page: Page, slug: string) {
  await expect(page).toHaveURL(new RegExp(`/${slug}$`));
  await expect(page.getByRole("heading", { level: 1, name: headingFor(slug) })).toBeVisible();
}
async function viaNav(page: Page, name: string) {
  const open = page.getByRole("button", { name: "Open navigation" });
  if (await open.isVisible()) await open.click();
  await page.getByRole("navigation", { name: "Workspace" }).getByRole("link", { name, exact: true }).click();
}

test(t("UI-0167"), async ({ page }) => {
  const order = ["dashboard", "markets", "reports", "alerts", "settings"];
  for (const slug of order) { await gotoScreen(page, slug, headingFor(slug)); }
  for (let i = 0; i < 20; i++) { await page.goBack({ waitUntil: "commit" }); await page.goForward({ waitUntil: "commit" }); }
  await expectOn(page, "settings");
  for (let i = 0; i < 4; i++) await page.goBack({ waitUntil: "commit" });
  await expectOn(page, "dashboard");
  await assertHealthy(page, { path: "/dashboard" });
});

test(t("UI-0168"), async () => notRun("na", "preview mode renders sample data with no fetch; covered by the staging-fixture suite (tests/ui/staging/async.spec.ts)"));
test(t("UI-0169"), async () => notRun("na", "preview mode has no mutation endpoint; covered by the staging-fixture suite (tests/ui/staging/async.spec.ts)"));

test(t("UI-0170"), async ({ page }) => {
  await page.goto("/dashboard", { waitUntil: "commit" });
  // navigate again before the first render settles
  await page.goto("/markets", { waitUntil: "commit" });
  await page.goto("/reports");
  await expectOn(page, "reports");
  await viaNav(page, "Alerts");
  await expectOn(page, "alerts");
});

test(t("UI-0171"), async ({ context, page }) => {
  await gotoScreen(page, "markets", "Markets");
  const other = await context.newPage();
  await gotoScreen(other, "markets", "Markets");
  await other.getByRole("button", { name: "Toggle color theme" }).click();
  await page.getByRole("group", { name: "Chart timeframe" }).getByRole("button", { name: "1h", exact: true }).click();
  await expect(page.getByRole("group", { name: "Chart timeframe" }).getByRole("button", { name: "1h", exact: true })).toHaveAttribute("aria-pressed", "true");
  await other.reload();
  await expectOn(other, "markets");
  await assertHealthy(page, { path: "/markets" });
  await assertHealthy(other, { path: "/markets" });
});

test(t("UI-0172"), async ({ page }) => {
  await gotoScreen(page, "markets", "Markets");
  await page.getByRole("group", { name: "Chart timeframe" }).getByRole("button", { name: "30m", exact: true }).click();
  await page.reload();
  await expectOn(page, "markets");
  await expect(page.locator("canvas").first()).toBeVisible();
  await assertHealthy(page, { path: "/markets" });
});

test(t("UI-0173"), async ({ page }) => {
  await gotoScreen(page, "markets", "Markets");
  await page.getByRole("button", { name: "Find instrument" }).click();
  await expect(page.getByRole("dialog")).toBeVisible();
  await page.reload();
  await expectOn(page, "markets");
  await assertHealthy(page, { path: "/markets" });
});

test(t("UI-0174"), async ({ page, guard }) => {
  guard.allow(/status of 404/); // the malformed path below is expected to 404
  for (const q of ["?symbol=%00%00&tf=zzz", "?x=%3Cscript%3Ealert(1)%3C/script%3E", "?" + "a=1&".repeat(400), "?page=-1&limit=999999999999", "#/../../etc/passwd"]) {
    for (const s of screens) {
      await page.goto(`/${s.slug}${q}`);
      await expect(page.getByRole("heading", { level: 1, name: s.heading })).toBeVisible();
    }
  }
  await page.goto("/markets/%E0%A4%A");
  await expect(page.locator("body")).toBeVisible();
});

test(t("UI-0175"), async ({ browser, baseURL }) => {
  const ctx = await browser.newContext({ baseURL });
  const page = await ctx.newPage();
  for (const s of screens) {
    await page.goto(`/${s.slug}`);
    await expect(page).toHaveURL(/\/login$/);
  }
  await ctx.close();
});

test(t("UI-0176"), async ({ page }) => {
  await gotoScreen(page, "dashboard", "Trading overview");
  await gotoScreen(page, "markets", "Markets");
  await page.getByRole("button", { name: "Find instrument" }).click();
  await expect(page.getByRole("dialog")).toBeVisible();
  await page.goBack();
  // either the dialog closes or the previous route renders; neither may leave a stuck scroll lock or pointer lock
  await expect(page.getByRole("heading", { level: 1 })).toBeVisible();
  note("afterBackUrl", new URL(page.url()).pathname);
  await page.goto("/markets");
  await assertHealthy(page, { path: "/markets" });
});

test(t("UI-0177"), async ({ context, page }) => {
  await gotoScreen(page, "markets", "Markets");
  const other = await context.newPage();
  await other.goto("about:blank");
  await other.bringToFront();
  await page.bringToFront();
  await page.getByRole("group", { name: "Chart timeframe" }).getByRole("button", { name: "5m", exact: true }).click();
  await expect(page.locator("canvas").first()).toBeVisible();
  await assertHealthy(page, { path: "/markets" });
});

test(t("UI-0178"), async ({ context, page }) => {
  test.setTimeout(120_000);
  await gotoScreen(page, "dashboard", "Trading overview");
  const other = await context.newPage();
  await other.goto("about:blank");
  await other.bringToFront();
  await other.waitForTimeout(30_000);
  await page.bringToFront();
  await expectOn(page, "dashboard");
  await expect(page.locator("canvas").first()).toBeVisible();
  await assertHealthy(page, { path: "/dashboard" });
});

test(t("UI-0179"), async ({ context, page }) => {
  await gotoScreen(page, "settings", "Settings");
  await context.clearCookies();
  await viaNav(page, "Reports").catch(() => undefined);
  await page.reload();
  await expect(page).toHaveURL(/\/login$/);
  await page.goto("/dashboard");
  await expect(page).toHaveURL(/\/login$/);
});

test(t("UI-0180"), async ({ page }, info) => {
  test.setTimeout(240_000);
  await gotoScreen(page, "dashboard", "Trading overview");
  const nodes = () => page.evaluate(() => document.getElementsByTagName("*").length);
  const names = screens.map((s) => s.heading === "Trading overview" ? "Dashboard" : s.heading);
  for (let i = 0; i < 10; i++) { await viaNav(page, names[i % names.length]); }
  const baseline = await nodes();
  const heap0 = isChromium(page) ? await page.evaluate(() => (performance as unknown as { memory?: { usedJSHeapSize: number } }).memory?.usedJSHeapSize ?? 0) : 0;
  for (let i = 0; i < 100; i++) await viaNav(page, names[i % names.length]);
  await expectOn(page, screens[99 % screens.length].slug);
  const after = await nodes();
  expect(after, "DOM growth after 100 route transitions").toBeLessThan(baseline * 1.5 + 200);
  if (heap0) {
    const heap1 = await page.evaluate(() => (performance as unknown as { memory: { usedJSHeapSize: number } }).memory.usedJSHeapSize);
    note("heapMB", `${(heap0 / 1e6).toFixed(1)} -> ${(heap1 / 1e6).toFixed(1)}`);
    expect(heap1, "heap after 100 route transitions (provisional budget: <3x)").toBeLessThan(heap0 * 3 + 20e6);
  }
  void info; void chromium;
});
