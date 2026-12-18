import { expect, getSyntheticAuthHeaders, screenshotDirectory, test, waitForConversationReady } from "./test";
import { mkdirSync } from "node:fs";
import { join } from "node:path";

function contrastRatio(foreground: string, background: string): number {
  const luminance = (color: string) => {
    const channels = color.match(/[\d.]+/g)?.slice(0, 3).map(Number) ?? [];
    const linear = channels.map((channel) => {
      const normalized = channel / 255;
      return normalized <= 0.04045 ? normalized / 12.92 : ((normalized + 0.055) / 1.055) ** 2.4;
    });
    return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2];
  };
  const values = [luminance(foreground), luminance(background)].sort((a, b) => b - a);
  return (values[0] + 0.05) / (values[1] + 0.05);
}

const screenshots = screenshotDirectory("phase5_1");
const testApi = process.env.DOCUMIND_TEST_API_URL ?? "http://127.0.0.1:8002";

test.afterEach(async ({ context }) => {
  const request = context.request;
  const headers = await getSyntheticAuthHeaders(request);
  const response = await request.get(`${testApi}/api/documents?limit=100`, { headers });
  if (!response.ok()) throw new Error("Could not list the synthetic document fixtures for cleanup.");
  const library = await response.json() as { documents: { id: string; original_filename: string }[] };
  for (const document of library.documents.filter((item) => item.original_filename.startsWith("fictional-"))) {
    const removed = await request.delete(`${testApi}/api/documents/${document.id}`, { headers });
    if (![204, 404].includes(removed.status())) throw new Error(`Could not clean synthetic document ${document.original_filename} (${removed.status()}).`);
  }
});

test("application pages fit approved responsive viewports and expose named controls", async ({ page }) => {
  mkdirSync(screenshots, { recursive: true });
  const routes = [
    { path: "/", name: "general-chat" },
    { path: "/documents", name: "library" },
    { path: "/document-chat", name: "document-chat" },
  ];
  const widths = [375, 390, 768, 1024, 1280, 1440, 1920];
  for (const width of widths) {
    await page.setViewportSize({ width, height: 900 });
    for (const route of routes) {
      await page.goto(route.path);
      await expect(page.locator("main")).toBeVisible();
      const layout = await page.evaluate(() => ({ width: window.innerWidth, documentWidth: document.documentElement.scrollWidth }));
      expect(layout.documentWidth, `${route.path} horizontal overflow at ${width}px`).toBeLessThanOrEqual(layout.width);
      const unnamed = await page.locator("button:visible").evaluateAll((buttons) => buttons.filter((button) => !button.getAttribute("aria-label") && !button.textContent?.trim()).length);
      expect(unnamed, `${route.path} unnamed visible buttons at ${width}px`).toBe(0);
      await expect(page.locator("#next-logo")).toBeHidden();
      if ([375, 768, 1440].includes(width)) {
        await page.screenshot({ path: join(screenshots, `${route.name}-${width}.png`), fullPage: true });
      }
    }
  }
});

test("keyboard focus is visible and core text contrast passes in both themes", async ({ page }) => {
  await page.goto("/");
  await expect(page.getByRole("heading", { name: "Welcome to DocuMind AI." })).toBeVisible();
  await page.getByRole("link", { name: "General Assistant" }).focus();
  await page.keyboard.press("Tab");
  await expect.poll(() => page.evaluate(() => document.activeElement instanceof Element && document.activeElement !== document.body)).toBeTruthy();
  const focus = await page.evaluate(() => {
    const active = document.activeElement;
    if (!(active instanceof HTMLElement)) return { visible: false, outline: "none", width: "0px" };
    const style = getComputedStyle(active);
    return { visible: active.matches(":focus-visible"), outline: style.outlineStyle, width: style.outlineWidth };
  });
  expect(focus.visible).toBe(true);
  expect(focus.outline).not.toBe("none");
  expect(Number.parseFloat(focus.width)).toBeGreaterThanOrEqual(2);
  await page.goto("/general");
  await waitForConversationReady(page);

  for (const theme of ["light", "dark"]) {
    if ((await page.locator("html").getAttribute("data-theme")) !== theme) {
      await page.getByRole("button", { name: /Switch to .* theme/ }).first().click();
    }
    const colors = await page.evaluate(() => {
      const body = getComputedStyle(document.body);
      const sidebar = document.querySelector(".sidebar")!;
      const label = document.querySelector(".sidebar-section-label")!;
      return {
        bodyText: body.color,
        bodyBackground: body.backgroundColor,
        mutedText: getComputedStyle(label).color,
        sidebarBackground: getComputedStyle(sidebar).backgroundColor,
      };
    });
    expect(contrastRatio(colors.bodyText, colors.bodyBackground), `${theme} body text contrast`).toBeGreaterThanOrEqual(4.5);
    expect(contrastRatio(colors.mutedText, colors.sidebarBackground), `${theme} sidebar label contrast`).toBeGreaterThanOrEqual(4.5);
  }
});

test("synthetic document upload, extraction, summary, indexing and grounded answer work end to end", async ({ page }) => {
  // Cold local model loads and CPU/GPU contention can exceed the normal UI-test budget.
  test.setTimeout(300_000);
  const existing = await page.request.get(`${testApi}/api/documents?limit=100`);
  if (existing.ok()) {
    const library = await existing.json() as { documents: { id: string; original_filename: string }[] };
    for (const document of library.documents.filter((item) => item.original_filename.startsWith("fictional-"))) {
      await page.request.delete(`${testApi}/api/documents/${document.id}`, { headers: await getSyntheticAuthHeaders(page.request) });
    }
  }
  const consoleErrors: string[] = [];
  page.on("console", (message) => { if (message.type() === "error") consoleErrors.push(message.text()); });
  page.on("pageerror", (error) => consoleErrors.push(error.message));
  await page.goto("/documents");
  const input = page.locator('input[type="file"]').first();
  await input.setInputFiles({
    name: "fictional-delivery-policy.txt",
    mimeType: "text/plain",
    buffer: Buffer.from("Fictional Northstar policy for software testing only. Order DEMO-4821 may be returned within 14 calendar days after confirmed delivery. Fictional damaged shipment reference: DEMO-DAMAGE. This invented policy contains no real company or customer information.", "utf8"),
  });
  await expect(page.getByRole("heading", { name: "fictional-delivery-policy.txt" })).toBeVisible();
  await expect(page.getByRole("button", { name: /fictional-delivery-policy/ })).toContainText(/ready/i, { timeout: 30_000 });
  await page.getByRole("button", { name: "concise", exact: true }).click();
  await expect(page.getByText("Summary ready.")).toBeVisible({ timeout: 180_000 });
  await expect(page.locator(".document-summary pre").first()).not.toBeEmpty();

  await page.locator('input[type="file"]').first().setInputFiles({
    name: "fictional-onboarding-note.txt",
    mimeType: "text/plain",
    buffer: Buffer.from("Invented testing note for Northstar Field Service. Synthetic onboarding is complete when the fictional demo team confirms the greeting phrase BLUE-CEDAR. This is fabricated test text only.", "utf8"),
  });
  await expect(page.getByRole("button", { name: /fictional-onboarding-note/ })).toContainText(/ready/i, { timeout: 30_000 });
  await expect(page.getByRole("button", { name: /fictional-onboarding-note/ })).toContainText(/ready/i, { timeout: 60_000 });

  await page.goto("/document-chat");
  await waitForConversationReady(page);
  await page.getByRole("tab", { name: "Open Sources panel" }).click();
  await expect(page.getByText("fictional-delivery-policy.txt", { exact: true })).toBeVisible();
  await expect(page.getByRole("checkbox", { name: /fictional-onboarding-note.txt/ })).toBeVisible();
  await expect(page.getByText("Ready").first()).toBeVisible({ timeout: 60_000 });
  await page.getByRole("checkbox").nth(0).check();
  await page.getByRole("checkbox").nth(1).check();
  const ask = page.getByRole("textbox", { name: "Ask your documents" });
  await ask.fill("What is the return period for order DEMO-4821?");
  await expect(ask).toHaveValue("What is the return period for order DEMO-4821?");
  await page.getByRole("tab", { name: "Open Technical details panel" }).click();
  await page.getByRole("button", { name: /Preview sources/ }).click();
  await expect(page.getByText(/DEMO-4821/).first()).toBeVisible({ timeout: 30_000 });
  await page.getByRole("button", { name: "Send question" }).click();
  // The factual answer can be followed by a separate fictional-data note.
  await expect(page.locator(".rag-turn.assistant .rag-answer-markdown").last()).toContainText(/14 calendar days|14 days/i, { timeout: 120_000 });
  await expect(page.getByText("Citation IDs validated against included evidence")).toBeVisible();
  await page.getByRole("tab", { name: "Open Technical details panel" }).click();
  await expect(page.getByRole("region", { name: "Answer performance details" })).toContainText("passages checked");
  await expect(page.getByRole("region", { name: "Answer performance details" })).toContainText("question preparation");
  const deliveryCitation = page.getByRole("button", { name: "[S1]", description: "fictional-delivery-policy.txt · Section 1" });
  await expect(deliveryCitation).toBeVisible();
  await deliveryCitation.click();
  await expect(page.getByRole("dialog", { name: "Source passage" })).toContainText("DEMO-4821");
  expect(consoleErrors).toEqual([]);
});
