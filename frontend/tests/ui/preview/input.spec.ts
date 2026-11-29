import type { Page } from "@playwright/test";
import { byCategory, title, type CatalogCase } from "../helpers/catalog";
import { expect, gotoScreen, test } from "../helpers/guard";
import { assertHealthy } from "../helpers/invariants";
import { cdp, isChromium } from "../helpers/gestures";
import { screens } from "../helpers/screens";
import { notRun, note } from "../helpers/status";

const cases = Object.fromEntries(byCategory("Input and focus").map((c) => [c.id, c]));
const T = (id: string) => title(cases[id] as CatalogCase);

const focusInfo = (page: Page) => page.evaluate(() => {
  const el = document.activeElement as HTMLElement | null;
  if (!el || el === document.body) return null;
  const r = el.getBoundingClientRect();
  const cs = getComputedStyle(el);
  return { tag: el.tagName, name: (el.getAttribute("aria-label") || el.getAttribute("title") || el.textContent || (el as HTMLInputElement).placeholder || el.getAttribute("name") || "").trim().slice(0, 40),
    visible: r.width > 0 && r.height > 0, indicator: cs.outlineStyle !== "none" || cs.boxShadow !== "none" || el.matches(":focus-visible") || (/^(INPUT|SELECT|TEXTAREA)$/.test(el.tagName) && el.matches(":focus")), key: `${el.tagName}|${el.id}|${r.x | 0},${r.y | 0}` };
});

async function tabThrough(page: Page, reverse: boolean) {
  const seen = new Set<string>(), unnamed: string[] = [];
  await page.locator("body").click({ position: { x: 1, y: 1 } });
  for (let i = 0; i < 90; i++) {
    await page.keyboard.press(reverse ? "Shift+Tab" : "Tab");
    const f = await focusInfo(page);
    if (!f) continue;
    expect(f.visible, `focused element visible (${f.tag} ${f.name})`).toBe(true);
    expect(f.indicator, `focus indicator on ${f.tag} "${f.name}"`).toBe(true);
    if (!f.name && f.tag !== "INPUT") unnamed.push(f.tag);
    if (seen.has(f.key)) break; // looped around: no keyboard trap
    seen.add(f.key);
  }
  expect(seen.size, "reached interactive controls by keyboard").toBeGreaterThan(3);
  expect(unnamed, "focusable controls without an accessible name").toEqual([]);
}

test(T("UI-0201"), async ({ page }) => { for (const s of screens) { await gotoScreen(page, s.slug, s.heading); await tabThrough(page, false); } });
test(T("UI-0202"), async ({ page }) => { for (const s of screens) { await gotoScreen(page, s.slug, s.heading); await tabThrough(page, true); } });

test(T("UI-0203"), async ({ page }) => {
  await gotoScreen(page, "markets", "Markets");
  const tf = page.getByRole("group", { name: "Chart timeframe" });
  for (const key of ["Enter", "Space"]) {
    await tf.getByRole("button", { name: key === "Enter" ? "5m" : "1h", exact: true }).focus();
    await page.keyboard.press(key);
    await expect(tf.getByRole("button", { name: key === "Enter" ? "5m" : "1h", exact: true })).toHaveAttribute("aria-pressed", "true");
  }
  await page.getByRole("button", { name: "Toggle color theme" }).focus();
  const before = await page.locator("html").getAttribute("class");
  await page.keyboard.press("Enter");
  await expect.poll(() => page.locator("html").getAttribute("class")).not.toBe(before);
});

const modalScreens = [["markets", "Markets", "Find instrument"], ["strategies", "Strategies", "Create strategy"], ["auto-trading", "Auto Trading", "Paper kill switch"]] as const;

test(T("UI-0204"), async ({ page }) => {
  for (const [slug, heading, opener] of modalScreens) {
    await gotoScreen(page, slug, heading);
    await page.getByRole("button", { name: opener }).click();
    await expect(page.getByRole("dialog")).toBeVisible();
    await page.keyboard.press("Escape");
    await expect(page.getByRole("dialog")).toBeHidden();
  }
});
test(T("UI-0205"), async ({ page }) => {
  for (const [slug, heading, opener] of modalScreens) {
    await gotoScreen(page, slug, heading);
    const btn = page.getByRole("button", { name: opener });
    await btn.focus();
    await page.keyboard.press("Enter");
    await expect(page.getByRole("dialog")).toBeVisible();
    await page.keyboard.press("Escape");
    await expect(btn, "focus returns to the opener").toBeFocused();
  }
});
test(T("UI-0206"), async ({ page }) => {
  for (const [slug, heading, opener] of modalScreens) {
    await gotoScreen(page, slug, heading);
    await page.getByRole("button", { name: opener }).click();
    const dialog = page.getByRole("dialog");
    await expect(dialog).toBeVisible();
    for (let i = 0; i < 25; i++) {
      await page.keyboard.press(i % 2 ? "Shift+Tab" : "Tab");
      expect(await page.evaluate(() => !!document.activeElement?.closest('[role="dialog"]')), `focus stays in dialog (tab #${i})`).toBe(true);
    }
    await page.keyboard.press("Escape");
  }
});
test(T("UI-0207"), async ({ page }) => {
  await gotoScreen(page, "markets", "Markets");
  await page.getByRole("button", { name: "Find instrument" }).click();
  await expect(page.getByRole("dialog")).toBeVisible();
  await page.mouse.click(2, 2);
  note("outsideClick", (await page.getByRole("dialog").count()) ? "dialog stays open" : "dialog closes");
  await page.keyboard.press("Escape");
  await assertHealthy(page, { path: "/markets" });
});
test(T("UI-0208"), async ({ page, guard }) => {
  await gotoScreen(page, "auto-trading", "Auto Trading");
  await page.getByRole("button", { name: "Start paper engine" }).click();
  await page.getByRole("button", { name: "Paper kill switch" }).click();
  const dialog = page.getByRole("dialog", { name: "Halt paper trading?" });
  await dialog.getByRole("textbox", { name: "Type STOP to confirm" }).fill("STOP");
  await page.mouse.click(2, 2); // click on the backdrop must never confirm the halt
  const halted = await page.getByRole("button", { name: "Clear paper halt" }).count();
  expect(halted, "backdrop click must not confirm a destructive action").toBe(0);
  expect(guard.mutations("/api/")).toBe(0);
  await page.keyboard.press("Escape");
  await expect(page.getByRole("button", { name: "Pause paper engine" })).toBeVisible();
});

const textFields = (page: Page) => page.locator('main input:is([type="text"], :not([type])), main input[type="search"], main [role="searchbox"]');
async function eachTextField(page: Page, fn: (field: ReturnType<Page["locator"]>) => Promise<void>) {
  let ran = 0;
  for (const s of screens) {
    await gotoScreen(page, s.slug, s.heading);
    const f = textFields(page).first();
    if (!(await f.count()) || !(await f.isEnabled())) continue;
    await fn(f); ran++;
    await assertHealthy(page, { path: `/${s.slug}` });
  }
  if (!ran) notRun("na", "no free-text field on any screen");
}
test(T("UI-0209"), async ({ page }) => eachTextField(page, async (f) => { await f.fill("A".repeat(20000)); await expect(f).toBeVisible(); }));
test(T("UI-0210"), async ({ page }) => eachTextField(page, async (f) => { await f.fill("₹ 日本語 🧑‍💻🚀 مرحبا ‮rtl‬ \u0000x"); await expect(f).toBeVisible(); }));
test(T("UI-0211"), async ({ page }) => eachTextField(page, async (f) => { await f.fill("   \t  "); await f.fill(""); await expect(f).toHaveValue(""); }));

const numberFields = async (page: Page) => page.locator('main input[type="number"]:not([disabled])');
async function eachNumber(page: Page, slugs: string[], fn: (f: ReturnType<Page["locator"]>, submit: ReturnType<Page["locator"]>) => Promise<void>) {
  let ran = 0;
  for (const slug of slugs) {
    const s = screens.find((x) => x.slug === slug)!;
    await gotoScreen(page, s.slug, s.heading);
    const nf = await numberFields(page);
    if (!(await nf.count())) continue;
    await fn(nf.first(), page.locator('main button[type="submit"]').first());
    ran++;
    await assertHealthy(page, { path: `/${s.slug}` });
  }
  if (!ran) notRun("na", "no number field");
}
const numberScreens = ["auto-trading", "backtesting", "settings"];
test(T("UI-0212"), async ({ page }) => eachNumber(page, numberScreens, async (f, submit) => { await f.fill("9".repeat(400)); await submit.click({ trial: true }).catch(() => undefined); await expect(f).toBeVisible(); }));
test(T("UI-0213"), async ({ page, guard }) => eachNumber(page, numberScreens, async (f, submit) => {
  for (const v of ["-1", "0", "-0", "-999999"]) {
    await f.fill(v);
    const valid = await f.evaluate((el: HTMLInputElement) => el.checkValidity());
    note("validity", `${v}:${valid}`);
    if (valid && (await submit.isEnabled())) await submit.click();
  }
  expect(guard.mutations("/api/")).toBe(0);
}));
test(T("UI-0214"), async ({ page }) => eachNumber(page, numberScreens, async (f) => {
  for (const v of ["1.5", "1e5", "1e999", "0.0000001", ".5", "1,5"]) { await f.fill(v).catch(() => undefined); await expect(f).toBeVisible(); }
}));

test(T("UI-0215"), async ({ page }) => {
  if (!isChromium(page)) notRun("blocked", "IME composition injection needs Chromium CDP Input.imeSetComposition; real IME needs a manual check");
  await gotoScreen(page, "strategies", "Strategies");
  const search = page.getByRole("searchbox").first();
  await search.focus();
  const s = await cdp(page);
  await s.send("Input.imeSetComposition", { text: "にほん", selectionStart: 3, selectionEnd: 3 });
  await page.goto("/reports"); // navigate away mid-composition
  await expect(page.getByRole("heading", { level: 1, name: "Reports" })).toBeVisible();
  await assertHealthy(page, { path: "/reports" });
});
test(T("UI-0216"), async () => notRun("blocked", "browser autofill and password-manager UI are outside the page and cannot be driven by Playwright; check manually"));

test(T("UI-0217"), async ({ page, guard }) => {
  await gotoScreen(page, "settings", "Settings");
  const name = page.locator('main input:is([type="text"], :not([type]))').first();
  await name.fill("Double Submit");
  const save = page.getByRole("button", { name: "Save profile" });
  await name.focus();
  await Promise.all([page.keyboard.press("Enter"), save.click({ noWaitAfter: true })]);
  await expect(page.getByRole("heading", { level: 1, name: "Settings" })).toBeVisible();
  note("apiMutations", String(guard.mutations("/api/")));
  expect(guard.mutations("/api/"), "preview mode must not send any API mutation").toBe(0);
  await assertHealthy(page, { path: "/settings" });
});

test(T("UI-0218"), async ({ page }) => eachTextField(page, async (f) => {
  await f.fill("selection across the input boundary");
  const b = (await f.boundingBox())!;
  await page.mouse.move(b.x + 20, b.y + b.height / 2);
  await page.mouse.down();
  await page.mouse.move(b.x + b.width + 120, b.y + b.height + 80, { steps: 8 });
  await page.mouse.up();
  await expect(f).toBeVisible();
}));
