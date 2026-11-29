import type { Page } from "@playwright/test";
import { byCategory, title, type CatalogCase } from "../helpers/catalog";
import { expect, gotoScreen, test } from "../helpers/guard";
import { cdp, isChromium, pinch, touchDown, touchMove, touchUp, type Pt } from "../helpers/gestures";
import { assertHealthy, assertOperable } from "../helpers/invariants";
import { notRun } from "../helpers/status";

const cases = Object.fromEntries(byCategory("Multi-touch").map((c) => [c.id, c]));
const T = (id: string) => title(cases[id] as CatalogCase);
const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));

async function chartPage(page: Page) {
  if (!isChromium(page)) notRun("blocked", "multi-touch needs Chromium CDP touch; other engines expose single taps only. Physical-device check required.");
  await gotoScreen(page, "markets", "Markets");
  const canvas = page.locator("canvas").first();
  await expect(canvas).toBeVisible();
  await canvas.scrollIntoViewIfNeeded();
  const box = (await canvas.boundingBox())!;
  const vp = page.viewportSize()!;
  const center: Pt = { x: Math.round(Math.min(box.x + box.width / 2, vp.width - 5)), y: Math.round(Math.min(box.y + box.height / 2, vp.height - 5)) };
  await cdp(page);
  return { canvas, box, center };
}
const frame = (page: Page) => page.locator("canvas").first().evaluate((c) => (c as HTMLCanvasElement).toDataURL().length);
async function finish(page: Page, guard: { mutations(p: string): number }) {
  await expect(page.locator("canvas").first()).toBeVisible();
  expect(guard.mutations("/api/"), "gesture caused a mutation request").toBe(0);
  await assertHealthy(page, { path: "/markets" });
  await page.evaluate(() => window.scrollTo(0, 0));
  await assertOperable(page);
}

test(T("UI-0157"), async ({ page, guard }) => {
  const { center } = await chartPage(page);
  for (let i = 0; i < 12; i++) await pinch(page, center, 60, 240, 150); // spread to max zoom
  for (let i = 0; i < 12; i++) await pinch(page, center, 240, 40, 150); // pinch to min zoom
  await finish(page, guard);
});
test(T("UI-0158"), async ({ page, guard }) => {
  const { center } = await chartPage(page);
  await pinch(page, center, 60, 240, 200);
  const a = (dx: number) => [{ x: center.x - 60 + dx, y: center.y, id: 1 }, { x: center.x + 60 + dx, y: center.y, id: 2 }];
  await touchDown(page, a(0));
  for (let i = 1; i <= 15; i++) { await touchMove(page, a(i * 8)); await sleep(16); }
  await touchUp(page);
  await finish(page, guard);
});
test(T("UI-0159"), async ({ page, guard }) => {
  const { center } = await chartPage(page);
  await pinch(page, center, 60, 200, 300, { liftOneAt: 10 });
  await finish(page, guard);
  const s = await cdp(page);
  await s.send("Input.dispatchTouchEvent", { type: "touchStart", touchPoints: [{ ...center, id: 3 }] });
  for (let i = 1; i <= 10; i++) { await s.send("Input.dispatchTouchEvent", { type: "touchMove", touchPoints: [{ x: center.x - i * 10, y: center.y, id: 3 }] }); await sleep(16); }
  await s.send("Input.dispatchTouchEvent", { type: "touchEnd", touchPoints: [] });
  await finish(page, guard);
});
test(T("UI-0160"), async ({ page, guard }) => {
  const { center } = await chartPage(page);
  await touchDown(page, [{ ...center, id: 1 }]);
  for (let i = 1; i <= 8; i++) { await touchMove(page, [{ x: center.x - i * 8, y: center.y, id: 1 }]); await sleep(16); }
  const two = (i: number) => [{ x: center.x - 64, y: center.y, id: 1 }, { x: center.x + 40 + i * 6, y: center.y, id: 2 }];
  await touchDown(page, two(0));
  for (let i = 1; i <= 10; i++) { await touchMove(page, two(i)); await sleep(16); }
  await touchUp(page);
  await finish(page, guard);
});
test(T("UI-0161"), async ({ page, guard }) => {
  await chartPage(page);
  const group = page.getByRole("group", { name: "Chart timeframe" });
  const a = (await group.getByRole("button", { name: "5m", exact: true }).boundingBox())!, b = (await group.getByRole("button", { name: "1h", exact: true }).boundingBox())!;
  const pa = { x: a.x + a.width / 2, y: a.y + a.height / 2, id: 1 }, pb = { x: b.x + b.width / 2, y: b.y + b.height / 2, id: 2 };
  await touchDown(page, [pa, pb]);
  await touchUp(page);
  await sleep(300);
  const pressed = await group.getByRole("button", { pressed: true }).count();
  expect(pressed, "exactly one timeframe selected after a two-finger tap").toBe(1);
  await finish(page, guard);
});
test(T("UI-0162"), async ({ page, guard }) => {
  const { center } = await chartPage(page);
  const pts = (n: number, o: number) => Array.from({ length: n }, (_, i) => ({ x: center.x - 80 + i * 80 + o, y: center.y, id: i + 1 }));
  await touchDown(page, pts(2, 0));
  for (let i = 1; i <= 5; i++) { await touchMove(page, pts(2, i * 4)); await sleep(16); }
  await touchDown(page, pts(3, 20)); // third contact
  for (let i = 1; i <= 5; i++) { await touchMove(page, pts(3, 20 + i * 4)); await sleep(16); }
  await touchUp(page);
  await finish(page, guard);
});
test(T("UI-0163"), async ({ page, guard }) => {
  const { box } = await chartPage(page);
  const vp = page.viewportSize()!;
  const edge: Pt = { x: Math.min(box.x + box.width - 4, vp.width - 4), y: Math.round(box.y + Math.min(box.height / 2, vp.height / 2)) };
  await pinch(page, edge, 20, 120, 250);
  await pinch(page, { x: 4, y: edge.y }, 20, 120, 250);
  await finish(page, guard);
});
test(T("UI-0164"), async ({ page, guard }) => {
  const { center } = await chartPage(page);
  const before = await frame(page);
  await pinch(page, center, 60, 220, 300, { cancel: true });
  await sleep(200);
  await finish(page, guard);
  // pointer must not be stuck: a normal click on a timeframe button still works
  await page.getByRole("group", { name: "Chart timeframe" }).getByRole("button", { name: "30m", exact: true }).click();
  await expect(page.getByRole("group", { name: "Chart timeframe" }).getByRole("button", { name: "30m", exact: true })).toHaveAttribute("aria-pressed", "true");
  void before;
});
test(T("UI-0165"), async ({ page, guard }) => {
  const { center } = await chartPage(page);
  await pinch(page, center, 60, 200, 200);
  await page.mouse.move(center.x, center.y);
  await page.mouse.move(center.x - 50, center.y, { steps: 5 });
  await page.keyboard.press("Tab");
  await page.keyboard.press("Shift+Tab");
  await page.getByRole("group", { name: "Chart timeframe" }).getByRole("button", { name: "1D", exact: true }).click();
  await expect(page.getByRole("group", { name: "Chart timeframe" }).getByRole("button", { name: "1D", exact: true })).toHaveAttribute("aria-pressed", "true");
  await finish(page, guard);
});
test(T("UI-0166"), async ({ page, guard }) => {
  const { center } = await chartPage(page);
  await touchDown(page, [{ ...center, id: 1 }]);
  await sleep(700); // long press: crosshair/tracking mode
  for (let i = 1; i <= 12; i++) { await touchMove(page, [{ x: center.x + i * 10, y: center.y, id: 1 }]); await sleep(16); }
  await touchUp(page);
  await finish(page, guard);
});
