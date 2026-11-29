import { expect, test } from "@playwright/test";
import { signInStaging } from "./staging-helpers";

const fixture = "http://127.0.0.1:3102/__fixture";
const path = "/api/v1/broker-connections";
const asOf = "2026-11-27T10:00:00Z";
const expiresAt = "2026-12-01T10:00:00Z";
const environment = "LIVE_READONLY";
const source = "broker";
const connectionId = "550e8400-e29b-41d4-a716-446655440110";
const provider = { id: "zerodha", displayName: "Zerodha", environment, maxConnections: 1, available: true,
  capabilities: ["profile_read", "holdings_read", "positions_read"] };
const empty = { source, environment, asOf, providers: [provider], connections: [], events: [] };
const connected = { ...empty, connections: [{ connectionId, providerId: provider.id, status: "connected", statusReason: null,
  maskedAccountId: "•••• 1268", capabilities: provider.capabilities, connectedAt: asOf, expiresAt, lastSyncedAt: null }] };

test.beforeEach(async ({ request }) => {
  expect((await request.post(`${fixture}/reset`)).status()).toBe(204);
});

test("authorizes Zerodha through Kite and displays the read-only portfolio", async ({ page }) => {
  const state = "fixture-authorization-state";
  const login = new URL("https://kite.zerodha.com/connect/login");
  login.search = new URLSearchParams({ v: "3", api_key: "fixture", redirect_params: `state=${state}` }).toString();
  const redirect = `/brokers/callback?state=${state}&request_token=fixture%2Brequest-token&status=success&action=login`;
  let snapshot: typeof empty | typeof connected = empty;
  let synced = false;

  await page.route(`**${path}`, (route) => route.fulfill({ json: snapshot }));
  await page.route(`**${path}/authorizations`, (route) => {
    expect(route.request().postDataJSON()).toEqual({ providerId: "zerodha" });
    return route.fulfill({ status: 201, json: { authorizationId: connectionId, providerId: "zerodha", authorizeUrl: login.href, expiresAt } });
  });
  await page.route(login.href, (route) => route.fulfill({ status: 302, headers: { location: new URL(redirect, page.url()).href } }));
  await page.route(`**${path}/authorizations/callback`, (route) => {
    expect(route.request().postDataJSON()).toEqual({ state, params: { request_token: "fixture+request-token", status: "success", action: "login" } });
    snapshot = connected;
    return route.fulfill({ json: { connectionId, snapshot } });
  });
  await page.route(`**${path}/${connectionId}/actions`, (route) => {
    expect(route.request().postDataJSON()).toEqual({ action: "sync" });
    synced = true;
    return route.fulfill({ json: { ...connected,
      connections: connected.connections.map((row) => ({ ...row, lastSyncedAt: asOf })) } });
  });
  await page.route(`**${path}/${connectionId}/portfolio`, (route) => route.fulfill({ json: { source, environment, connectionId,
    asOf: synced ? asOf : null, orders: null, funds: null, positions: [], holdings: synced ? [{
      instrument: { instrumentId: "NSE:SBIN", providerSymbol: "SBIN" }, quantity: "2", averagePrice: "503.50", lastPrice: "510.00",
    }] : [] } }));

  await signInStaging(page);
  await page.goto("/brokers");
  await page.getByRole("button", { name: "Add broker", exact: true }).click();
  const dialog = page.getByRole("dialog", { name: "Add a broker" });
  await dialog.getByLabel("Broker", { exact: true }).selectOption({ label: "Zerodha, read-only" });
  await dialog.getByRole("button", { name: "Continue to Zerodha" }).click();
  const confirm = page.getByRole("button", { name: "Complete Zerodha authorization" });
  await expect(confirm).toBeVisible();
  await expect(page).toHaveURL(/\/brokers\/callback$/);
  await confirm.click();
  await expect(page).toHaveURL(/\/brokers$/);
  const zerodha = page.getByRole("region", { name: "Zerodha, read-only" });
  await expect(zerodha.getByText("•••• 1268")).toBeVisible();
  await zerodha.getByRole("button", { name: "Sync portfolio" }).click();
  await page.getByRole("button", { name: "Sync broker account" }).click();
  await zerodha.getByRole("button", { name: "View portfolio" }).click();
  const portfolio = page.getByRole("region", { name: "Stored portfolio · •••• 1268" });
  await expect(portfolio.getByText("Read-only broker snapshot", { exact: false })).toBeVisible();
  await expect(portfolio.getByRole("region", { name: "Holdings table" })).toContainText("SBIN");
  await expect(page.getByText("Demo connections", { exact: true })).toHaveCount(0);
});

test("marks an unavailable Zerodha provider owner-only and disables connection", async ({ page }) => {
  await page.route(`**${path}`, (route) => route.fulfill({ json: { ...empty, providers: [{ ...provider, available: false }] } }));
  await signInStaging(page);
  await page.goto("/brokers");
  const card = page.getByRole("region", { name: "Zerodha, read-only" });
  await expect(card.getByText("Owner only", { exact: true })).toBeVisible();
  await expect(page.getByRole("button", { name: "Add broker", exact: true })).toBeDisabled();
  await expect(card.getByRole("button", { name: "View portfolio" })).toHaveCount(0);
});
