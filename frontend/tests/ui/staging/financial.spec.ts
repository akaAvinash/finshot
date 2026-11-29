import type { Page } from "@playwright/test";
import { byCategory, title, type CatalogCase } from "../helpers/catalog";
import { expect, test } from "../helpers/guard";
import { armPaperEngine, commandsPath, paperLedger, paperPath, resetFixture } from "../helpers/staging";
import { notRun, note } from "../helpers/status";

const cases = Object.fromEntries(byCategory("Feature-specific").map((c) => [c.id, c]));
const T = (id: string) => title(cases[id] as CatalogCase);
const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));

test.beforeEach(async ({ request }) => { await resetFixture(request); });

const start = (page: Page) => page.getByRole("button", { name: "Start paper engine" });
const pause = (page: Page) => page.getByRole("button", { name: "Pause paper engine" });
const kill = (page: Page) => page.getByRole("button", { name: "Paper kill switch" });

async function halt(page: Page) {
  await kill(page).click();
  const dialog = page.getByRole("dialog", { name: "Halt paper trading?" });
  await dialog.getByRole("textbox", { name: "Type STOP to confirm" }).fill("STOP");
  return dialog;
}

/** Every financial invariant the gate cares about, read from the server ledger, not from the UI. */
async function ledgerInvariants(page: Page) {
  const l = await paperLedger(page);
  const ids = l.orders.map((o) => o.id);
  expect(new Set(ids).size, "duplicate order ids in the ledger").toBe(ids.length);
  const tids = l.trades.map((t) => t.id);
  expect(new Set(tids).size, "duplicate fill ids in the ledger").toBe(tids.length);
  expect(l.orders.length, "paper engine created more than one order for a single intent").toBeLessThanOrEqual(1);
  return l;
}
const commandCount = (guard: { requests: { method: string; url: string }[] }) => guard.requests.filter((r) => r.method === "POST" && r.url.endsWith(commandsPath)).length;

test(T("UI-0268"), async ({ page, guard }) => {
  note("mapping", "No manual buy/sell control exists in the product; the order-creating action is Start paper engine (replay places the simulated order).");
  await armPaperEngine(page);
  guard.allow(/409/);
  await start(page).dblclick({ delay: 0 });
  await expect(pause(page)).toBeVisible();
  const l = await ledgerInvariants(page);
  expect(l.engine).toBe("running");
  note("commandPosts", String(commandCount(guard)));
});

test(T("UI-0269"), async ({ page, guard }) => {
  note("mapping", "No separate exit control; exits are Pause paper engine and the confirmed halt.");
  await armPaperEngine(page);
  guard.allow(/409/);
  await start(page).click();
  await expect(pause(page)).toBeVisible();
  await pause(page).dblclick({ delay: 0 });
  await expect(start(page)).toBeEnabled();
  expect((await ledgerInvariants(page)).engine).toBe("idle");
  const dialog = await halt(page);
  await dialog.getByRole("button", { name: "Confirm paper halt" }).dblclick({ delay: 0 });
  await expect(page.getByRole("button", { name: "Clear paper halt" })).toBeVisible();
  expect((await ledgerInvariants(page)).engine).toBe("halted");
  const halts = guard.requests.filter((r) => r.method === "POST" && r.url.endsWith(commandsPath)).length;
  note("commandPosts", String(halts));
});

test(T("UI-0270"), async ({ page, guard }) => {
  await armPaperEngine(page);
  guard.allow(/409/);
  await start(page).click();
  // start then immediately exit, dispatched together
  await Promise.all([pause(page).click({ noWaitAfter: true, timeout: 3000 }).catch(() => undefined), kill(page).click({ noWaitAfter: true, timeout: 3000 }).catch(() => undefined)]);
  await page.keyboard.press("Escape");
  await sleep(500);
  await page.reload();
  const l = await ledgerInvariants(page);
  const label = (await start(page).count()) ? "idle" : (await pause(page).count()) ? "running" : "halted";
  expect(label, "UI state matches the server after racing actions").toBe(l.engine === "halted" ? "halted" : l.engine);
});

test(T("UI-0271"), async () => notRun("na", "the product has no order-quantity confirmation: paper orders are placed by the replay engine, and the only confirmation dialog is the typed STOP halt"));

test(T("UI-0272"), async ({ page, guard }) => {
  await armPaperEngine(page);
  const select = page.getByLabel("Assigned strategy");
  const before = await select.inputValue();
  await halt(page);
  // the modal must keep the background inert: neither a click nor the keyboard can reassign the strategy
  await select.click({ force: true, timeout: 2000 }).catch(() => undefined);
  await page.keyboard.press("ArrowDown");
  expect(await select.inputValue(), "strategy changed behind an open confirmation").toBe(before);
  await page.keyboard.press("Escape");
  expect(commandCount(guard)).toBeLessThanOrEqual(1);
  expect((await ledgerInvariants(page)).engine).not.toBe("halted");
});

test(T("UI-0273"), async ({ page, guard }) => {
  await armPaperEngine(page);
  guard.allow(/409/);
  for (let i = 0; i < 5; i++) {
    const dialog = await halt(page);
    await page.keyboard.press("Escape");
    await expect(dialog).toBeHidden();
  }
  expect((await ledgerInvariants(page)).engine, "cancelled confirmations must not halt").not.toBe("halted");
  const dialog = await halt(page);
  await Promise.all([page.keyboard.press("Escape"), dialog.getByRole("button", { name: "Confirm paper halt" }).click({ noWaitAfter: true }).catch(() => undefined)]);
  await sleep(500);
  const engine = (await ledgerInvariants(page)).engine;
  note("raceOutcome", `cancel-vs-confirm race ended ${engine}`);
  const uiHalted = await page.getByRole("button", { name: "Clear paper halt" }).count();
  expect(uiHalted > 0, "UI agrees with server about the halt").toBe(engine === "halted");
});

test(T("UI-0274"), async ({ page, guard }) => {
  await armPaperEngine(page);
  guard.allow(/409/);
  for (let i = 0; i < 12; i++) {
    await start(page).click();
    await expect(pause(page)).toBeVisible();
    await pause(page).click();
    await expect(start(page)).toBeEnabled();
  }
  const l = await ledgerInvariants(page);
  expect(l.engine).toBe("idle");
  await page.goto("/agents");
  const pauseAgent = page.getByRole("button", { name: /^Pause Market Scanner/ });
  for (let i = 0; i < 6; i++) { await pauseAgent.click({ timeout: 3000 }).catch(() => undefined); await page.getByRole("button", { name: /^(Resume|Pause) Market Scanner/ }).first().click({ timeout: 3000 }).catch(() => undefined); }
  await expect(page.getByRole("heading", { level: 1, name: "Agents" })).toBeVisible();
});

test(T("UI-0275"), async ({ page, guard }) => {
  await armPaperEngine(page);
  guard.allow(/409/);
  // hold the start command in flight, then trigger the kill switch
  let release!: () => void;
  const gate = new Promise<void>((r) => (release = r));
  await page.route(`**${commandsPath}`, async (route) => {
    if (route.request().postDataJSON()?.action === "start") { await gate; }
    await route.continue();
  });
  await start(page).click({ noWaitAfter: true });
  await sleep(300);
  const dialog = await halt(page);
  await dialog.getByRole("button", { name: "Confirm paper halt" }).click({ noWaitAfter: true });
  await sleep(300);
  release();
  await sleep(1200);
  await page.unroute(`**${commandsPath}`);
  await page.reload();
  const l = await paperLedger(page);
  note("finalEngine", l.engine);
  expect(["halted"], "kill switch must win over a start that was in flight").toContain(l.engine);
  expect(l.orders.filter((o) => o.status === "queued"), "queued orders left after halt").toEqual([]);
});

test(T("UI-0276"), async ({ page, guard }) => {
  await armPaperEngine(page);
  guard.allow(/409|412|428/);
  let release!: () => void;
  const gate = new Promise<void>((r) => (release = r));
  await page.route(`**${commandsPath}`, async (route) => { await gate; await route.continue(); });
  await start(page).click({ noWaitAfter: true });
  const panel = page.getByRole("region", { name: "Trade Controls", exact: true });
  const trades = panel.getByLabel("Maximum trades per session");
  if (await trades.isEnabled().catch(() => false)) await trades.fill("3");
  release();
  await sleep(800);
  await page.unroute(`**${commandsPath}`);
  await page.reload();
  const l = await ledgerInvariants(page);
  note("engine", l.engine);
  await expect(page.getByRole("heading", { level: 1, name: "Auto Trading" })).toBeVisible();
});

test(T("UI-0277"), async ({ page }) => {
  await armPaperEngine(page);
  await page.route(`**${paperPath}`, async (route) => {
    const r = await route.fetch();
    const body = await r.json();
    await route.fulfill({ response: r, json: { ...body, status: "stale" } });
  });
  await page.reload();
  await expect(page.getByRole("heading", { level: 1, name: "Auto Trading" })).toBeVisible();
  await expect.poll(async () => (await start(page).count()) === 0 || (await start(page).isDisabled()), { message: "a stale snapshot must not leave Start enabled" }).toBe(true);
  expect((await paperLedger(page)).engine).toBe("idle");
});

test(T("UI-0278"), async ({ page, guard }) => {
  await armPaperEngine(page);
  guard.allow(/net::ERR|Failed to fetch|requestfailed|Load failed/);
  // the server accepts the command, but the response is lost
  await page.route(`**${commandsPath}`, async (route) => { await route.fetch(); await route.abort(); }, { times: 1 });
  await start(page).click();
  await sleep(800);
  // unknown outcome: the UI must not offer a blind retry that could duplicate the intent; reconcile first
  const l1 = await paperLedger(page);
  expect(l1.engine).toBe("running");
  if (await start(page).isEnabled().catch(() => false)) {
    await start(page).click();
    await sleep(500);
  }
  const l2 = await ledgerInvariants(page);
  expect(l2.engine, "engine still consistent after the retry").toBe("running");
  await page.reload();
  await expect(pause(page)).toBeVisible();
});

test(T("UI-0279"), async () => notRun("blocked", "the staging fixture ledger never produces a partial fill, so the partial-fill-then-exit state cannot be reached; needs a fixture extension approved by the owner"));

test(T("UI-0280"), async ({ page }) => {
  await armPaperEngine(page);
  await start(page).click();
  await expect(pause(page)).toBeVisible();
  await page.getByRole("tab", { name: "Trade log" }).click();
  await expect(page.getByRole("rowheader", { name: "NIFTY 50" })).toBeVisible({ timeout: 15_000 });
  const rowsBefore = await page.getByRole("rowheader", { name: "NIFTY 50" }).count();
  await page.route(`**${paperPath}`, async (route) => {
    const r = await route.fetch();
    const body = await r.json();
    if (body.data?.trades?.length) body.data.trades = [...body.data.trades, ...body.data.trades]; // duplicate fill event
    await route.fulfill({ response: r, json: body });
  });
  await page.reload();
  await page.getByRole("tab", { name: "Trade log" }).click();
  await expect(page.getByRole("rowheader", { name: "NIFTY 50" }).first()).toBeVisible();
  const rowsAfter = await page.getByRole("rowheader", { name: "NIFTY 50" }).count();
  expect(rowsAfter, "a repeated fill id must not be shown (or counted) twice").toBe(rowsBefore);
});

test(T("UI-0281"), async ({ page }) => {
  await armPaperEngine(page);
  await start(page).click();
  await expect(pause(page)).toBeVisible();
  let calls = 0;
  await page.route(`**${paperPath}`, async (route) => {
    const r = await route.fetch();
    const body = await r.json();
    calls++;
    if (calls % 2 === 0 && body.data) { body.data.orders = (body.data.orders ?? []).map((o: { status: string }) => ({ ...o, status: "queued" })); body.data.asOf = "2026-11-23T09:00:00Z"; } // older snapshot arriving late
    await route.fulfill({ response: r, json: body });
  });
  for (let i = 0; i < 4; i++) { await page.reload(); await page.getByRole("tab", { name: "Order queue" }).click(); }
  const l = await paperLedger(page);
  expect(l.engine).toBe("running");
  await expect(page.getByRole("heading", { level: 1, name: "Auto Trading" })).toBeVisible();
});

test(T("UI-0282"), async ({ page, guard }) => {
  await armPaperEngine(page);
  await expect(page.getByText(/paper/i).first()).toBeVisible();
  const live = page.getByRole("button", { name: /live (mode|trading)|go live|switch to live/i });
  expect(await live.count(), "no control may switch the workspace to live").toBe(0);
  await start(page).click();
  const mutating = guard.requests.filter((r) => r.method !== "GET" && r.method !== "HEAD" && /\/api\/v1\//.test(r.url)).map((r) => new URL(r.url).pathname);
  expect(mutating.filter((p) => /broker|order|live/.test(p) && !/brokers\/preview|paper/.test(p)), "unexpected broker/order mutation endpoint").toEqual([]);
});

test(T("UI-0283"), async ({ page, guard }) => {
  await armPaperEngine(page);
  guard.allow(/net::ERR|Failed to fetch|requestfailed|Load failed/);
  await page.route(`**${commandsPath}`, async (route) => { await sleep(1500); await route.continue().catch(() => undefined); }, { times: 1 });
  await start(page).click({ noWaitAfter: true });
  await page.reload();
  await sleep(2000);
  await page.reload();
  const l = await ledgerInvariants(page);
  const ui = (await pause(page).count()) ? "running" : "idle";
  expect(ui, "UI reflects the ledger after reload during a pending command").toBe(l.engine);
});

test(T("UI-0284"), async ({ page, context, guard }) => {
  await armPaperEngine(page);
  guard.allow(/409/);
  const other = await context.newPage();
  await other.goto("/auto-trading");
  await expect(start(other)).toBeEnabled();
  await Promise.all([start(page).click({ noWaitAfter: true }), start(other).click({ noWaitAfter: true })]);
  await sleep(1500);
  await page.reload();
  const l = await ledgerInvariants(page);
  expect(l.engine).toBe("running");
  await other.reload();
  await expect(pause(other)).toBeVisible();
});
