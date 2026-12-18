import { defineConfig, devices } from "@playwright/test";
import { mkdtempSync } from "node:fs";
import { resolve } from "node:path";

const databaseUrl = process.env.DOCUMIND_TEST_DATABASE_URL;
const migrationUrl = process.env.DOCUMIND_TEST_MIGRATION_URL;
const protectedDatabase = process.env.PERSONAL_DATABASE_NAME;
if (!databaseUrl || !migrationUrl || !protectedDatabase) {
  throw new Error("E2E requires DOCUMIND_TEST_DATABASE_URL, DOCUMIND_TEST_MIGRATION_URL, and PERSONAL_DATABASE_NAME for an isolated synthetic database.");
}

const testDataDir = mkdtempSync("/private/tmp/documind-playwright-");
const testApi = process.env.DOCUMIND_TEST_API_URL ?? "http://127.0.0.1:8002";
const testFrontend = process.env.PLAYWRIGHT_BASE_URL ?? "http://127.0.0.1:3002";
const testApiPort = new URL(testApi).port;
const testFrontendPort = new URL(testFrontend).port;
const frontendDist = `.next-playwright-${process.pid}`;

export default defineConfig({
  testDir: "./e2e",
  timeout: 120_000,
  expect: { timeout: 20_000 },
  workers: 1,
  fullyParallel: false,
  reporter: "list",
  use: { baseURL: testFrontend, ...devices["Desktop Chrome"], storageState: { cookies: [], origins: [] }, trace: "retain-on-failure" },
  webServer: [
    {
      command: "bash scripts/run_backend.sh testing",
      cwd: "..",
      url: `${testApi}/api/runtime`,
      reuseExistingServer: false,
      timeout: 30_000,
      env: {
        APP_PORT: testApiPort,
        DATA_DIR: testDataDir,
        PERSONAL_DATA_DIR: resolve(process.cwd(), "../data"),
        PERSONAL_DATABASE_NAME: protectedDatabase,
        RAG_ENABLED: "true",
        DATABASE_URL: databaseUrl,
        DATABASE_MIGRATION_URL: migrationUrl,
        FRONTEND_ORIGINS: testFrontend,
      },
    },
    {
      command: `npm run dev -- --port ${testFrontendPort}`,
      url: testFrontend,
      reuseExistingServer: false,
      timeout: 120_000,
      env: {
        NEXT_PUBLIC_API_BASE_URL: testApi,
        NEXT_PUBLIC_RUNTIME_ENV: "testing",
        NEXT_DIST_DIR: frontendDist,
      },
    },
  ],
});
