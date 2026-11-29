import type { Page } from "@playwright/test";
import { byCategory, title, type CatalogCase } from "../helpers/catalog";
import { expect, test } from "../helpers/guard";
import { resetFixture, signInStaging } from "../helpers/staging";
import { note } from "../helpers/status";

const cases = Object.fromEntries(byCategory("Feature-specific").map((c) => [c.id, c]));
const T = (id: string) => title(cases[id] as CatalogCase);
const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));
const otpRequest = "/api/v1/auth/otp/request";

test.beforeEach(async ({ request }) => { await resetFixture(request, false); });

async function requestEmailCode(page: Page) {
  await page.goto("/login");
  await page.getByRole("button", { name: "First-time email" }).click();
  await page.getByLabel("Mobile number").fill("98765 43219");
  await page.getByRole("button", { name: "Request code", exact: true }).click();
  await expect(page.getByLabel("Email verification code")).toBeVisible();
}

// Synthetic fixture credentials only (tests/staging/auth-fixture.mjs): number 98765 43219, email code 842615.
test(T("UI-0239"), async ({ page, guard }) => {
  guard.allow(/./);
  await requestEmailCode(page);
  const again = page.getByRole("button", { name: "Request a new code" });
  for (let i = 0; i < 12; i++) await again.click({ timeout: 1500, noWaitAfter: true }).catch(() => undefined);
  await sleep(800);
  const posts = guard.requests.filter((r) => r.method === "POST" && r.url.endsWith(otpRequest)).length;
  note("otpRequestPosts", String(posts));
  expect(posts, "resend spam must be throttled or disabled client-side (provisional budget <= 6 requests)").toBeLessThanOrEqual(6);
  await page.getByLabel("Email verification code").fill("842615");
  await page.getByRole("button", { name: "Verify email code" }).click();
  await expect(page).toHaveURL(/\/login\/authenticator$/);
});

test(T("UI-0240"), async ({ page, guard }) => {
  guard.allow(/./);
  await requestEmailCode(page);
  const code = page.getByLabel("Email verification code");
  await Promise.all([page.getByRole("button", { name: "Request a new code" }).click({ noWaitAfter: true }), code.fill("842615")]);
  await page.getByRole("button", { name: "Verify email code" }).click();
  await expect.poll(() => /authenticator$/.test(page.url()) || page.getByRole("main").getByRole("alert").count().then((n) => n > 0), { timeout: 8000 }).toBeTruthy();
  await expect(page.getByRole("main")).toBeVisible();
});

test(T("UI-0241"), async ({ page, guard }) => {
  guard.allow(/./);
  await requestEmailCode(page);
  await page.getByLabel("Email verification code").fill("842615");
  const verify = page.getByRole("button", { name: "Verify email code" });
  await verify.dblclick({ delay: 0 });
  await expect(page).toHaveURL(/\/login\/authenticator$/);
  const verifies = guard.requests.filter((r) => r.method === "POST" && r.url.endsWith("/api/v1/auth/otp/verify")).length;
  note("verifyPosts", String(verifies));
  expect(verifies, "double submit sent more than one verification").toBeLessThanOrEqual(1);
});

test(T("UI-0242"), async ({ page, guard }) => {
  guard.allow(/./);
  await requestEmailCode(page);
  await page.getByLabel("Email verification code").fill("842615");
  const change = page.getByRole("button", { name: /change|different|back|use another/i }).first();
  if (await change.count()) await change.click();
  else await page.getByRole("button", { name: "Authenticator", exact: true }).click();
  await page.getByLabel("Mobile number").fill("98765 43210");
  // the code that was issued for the old number must not carry over to a new number
  const verify = page.getByRole("button", { name: "Verify email code" });
  if (await verify.isVisible().catch(() => false)) {
    await verify.click();
    await expect(page).not.toHaveURL(/\/login\/authenticator$/);
  }
  await expect(page).not.toHaveURL(/\/dashboard$/);
});

test(T("UI-0243"), async ({ page, guard }) => {
  guard.allow(/./);
  await page.goto("/login");
  const modes = ["Authenticator", "Recovery code", "First-time email"] as const;
  for (let i = 0; i < 30; i++) await page.getByRole("button", { name: modes[i % 3], exact: true }).click({ timeout: 3000 });
  await expect(page).toHaveURL(/\/login$/);
  await expect(page.getByLabel("Mobile number")).toBeVisible();
  const submits = guard.requests.filter((r) => r.method === "POST" && /\/auth\/(login|otp)/.test(r.url)).length;
  expect(submits, "switching modes must never submit").toBe(0);
  await page.getByRole("button", { name: "Authenticator", exact: true }).click();
  await signInStaging(page);
});

test(T("UI-0244"), async ({ page, context, guard }) => {
  guard.allow(/./);
  await signInStaging(page);
  const other = await context.newPage();
  await other.goto("/settings");
  await expect(other.getByRole("heading", { level: 1, name: "Settings" })).toBeVisible();
  await page.getByRole("button", { name: "Sign out", exact: true }).click();
  await expect(page).toHaveURL(/\/login$/);
  await other.reload();
  await expect(other).toHaveURL(/\/login$/);
  await other.goto("/dashboard");
  await expect(other).toHaveURL(/\/login$/);
});

test(T("UI-0245"), async ({ page, context, guard }) => {
  guard.allow(/./);
  await signInStaging(page, "/login");
  await page.goto("/settings");
  const name = page.locator('main input:is([type="text"], :not([type]))').first();
  await expect(name).toBeVisible();
  await name.fill("Expired Session QA");
  await context.clearCookies(); // session disappears mid-action
  await page.getByRole("button", { name: "Save profile" }).click();
  await expect.poll(async () => /\/login/.test(page.url()) || (await page.locator('[role="alert"], :text-matches("sign in|session|expired", "i")').count()) > 0, { timeout: 10_000 }).toBe(true);
  await page.goto("/dashboard");
  await expect(page).toHaveURL(/\/login$/);
});
