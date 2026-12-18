import { execFileSync } from "node:child_process";
import { randomUUID } from "node:crypto";
import { mkdir } from "node:fs/promises";
import { resolve } from "node:path";
import { expect, test } from "@playwright/test";

const apiUrl = process.env.DOCUMIND_MEDICAL_HISTORY_API_URL ?? "http://127.0.0.1:8036";
const dataDir = process.env.DOCUMIND_MEDICAL_HISTORY_DATA_DIR;
const evidenceRoot = process.env.MEDICAL_HISTORY_EVIDENCE_ROOT ?? "/private/tmp/documind-phase64-history-evidence";

test("synthetic medical timeline and comparison preserve source scope and uncertainty", async ({ page, browser, request }) => {
  test.setTimeout(240_000);
  const browserErrors: string[] = [];
  page.on("pageerror", (error) => browserErrors.push(error.message));
  page.on("console", (message) => { if (message.type() === "error") browserErrors.push(message.text()); });

  const runtimeResponse = await request.get(`${apiUrl}/api/runtime`);
  expect(runtimeResponse.ok()).toBe(true);
  expect(await runtimeResponse.json()).toMatchObject({ environment: "testing", isolated: true, rag_enabled: false });
  expect(dataDir).toBeTruthy();

  await page.goto("/");
  await page.getByRole("button", { name: "Create an account" }).click();
  await page.getByLabel("Username").fill(`synthetic-history-${randomUUID().slice(0, 10)}`);
  await page.locator("#auth-password").fill(randomUUID());
  await page.getByRole("button", { name: "Create account" }).click();
  await expect(page.getByRole("heading", { name: "Welcome to DocuMind AI." })).toBeVisible();
  const medicalStatus = await page.evaluate(async (baseUrl) => {
    const identity = await fetch(`${baseUrl}/api/runtime`).then((response) => response.json()) as { runtime_id: string };
    return fetch(`${baseUrl}/api/medical/status`, {
      credentials: "include", headers: { "X-DocuMind-Runtime-ID": identity.runtime_id },
    }).then((response) => response.json());
  }, apiUrl);
  expect(medicalStatus).toMatchObject({ enabled: true, mode: "synthetic_development_only" });
  const ownerId = await page.evaluate(async (baseUrl) => {
    const identity = await fetch(`${baseUrl}/api/runtime`).then((response) => response.json()) as { runtime_id: string };
    const response = await fetch(`${baseUrl}/api/auth/session`, {
      credentials: "include", headers: { "X-DocuMind-Runtime-ID": identity.runtime_id },
    });
    if (!response.ok) throw new Error("Synthetic browser session could not be resolved.");
    return (await response.json() as { user: { id: string } }).user.id;
  }, apiUrl);
  const seeded = JSON.parse(execFileSync(resolve(process.cwd(), "../.venv/bin/python"), [
    resolve(process.cwd(), "../backend/tests/seed_medical_history_browser.py"), ownerId,
  ], {
    env: { ...process.env, PYTHONPATH: resolve(process.cwd(), "../backend"), DOCUMIND_MEDICAL_TEST_DATA_DIR: dataDir },
    encoding: "utf8", stdio: ["ignore", "pipe", "pipe"],
  })) as {
    record_a: string; record_b: string; early: { document_id: string; report_id: string };
    late: { document_id: string; report_id: string }; mismatch: { report_id: string };
    pending: { document_id: string; report_id: string }; undated: { report_id: string };
    duplicate: { report_id: string }; other_record: { report_id: string }; other_record_later: { report_id: string };
  };

  await page.getByRole("link", { name: "Medical Assistant" }).click();
  await expect(page.getByText("SYNTHETIC DEVELOPMENT · LIMITED")).toBeVisible();
  const timelineLink = page.getByRole("link", { name: "Health Timeline" });
  await timelineLink.click();
  await expect(timelineLink).toHaveAttribute("aria-current", "page");
  const workspace = page.locator(".medical-history-workspace");
  const recordSelect = workspace.getByRole("combobox", { name: "Select medical record" });
  await expect(recordSelect.locator("option")).toHaveCount(3);
  await expect(workspace.getByText("Select one record. Results from different records are never combined.")).toBeVisible();
  await recordSelect.selectOption(seeded.record_a);

  const earlyEvent = workspace.locator(".medical-history-timeline li").filter({ hasText: "synthetic-early-panel.txt" });
  await expect(earlyEvent).toContainText("2026-01-02");
  await expect(earlyEvent).toContainText("2/2 observations confirmed");
  await expect(workspace.getByText("Report date not stated")).toBeVisible();
  const duplicateDateReports = workspace.locator(".medical-history-timeline li").filter({ hasText: "2026-01-02" });
  await expect(duplicateDateReports).toHaveCount(2);
  await expect(workspace).toContainText("Upload time is not used as a report date.");
  await expect(workspace.getByRole("combobox", { name: "Select measurement" })).toBeVisible();
  await expect(workspace.getByRole("img", {
    name: "Fictional analyte measurements over supported report dates, in units/L",
  })).toBeVisible();
  await expect(workspace).toContainText("Change from prior displayed result: 3.00 units/L");
  const contextSafetyNotes = workspace.getByText(/sufficient confirmed, source-supported measurement context is unavailable/i);
  await expect(contextSafetyNotes).toBeVisible();
  await expect(contextSafetyNotes.first()).toBeVisible();
  const earlyEvidence = earlyEvent.getByText("View source evidence");
  await earlyEvidence.click();
  await expect(earlyEvent).toContainText("Report date: 2026-01-02");

  const earlier = workspace.getByRole("combobox", { name: "Earlier report" });
  const later = workspace.getByRole("combobox", { name: "Later report" });
  await earlier.selectOption({ label: "2026-01-02 · synthetic-early-panel" });
  await later.selectOption({ label: "2026-02-02 · synthetic-late-panel" });
  const status = workspace.locator(".medical-history-comparison-status");
  await expect(status.filter({ hasText: "compatible measurement context" })).toBeVisible();
  await expect(status.filter({ hasText: "descriptive difference: 3.00 units/L" })).toBeVisible();
  await expect(workspace.getByText("Source-reported reference interval: 8-10 units/L")).toBeVisible();
  await expect(workspace.getByText("Source-reported reference interval: 11-13 units/L")).toBeVisible();
  await expect(status.filter({ hasText: "qualitative display only" })).toBeVisible();
  await expect(status.filter({ hasText: "present in later only" })).toBeVisible();
  await mkdir(evidenceRoot, { recursive: true });
  await workspace.locator("#timeline").scrollIntoViewIfNeeded();
  await page.screenshot({ path: `${evidenceRoot}/medical-history-light.png`, animations: "disabled" });
  await page.getByRole("button", { name: "Switch to dark theme" }).click();
  await expect(page.locator("html")).toHaveAttribute("data-theme", "dark");
  const compareLink = page.getByRole("link", { name: "Compare Reports" });
  await compareLink.click();
  await expect(compareLink).toHaveAttribute("aria-current", "page");
  await page.screenshot({ path: `${evidenceRoot}/medical-history-dark.png`, animations: "disabled" });
  await page.getByRole("button", { name: "Switch to light theme" }).click();

  await earlier.selectOption({ label: "2026-01-02 · synthetic-early-panel" });
  await later.selectOption({ label: "2026-03-02 · synthetic-unit-change" });
  await expect(status.filter({ hasText: "incompatible units" })).toBeVisible();

  const secondContext = await browser.newContext({ storageState: { cookies: [], origins: [] } });
  const secondOwnerPage = await secondContext.newPage();
  await secondOwnerPage.goto("/");
  await secondOwnerPage.getByRole("button", { name: "Create an account" }).click();
  await secondOwnerPage.getByLabel("Username").fill(`synthetic-other-${randomUUID().slice(0, 8)}`);
  await secondOwnerPage.locator("#auth-password").fill(randomUUID());
  await secondOwnerPage.getByRole("button", { name: "Create account" }).click();
  await expect(secondOwnerPage.getByRole("heading", { name: "Welcome to DocuMind AI." })).toBeVisible();
  const crossOwner = await secondOwnerPage.evaluate(async ({ baseUrl, recordId, reportIdA, reportIdB }) => {
    const identity = await fetch(`${baseUrl}/api/runtime`).then((response) => response.json()) as { runtime_id: string };
    const headers = { "X-DocuMind-Runtime-ID": identity.runtime_id };
    const timeline = await fetch(`${baseUrl}/api/medical/history/records/${recordId}/timeline`, { credentials: "include", headers });
    const comparison = await fetch(`${baseUrl}/api/medical/history/records/${recordId}/compare?report_id_a=${reportIdA}&report_id_b=${reportIdB}`, { credentials: "include", headers });
    return [timeline.status, comparison.status];
  }, { baseUrl: apiUrl, recordId: seeded.record_a, reportIdA: seeded.early.report_id, reportIdB: seeded.late.report_id });
  expect(crossOwner).toEqual([404, 404]);
  await secondContext.close();

  await workspace.locator(".medical-history-timeline li").filter({ hasText: "synthetic-late-panel.txt" })
    .getByRole("button", { name: "Open source report" }).click();
  const detail = page.locator(".medical-report-detail");
  await expect(detail).toBeVisible();
  await expect(detail).toContainText("Fictional qualitative result: Negative");
  await expect(detail.getByText("Fictional analyte", { exact: true })).toBeVisible();

  const pendingEvent = workspace.locator(".medical-history-timeline li").filter({ hasText: "synthetic-review-pending.txt" });
  await pendingEvent.getByRole("button", { name: "Open source report" }).click();
  await detail.getByRole("button", { name: "Confirm reviewed value" }).click();
  await expect(detail.getByText("confirmed", { exact: true })).toBeVisible();
  await expect(pendingEvent).toContainText("1/1 observations confirmed");

  const lateEvent = workspace.locator(".medical-history-timeline li").filter({ hasText: "synthetic-late-panel.txt" });
  await lateEvent.getByRole("button", { name: "Open source report" }).click();
  const analyteCard = detail.locator(".medical-observation-card").filter({ hasText: "Extracted: Present" });
  await analyteCard.getByRole("button", { name: "Correct value" }).click();
  await analyteCard.getByLabel("Corrected display value").fill("Present, synthetic correction");
  await analyteCard.getByLabel("Reason for correction").fill("Synthetic acceptance correction");
  await analyteCard.getByRole("button", { name: "Save correction" }).click();
  await expect(analyteCard).toContainText("Current: Present, synthetic correction");
  await earlier.selectOption({ label: "2026-01-02 · synthetic-early-panel" });
  await later.selectOption({ label: "2026-02-02 · synthetic-late-panel" });
  await expect(status.filter({ hasText: "compatible measurement context" })).toBeVisible();
  const analyteComparison = workspace.locator(".medical-history-comparison-list article").filter({ hasText: "Correction reason: Synthetic acceptance correction" });
  await expect(analyteComparison).toContainText("Original source value: Present");
  await expect(analyteComparison).toContainText("Correction reason: Synthetic acceptance correction");

  await page.getByRole("link", { name: "My Reports" }).click();
  await detail.getByRole("button", { name: "← All reports" }).click();
  const earlyRow = page.locator(".medical-document-row").filter({ hasText: "synthetic-early-panel.txt" });
  await earlyRow.getByRole("button", { name: "Review" }).click();
  const contextCard = detail.locator(".medical-observation-card").filter({ hasText: "Extracted: 9.00 units/L" })
    .locator('[aria-label="Specimen context review"]');
  await expect(contextCard).toContainText("synthetic-serum");
  await contextCard.getByRole("button", { name: "Review or correct" }).click();
  await contextCard.getByLabel("Value source").selectOption("user_supplied");
  await contextCard.getByLabel("Explicit value").fill("synthetic-plasma user correction");
  await contextCard.getByLabel("Reason for correction").fill("Synthetic context correction");
  await contextCard.getByRole("button", { name: "Save context" }).click();
  await expect(contextCard).toContainText("User-supplied context is retained separately");
  await contextCard.getByRole("button", { name: "Confirm reviewed context" }).click();
  await expect(contextCard).toContainText("corrected");
  await expect(contextCard).toContainText("Specimen: synthetic-serum");
  await timelineLink.click();
  await earlier.selectOption({ label: "2026-01-02 · synthetic-early-panel" });
  await later.selectOption({ label: "2026-02-02 · synthetic-late-panel" });
  await expect(status.filter({ hasText: "measurement context unavailable" })).toBeVisible();
  await expect(workspace.getByText(/Comparison withheld:.*specimen not source supported/)).toBeVisible();

  await page.getByRole("link", { name: "My Reports" }).click();
  await detail.getByRole("button", { name: "← All reports" }).click();
  page.once("dialog", (dialog) => dialog.accept());
  await page.getByRole("button", { name: "Delete synthetic-review-pending.txt" }).click();
  await expect(page.getByText("synthetic-review-pending.txt")).toHaveCount(0);
  await timelineLink.click();
  await expect(workspace.getByText("synthetic-review-pending.txt")).toHaveCount(0);

  await recordSelect.selectOption(seeded.record_b);
  await expect(workspace.locator(".medical-history-timeline li")).toHaveCount(2);
  await expect(workspace).toContainText("synthetic-separate-record.txt");
  await expect(workspace).not.toContainText("synthetic-early-panel.txt");
  await earlier.selectOption({ label: "2026-05-02 · synthetic-separate-record" });
  await later.selectOption({ label: "2026-06-02 · synthetic-separate-record-later" });
  await expect(status.filter({ hasText: "measurement context unavailable" })).toBeVisible();
  await expect(status.filter({ hasText: "descriptive difference" })).toHaveCount(0);

  await page.setViewportSize({ width: 375, height: 812 });
  await page.getByRole("button", { name: "Open navigation" }).click();
  await expect(page.getByRole("dialog")).toBeVisible();
  await page.getByRole("link", { name: "Compare Reports" }).click();
  await expect(page.getByRole("link", { name: "Compare Reports" })).toHaveAttribute("aria-current", "page");
  await expect(page.getByRole("dialog")).toHaveCount(0);
  await expect(workspace.getByRole("heading", { name: "Compare reports" })).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
  await page.screenshot({ path: `${evidenceRoot}/medical-history-mobile-375.png`, animations: "disabled" });
  expect(browserErrors).toEqual([]);
});
