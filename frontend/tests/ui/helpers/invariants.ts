import { expect, type Page } from "@playwright/test";

export interface HealthOptions { allowHorizontalOverflow?: boolean; dialogs?: number; path?: string }

/** Safety invariants that must hold after any interaction: layout intact, no stuck overlay / pointer lock, still operable. */
export async function assertHealthy(page: Page, opts: HealthOptions = {}) {
  const s = await page.evaluate(() => ({
    overflow: document.documentElement.scrollWidth - window.innerWidth,
    scrollX: window.scrollX,
    pointer: getComputedStyle(document.body).pointerEvents,
    locked: document.body.hasAttribute("data-scroll-locked"),
    dialogs: document.querySelectorAll('[role="dialog"],[role="alertdialog"]').length,
    h1: document.querySelectorAll("h1").length,
    path: location.pathname,
    selection: String(window.getSelection() ?? "").length,
  }));
  if (!opts.allowHorizontalOverflow) expect(s.overflow, "page-level horizontal overflow").toBeLessThanOrEqual(1);
  expect(s.pointer, "body pointer-events").not.toBe("none");
  if ((opts.dialogs ?? 0) === 0) { expect(s.dialogs, "stuck dialog").toBe(0); expect(s.locked, "stuck scroll lock").toBe(false); }
  expect(s.h1, "page heading present").toBeGreaterThan(0);
  if (opts.path) expect(s.path, "unexpected navigation").toBe(opts.path);
  return s;
}

/** Recoverability probe: a real click on the theme toggle must still work (and is then undone). */
export async function assertOperable(page: Page) {
  const toggle = page.getByRole("button", { name: "Toggle color theme" });
  if (!(await toggle.isVisible().catch(() => false))) return;
  const before = await page.locator("html").getAttribute("class");
  await toggle.click({ timeout: 5000 });
  await expect.poll(() => page.locator("html").getAttribute("class")).not.toBe(before);
  await toggle.click({ timeout: 5000 });
  await expect.poll(() => page.locator("html").getAttribute("class")).toBe(before);
}
