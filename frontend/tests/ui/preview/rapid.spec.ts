import type { Locator, Page, TestInfo } from "@playwright/test";
import { byCategory, title, type CatalogCase } from "../helpers/catalog";
import { expect, gotoScreen, test } from "../helpers/guard";
import { assertHealthy, assertOperable } from "../helpers/invariants";
import { burst, centerOf, median, sequence } from "../helpers/rapid";
import { screens, screensFor, type Screen } from "../helpers/screens";
import { notRun, note } from "../helpers/status";

const isTouch = (info: TestInfo) => !!info.project.use.hasTouch;
const main = (page: Page) => page.locator("main");

/** Single-choice groups: aria-pressed buttons, tabs, or selects with >=N options (excluding the sample-data harness select). */
async function pressedGroup(page: Page, min: number): Promise<Locator[] | null> {
  const groups = main(page).locator('[role="group"]:has(button[aria-pressed])');
  for (let i = 0; i < (await groups.count()); i++) {
    const btns = groups.nth(i).locator("button[aria-pressed]:not([disabled])");
    const n = await btns.count();
    if (n >= min) return Array.from({ length: n }, (_, k) => btns.nth(k));
  }
  return null;
}
async function tabs(page: Page, min: number): Promise<Locator[] | null> {
  const t = main(page).getByRole("tab");
  const n = await t.count();
  return n >= min ? Array.from({ length: n }, (_, k) => t.nth(k)) : null;
}
async function selectOf(page: Page, min: number): Promise<Locator | null> {
  const sels = main(page).locator("select:not([disabled])");
  for (let i = 0; i < (await sels.count()); i++) {
    const s = sels.nth(i);
    const label = (await s.getAttribute("aria-label")) ?? "";
    if ((await s.locator("option").count()) >= min && !/preview|response|data/i.test(label)) return s;
  }
  return null;
}
async function isSelected(el: Locator) {
  return (await el.getAttribute("aria-pressed")) === "true" || (await el.getAttribute("aria-selected")) === "true";
}

async function healthy(page: Page, screen: Screen) {
  await assertHealthy(page, { path: `/${screen.slug}` });
  await assertOperable(page);
}

/** Visit sampled screens and run `body` on each where the control kind exists. Not applicable anywhere => na. */
async function overScreens(page: Page, c: CatalogCase, body: (screen: Screen) => Promise<boolean>, opts: { optional?: boolean } = {}) {
  const n = Number(c.id.slice(3));
  const tried = [...screensFor(n, 4), ...screens];
  let ran = 0;
  const seen = new Set<string>();
  for (const screen of tried) {
    if (seen.has(screen.slug)) continue;
    seen.add(screen.slug);
    await gotoScreen(page, screen.slug, screen.heading);
    if (await body(screen)) {
      ran++;
      note("screen", screen.slug);
      await healthy(page, screen);
    }
    if (ran === 2) break;
  }
  if (!ran && !opts.optional) notRun("na", "no screen exposes this control type");
  return ran;
}

function parse(c: CatalogCase) {
  const m = /^(?:(\d+) taps\/clicks on same enabled control with (\d+) ms gap|(alternate two options|cycle three options|toggle checkbox\/switch|select then immediately deselect|open\/close dropdown|change tabs|change filters|change chart timeframe) (\d+) times at (\d+) ms intervals)$/.exec(c.steps)!;
  return m[1] ? { kind: "taps", n: Number(m[1]), gap: Number(m[2]) } : { kind: m[3], n: Number(m[4]), gap: Number(m[5]) };
}

const dialogOpeners: Record<string, string> = {
  markets: "Find instrument", strategies: "Create strategy", "auto-trading": "Paper kill switch",
};

async function rapidSelect(s: Locator, p: { n: number; gap: number }) {
  const values = await s.locator("option").evaluateAll((o) => (o as HTMLOptionElement[]).map((x) => x.value));
  await sequence(Array.from({ length: p.n }, (_, i) => async () => { await s.selectOption(values[i % values.length]); }), p.gap);
  await expect(s).toHaveValue(values[(p.n - 1) % values.length]);
}

function rapidCase(c: CatalogCase) {
  const p = parse(c);
  test(title(c), async ({ page }, info) => {
    test.setTimeout(60_000 + p.n * p.gap * 6);
    const touch = isTouch(info);
    const tap = (at: { x: number; y: number }) => (touch ? page.touchscreen.tap(at.x, at.y) : page.mouse.click(at.x, at.y));
    // layout can shift between taps (panel height changes), so re-resolve the target for every tap
    const tapEl = (el: Locator) => (touch ? el.tap({ timeout: 2000, noWaitAfter: true }) : el.click({ timeout: 2000, noWaitAfter: true }));

    if (p.kind === "taps") {
      await overScreens(page, c, async () => {
        // an idempotent option button: any number of taps must leave it selected with no error
        const group = await pressedGroup(page, 2);
        const target = group ? group[group.length - 1] : (await tabs(page, 2))?.[1];
        if (!target) return false;
        const gaps = await burst(page, await centerOf(target), p.n, p.gap, touch);
        note("achievedGapMs", String(median(gaps)));
        await expect.poll(() => isSelected(target)).toBe(true);
        return true;
      }, { optional: true });
      // theme toggle: every real tap flips it exactly once (parity)
      await gotoScreen(page, "dashboard", "Trading overview");
      const toggle = page.getByRole("button", { name: "Toggle color theme" });
      const before = await page.locator("html").getAttribute("class");
      await burst(page, await centerOf(toggle), p.n, p.gap, touch);
      await expect.poll(async () => (await page.locator("html").getAttribute("class")) === before).toBe(p.n % 2 === 0);
      return;
    }
    if (p.kind === "alternate two options" || p.kind === "cycle three options" || p.kind === "change chart timeframe") {
      const need = p.kind === "alternate two options" ? 2 : 3;
      await overScreens(page, c, async () => {
        if (p.kind === "change chart timeframe" && !(await page.locator("canvas").count())) return false;
        let els: Locator[] | null = await pressedGroup(page, need);
        if (!els) els = await tabs(page, need);
        if (!els && p.kind !== "change chart timeframe") {
          const s = await selectOf(page, need);
          if (s) { await rapidSelect(s, p); return true; }
        }
        if (!els) return false;
        const width = p.kind === "alternate two options" ? 2 : Math.min(3, els.length);
        const picks = Array.from({ length: p.n }, (_, i) => i % width);
        await sequence(picks.map((i) => () => tapEl(els![i])), p.gap);
        const last = picks[picks.length - 1];
        await expect.poll(() => isSelected(els![last]), { message: "final intended selection is displayed" }).toBe(true);
        for (let i = 0; i < els.length; i++) if (i !== last) expect(await isSelected(els[i]), "single selection").toBe(false);
        return true;
      });
      return;
    }
    if (p.kind === "toggle checkbox/switch" || p.kind === "select then immediately deselect") {
      await overScreens(page, c, async () => {
        const box = main(page).locator('input[type="checkbox"]:not([disabled])').first();
        if (!(await box.count())) return false;
        const before = await box.isChecked();
        const at = await centerOf(box);
        const count = p.kind === "toggle checkbox/switch" ? p.n : p.n * 2;
        await sequence(Array.from({ length: count }, () => () => tap(at)), p.gap);
        await expect.poll(() => box.isChecked()).toBe(count % 2 === 0 ? before : !before);
        return true;
      });
      return;
    }
    if (p.kind === "open/close dropdown") {
      await overScreens(page, c, async (screen) => {
        const name = dialogOpeners[screen.slug];
        if (!name) return false;
        const opener = page.getByRole("button", { name }).first();
        if (!(await opener.count()) || (await opener.isDisabled())) return false;
        const acts: (() => Promise<void>)[] = [];
        for (let i = 0; i < p.n; i++) {
          acts.push(async () => { await opener.click({ timeout: 3000 }); });
          acts.push(async () => { await page.keyboard.press("Escape"); });
        }
        await sequence(acts, p.gap);
        await expect.poll(() => page.locator('[role="dialog"]').count(), { message: "dialog closed" }).toBe(0);
        await expect(opener).toBeEnabled();
        return true;
      });
      return;
    }
    if (p.kind === "change tabs") {
      await overScreens(page, c, async () => {
        const t = await tabs(page, 2);
        if (!t) return false;
        const picks = Array.from({ length: p.n }, (_, i) => i % t.length);
        await sequence(picks.map((i) => () => tapEl(t[i])), p.gap);
        await expect.poll(() => isSelected(t[picks[picks.length - 1]])).toBe(true);
        return true;
      });
      return;
    }
    // change filters: selects (non-harness) and search inputs
    await overScreens(page, c, async () => {
      const s = await selectOf(page, 2);
      if (s) { await rapidSelect(s, p); return true; }
      const search = main(page).getByRole("searchbox").first();
      if (!(await search.count())) return false;
      const words = ["a", "ab", "abc", "NIFTY", "", "zz"];
      await sequence(Array.from({ length: p.n }, (_, i) => async () => { await search.fill(words[i % words.length]); }), p.gap);
      await expect(search).toHaveValue(words[(p.n - 1) % words.length]);
      return true;
    });
  });
}

test.describe("Rapid interaction", () => {
  for (const c of byCategory("Rapid interaction")) rapidCase(c);
});
