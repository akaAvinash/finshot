import { createHash } from "node:crypto";
import type { Page } from "@playwright/test";
import { byCategory, title, type CatalogCase } from "../helpers/catalog";
import { expect, gotoScreen, test } from "../helpers/guard";
import { cdp, isChromium } from "../helpers/gestures";
import { assertHealthy, assertOperable } from "../helpers/invariants";
import { rng, seedFromEnv } from "../helpers/rng";
import { screens } from "../helpers/screens";
import { notRun, note } from "../helpers/status";

const cases = Object.fromEntries(byCategory("Soak and fuzz").map((c) => [c.id, c]));
const T = (id: string) => title(cases[id] as CatalogCase);
const full = process.env.UI_SOAK_FULL === "1";
/** Scale a catalog duration/cycle count down unless the nightly asks for the full amount. Reduced runs are labelled and never counted as a pass of the full case. */
function scaled(id: string, catalogValue: number, reducedValue: number) {
  if (!full) note("reduced", `catalog asks for ${catalogValue}; this run used ${reducedValue}. Set UI_SOAK_FULL=1 for the full case.`);
  note("soakAmount", String(full ? catalogValue : reducedValue));
  return full ? catalogValue : reducedValue;
}

async function heapMB(page: Page) {
  if (!isChromium(page)) return 0;
  const s = await cdp(page);
  await s.send("HeapProfiler.collectGarbage");
  const { usedSize } = (await s.send("Runtime.getHeapUsage")) as { usedSize: number };
  return usedSize / 1e6;
}
const dom = (page: Page) => page.evaluate(() => document.getElementsByTagName("*").length);

type Action = { kind: string; arg: number };
const kinds = ["click", "click", "click", "type", "key", "key", "scroll", "nav", "resize", "wheel", "select", "back"] as const;
const keys = ["Tab", "Shift+Tab", "Enter", "Space", "Escape", "ArrowDown", "ArrowUp", "ArrowLeft", "ArrowRight", "Home", "End"];
const junk = ["", "   ", "0", "-1", "1e9", "9".repeat(60), "<b>x</b>", "'; DROP TABLE x;--", "₹🚀日本", "A".repeat(500)];

/** The plan depends only on the seed (never on the viewport), so desktop and mobile run the same sequence of intents. */
function plan(seed: number, steps: number): Action[] {
  const r = rng(seed);
  return Array.from({ length: steps }, () => ({ kind: r.pick(kinds), arg: r.int(1_000_000) }));
}

async function perform(page: Page, a: Action, valid: boolean) {
  const pick = <T,>(xs: T[]) => xs[a.arg % xs.length];
  switch (a.kind) {
    case "click": {
      const names = await page.locator("main button:not([disabled]), main a[href], main [role=tab]").evaluateAll((els) => els.filter((e) => { const r = e.getBoundingClientRect(); return r.width > 0 && r.height > 0 && !/sign out/i.test(e.getAttribute("aria-label") ?? e.textContent ?? "") && !(e as HTMLAnchorElement).href?.startsWith("http") ; }).map((e, i) => i));
      if (!names.length) return;
      await page.locator("main button:not([disabled]), main a[href], main [role=tab]").nth(pick(names)).click({ timeout: 1500, noWaitAfter: true, trial: false }).catch(() => undefined);
      return;
    }
    case "type": {
      const inputs = page.locator("main input:not([type=checkbox]):not([type=radio]):not([disabled]):visible, main textarea:visible");
      const n = await inputs.count();
      if (n) await inputs.nth(a.arg % n).fill(valid ? String(a.arg % 500) : pick(junk)).catch(() => undefined);
      return;
    }
    case "key": await page.keyboard.press(pick(keys)).catch(() => undefined); return;
    case "scroll": await page.evaluate((y) => window.scrollTo(0, y), (a.arg % 4000)); return;
    case "wheel": await page.mouse.wheel(0, (a.arg % 1500) - 700).catch(() => undefined); return;
    case "nav": { const s = pick([...screens]); await page.goto(`/${s.slug}`, { waitUntil: "domcontentloaded" }).catch(() => undefined); return; }
    case "resize": await page.setViewportSize({ width: 320 + (a.arg % 1400), height: 480 + (a.arg % 600) }).catch(() => undefined); return;
    case "select": { const sel = page.locator("main select:not([disabled]):visible"); const n = await sel.count(); if (n) { const s = sel.nth(a.arg % n); const c = await s.locator("option").count(); await s.selectOption({ index: a.arg % c }).catch(() => undefined); } return; }
    case "back": await page.goBack({ waitUntil: "domcontentloaded" }).catch(() => undefined); return;
  }
}

async function fuzz(page: Page, seed: number, ms: number, valid: boolean) {
  const steps = plan(seed, 100_000);
  const planHash = createHash("sha256").update(JSON.stringify(steps.slice(0, 500))).digest("hex").slice(0, 16);
  note("seed", String(seed)); note("planHash", planHash);
  const vp = page.viewportSize()!;
  await gotoScreen(page, "dashboard", "Trading overview");
  const t0 = Date.now(); let i = 0, performed = 0;
  const heap0 = await heapMB(page);
  while (Date.now() - t0 < ms && i < steps.length) {
    await perform(page, steps[i++], valid).catch(() => undefined); // a navigation action may destroy an in-flight evaluate
    performed++;
    if (i % 25 === 0) {
      await page.keyboard.press("Escape").catch(() => undefined);
      if (!/^\/(dashboard|markets|auto-trading|brokers|strategies|backtesting|reports|agents|alerts|settings)$/.test(new URL(page.url()).pathname)) { await page.goto("/dashboard"); }
      const slug = new URL(page.url()).pathname.slice(1);
      await page.setViewportSize(vp).catch(() => undefined);
      await page.waitForLoadState("domcontentloaded").catch(() => undefined);
      await assertHealthy(page, { path: `/${slug}` });
    }
  }
  note("actionsPerformed", String(performed));
  await page.setViewportSize(vp);
  await page.goto("/dashboard");
  await assertOperable(page);
  const heap1 = await heapMB(page);
  note("heapMB", `${heap0.toFixed(1)} -> ${heap1.toFixed(1)}`);
  if (heap0) expect(heap1, "heap after soak (provisional budget: < 3x baseline + 30 MB)").toBeLessThan(heap0 * 3 + 30);
}

test(T("UI-0290"), async ({ page }) => { test.setTimeout(8 * 60_000 + (full ? 0 : 0)); await fuzz(page, seedFromEnv(), scaled("UI-0290", 5 * 60_000, 40_000), true); });
test(T("UI-0291"), async ({ page }) => { test.setTimeout(20 * 60_000); await fuzz(page, seedFromEnv() + 1, scaled("UI-0291", 15 * 60_000, 60_000), false); });

test(T("UI-0292"), async ({ page }) => {
  test.setTimeout(30 * 60_000);
  const cycles = scaled("UI-0292", 500, 40);
  await gotoScreen(page, "markets", "Markets");
  const heap0 = await heapMB(page), nodes0 = await dom(page);
  for (let i = 0; i < cycles; i++) {
    await page.goto(i % 2 ? "/markets" : "/strategies");
    if (i % 2) {
      await page.getByRole("button", { name: "Find instrument" }).click();
      await page.keyboard.press("Escape");
      await page.getByRole("group", { name: "Chart timeframe" }).getByRole("button").nth(i % 6).click();
    } else {
      await page.getByRole("searchbox").first().fill(i % 4 ? "NIFTY" : "");
      await page.locator("main select").nth(1).selectOption({ index: i % 4 }).catch(() => undefined);
    }
  }
  await gotoScreen(page, "markets", "Markets");
  const heap1 = await heapMB(page), nodes1 = await dom(page);
  note("heapMB", `${heap0.toFixed(1)} -> ${heap1.toFixed(1)}`); note("domNodes", `${nodes0} -> ${nodes1}`);
  expect(nodes1, "DOM growth after repeated cycles").toBeLessThan(nodes0 * 1.5 + 200);
  if (heap0) expect(heap1).toBeLessThan(heap0 * 3 + 30);
  await assertHealthy(page, { path: "/markets" });
});

test(T("UI-0293"), async ({ page }) => {
  test.setTimeout(40 * 60_000);
  note("mapping", "The product has no streaming dashboard (HTTP snapshots only); this runs repeated dashboard interaction instead.");
  const ms = scaled("UI-0293", 30 * 60_000, 40_000);
  await gotoScreen(page, "dashboard", "Trading overview");
  const t0 = Date.now(); let i = 0;
  const heap0 = await heapMB(page);
  while (Date.now() - t0 < ms) {
    await page.getByRole("button", { name: ["1W", "1M", "All"][i++ % 3], exact: true }).click({ timeout: 3000 }).catch(() => undefined);
    await page.getByRole("button", { name: /^Refresh/ }).first().click({ timeout: 3000 }).catch(() => undefined);
    await page.waitForTimeout(100);
  }
  const heap1 = await heapMB(page);
  note("heapMB", `${heap0.toFixed(1)} -> ${heap1.toFixed(1)}`);
  if (heap0) expect(heap1).toBeLessThan(heap0 * 3 + 30);
  await assertHealthy(page, { path: "/dashboard" });
});

test(T("UI-0294"), async ({ page }) => { test.setTimeout(150 * 60_000); await fuzz(page, seedFromEnv() + 2, scaled("UI-0294", 120 * 60_000, 60_000), false); });

test(T("UI-0295"), async ({ page }) => {
  test.setTimeout(30 * 60_000);
  const cycles = scaled("UI-0295", 100, 30);
  await gotoScreen(page, "markets", "Markets");
  const samples: number[] = [];
  for (let i = 0; i < cycles; i++) {
    await page.getByRole("link", { name: "Dashboard", exact: true }).first().click().catch(() => page.goto("/dashboard"));
    await expect(page.getByRole("heading", { level: 1, name: "Trading overview" })).toBeVisible();
    await page.getByRole("navigation", { name: "Workspace" }).getByRole("link", { name: "Markets", exact: true }).click().catch(() => page.goto("/markets"));
    await expect(page.locator("canvas").first()).toBeVisible();
    if (i % Math.max(1, Math.floor(cycles / 5)) === 0) samples.push(await heapMB(page));
  }
  note("heapSamplesMB", samples.map((s) => s.toFixed(1)).join(","));
  if (samples[0]) expect(samples.at(-1)!, "heap after repeated chart mount/unmount (provisional: < 2x first sample + 20 MB)").toBeLessThan(samples[0] * 2 + 20);
  const canvases = await page.locator("canvas").count();
  expect(canvases, "leaked chart canvases").toBeLessThan(10);
});

test(T("UI-0296"), async () => notRun("na", "preview mode issues no network requests; offline/online cycling is covered in the staging suite (tests/ui/staging/soak.spec.ts)"));

test(T("UI-0297"), async ({ page }, info) => {
  test.setTimeout(10 * 60_000);
  note("profile", info.project.name);
  await fuzz(page, 20261129, scaled("UI-0297", 60_000, 30_000), true);
});
