import { execFileSync } from "node:child_process";
import { randomUUID } from "node:crypto";
import { mkdir } from "node:fs/promises";
import { resolve } from "node:path";
import { expect, test } from "@playwright/test";

const apiUrl = process.env.DOCUMIND_MEDICAL_API_URL ?? "http://127.0.0.1:8035";
const dataDir = process.env.DOCUMIND_MEDICAL_TEST_DATA_DIR;
const evidenceRoot = process.env.MEDICAL_EVIDENCE_ROOT ?? "/private/tmp/documind-phase63-evidence";

test("synthetic persisted laboratory dashboard is owner- and record-scoped", async ({ page, request }) => {
  const errors: string[] = [];
  page.on("pageerror", (error) => errors.push(error.message));
  page.on("console", (message) => { if (message.type() === "error") errors.push(message.text()); });

  const runtime = await request.get(`${apiUrl}/api/runtime`);
  expect(runtime.ok()).toBe(true);
  expect(await runtime.json()).toMatchObject({ environment: "testing", isolated: true, rag_enabled: false });
  expect(dataDir).toBeTruthy();

  await page.goto("/");
  await page.getByRole("button", { name: "Create an account" }).click();
  await page.getByLabel("Username").fill(`synthetic-lab-${randomUUID().slice(0, 10)}`);
  await page.locator("#auth-password").fill("synthetic-laboratory-password-123");
  await page.getByRole("button", { name: "Create account" }).click();
  await expect(page.getByRole("heading", { name: "Welcome to DocuMind AI." })).toBeVisible();
  const ownerId = await page.evaluate(async (baseUrl) => {
    const identity = await fetch(`${baseUrl}/api/runtime`).then((response) => response.json()) as { runtime_id: string };
    const response = await fetch(`${baseUrl}/api/auth/session`, { credentials: "include", headers: { "X-DocuMind-Runtime-ID": identity.runtime_id } });
    if (!response.ok) throw new Error("Synthetic browser session could not be resolved.");
    return (await response.json() as { user: { id: string } }).user.id;
  }, apiUrl);
  execFileSync(resolve(process.cwd(), "../.venv/bin/python"), [resolve(process.cwd(), "../backend/tests/seed_medical_laboratory_browser.py"), ownerId], {
    env: { ...process.env, PYTHONPATH: resolve(process.cwd(), "../backend"), DOCUMIND_MEDICAL_TEST_DATA_DIR: dataDir },
    stdio: "pipe",
  });

  await page.getByRole("link", { name: "Medical Assistant" }).click();
  await expect(page.getByText("SYNTHETIC DEVELOPMENT · LIMITED")).toBeVisible();
  await page.getByRole("link", { name: "Lab Results" }).click();
  const lab = page.locator("#lab-results");
  await expect(lab.getByRole("combobox", { name: "Select medical record" })).toBeVisible();
  await expect(lab.getByText("Fictional analyte", { exact: true })).toBeVisible();
  await expect(lab.getByText("Fictional qualitative marker", { exact: true })).toBeVisible();
  await expect(lab.locator(".medical-lab-counts")).toContainText("2Total");
  await expect(lab.locator(".medical-lab-counts")).toContainText("2Awaiting review");
  await expect(lab.getByText("Report range: 10–20 units/L", { exact: true })).toBeVisible();
  await mkdir(evidenceRoot, { recursive: true });
  await lab.screenshot({ path: `${evidenceRoot}/medical-lab-results-light.png` });
  await page.getByRole("button", { name: "Switch to dark theme" }).click();
  await expect(page.locator("html")).toHaveAttribute("data-theme", "dark");
  await lab.screenshot({ path: `${evidenceRoot}/medical-lab-results-dark.png` });
  await page.getByRole("button", { name: "Switch to light theme" }).click();
  await page.setViewportSize({ width: 375, height: 812 });
  await expect(lab.getByText("Fictional analyte", { exact: true })).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
  await page.setViewportSize({ width: 1280, height: 900 });

  const sourceButton = lab.getByRole("button", { name: "Open source report" }).first();
  await sourceButton.click();
  const reportDetail = page.locator(".medical-report-detail");
  await expect(reportDetail).toBeVisible();
  await expect(reportDetail.getByText("Fictional analyte: 9.00")).toBeVisible();
  await reportDetail.getByRole("button", { name: "Confirm reviewed value" }).click();
  await expect(reportDetail.getByText("confirmed", { exact: true })).toBeVisible();
  await page.getByRole("link", { name: "Lab Results" }).click();
  await expect(lab.locator(".medical-lab-counts")).toContainText("1Confirmed");
  await expect(lab.locator(".medical-range-figure")).toBeVisible();
  await expect(lab.locator(".medical-range-track")).toHaveAttribute("role", "img");

  await lab.getByRole("button", { name: "Open source report" }).first().click();
  await reportDetail.getByRole("button", { name: "Correct value" }).click();
  await reportDetail.getByLabel("Corrected display value").fill("12 units/L");
  await reportDetail.getByLabel("Reason for correction").fill("Synthetic browser correction");
  await reportDetail.getByRole("button", { name: "Save correction" }).click();
  await page.getByRole("link", { name: "Lab Results" }).click();
  const correctedCard = lab.locator(".medical-lab-card").filter({ hasText: "Fictional analyte" });
  await expect(correctedCard).toContainText("User-corrected");
  await expect(correctedCard).toContainText("9.00 units/L");
  await expect(correctedCard).toContainText("12 units/L");
  await expect(lab.locator(".medical-lab-counts")).toContainText("1Corrected");

  await page.getByRole("link", { name: "My Reports" }).click();
  await reportDetail.getByRole("button", { name: "← All reports" }).click();
  page.once("dialog", (dialog) => dialog.accept());
  await page.getByRole("button", { name: "Delete synthetic-chemistry-panel.txt" }).click();
  await page.getByRole("link", { name: "Lab Results" }).click();
  await expect(lab.getByText("Fictional analyte", { exact: true })).toHaveCount(0);
  await expect(lab.getByText("Fictional qualitative marker", { exact: true })).toBeVisible();

  expect(errors).toEqual([]);
});
