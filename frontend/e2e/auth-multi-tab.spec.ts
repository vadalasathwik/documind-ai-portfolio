import { expect, test } from "@playwright/test";
import { randomUUID } from "node:crypto";

test("account changes across tabs clear stale state and cancel the prior owner's stream", async ({ browser }) => {
  const context = await browser.newContext({ storageState: { cookies: [], origins: [] } });
  const first = await context.newPage();
  const second = await context.newPage();
  const ownerA = `synthetic-a-${randomUUID().slice(0, 8)}`;
  const ownerB = `synthetic-b-${randomUUID().slice(0, 8)}`;
  try {
    await first.addInitScript(() => {
      const originalFetch = window.fetch.bind(window);
      window.fetch = async (input, init) => {
        const url = input instanceof Request ? input.url : String(input);
        if (new URL(url, location.href).pathname.endsWith("/api/chat")) {
          const encoder = new TextEncoder();
          const stream = new ReadableStream<Uint8Array>({
            start(controller) {
              controller.enqueue(encoder.encode('event: started\ndata: {"request_id":"synthetic-stream","model":"qwen3.5:9b"}\n\n'));
              controller.enqueue(encoder.encode('event: delta\ndata: {"text":"SYNTHETIC_OWNER_A_PRIVATE_STREAM"}\n\n'));
              init?.signal?.addEventListener("abort", () => {
                window.sessionStorage.setItem("synthetic-owner-stream-aborted", "yes");
                try { controller.error(new DOMException("Account changed", "AbortError")); } catch { /* The stream may already be closed. */ }
              }, { once: true });
            },
          });
          return new Response(stream, { status: 200, headers: { "Content-Type": "text/event-stream" } });
        }
        return originalFetch(input, init);
      };
    });
    await first.goto("/");
    await first.getByRole("button", { name: "Create an account" }).click();
    await first.getByLabel("Username").fill(ownerA);
    await first.locator("#auth-password").fill("synthetic-multi-tab-password-123");
    await first.getByRole("button", { name: "Create account" }).click();
    await expect(first.getByRole("heading", { name: "Welcome to DocuMind AI." })).toBeVisible();

    await second.goto("/");
    await expect(second.getByRole("heading", { name: "Welcome to DocuMind AI." })).toBeVisible();
    await first.goto("/general");
    await expect(first.getByRole("textbox", { name: "Message DocuMind AI" })).toBeVisible();
    await first.getByRole("textbox", { name: "Message DocuMind AI" }).fill("Hold this private synthetic response open.");
    await first.getByRole("textbox", { name: "Message DocuMind AI" }).press("Enter");
    await expect(first.getByText("SYNTHETIC_OWNER_A_PRIVATE_STREAM")).toBeVisible();

    await second.locator(".account-menu summary").click();
    await second.getByRole("button", { name: "Sign out" }).click();
    await expect(first.getByRole("heading", { name: "Welcome back" })).toBeVisible();
    await expect(first.getByText("SYNTHETIC_OWNER_A_PRIVATE_STREAM")).toHaveCount(0);
    await expect.poll(() => first.evaluate(() => sessionStorage.getItem("synthetic-owner-stream-aborted"))).toBe("yes");

    await second.getByRole("button", { name: "Create an account" }).click();
    await second.getByLabel("Username").fill(ownerB);
    await second.locator("#auth-password").fill("synthetic-multi-tab-password-456");
    await second.getByRole("button", { name: "Create account" }).click();
    await expect(second.getByRole("heading", { name: "Welcome to DocuMind AI." })).toBeVisible();
    await expect(first.getByRole("textbox", { name: "Message DocuMind AI" })).toBeVisible();
    await expect(first.locator(".account-menu summary")).toHaveText(ownerB);
    await expect(first.getByText("SYNTHETIC_OWNER_A_PRIVATE_STREAM")).toHaveCount(0);
  } finally {
    await context.close();
  }
});
