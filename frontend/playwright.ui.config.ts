import { defineConfig, devices } from "@playwright/test";

// UI interaction QA (qa/ui/TEST_CASE_CATALOG.csv). Preview mode: sample data only, no backend, no network mutation.
const baseURL = "http://127.0.0.1:3110";
const profiles = (process.env.UI_PROFILES ?? "chromium-desktop").split(",");
const all = {
  "chromium-desktop": { ...devices["Desktop Chrome"], viewport: { width: 1440, height: 1000 } },
  "chromium-mobile": { ...devices["Pixel 7"] },
  "firefox-desktop": { ...devices["Desktop Firefox"], viewport: { width: 1440, height: 1000 } },
  "webkit-desktop": { ...devices["Desktop Safari"], viewport: { width: 1440, height: 1000 } },
  "webkit-mobile": { ...devices["iPhone 14"] },
} as const;

export default defineConfig({
  testDir: "./tests/ui/preview",
  outputDir: "./test-results/ui",
  fullyParallel: true,
  workers: Number(process.env.UI_WORKERS ?? 2),
  retries: 0, // retries would hide first failures; flakiness is reported, not erased
  timeout: Number(process.env.UI_TIMEOUT ?? 60_000),
  reporter: [["list"], ["json", { outputFile: process.env.UI_JSON ?? "test-results/ui-results.json" }],
    ["junit", { outputFile: process.env.UI_JUNIT ?? "test-results/ui-junit.xml" }]],
  use: { baseURL, trace: "retain-on-failure", screenshot: "only-on-failure" },
  projects: profiles.map((name) => ({ name, use: all[name as keyof typeof all] })),
  webServer: {
    command: "npm run start -- --hostname 127.0.0.1 --port 3110",
    url: `${baseURL}/login`,
    timeout: 60_000,
    reuseExistingServer: !process.env.CI,
  },
});
