import { mkdir } from "node:fs/promises";
import { randomUUID } from "node:crypto";
import { expect, test } from "@playwright/test";

const apiUrl = "http://127.0.0.1:8038";
const evidenceDir = process.env.DOCUMIND_MILESTONE_B_EVIDENCE_DIR ?? "/private/tmp/documind-medical-milestone-b";

test("patient understanding summary stays synthetic, fresh and available without inference", async ({ page }) => {
  test.setTimeout(120_000);
  page.setDefaultTimeout(12_000);
  const runId = randomUUID().slice(0, 12);
  const browserErrors: string[] = [];
  let expectedDuplicateConflict = false;
  page.on("response", (response) => {
    if (response.status() === 409 && response.url().endsWith("/api/medical/documents/archive-upload")) expectedDuplicateConflict = true;
  });
  page.on("pageerror", (error) => browserErrors.push(error.message));
  page.on("console", (message) => {
    if (message.type() === "error" && !(expectedDuplicateConflict && message.text().includes("status of 409"))) browserErrors.push(message.text());
  });
  const runtimeResponse = await page.request.get(`${apiUrl}/api/runtime`);
  expect(runtimeResponse.ok()).toBe(true);
  const runtime = await runtimeResponse.json() as { environment: string; isolated: boolean; rag_enabled: boolean };
  expect(runtime).toMatchObject({ environment: "testing", isolated: true, rag_enabled: false });
  const runEvidenceDir = `${evidenceDir}/${runId}`;
  await mkdir(runEvidenceDir, { recursive: true });

  await page.goto("/");
  await expect(page.getByRole("button", { name: "Create an account" })).toBeVisible();
  await page.screenshot({ path: `${runEvidenceDir}/sign-in.png`, fullPage: true });
  console.info("milestone-b-e2e: sign-in captured");
  await page.getByRole("button", { name: "Create an account" }).click();
  await page.getByLabel("Username").fill(`synthetic-summary-${runId}`);
  await page.locator("#auth-password").fill(`Synthetic-Summary-${runId}!`);
  await page.getByRole("button", { name: "Create account" }).click();
  await expect(page.getByRole("heading", { name: "Welcome to DocuMind AI." })).toBeVisible();
  await page.getByRole("link", { name: "Medical Assistant" }).click();
  await expect(page.getByRole("heading", { name: "Medical Assistant" })).toBeVisible();
  await page.getByRole("link", { name: "My Documents" }).click();

  const intake = page.locator(".medical-document-intake");
  await intake.getByRole("button", { name: "Create synthetic record" }).click();
  await expect(intake.getByRole("combobox", { name: "Medical record for uploads" })).toHaveValue(/.+/);
  const upload = intake.locator('input[type="file"]');
  const file = { name: "synthetic-visit-note.txt", mimeType: "text/plain", buffer: Buffer.from("Fictional visit note. Follow-up date: not provided. No structured laboratory or prescription facts are included.") };
  await upload.setInputFiles(file);
  await intake.locator(".medical-upload-queue-row select").selectOption("visit_note");
  const uploadStarted = Date.now();
  await intake.getByRole("button", { name: "Upload documents", exact: true }).click();
  await expect(intake.getByRole("status")).toContainText("synthetic-visit-note.txt: added");
  console.info("milestone-b-e2e: upload completed");
  const uploadToReviewReadyMs = Date.now() - uploadStarted;
  await expect(intake.locator(".medical-unified-document-list")).toContainText("visit note · ready");

  // The deterministic summary endpoint's response is the direct zero-inference evidence.
  const summaryResponses: Array<{ model_calls: number; summary_method: string; document_count: number }> = [];
  page.on("response", async (response) => {
    if (!response.url().includes("/api/medical/records/") || !response.url().endsWith("/understanding")) return;
    if (!response.ok()) return;
    const body = await response.json().catch(() => null) as { understanding?: { model_calls: number; summary_method: string; documents: unknown[] } } | null;
    if (body?.understanding) summaryResponses.push({ model_calls: body.understanding.model_calls,
      summary_method: body.understanding.summary_method, document_count: body.understanding.documents.length });
  });
  const summaryStarted = Date.now();
  await page.getByRole("link", { name: "Overview" }).click();
  const summary = page.locator(".medical-patient-summary");
  await expect(summary.getByRole("heading", { name: "Patient summary" })).toBeVisible();
  await expect(summary).toContainText("synthetic-visit-note.txt");
  await expect(summary).toContainText("structured findings are not supported for this document type");
  const firstSummaryRenderMs = Date.now() - summaryStarted;
  await summary.scrollIntoViewIfNeeded();
  await summary.screenshot({ path: `${runEvidenceDir}/patient-summary-english.png` });
  await page.screenshot({ path: `${runEvidenceDir}/overview-english.png`, fullPage: true });
  console.info("milestone-b-e2e: English summary captured");

  const warmSummaryStarted = Date.now();
  const warmSummaryResponse = page.waitForResponse((response) => response.url().endsWith("/understanding") && response.ok());
  await page.getByRole("button", { name: "Refresh overview" }).click();
  await warmSummaryResponse;
  const warmSummaryRefreshMs = Date.now() - warmSummaryStarted;

  await page.locator(".medical-assistant-toolbar select").selectOption("te");
  await expect(summary.getByRole("heading", { name: "రోగి సారాంశం" })).toBeVisible();
  await expect(summary).toContainText("synthetic-visit-note.txt");
  await summary.scrollIntoViewIfNeeded();
  await summary.screenshot({ path: `${runEvidenceDir}/patient-summary-telugu.png` });
  await page.screenshot({ path: `${runEvidenceDir}/overview-telugu.png`, fullPage: true });
  console.info("milestone-b-e2e: Telugu summary captured");
  await page.locator(".medical-assistant-toolbar select").selectOption("en");

  const duplicateStarted = Date.now();
  await page.getByRole("link", { name: "My Documents" }).click();
  console.info("milestone-b-e2e: returned to documents");
  await intake.locator('input[type="file"]').setInputFiles(file);
  await intake.locator(".medical-upload-queue-row select").selectOption("visit_note");
  await intake.getByRole("button", { name: "Upload documents", exact: true }).click();
  await expect(intake.getByRole("status")).toContainText("already added");
  expect(expectedDuplicateConflict).toBe(true);
  const duplicateHandlingMs = Date.now() - duplicateStarted;
  await expect(intake.locator(".medical-unified-document-list article")).toHaveCount(1);
  console.info("milestone-b-e2e: duplicate handling verified");

  await page.setViewportSize({ width: 375, height: 812 });
  await page.getByRole("button", { name: "Open navigation" }).click();
  await page.getByRole("link", { name: "Overview" }).click();
  await expect(page.locator(".app-sidebar")).not.toHaveClass(/mobile-open/);
  await page.waitForTimeout(250); // Allow the existing mobile drawer transition to finish before screenshot/layout assertions.
  await expect(page.locator(".medical-patient-summary")).toContainText("synthetic-visit-note.txt");
  const mobileMetrics = await page.evaluate(() => ({ viewportWidth: window.innerWidth, documentWidth: document.documentElement.scrollWidth, scrollX: window.scrollX }));
  expect(mobileMetrics).toEqual({ viewportWidth: 375, documentWidth: 375, scrollX: 0 });
  await page.locator(".medical-patient-summary").scrollIntoViewIfNeeded();
  await page.locator(".medical-patient-summary").screenshot({ path: `${runEvidenceDir}/patient-summary-mobile-375.png` });
  await page.screenshot({ path: `${runEvidenceDir}/overview-mobile-375.png`, fullPage: true });
  expect(summaryResponses.length).toBeGreaterThan(0);
  expect(summaryResponses.every((item) => item.model_calls === 0 && item.summary_method === "deterministic_persisted_records_no_model" && item.document_count === 1)).toBe(true);
  expect(browserErrors).toEqual([]);
  console.info(JSON.stringify({ upload_to_ready_ms: uploadToReviewReadyMs, first_summary_render_ms: firstSummaryRenderMs,
    warm_summary_refresh_ms: warmSummaryRefreshMs, duplicate_handling_ms: duplicateHandlingMs,
    summary_calls: summaryResponses.length, model_calls: 0, mobile_metrics: mobileMetrics,
    screenshot_dir: runEvidenceDir, browser_errors: browserErrors.length }));
});
