import type { Page } from "@playwright/test";
import { byCategory, title, type CatalogCase } from "../helpers/catalog";
import { expect, gotoScreen, test } from "../helpers/guard";
import { assertHealthy } from "../helpers/invariants";
import { isChromium } from "../helpers/gestures";
import { screens } from "../helpers/screens";
import { notRun, note } from "../helpers/status";

const widthOf = (steps: string) => Number(/^(\d+)px/.exec(steps)?.[1]);

/** Every control inside main must be reachable: inside the document width or inside an intentional horizontal scroller. */
async function assertControlsReachable(page: Page) {
  const bad = await page.evaluate(() => {
    const out: string[] = [];
    const vw = document.documentElement.clientWidth;
    for (const el of document.querySelectorAll<HTMLElement>("main button, main a, main input, main select")) {
      const r = el.getBoundingClientRect();
      if (!r.width || !r.height || getComputedStyle(el).visibility === "hidden") continue;
      if (r.left < -1 || r.right > vw + 1) {
        let p: HTMLElement | null = el.parentElement, scroller = false;
        while (p && p !== document.body) { const cs = getComputedStyle(p); if (/(auto|scroll)/.test(cs.overflowX) && p.scrollWidth > p.clientWidth) { scroller = true; break; } p = p.parentElement; }
        if (!scroller) out.push(`${el.tagName} "${(el.getAttribute("aria-label") || el.textContent || "").trim().slice(0, 30)}" ${Math.round(r.left)}..${Math.round(r.right)} of ${vw}`);
      }
    }
    return out;
  });
  expect(bad, "controls clipped outside the viewport without an intentional scroller").toEqual([]);
}

async function eachScreen(page: Page, fn: (slug: string) => Promise<void>) {
  for (const s of screens) {
    await gotoScreen(page, s.slug, s.heading);
    await fn(s.slug);
    await assertHealthy(page, { path: `/${s.slug}` });
    await assertControlsReachable(page);
  }
}

function viewportCase(c: CatalogCase, width: number, height: number) {
  test(title(c), async ({ page }) => {
    await page.setViewportSize({ width, height });
    await eachScreen(page, async () => undefined);
  });
}

const cases = Object.fromEntries(byCategory("Layout").map((c) => [c.id, c]));
const T = (id: string) => title(cases[id]);

for (const c of byCategory("Layout")) {
  const w = widthOf(c.steps);
  if (w) viewportCase(c, w, w <= 430 ? 800 : w <= 768 ? 1024 : 900);
}

test(T("UI-0188"), async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await gotoScreen(page, "markets", "Markets");
  await page.getByRole("group", { name: "Chart timeframe" }).getByRole("button", { name: "1h", exact: true }).click();
  await page.setViewportSize({ width: 844, height: 390 });
  await expect(page.locator("canvas").first()).toBeVisible();
  await expect(page.getByRole("group", { name: "Chart timeframe" }).getByRole("button", { name: "1h", exact: true })).toHaveAttribute("aria-pressed", "true");
  await assertHealthy(page, { path: "/markets" });
  await assertControlsReachable(page);
});

test(T("UI-0189"), async ({ page }) => {
  await page.setViewportSize({ width: 844, height: 390 });
  await gotoScreen(page, "markets", "Markets");
  await page.getByRole("button", { name: "Find instrument" }).click();
  const dialog = page.getByRole("dialog", { name: "Find an instrument" });
  await expect(dialog).toBeVisible();
  await page.setViewportSize({ width: 390, height: 844 });
  await expect(dialog).toBeVisible();
  const box = await dialog.boundingBox();
  expect(box && box.x >= -1 && box.x + box.width <= 391, "dialog stays inside portrait viewport").toBeTruthy();
  await page.keyboard.press("Escape");
  await expect(dialog).toBeHidden();
  await assertHealthy(page, { path: "/markets" });
});

// Real browser zoom is a browser-UI feature; CSS-pixel equivalents are emulated by narrowing the layout viewport.
test(T("UI-0190"), async ({ page }) => {
  note("emulation", "200% zoom emulated as a 720 CSS px layout viewport");
  await page.setViewportSize({ width: 720, height: 450 });
  await eachScreen(page, async () => undefined);
});
test(T("UI-0191"), async ({ page }) => {
  note("emulation", "400% zoom emulated as a 320 CSS px layout viewport");
  await page.setViewportSize({ width: 320, height: 256 });
  await eachScreen(page, async () => undefined);
});

test(T("UI-0192"), async ({ page }) => {
  note("emulation", "text scaling emulated with html{font-size:200%}");
  await page.setViewportSize({ width: 1280, height: 900 });
  for (const s of screens) {
    await gotoScreen(page, s.slug, s.heading);
    await page.addStyleTag({ content: "html{font-size:200% !important}" });
    await assertHealthy(page, { path: `/${s.slug}` });
    await assertControlsReachable(page);
  }
});

test(T("UI-0193"), async ({ page }) => {
  note("emulation", "virtual keyboard emulated by shrinking the viewport height to 280 px; a real OS keyboard needs a device check");
  await page.setViewportSize({ width: 390, height: 844 });
  await gotoScreen(page, "settings", "Settings");
  const field = page.locator('main input:is([type="text"], :not([type])), main input[type="number"]').first();
  await field.scrollIntoViewIfNeeded();
  await page.setViewportSize({ width: 390, height: 280 });
  await field.focus();
  await page.keyboard.type("x");
  await expect(field).toBeInViewport();
});

test(T("UI-0194"), async () => notRun("blocked", "env(safe-area-inset-*) is non-zero only on notched devices; needs a physical device or device lab"));

test(T("UI-0195"), async ({ page }) => {
  await gotoScreen(page, "markets", "Markets");
  const sizes = [[1440, 900], [900, 700], [400, 800], [1200, 500], [320, 640], [1920, 1080], [768, 1024], [1000, 400]];
  for (let i = 0; i < 40; i++) { const [w, h] = sizes[i % sizes.length]; await page.setViewportSize({ width: w, height: h }); }
  await expect(page.locator("canvas").first()).toBeVisible();
  await assertHealthy(page, { path: "/markets" });
  const cw = await page.locator("canvas").first().evaluate((c) => c.getBoundingClientRect().width);
  expect(cw, "chart resized with the viewport").toBeLessThanOrEqual(1000);
});

test(T("UI-0196"), async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await gotoScreen(page, "settings", "Settings");
  const name = page.locator('main input:is([type="text"], :not([type]))').first();
  await name.fill("Wolfeschlegelsteinhausenbergerdorff ".repeat(8) + "₹" + "9".repeat(60));
  await assertHealthy(page, { path: "/settings" });
  await assertControlsReachable(page);
  await gotoScreen(page, "backtesting", "Backtesting");
  const capital = page.locator('input[type="number"]').first();
  await capital.fill("9".repeat(40));
  await assertHealthy(page, { path: "/backtesting" });
});

test(T("UI-0197"), async ({ page }) => {
  await gotoScreen(page, "markets", "Markets");
  const toggle = page.getByRole("button", { name: "Toggle color theme" });
  for (let i = 0; i < 10; i++) { await page.getByRole("group", { name: "Chart timeframe" }).getByRole("button").nth(i % 6).click(); await toggle.click(); }
  await expect(page.locator("canvas").first()).toBeVisible();
  await assertHealthy(page, { path: "/markets" });
});

test(T("UI-0198"), async ({ page }) => {
  await page.emulateMedia({ reducedMotion: "reduce" });
  await eachScreen(page, async () => undefined);
  const animated = await page.evaluate(() => document.getAnimations().filter((a) => (a as CSSAnimation).animationName && a.playState === "running" && (a.effect?.getTiming().iterations ?? 1) === Infinity).length);
  note("infiniteAnimationsUnderReducedMotion", String(animated));
  expect(animated, "infinite animations still running under prefers-reduced-motion").toBe(0);
});

test(T("UI-0199"), async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  let ran = 0;
  for (const s of screens) {
    await gotoScreen(page, s.slug, s.heading);
    const scroller = page.locator("main [role='region'][tabindex='0'], main .overflow-x-auto").first();
    if (!(await scroller.count())) continue;
    await scroller.scrollIntoViewIfNeeded();
    const state = await scroller.evaluate((el) => { el.scrollLeft = 0; const l0 = el.scrollLeft; el.scrollLeft = 1e5; return { l0, l1: el.scrollLeft, canScroll: el.scrollWidth > el.clientWidth }; });
    if (!state.canScroll) continue;
    ran++;
    expect(state.l1, "scroller reaches its end").toBeGreaterThan(0);
    await scroller.evaluate((el) => { el.scrollLeft = 0; });
    await assertHealthy(page, { path: `/${s.slug}` });
  }
  if (!ran) notRun("na", "no nested horizontal scroller found on 390 px screens");
});

test(T("UI-0200"), async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  let ran = 0;
  for (const s of screens) {
    await gotoScreen(page, s.slug, s.heading);
    const tables = await page.locator("main table").count();
    if (!tables) continue;
    ran++;
    await assertHealthy(page, { path: `/${s.slug}` });
    const clipped = await page.evaluate(() => [...document.querySelectorAll("main table")].filter((t) => {
      let p = t.parentElement; while (p && p !== document.body) { if (/(auto|scroll)/.test(getComputedStyle(p).overflowX)) return false; p = p.parentElement; }
      return t.getBoundingClientRect().right > document.documentElement.clientWidth + 1;
    }).length);
    expect(clipped, "tables wider than the viewport without a scroll container").toBe(0);
  }
  if (!ran) notRun("na", "no table on the sampled screens");
});

void isChromium;
