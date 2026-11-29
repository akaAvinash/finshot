import { byCategory, title, type CatalogCase } from "../helpers/catalog";
import { gotoScreen, test } from "../helpers/guard";
import { endPoint, isChromium, mouseDrag, startPoint, touchSwipe, type Dir, type Pt } from "../helpers/gestures";
import { assertHealthy, assertOperable } from "../helpers/invariants";
import { screens, screensFor, type Screen } from "../helpers/screens";
import { notRun, note } from "../helpers/status";

type Origin = "center" | "edge" | "nested";
const originOf = (s: string): Origin => (s.includes("edge") ? "edge" : s.includes("nested") ? "nested" : "center");
const toDir = (s: string) => s.replace("diagonal ", "") as Dir;
const opposite: Record<string, Dir> = { left: "right", right: "left", up: "down", down: "up" };

async function sampledScreens(page: import("@playwright/test").Page, n: number, origin: Origin, dir: Dir, want = 2) {
  const out: { screen: Screen; from: Pt }[] = [];
  const start = screensFor(n, 1)[0];
  const order = [...screens.slice(screens.indexOf(start)), ...screens.slice(0, screens.indexOf(start))];
  for (const screen of order) {
    await gotoScreen(page, screen.slug, screen.heading);
    const from = await startPoint(page, origin, dir);
    if (from) out.push({ screen, from });
    if (out.length === want) break;
    if (origin !== "nested" && out.length === want) break;
  }
  return out;
}

async function afterGesture(page: import("@playwright/test").Page, screen: Screen) {
  await assertHealthy(page, { path: `/${screen.slug}` });
  await page.evaluate(() => window.scrollTo(0, 0));
  await assertOperable(page);
}

async function matrixCase(c: CatalogCase) {
  const m = /^(left|right|up|down|diagonal [a-z-]+): (slow drag|normal swipe|fast flick) \((\d+) ms\) from (.+?);/.exec(c.steps)!;
  const dir = toDir(m[1]), ms = Number(m[3]), origin = originOf(m[4]);
  test(title(c), async ({ page }) => {
    const touch = !m[2].includes("drag");
    if (touch && !isChromium(page)) notRun("blocked", "touch swipes need Chromium CDP touch; this browser exposes taps only. Physical-device check required.");
    const n = Number(c.id.slice(3));
    const targets = await sampledScreens(page, n, origin, dir);
    if (!targets.length) notRun("na", `no ${origin} start point on any screen`);
    for (const { screen } of targets) {
      await gotoScreen(page, screen.slug, screen.heading);
      const from = (await startPoint(page, origin, dir))!;
      const to = await endPoint(page, from, dir);
      const d = touch ? await touchSwipe(page, from, to, ms) : await mouseDrag(page, from, to, ms);
      note("delivered", JSON.stringify({ screen: screen.slug, ...d }));
      await afterGesture(page, screen);
    }
  });
}

async function extremeCase(c: CatalogCase) {
  const dir = c.steps.match(/\b(left|right|up|down)\b/)![1] as Dir;
  const n = Number(c.id.slice(3));
  const kind = c.steps.includes("consecutive") ? "repeat" : c.steps.startsWith("Alternate") ? "alternate" : c.steps.includes("beyond component") ? "beyond"
    : c.steps.includes("during animation") ? "animation" : c.steps.includes("data refreshes") ? "refresh" : "cancel";
  test(title(c), async ({ page }) => {
    const touchOnly = kind !== "beyond";
    if (touchOnly && !isChromium(page)) notRun("blocked", "touch swipes/cancel need Chromium CDP touch; physical-device check required.");
    for (const screen of screensFor(n, 2)) {
      await gotoScreen(page, screen.slug, screen.heading);
      const from = (await startPoint(page, "center", dir))!;
      const to = await endPoint(page, from, dir);
      const back = await endPoint(page, from, opposite[dir]);
      if (kind === "repeat") {
        // go to the scroll boundary in this direction first, then swipe against it
        await page.evaluate((d) => window.scrollTo(d === "down" ? 1e6 : 0, d === "down" ? 1e6 : 0), dir);
        for (let i = 0; i < 20; i++) await touchSwipe(page, from, to, 120);
      } else if (kind === "alternate") {
        for (let i = 0; i < 20; i++) await touchSwipe(page, i % 2 ? back : from, i % 2 ? from : to, 120);
      } else if (kind === "beyond") {
        const out = { x: dir === "left" ? -40 : dir === "right" ? 1e4 : to.x, y: dir === "up" ? -40 : dir === "down" ? 1e4 : to.y };
        const vp = page.viewportSize()!;
        await mouseDrag(page, from, to, 300, { x: Math.min(out.x, vp.width + 40), y: Math.min(out.y, vp.height + 40) });
        // pointer must not stay captured: a plain click right after must act
      } else if (kind === "animation") {
        await page.getByRole("button", { name: "Toggle color theme" }).click();
        await touchSwipe(page, from, to, 200);
        await page.getByRole("button", { name: "Toggle color theme" }).click();
      } else if (kind === "refresh") {
        const refresh = page.getByRole("button", { name: /Refresh/ }).first();
        const select = page.locator("main select").first();
        if (await refresh.count()) await refresh.click();
        else if (await select.count()) await select.selectOption({ index: 1 });
        await touchSwipe(page, from, to, 200);
        if (!(await refresh.count()) && (await select.count())) await select.selectOption({ index: 0 });
      } else {
        await touchSwipe(page, from, to, 250, { cancel: true });
      }
      await afterGesture(page, screen);
    }
  });
}

test.describe("Gesture matrix", () => {
  for (const c of byCategory("Gesture")) matrixCase(c);
});
test.describe("Extreme gestures", () => {
  for (const c of byCategory("Extreme gesture")) extremeCase(c);
});
