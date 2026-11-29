import type { Locator, Page } from "@playwright/test";
import { tapAt, type Pt } from "./gestures";

const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));

export async function centerOf(el: Locator): Promise<Pt> {
  await el.scrollIntoViewIfNeeded();
  const box = await el.boundingBox();
  if (!box) throw new Error("control has no box");
  return { x: Math.round(box.x + box.width / 2), y: Math.round(box.y + box.height / 2) };
}

/** Dispatch `count` real pointer taps at a point with a fixed gap; returns the achieved gaps (ms) measured in the page. */
export async function burst(page: Page, at: Pt, count: number, gapMs: number, touch = false): Promise<number[]> {
  await page.evaluate(() => { (window as unknown as { __ts: number[] }).__ts = []; document.addEventListener("pointerdown", () => (window as unknown as { __ts: number[] }).__ts.push(performance.now()), true); });
  if (gapMs === 0) await Promise.all(Array.from({ length: count }, () => tapAt(page, at, touch)));
  else for (let i = 0; i < count; i++) { await tapAt(page, at, touch); if (i < count - 1) await sleep(gapMs); }
  const ts = await page.evaluate(() => (window as unknown as { __ts: number[] }).__ts);
  return ts.slice(1).map((t, i) => Math.round(t - ts[i]));
}

/** Sequence of intended actions with a target interval; each action is a function so the caller controls what "tap" means. */
export async function sequence(actions: (() => Promise<void>)[], gapMs: number) {
  const started = Date.now();
  for (let i = 0; i < actions.length; i++) {
    await actions[i]();
    const due = started + (i + 1) * gapMs;
    const wait = due - Date.now();
    if (wait > 0 && i < actions.length - 1) await sleep(wait);
  }
}
export const median = (xs: number[]) => (xs.length ? [...xs].sort((a, b) => a - b)[Math.floor(xs.length / 2)] : 0);
