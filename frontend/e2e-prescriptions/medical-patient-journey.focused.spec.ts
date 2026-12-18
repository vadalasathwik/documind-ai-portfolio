import { randomUUID } from "node:crypto";
import { expect, test } from "@playwright/test";

function syntheticLabPdf(): Buffer {
  const lines = [
    "SYNTHETIC TEST FIXTURE - NOT FOR CLINICAL USE",
    "Laboratory Report",
    "Report type: laboratory",
    "Report date: 2026-06-10",
    "Sodium: 142 mmol/L (135 - 145 mmol/L)",
  ];
  const commands = ["BT", "/F1 11 Tf", "50 760 Td", ...lines.flatMap((line, index) => [index ? "0 -18 Td" : "", `(${line}) Tj`]), "ET"].filter(Boolean).join("\n");
  const stream = `<< /Length ${Buffer.byteLength(commands)} >>\nstream\n${commands}\nendstream`;
  const objects = [
    "<< /Type /Catalog /Pages 2 0 R >>",
    "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
    "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 5 0 R >> >> /Contents 4 0 R >>",
    stream,
    "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
  ];
  let pdf = "%PDF-1.4\n";
  const offsets = [0];
  for (const [index, object] of objects.entries()) {
    offsets.push(Buffer.byteLength(pdf));
    pdf += `${index + 1} 0 obj\n${object}\nendobj\n`;
  }
  const xref = Buffer.byteLength(pdf);
  pdf += `xref\n0 ${objects.length + 1}\n0000000000 65535 f \n`;
  for (const offset of offsets.slice(1)) pdf += `${String(offset).padStart(10, "0")} 00000 n \n`;
  pdf += `trailer\n<< /Size ${objects.length + 1} /Root 1 0 R >>\nstartxref\n${xref}\n%%EOF`;
  return Buffer.from(pdf, "ascii");
}

test("synthetic patient can upload, classify, review, confirm and reach Overview", async ({ page }) => {
  const errors: string[] = [];
  page.on("pageerror", (error) => errors.push(error.message));
  page.on("console", (message) => { if (message.type() === "error") errors.push(message.text()); });

  const runtime = await page.request.get("http://127.0.0.1:8038/api/runtime");
  expect(runtime.ok()).toBe(true);
  expect(await runtime.json()).toMatchObject({ environment: "testing", isolated: true });
  await page.goto("/");
  await page.getByRole("button", { name: "Create an account" }).click();
  await page.getByLabel("Username").fill(`synthetic-journey-${randomUUID().slice(0, 10)}`);
  await page.locator("#auth-password").fill(`Synthetic-Journey-${randomUUID()}!`);
  await page.getByRole("button", { name: "Create account" }).click();
  await expect(page.getByRole("heading", { name: "Welcome to DocuMind AI." })).toBeVisible();
  await page.getByRole("link", { name: "Medical Assistant" }).click();
  await page.getByRole("link", { name: "My Documents" }).click();
  const workspace = page.locator(".medical-document-intake");
  const recordResponse = page.waitForResponse((response) => response.url().endsWith("/api/medical/records") && response.request().method() === "POST");
  await workspace.getByRole("button", { name: "Create synthetic record" }).click();
  const recordId = (await (await recordResponse).json() as { record: { record_id: string } }).record.record_id;
  await expect(workspace.locator(".medical-record-option[aria-pressed='true']")).toContainText("Record 1");
  for (const [section, selector] of [["Lab Results", "Select medical record"], ["My Medicines", "Medical record"], ["Health Timeline", "Select medical record"], ["Overview", "Overview medical record"]] as const) {
    await page.getByRole("link", { name: section }).click();
    await expect(page.getByRole("combobox", { name: selector })).toHaveValue(recordId);
  }
  await page.getByRole("link", { name: "My Documents" }).click();

  const input = workspace.locator('input[type="file"]');
  await input.setInputFiles({ name: "synthetic-unknown.pdf", mimeType: "application/pdf", buffer: syntheticLabPdf() });
  const documentType = workspace.getByRole("combobox", { name: "Document type for synthetic-unknown.pdf" });
  await expect(documentType).toHaveValue("");
  await documentType.selectOption("laboratory");
  await workspace.getByRole("button", { name: "Upload documents", exact: true }).click();
  const review = workspace.getByRole("button", { name: "Review laboratory report" });
  await expect(review).toBeVisible({ timeout: 60_000 });
  await review.click();
  const detail = page.locator(".medical-report-detail");
  await expect(detail).toContainText("Sodium");
  await expect(detail).toContainText("135 - 145 mmol/L");
  await expect(detail.locator(".medical-telemetry")).toContainText("Local model telemetry unavailable");
  const confirm = detail.getByRole("button", { name: "Confirm reviewed value" });
  await expect(confirm).toBeVisible();
  await confirm.click();
  await expect(detail.locator(".medical-observation-heading")).toContainText("confirmed");

  await page.getByRole("link", { name: "Overview" }).click();
  const patientSummary = page.locator(".medical-patient-summary");
  await expect(patientSummary).toContainText("Sodium: 142 mmol/L");
  await expect(patientSummary).toContainText("synthetic-unknown.pdf");
  await patientSummary.getByRole("button", { name: "View original" }).click();
  const originalDialog = page.getByRole("dialog", { name: "synthetic-unknown.pdf" });
  await expect(originalDialog).toBeVisible();
  await expect(originalDialog.locator("iframe")).toHaveAttribute("src", /^blob:/);
  await originalDialog.getByRole("button", { name: "Close original document" }).click();
  expect(errors).toEqual([]);
  const screenshot = process.env.MEDICAL_JOURNEY_SCREENSHOT;
  if (screenshot) {
    await patientSummary.scrollIntoViewIfNeeded();
    await page.screenshot({ path: screenshot, fullPage: true });
  }
});
