import { expect, type APIRequestContext, type Page } from "@playwright/test";
import { signInStaging } from "../../staging/staging-helpers";

export const fixture = "http://127.0.0.1:3102/__fixture";
export const commandsPath = "/api/v1/auto-trading/paper/commands";
export const paperPath = "/api/v1/auto-trading/paper";

export async function resetFixture(request: APIRequestContext, workspace = true) {
  expect((await request.post(`${fixture}/reset`)).status()).toBe(204);
  if (workspace) expect((await request.post(`${fixture}/workspace/enable`)).status()).toBe(204);
}

export { signInStaging };

/** Same path the repo's own staging test takes: draft -> passing backtest -> activate -> assign to the paper engine. Synthetic data only. */
export async function armPaperEngine(page: Page, name = "UI QA strategy") {
  await signInStaging(page);
  await page.goto("/strategies");
  await page.getByRole("button", { name: "Create strategy" }).click();
  await page.getByLabel("Strategy name").fill(name);
  await page.getByRole("button", { name: "Save draft" }).click();
  await page.getByRole("button", { name: `View ${name}` }).click();
  await page.getByRole("button", { name: "Edit draft" }).click();
  await page.getByRole("button", { name: "Save draft" }).click();
  await page.getByRole("link", { name: "Open Backtesting" }).click();
  await page.getByRole("button", { name: "Run demo backtest" }).click();
  await page.reload();
  await expect(page.getByRole("region", { name: "Run queue" })).toContainText("Completed", { timeout: 15_000 });
  await page.goto("/strategies");
  await page.getByRole("button", { name: `View ${name}` }).click();
  await page.getByRole("button", { name: "Activate demo" }).click();
  await expect(page.getByText("Version 1", { exact: false })).toBeVisible();
  await page.goto("/auto-trading");
  await page.getByLabel("Assigned strategy").selectOption({ label: `${name} · NIFTY 50` });
  await expect(page.getByRole("button", { name: "Start paper engine" })).toBeEnabled();
}

/** Server-side ledger view of the paper engine, read through the real API with the page's own session. */
export async function paperLedger(page: Page) {
  const r = await page.context().request.get(paperPath, { timeout: 10_000 });
  const body = await r.json();
  const data = body.data ?? body;
  return { engine: data.engine as string, orders: (data.orders ?? []) as { id: string; status: string }[], trades: (data.trades ?? []) as { id: string }[], status: body.status as string };
}
