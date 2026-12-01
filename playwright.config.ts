import { defineConfig, devices } from "@playwright/test";

export default defineConfig({
  testDir: "./tests/ui-ux-regression",
  fullyParallel: false,
  forbidOnly: Boolean(process.env.CI),
  retries: 0,
  workers: 1,
  reporter: [
    ["list"],
    ["html", { open: "never", outputFolder: "playwright-report" }],
  ],
  timeout: 30_000,
  expect: {
    timeout: 10_000,
  },
  use: {
    ...devices["Desktop Chrome"],
    baseURL: "http://127.0.0.1:20140",
    viewport: { width: 1440, height: 900 },
    headless: true,
    trace: "on-first-retry",
    screenshot: "only-on-failure",
    video: "off",
  },
  webServer: {
    command: "uv run governor",
    url: "http://127.0.0.1:20140/governor/ui",
    reuseExistingServer: true,
    timeout: 180_000,
  },
  outputDir: "test-results",
});
