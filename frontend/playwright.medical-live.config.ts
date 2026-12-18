import { defineConfig, devices } from "@playwright/test";

const baseURL = process.env.PLAYWRIGHT_BASE_URL;
const outputDir = process.env.MEDICAL_BROWSER_OUTPUT_DIR;
if (!baseURL || !outputDir || !process.env.DOCUMIND_MEDICAL_API_URL || !process.env.DOCUMIND_LIVE_PROVIDER_URL) {
  throw new Error("The live Medical runner must supply frontend, API, provider, and private output paths.");
}

export default defineConfig({
  testDir: "./e2e",
  testMatch: process.env.DOCUMIND_LIVE_TEST_MATCH ?? "medical-ollama-live.spec.ts",
  outputDir,
  timeout: 600_000,
  expect: { timeout: 90_000 },
  workers: 1,
  fullyParallel: false,
  reporter: "list",
  use: { baseURL, ...devices["Desktop Chrome"], storageState: { cookies: [], origins: [] }, trace: "retain-on-failure" },
});
