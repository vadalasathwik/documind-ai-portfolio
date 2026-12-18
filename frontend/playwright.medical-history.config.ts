import { defineConfig, devices } from "@playwright/test";
import { mkdtempSync } from "node:fs";
import { resolve } from "node:path";

const dataDir = process.env.DOCUMIND_MEDICAL_HISTORY_DATA_DIR ?? mkdtempSync("/private/tmp/documind-phase64-history-");
process.env.DOCUMIND_MEDICAL_HISTORY_DATA_DIR = dataDir;
const apiUrl = process.env.DOCUMIND_MEDICAL_HISTORY_API_URL ?? "http://127.0.0.1:8036";
const frontendUrl = process.env.PLAYWRIGHT_MEDICAL_HISTORY_BASE_URL ?? "http://127.0.0.1:3036";
const apiPort = new URL(apiUrl).port;
const frontendPort = new URL(frontendUrl).port;
const nextDistDir = `.next-playwright-medical-history-${process.pid}`;

export default defineConfig({
  testDir: "./e2e",
  testMatch: ["medical-history.spec.ts"],
  outputDir: process.env.PLAYWRIGHT_MEDICAL_HISTORY_OUTPUT_DIR ?? "/private/tmp/documind-phase64-history-artifacts",
  timeout: 180_000,
  expect: { timeout: 30_000 },
  workers: 1,
  fullyParallel: false,
  reporter: "list",
  use: { baseURL: frontendUrl, ...devices["Desktop Chrome"], storageState: { cookies: [], origins: [] }, trace: "retain-on-failure" },
  webServer: [
    {
      command: "bash scripts/run_backend.sh testing",
      cwd: "..",
      url: `${apiUrl}/api/runtime`,
      reuseExistingServer: false,
      timeout: 45_000,
      env: {
        APP_PORT: apiPort,
        DATA_DIR: dataDir,
        PERSONAL_DATA_DIR: resolve(process.cwd(), "../data"),
        PERSONAL_DATABASE_NAME: "documind_phase3",
        RAG_ENABLED: "false",
        MEDICAL_INGESTION_ENABLED: "true",
        FRONTEND_ORIGINS: frontendUrl,
      },
    },
    {
      command: `npm run dev -- --port ${frontendPort}`,
      url: frontendUrl,
      reuseExistingServer: false,
      timeout: 120_000,
      env: {
        NEXT_PUBLIC_API_BASE_URL: apiUrl,
        NEXT_PUBLIC_RUNTIME_ENV: "testing",
        NEXT_DIST_DIR: nextDistDir,
      },
    },
  ],
});
