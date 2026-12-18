import { defineConfig, devices } from "@playwright/test";
import { mkdtempSync } from "node:fs";
import { resolve } from "node:path";

const dataDir = process.env.DOCUMIND_PRESCRIPTION_DATA_DIR;
if (!dataDir || !dataDir.startsWith("/private/tmp/documind-prescriptions-playwright.")) {
  throw new Error("Prescription Playwright requires its wrapper-created synthetic DATA_DIR.");
}
const resultsDir = mkdtempSync("/private/tmp/documind-phase65a3-playwright-results-");

export default defineConfig({
  testDir: "./e2e-prescriptions",
  outputDir: resultsDir,
  timeout: 300_000,
  expect: { timeout: 30_000 },
  workers: 1,
  fullyParallel: false,
  reporter: "list",
  use: {
    baseURL: "http://127.0.0.1:3038",
    ...devices["Desktop Chrome"],
    storageState: { cookies: [], origins: [] },
    trace: "retain-on-failure",
    screenshot: "only-on-failure",
  },
  webServer: [
    {
      command: "bash scripts/run_backend.sh testing",
      cwd: "..",
      url: "http://127.0.0.1:8038/api/runtime",
      reuseExistingServer: false,
      timeout: 30_000,
      env: {
        APP_PORT: "8038",
        DATA_DIR: dataDir,
        PERSONAL_DATA_DIR: resolve(process.cwd(), "../data"),
        PERSONAL_DATABASE_NAME: "documind_phase3",
        RAG_ENABLED: "false",
        MEDICAL_INGESTION_ENABLED: "true",
        FRONTEND_ORIGINS: "http://127.0.0.1:3038",
      },
    },
    {
      command: "npm run dev -- --port 3038",
      url: "http://127.0.0.1:3038",
      reuseExistingServer: false,
      timeout: 120_000,
      env: {
        NEXT_PUBLIC_API_BASE_URL: "http://127.0.0.1:8038",
        NEXT_PUBLIC_RUNTIME_ENV: "testing",
        NEXT_DIST_DIR: `.next-prescriptions-${process.pid}`,
      },
    },
  ],
});
