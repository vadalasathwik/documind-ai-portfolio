import { defineConfig, devices } from "@playwright/test";

const baseURL = process.env.PLAYWRIGHT_BASE_URL;
const outputDir = process.env.MEDICAL_BROWSER_OUTPUT_DIR;
if (!baseURL || !outputDir || !process.env.DOCUMIND_MEDICAL_API_URL || !process.env.DOCUMIND_SYNTHETIC_PROVIDER_URL) {
  throw new Error("The isolated Medical runner must supply frontend, API, provider, and private output paths.");
}

export default defineConfig({
  testDir: "./e2e",
  testMatch: process.env.DOCUMIND_MEDICAL_TEST_MATCH?.split(",") ?? "medical-chat-isolated.spec.ts",
  outputDir,
  timeout: 180_000,
  expect: { timeout: 30_000 },
  workers: 1,
  fullyParallel: false,
  reporter: "list",
  use: { baseURL, ...devices["Desktop Chrome"], storageState: { cookies: [], origins: [] }, trace: "retain-on-failure" },
});
