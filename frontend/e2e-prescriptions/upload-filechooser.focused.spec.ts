import { randomUUID } from "node:crypto";
import { expect, test } from "@playwright/test";

test("native picker selection queues single and multiple synthetic PDFs and enables upload after classification", async ({ page }) => {
  const errors: string[] = [];
  const failedRequests: string[] = [];
  const errorResponses: string[] = [];
  page.on("pageerror", (error) => errors.push(error.message));
  page.on("console", (message) => { if (message.type() === "error") errors.push(message.text()); });
  page.on("requestfailed", (request) => failedRequests.push(`${request.method()} ${request.url()}`));
  page.on("response", (response) => { if (response.status() >= 400) errorResponses.push(`${response.status()} ${response.url()}`); });

  const runtimeResponse = await page.request.get("http://127.0.0.1:8038/api/runtime");
  expect(runtimeResponse.ok()).toBe(true);
  expect(await runtimeResponse.json()).toMatchObject({ environment: "testing", isolated: true, rag_enabled: false });

  await page.goto("/");
  await page.getByRole("button", { name: "Create an account" }).click();
  await page.getByLabel("Username").fill(`synthetic-picker-${randomUUID().slice(0, 10)}`);
  await page.locator("#auth-password").fill(`Synthetic-Picker-${randomUUID()}!`);
  await page.getByRole("button", { name: "Create account" }).click();
  await expect(page.getByRole("heading", { name: "Welcome to DocuMind AI." })).toBeVisible();
  await page.getByRole("link", { name: "Medical Assistant" }).click();
  await page.getByRole("link", { name: "My Documents" }).click();

  const workspace = page.locator(".medical-document-intake");
  await workspace.getByRole("button", { name: "Create synthetic record" }).click();
  const selectedRecord = workspace.locator(".medical-record-option[aria-pressed='true']");
  await expect(selectedRecord).toHaveCount(1);
  await workspace.getByRole("button", { name: "Create another record" }).click();
  await expect(workspace.locator(".medical-record-option")).toHaveCount(2);
  await page.reload();

  const input = workspace.locator('input[type="file"]');
  await expect(workspace.locator(".medical-record-option[aria-pressed='true']")).toHaveCount(1);
  await expect(input).toBeEnabled();
  await expect(input).toHaveAttribute("multiple", "");
  await expect(input).toHaveAttribute("accept", /application\/pdf/);

  const singleChooserPromise = page.waitForEvent("filechooser");
  await input.click();
  const singleChooser = await singleChooserPromise;
  expect(singleChooser.isMultiple()).toBe(true);
  await singleChooser.setFiles({ name: "quarterly-report.pdf", mimeType: "application/pdf", buffer: Buffer.from("%PDF-1.4\nsynthetic fixture\n%%EOF") });
  const singleType = workspace.getByRole("combobox", { name: "Document type for quarterly-report.pdf" });
  await expect(singleType).toHaveValue("");
  await expect(workspace.locator(".medical-upload-queue-row")).toHaveCount(1);
  await expect(input).toHaveValue("");
  await expect(workspace.locator("#medical-upload-queue-status")).toContainText("Choose a document type");
  await expect(workspace.getByRole("button", { name: "Upload documents", exact: true })).toBeDisabled();
  await singleType.selectOption("laboratory");
  await expect(workspace.getByRole("button", { name: "Upload documents", exact: true })).toBeEnabled();

  const multipleChooserPromise = page.waitForEvent("filechooser");
  await input.click();
  const multipleChooser = await multipleChooserPromise;
  await multipleChooser.setFiles([
    { name: "blood-lab-results.pdf", mimeType: "application/pdf", buffer: Buffer.from("%PDF-1.4\nsynthetic lab\n%%EOF") },
    { name: "fictional-prescription.pdf", mimeType: "application/pdf", buffer: Buffer.from("%PDF-1.4\nsynthetic prescription\n%%EOF") },
  ]);
  await expect(workspace.locator(".medical-upload-queue-row")).toHaveCount(3);
  await expect(workspace.getByRole("combobox", { name: "Document type for blood-lab-results.pdf" })).toHaveValue("laboratory");
  await expect(workspace.getByRole("combobox", { name: "Document type for fictional-prescription.pdf" })).toHaveValue("prescription");
  await expect(workspace.getByRole("button", { name: "Upload documents", exact: true })).toBeEnabled();
  await expect(workspace.locator("#medical-upload-queue-status")).toHaveText("3 files are queued and ready to upload.");
  expect(failedRequests).toEqual([]);
  expect(errorResponses).toEqual([]);
  expect(errors).toEqual([]);
});
