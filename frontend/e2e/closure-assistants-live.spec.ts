import { expect, test, type Page } from "@playwright/test";
import { randomUUID } from "node:crypto";

const api = process.env.DOCUMIND_MEDICAL_API_URL!;

async function register(page: Page) {
  await page.goto("/");
  await page.getByRole("button", { name: "Create an account" }).click();
  await page.getByLabel("Username").fill(`synthetic-closure-${randomUUID().slice(0, 10)}`);
  await page.locator("#auth-password").fill(`Synthetic-${randomUUID()}!`);
  await page.getByRole("button", { name: "Create account" }).click();
  await expect(page.getByRole("heading", { name: "Welcome to DocuMind AI." })).toBeVisible();
}

test("General streams, follows context, restores history and recovers after stop", async ({ page }) => {
  test.setTimeout(360_000);
  await register(page);
  await page.getByRole("link", { name: "General Assistant" }).click();
  const composer = page.getByRole("textbox", { name: "Message DocuMind AI" });
  const answer = page.locator(".message-row.assistant").last();
  await composer.fill("For this synthetic conversation remember the project name Amber Finch. Reply with the name.");
  await composer.press("Enter");
  await expect(answer.locator(".telemetry-pills")).toBeVisible({ timeout: 180_000 });
  await expect(answer).toContainText(/Amber Finch/i);
  await composer.fill("What project name did I just give you?");
  await composer.press("Enter");
  await expect(answer.locator(".telemetry-pills")).toBeVisible({ timeout: 180_000 });
  await expect(answer).toContainText(/Amber Finch/i);
  await page.reload();
  await expect(answer).toContainText(/Amber Finch/i, { timeout: 30_000 });
  await composer.fill("Write a detailed numbered explanation of how a fictional library organizes its books.");
  await composer.press("Enter");
  const stop = page.getByRole("button", { name: "Stop generation" });
  await expect(stop).toBeVisible({ timeout: 30_000 });
  await stop.click();
  await expect(page.getByRole("button", { name: "Send message" })).toBeVisible();
  await composer.fill("Reply with the project name Amber Finch.");
  await composer.press("Enter");
  await expect(answer.locator(".telemetry-pills")).toBeVisible({ timeout: 180_000 });
  await expect(answer).toContainText(/Amber Finch/i);
});

test("Document answers from indexed synthetic sources in both modes and restores history", async ({ page }) => {
  test.setTimeout(600_000);
  await register(page);
  await page.getByRole("link", { name: "Document Assistant" }).click();
  await page.goto("/documents");
  const input = page.locator('input[type="file"]').first();
  await input.setInputFiles([
    { name: "synthetic-amber.txt", mimeType: "text/plain", buffer: Buffer.from("Synthetic project Amber Finch verification phrase is BLUE-ORCHID-742.") },
    { name: "synthetic-copper.txt", mimeType: "text/plain", buffer: Buffer.from("Synthetic project Copper Wren verification phrase is SILVER-LEAF-381.") },
  ]);
  await expect(page.getByRole("button", { name: /synthetic-amber/ })).toContainText(/ready/i, { timeout: 120_000 });
  await expect(page.getByRole("button", { name: /synthetic-copper/ })).toContainText(/ready/i, { timeout: 120_000 });
  await page.goto("/document-chat");
  await page.getByRole("tab", { name: "Open Sources panel" }).click();
  await page.getByRole("checkbox", { name: /synthetic-amber/ }).check();
  await page.getByRole("checkbox", { name: /synthetic-copper/ }).check();
  const composer = page.getByRole("textbox", { name: "Ask your documents" });
  const answer = page.locator(".rag-turn.assistant").last();
  for (const mode of ["standard", "agentic"]) {
    await page.getByLabel("Answer style").selectOption(mode);
    await composer.fill("Compare the verification phrases for synthetic projects Amber Finch and Copper Wren. Cite both sources.");
    await page.getByRole("button", { name: "Send question" }).click();
    await expect(answer).toContainText("BLUE-ORCHID-742", { timeout: 180_000 });
    await expect(answer).toContainText("SILVER-LEAF-381", { timeout: 180_000 });
    await expect(answer.getByRole("button", { name: /\[S[12]\]/ }).first()).toBeVisible();
    await expect(page.getByRole("button", { name: "Stop", exact: true })).toHaveCount(0, { timeout: 180_000 });
  }
  await page.reload();
  await expect(answer).toContainText("BLUE-ORCHID-742", { timeout: 30_000 });
  await composer.fill("What is the fictional ocean temperature? The documents may not contain it.");
  await page.getByRole("button", { name: "Send question" }).click();
  await expect(answer).toContainText(/not|insufficient|no evidence|cannot|couldn't/i, { timeout: 180_000 });
  await composer.fill("Write a long comparison of all details in both synthetic documents.");
  await page.getByRole("button", { name: "Send question" }).click();
  const stop = page.getByRole("button", { name: "Stop", exact: true });
  await expect(stop).toBeVisible({ timeout: 30_000 });
  await stop.click();
  await expect(stop).toHaveCount(0);
  expect(api).toBeTruthy();
});
