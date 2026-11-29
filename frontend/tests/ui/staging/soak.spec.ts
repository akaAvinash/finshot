import { byId, title } from "../helpers/catalog";
import { expect, test } from "../helpers/guard";
import { assertHealthy } from "../helpers/invariants";
import { resetFixture, signInStaging } from "../helpers/staging";
import { note } from "../helpers/status";

test(title(byId("UI-0296")), async ({ page, request, guard }) => {
  test.setTimeout(10 * 60_000);
  guard.allow(/./); // offline requests fail by design
  await resetFixture(request);
  await signInStaging(page);
  await page.goto("/dashboard");
  await expect(page.getByRole("region", { name: "Backend demo market indices" })).toBeVisible();
  const refresh = page.getByRole("button", { name: "Refresh dashboard" });
  for (let i = 0; i < 50; i++) {
    await page.context().setOffline(true);
    await refresh.click({ timeout: 5000 });
    await expect(page.locator('[role="alert"]').first()).toBeVisible({ timeout: 8000 });
    await page.context().setOffline(false);
    const retry = page.getByRole("button", { name: /^Retry/ }).first();
    if (await retry.count()) await retry.click(); else await refresh.click();
    await expect(page.getByRole("region", { name: "Backend demo market indices" })).toBeVisible({ timeout: 8000 });
  }
  note("cycles", "50");
  await assertHealthy(page, { path: "/dashboard" });
});
