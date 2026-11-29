import { expect, test as base, type Page, type Request } from "@playwright/test";

export interface Guard {
  problems: string[];
  /** Mark a console/network message as an expected, injected failure. */
  allow(pattern: RegExp): void;
  requests: { method: string; url: string; at: number }[];
  mutations(pathPart: string): number;
}

/** Collects uncaught page errors, console errors, failed requests and 5xx responses; fails the test on any unexpected one. */
export const test = base.extend<{ guard: Guard }>({
  context: async ({ context, baseURL }, provide) => {
    if (process.env.UI_MODE !== "staging" && baseURL) {
      // Preview mode only: the cookie gates public sample content (src/lib/auth/preview-session.ts); no real session exists.
      await context.addCookies([{ name: "tradeo-preview-session", value: "phase-1", url: baseURL }]);
    }
    await provide(context);
  },
  guard: [async ({ page }, provide) => {
    const allowed: RegExp[] = [];
    const problems: string[] = [];
    const requests: Guard["requests"] = [];
    const ok = (text: string) => allowed.some((re) => re.test(text));
    const note = (text: string) => { if (!ok(text)) problems.push(text); };
    page.on("pageerror", (e) => note(`pageerror: ${e.message}`));
    page.on("console", (m) => { if (m.type() === "error") note(`console.error: ${m.text()}`); });
    page.on("request", (r: Request) => requests.push({ method: r.method(), url: r.url(), at: Date.now() }));
    page.on("requestfailed", (r) => { if (!/ERR_ABORTED|NS_BINDING_ABORTED|cancelled|Load request cancelled/i.test(r.failure()?.errorText ?? "")) note(`requestfailed: ${r.method()} ${new URL(r.url()).pathname} ${r.failure()?.errorText}`); });
    page.on("response", (r) => { if (r.status() >= 500) note(`http ${r.status()}: ${r.request().method()} ${new URL(r.url()).pathname}`); });
    const guard: Guard = {
      problems, requests, allow: (re) => allowed.push(re),
      mutations: (part) => requests.filter((r) => r.method !== "GET" && r.method !== "HEAD" && r.url.includes(part)).length,
    };
    await provide(guard);
    expect(problems, "unexpected page errors / failed requests").toEqual([]);
  }, { auto: true }],
});
export { expect };

export async function gotoScreen(page: Page, slug: string, heading: string) {
  await page.goto(`/${slug}`);
  await expect(page.getByRole("heading", { level: 1, name: heading })).toBeVisible();
  // client components render after hydration: wait for loading skeletons to clear before interacting
  await page.waitForLoadState("load");
  await expect(page.locator('main [role="status"][aria-label^="Loading"]')).toHaveCount(0, { timeout: 8000 }).catch(() => undefined);
  await page.waitForTimeout(150);
}
