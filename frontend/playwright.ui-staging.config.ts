import { randomBytes } from "node:crypto";
import { defineConfig, devices } from "@playwright/test";

// UI QA against the repo's local staging fixture (fake upstream API with a ledger). Fixture ports are fixed by the fixture.
process.env.UI_MODE = "staging"; // read by tests/ui/helpers/guard.ts (no preview cookie in staging)
const baseURL = "http://127.0.0.1:3101";
const upstream = "http://127.0.0.1:3102";
const nextOrigin = "http://127.0.0.1:3103";
const ingressEnv = { TRADEO_AUTH_INGRESS_TOKEN: randomBytes(32).toString("base64url") };
const profiles = (process.env.UI_PROFILES ?? "chromium-desktop").split(",");
const all = {
  "chromium-desktop": { ...devices["Desktop Chrome"], viewport: { width: 1440, height: 1000 } },
  "chromium-mobile": { ...devices["Pixel 7"] },
  "firefox-desktop": { ...devices["Desktop Firefox"], viewport: { width: 1440, height: 1000 } },
  "webkit-desktop": { ...devices["Desktop Safari"], viewport: { width: 1440, height: 1000 } },
} as const;

export default defineConfig({
  testDir: "./tests/ui/staging",
  outputDir: "./test-results/ui-staging",
  workers: 1, // the fixture holds shared state and resets it per test
  retries: 0,
  timeout: Number(process.env.UI_TIMEOUT ?? 60_000),
  reporter: [["list"], ["json", { outputFile: process.env.UI_JSON ?? "test-results/ui-staging-results.json" }],
    ["junit", { outputFile: process.env.UI_JUNIT ?? "test-results/ui-staging-junit.xml" }]],
  use: { baseURL, trace: "retain-on-failure", screenshot: "only-on-failure" },
  projects: profiles.map((name) => ({ name, use: all[name as keyof typeof all] })),
  webServer: [
    { command: "node tests/staging/auth-fixture.mjs", url: `${upstream}/health`, reuseExistingServer: false, env: ingressEnv },
    {
      command: "npm run start -- --hostname 127.0.0.1 --port 3103",
      url: `${nextOrigin}/login`,
      timeout: 60_000,
      reuseExistingServer: false,
      env: { ...ingressEnv, TRADEO_AUTH_MODE: "staging", TRADEO_API_ORIGIN: upstream, TRADEO_PUBLIC_ORIGIN: baseURL, TRADEO_TESTER_SIGN_IN_ENABLED: "true" },
    },
  ],
});
