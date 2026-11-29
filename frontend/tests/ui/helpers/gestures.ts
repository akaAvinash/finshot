import type { CDPSession, Page } from "@playwright/test";

export type Dir = "left" | "right" | "up" | "down" | "up-left" | "up-right" | "down-left" | "down-right";
export type Kind = "mouse" | "touch";
export interface Pt { x: number; y: number }
export interface Delivered { kind: Kind; events: number; ms: number; from: Pt; to: Pt }

const vec: Record<Dir, Pt> = {
  left: { x: -1, y: 0 }, right: { x: 1, y: 0 }, up: { x: 0, y: -1 }, down: { x: 0, y: 1 },
  "up-left": { x: -1, y: -1 }, "up-right": { x: 1, y: -1 }, "down-left": { x: -1, y: 1 }, "down-right": { x: 1, y: 1 },
};
const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));
const clamp = (v: number, lo: number, hi: number) => Math.min(hi, Math.max(lo, v));

export const isChromium = (page: Page) => page.context().browser()?.browserType().name() === "chromium";

const sessions = new WeakMap<Page, CDPSession>();
export async function cdp(page: Page) {
  let s = sessions.get(page);
  if (!s) {
    s = await page.context().newCDPSession(page);
    await s.send("Emulation.setTouchEmulationEnabled", { enabled: true, maxTouchPoints: 5 });
    sessions.set(page, s);
  }
  return s;
}

export async function viewport(page: Page) {
  return page.evaluate(() => ({ w: window.innerWidth, h: window.innerHeight }));
}

/** Start point for the requested origin, 1..5 px rules honoured; null when the screen has no such origin (not applicable). */
export async function startPoint(page: Page, origin: "center" | "edge" | "nested", dir: Dir): Promise<Pt | null> {
  const { w, h } = await viewport(page);
  const d = vec[dir];
  if (origin === "center") return { x: Math.round(w / 2), y: Math.round(h / 2) };
  if (origin === "edge") {
    // 3 px inside the edge the gesture departs from
    return { x: d.x < 0 ? w - 3 : d.x > 0 ? 3 : Math.round(w / 2), y: d.y < 0 ? h - 3 : d.y > 0 ? 3 : Math.round(h / 2) };
  }
  return page.evaluate(() => {
    for (const el of document.querySelectorAll<HTMLElement>("main *")) {
      const cs = getComputedStyle(el);
      const scrollable = /(auto|scroll)/.test(cs.overflowX + cs.overflowY) && (el.scrollHeight > el.clientHeight + 2 || el.scrollWidth > el.clientWidth + 2);
      if (!scrollable) continue;
      const r = el.getBoundingClientRect();
      const x = Math.min(Math.max(r.left + r.width / 2, 1), window.innerWidth - 1), y = Math.min(Math.max(r.top + r.height / 2, 1), window.innerHeight - 1);
      if (r.width > 20 && r.height > 20 && r.bottom > 0 && r.top < window.innerHeight && r.right > 0 && r.left < window.innerWidth) return { x: Math.round(x), y: Math.round(y) };
    }
    return null;
  });
}

/** Travel to the boundary or 95% of the available viewport, whichever is nearer. */
export async function endPoint(page: Page, from: Pt, dir: Dir): Promise<Pt> {
  const { w, h } = await viewport(page);
  const d = vec[dir];
  const room = (c: number, s: number, max: number) => (s < 0 ? c - 1 : s > 0 ? max - 1 - c : Infinity);
  const tx = d.x ? room(from.x, d.x, w) : Infinity, ty = d.y ? room(from.y, d.y, h) : Infinity;
  const dist = Math.max(0, Math.min(tx, ty) * 0.95);
  const norm = Math.hypot(d.x, d.y);
  return { x: Math.round(clamp(from.x + (d.x / norm) * dist * (d.x && d.y ? Math.SQRT2 : 1), 1, w - 1)), y: Math.round(clamp(from.y + (d.y / norm) * dist * (d.x && d.y ? Math.SQRT2 : 1), 1, h - 1)) };
}

function lerp(a: Pt, b: Pt, t: number): Pt { return { x: a.x + (b.x - a.x) * t, y: a.y + (b.y - a.y) * t }; }
const stepsFor = (ms: number) => Math.max(4, Math.min(60, Math.round(ms / 16)));

export async function mouseDrag(page: Page, from: Pt, to: Pt, ms: number, release: Pt = to): Promise<Delivered> {
  const n = stepsFor(ms), t0 = Date.now();
  await page.mouse.move(from.x, from.y);
  await page.mouse.down();
  for (let i = 1; i <= n; i++) { const p = lerp(from, to, i / n); await page.mouse.move(p.x, p.y); await sleep(ms / n); }
  if (release !== to) await page.mouse.move(release.x, release.y);
  await page.mouse.up();
  return { kind: "mouse", events: n + 2, ms: Date.now() - t0, from, to };
}

export async function touchSwipe(page: Page, from: Pt, to: Pt, ms: number, opts: { cancel?: boolean } = {}): Promise<Delivered> {
  const s = await cdp(page);
  const n = stepsFor(ms), t0 = Date.now();
  await s.send("Input.dispatchTouchEvent", { type: "touchStart", touchPoints: [{ ...from, id: 1 }] });
  for (let i = 1; i <= n; i++) { await s.send("Input.dispatchTouchEvent", { type: "touchMove", touchPoints: [{ ...lerp(from, to, i / n), id: 1 }] }); await sleep(ms / n); }
  await s.send("Input.dispatchTouchEvent", { type: opts.cancel ? "touchCancel" : "touchEnd", touchPoints: [] });
  return { kind: "touch", events: n + 2, ms: Date.now() - t0, from, to };
}

/** Two-finger pinch (scale>1 spreads, <1 pinches). Chromium CDP only. */
export async function pinch(page: Page, center: Pt, startGap: number, endGap: number, ms = 400, opts: { cancel?: boolean; liftOneAt?: number } = {}) {
  const s = await cdp(page), n = stepsFor(ms);
  const pts = (gap: number) => [{ x: center.x - gap / 2, y: center.y, id: 1 }, { x: center.x + gap / 2, y: center.y, id: 2 }];
  await s.send("Input.dispatchTouchEvent", { type: "touchStart", touchPoints: pts(startGap) });
  for (let i = 1; i <= n; i++) {
    const gap = startGap + (endGap - startGap) * (i / n);
    await s.send("Input.dispatchTouchEvent", { type: "touchMove", touchPoints: pts(gap) });
    await sleep(ms / n);
    if (opts.liftOneAt === i) await s.send("Input.dispatchTouchEvent", { type: "touchEnd", touchPoints: [pts(gap)[1]] });
  }
  await s.send("Input.dispatchTouchEvent", { type: opts.cancel ? "touchCancel" : "touchEnd", touchPoints: [] });
}

export async function touchDown(page: Page, pts: (Pt & { id: number })[]) { await (await cdp(page)).send("Input.dispatchTouchEvent", { type: "touchStart", touchPoints: pts }); }
export async function touchMove(page: Page, pts: (Pt & { id: number })[]) { await (await cdp(page)).send("Input.dispatchTouchEvent", { type: "touchMove", touchPoints: pts }); }
export async function touchUp(page: Page) { await (await cdp(page)).send("Input.dispatchTouchEvent", { type: "touchEnd", touchPoints: [] }); }

/** Real tap at a point: touchscreen when the context has touch, mouse otherwise. */
export async function tapAt(page: Page, p: Pt, touch: boolean) {
  if (touch) await page.touchscreen.tap(p.x, p.y);
  else await page.mouse.click(p.x, p.y);
}

export const allDirs = Object.keys(vec) as Dir[];
