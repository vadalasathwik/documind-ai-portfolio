import { defineConfig, devices } from "@playwright/test";

const baseURL = process.env.PLAYWRIGHT_MEDICAL_BASE_URL ?? "http://127.0.0.1:3035";

export default defineConfig({
  testDir: "./e2e",
  testMatch: ["medical-report.spec.ts", "medical-laboratory.spec.ts"],
  outputDir: process.env.PLAYWRIGHT_MEDICAL_OUTPUT_DIR ?? "/private/tmp/documind-phase62-playwright-artifacts",
  timeout: 300_000,
  expect: { timeout: 30_000 },
  workers: 1,
  fullyParallel: false,
  reporter: "list",
  use: { baseURL, ...devices["Desktop Chrome"], storageState: { cookies: [], origins: [] }, trace: "retain-on-failure" },
});
