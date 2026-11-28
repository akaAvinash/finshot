import { expect, test, type Page } from "@playwright/test";
import { capture, openDashboard } from "./preview-helpers";

class FinShotLanding {
  constructor(private readonly page: Page) {}

  async open() {
    await this.page.goto("/");
    await expect(this.page.getByRole("heading", { level: 1, name: "Read the market. Rehearse the trade." })).toBeVisible();
  }

  braid() {
    return this.page.getByTestId("gold-braid");
  }

  braidFrame() {
    return this.braid().evaluate((canvas: HTMLCanvasElement) => canvas.toDataURL());
  }

  palette() {
    return this.page.evaluate(() => {
      const styles = getComputedStyle(document.documentElement);
      return ["--primary", "--accent-foreground", "--chart-line"].map((name) => styles.getPropertyValue(name).trim());
    });
  }

  async expectStill() {
    await this.page.evaluate(() => new Promise<void>((resolve) =>
      requestAnimationFrame(() => requestAnimationFrame(() => resolve()))));
    const still = await this.braidFrame();
    await this.page.evaluate(() => new Promise<void>((resolve) =>
      requestAnimationFrame(() => requestAnimationFrame(() => requestAnimationFrame(() => resolve())))));
    expect(await this.braidFrame()).toBe(still);
  }

  openWorkspace() {
    return this.page.getByRole("link", { name: "Open workspace" }).click();
  }
}

test("moves the gold lights once and opens sign-in with a matching heartbeat", async ({ page }) => {
  const landing = new FinShotLanding(page);
  await page.clock.install();
  await landing.open();
  await expect(page.getByText("Explore Indian markets, test trading ideas, and build your routine automation trade setups", { exact: true })).toBeVisible();
  await expect(page.getByRole("main")).not.toContainText(/paper trad/i);
  await expect(page.getByRole("main").locator('img[src="/brand/finshot-gold-fin.png"]')).toHaveCount(0);
  const brand = page.getByRole("link", { name: "FinShot home" });
  await expect(brand).toBeVisible();
  await expect(brand.locator("img")).toHaveAttribute("src", "/brand/finshot-gold-fin.png");
  await expect(landing.braid()).toBeVisible();
  await expect(page.getByRole("button", { name: /pause|resume background animation/i })).toHaveCount(0);
  expect(await landing.braid().evaluate((canvas) => canvas.clientWidth)).toBe(await page.evaluate(() => window.innerWidth));
  const initial = await landing.braidFrame();
  await expect.poll(() => landing.braidFrame()).not.toBe(initial);
  await capture(page, "landing-desktop-dark");

  await page.clock.fastForward(5_000);
  await landing.expectStill();

  const palette = await landing.palette();
  await landing.openWorkspace();
  await expect(page).toHaveURL(/\/login$/);
  await expect(page.getByLabel("Mobile number")).toBeVisible();
  await expect(page.getByText("Strategies, backtests and automated trade.", { exact: true })).toBeVisible();
  await expect(page.getByRole("main")).not.toContainText(/paper (?:engine|mode|trad)/i);
  const heartbeat = page.getByTestId("login-heartbeat");
  await expect(heartbeat).toHaveCSS("animation-duration", "4.5s");
  await expect(heartbeat).toHaveCSS("animation-iteration-count", "infinite");
  expect(await landing.palette()).toEqual(palette);
  await capture(page, "login-gold-heartbeat");
  await page.goBack();
  await expect(page.getByRole("heading", { name: "How FinShot works" })).toBeVisible();
});

test("fits a phone and keeps the gold braid still in reduced motion across themes", async ({ page }) => {
  const landing = new FinShotLanding(page);
  await page.setViewportSize({ width: 360, height: 800 });
  await page.emulateMedia({ reducedMotion: "reduce" });
  await landing.open();
  await expect(landing.braid()).toBeVisible();
  await landing.expectStill();
  const narrow = await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth);
  expect(narrow).toBe(true);

  const dark = await landing.braidFrame();
  await page.getByRole("button", { name: "Toggle color theme" }).click();
  await expect(page.locator("html")).toHaveClass(/light/);
  await expect.poll(() => landing.braidFrame()).not.toBe(dark);
  await landing.expectStill();
  await capture(page, "landing-mobile-light");
  await landing.openWorkspace();
  await expect(page.getByTestId("login-heartbeat")).toBeHidden();
});

test("restarts the sign-in heartbeat when the tab becomes visible again", async ({ page }) => {
  await page.goto("/login");
  const mobileNumber = page.getByLabel("Mobile number");
  await mobileNumber.fill("98765 43210");
  const heartbeat = page.getByTestId("login-heartbeat");
  const original = await heartbeat.elementHandle();

  await heartbeat.evaluate((path) => {
    path.getAnimations().forEach((animation) => animation.pause());
    Object.defineProperty(document, "visibilityState", { configurable: true, value: "hidden" });
    document.dispatchEvent(new Event("visibilitychange"));
  });
  expect(await original.evaluate((path) => path.isConnected)).toBe(true);
  await page.evaluate(() => {
    Reflect.deleteProperty(document, "visibilityState");
    document.dispatchEvent(new Event("visibilitychange"));
  });

  await expect.poll(() => original.evaluate((path) => path.isConnected)).toBe(false);
  await expect.poll(() => heartbeat.evaluate((path) => path.getAnimations().some((animation) => animation.playState === "running"))).toBe(true);
  await expect(mobileNumber).toHaveValue("98765 43210");
});

test("opens the dashboard with the same palette for a signed-in user", async ({ page }) => {
  const landing = new FinShotLanding(page);
  await openDashboard(page);
  await landing.open();
  const palette = await landing.palette();
  await landing.openWorkspace();
  await expect(page).toHaveURL(/\/dashboard$/);
  await expect(page.getByRole("heading", { name: "Trading overview" })).toBeVisible();
  expect(await landing.palette()).toEqual(palette);
});
