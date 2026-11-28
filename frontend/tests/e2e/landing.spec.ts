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

  pause() {
    return this.page.getByRole("button", { name: "Pause background animation" });
  }

  resume() {
    return this.page.getByRole("button", { name: "Resume background animation" });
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

test("moves the gold lights and pauses and resumes them before opening sign-in", async ({ page }) => {
  const landing = new FinShotLanding(page);
  await landing.open();
  await expect(page.getByText("Explore Indian markets, test trading ideas, and build your routine automation trade setups", { exact: true })).toBeVisible();
  await expect(page.getByRole("main")).not.toContainText(/paper trad/i);
  await expect(page.getByRole("main").locator('img[src="/brand/finshot-gold-fin.png"]')).toHaveCount(0);
  const brand = page.getByRole("link", { name: "FinShot home" });
  await expect(brand).toBeVisible();
  await expect(brand.locator("img")).toHaveAttribute("src", "/brand/finshot-gold-fin.png");
  await expect(landing.braid()).toBeVisible();
  expect(await landing.braid().evaluate((canvas) => canvas.clientWidth)).toBe(await page.evaluate(() => window.innerWidth));
  const initial = await landing.braidFrame();
  await expect.poll(() => landing.braidFrame()).not.toBe(initial);
  await capture(page, "landing-desktop-dark");

  await landing.pause().click();
  await expect(landing.resume()).toBeVisible();
  await landing.expectStill();
  const paused = await landing.braidFrame();
  await landing.resume().press("Enter");
  await expect.poll(() => landing.braidFrame()).not.toBe(paused);

  await landing.openWorkspace();
  await expect(page).toHaveURL(/\/login$/);
  await expect(page.getByLabel("Mobile number")).toBeVisible();
  await page.goBack();
  await expect(page.getByRole("heading", { name: "How FinShot works" })).toBeVisible();
});

test("fits a phone and keeps the gold braid still in reduced motion across themes", async ({ page }) => {
  const landing = new FinShotLanding(page);
  await page.setViewportSize({ width: 360, height: 800 });
  await page.emulateMedia({ reducedMotion: "reduce" });
  await landing.open();
  await expect(landing.braid()).toBeVisible();
  await expect(landing.pause()).toBeHidden();
  await landing.expectStill();
  const narrow = await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth);
  expect(narrow).toBe(true);

  const dark = await landing.braidFrame();
  await page.getByRole("button", { name: "Toggle color theme" }).click();
  await expect(page.locator("html")).toHaveClass(/light/);
  await expect.poll(() => landing.braidFrame()).not.toBe(dark);
  await landing.expectStill();
  await capture(page, "landing-mobile-light");
});

test("opens the dashboard from the homepage for a signed-in user", async ({ page }) => {
  const landing = new FinShotLanding(page);
  await openDashboard(page);
  await landing.open();
  await landing.openWorkspace();
  await expect(page).toHaveURL(/\/dashboard$/);
  await expect(page.getByRole("heading", { name: "Trading overview" })).toBeVisible();
});
