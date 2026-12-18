import { randomUUID } from "node:crypto";
import type { BrowserContext, Page } from "@playwright/test";
import { expect, getSyntheticAuthHeaders, test, waitForConversationReady } from "./test";

type SyntheticOwner = { context: BrowserContext; username: string; password: string; page: Page };
type ResourceUsage = { active_generation_calls: number; queued_generation_calls: number; active_workflows: number; queued_workflows: number };

const apiBase = () => process.env.DOCUMIND_TEST_API_URL ?? "http://127.0.0.1:8002";
const frontendOrigin = () => process.env.PLAYWRIGHT_BASE_URL ?? "http://127.0.0.1:3002";

test("two synthetic owners share one inference slot through wait, cancellation and revocation", async ({ browser }) => {
  const runtimeResponse = await browser.newContext({ storageState: { cookies: [], origins: [] } });
  const runtime = await runtimeResponse.request.get(`${apiBase()}/api/runtime`);
  const runtimeId = (await runtime.json() as { runtime_id: string }).runtime_id;
  await runtimeResponse.close();

  const owners: SyntheticOwner[] = [];
  const createOwner = async (label: string): Promise<SyntheticOwner> => {
    const context = await browser.newContext({ storageState: { cookies: [], origins: [] } });
    const username = `synthetic-capacity-${label}-${randomUUID().slice(0, 10)}`;
    const password = "synthetic-capacity-password-123";
    const registration = await context.request.post(`${apiBase()}/api/auth/register`, {
      headers: { Origin: frontendOrigin(), "X-DocuMind-Runtime-ID": runtimeId },
      data: { username, password },
    });
    expect(registration.ok()).toBeTruthy();
    const owner = { context, username, password, page: await context.newPage() } as SyntheticOwner;
    owners.push(owner);
    await owner.page.goto("/general");
    await waitForConversationReady(owner.page);
    return owner;
  };

  const [ownerA, ownerB] = await Promise.all([createOwner("a"), createOwner("b")]);
  const usage = async (owner: SyntheticOwner) => {
    const response = await owner.context.request.get(`${apiBase()}/api/resources/usage`, {
      headers: await getSyntheticAuthHeaders(owner.context.request),
    });
    expect(response.ok()).toBeTruthy();
    return response.json() as Promise<ResourceUsage>;
  };

  try {
    const firstPrompt = "Write a detailed, fictional, approximately 700-token explanation of how a greenhouse can conserve water while growing tomatoes. Use several short paragraphs and practical steps.";
    const firstComposer = ownerA.page.getByRole("textbox", { name: "Message DocuMind AI" });
    await firstComposer.fill(firstPrompt);
    await firstComposer.press("Enter");
    await expect.poll(async () => (await usage(ownerA)).active_generation_calls, { timeout: 30_000 }).toBe(1);

    const secondComposer = ownerB.page.getByRole("textbox", { name: "Message DocuMind AI" });
    await secondComposer.fill("Reply briefly with the word queued.");
    await secondComposer.press("Enter");
    await expect(ownerB.page.getByRole("status").filter({ hasText: "Waiting for local model capacity" })).toBeVisible({ timeout: 20_000 });
    await expect.poll(async () => (await usage(ownerB)).queued_generation_calls).toBe(1);
    await ownerB.page.getByRole("button", { name: "Stop generation" }).click();
    await expect(ownerB.page.locator(".message-row.assistant").last()).toContainText("Generation stopped");
    await expect.poll(async () => (await usage(ownerB)).queued_generation_calls).toBe(0);
    await expect.poll(async () => (await usage(ownerB)).active_workflows).toBe(0);
    await expect.poll(async () => (await usage(ownerB)).queued_workflows).toBe(0);
    expect((await usage(ownerA)).active_generation_calls).toBe(1);

    await secondComposer.fill("Reply briefly with the word revoked.");
    await secondComposer.press("Enter");
    await expect(ownerB.page.getByRole("status").filter({ hasText: "Waiting for local model capacity" })).toBeVisible({ timeout: 20_000 });
    await expect.poll(async () => (await usage(ownerB)).queued_generation_calls).toBe(1);
    const baseHeaders = { Origin: frontendOrigin(), "X-DocuMind-Runtime-ID": runtimeId };
    const session = await ownerB.context.request.get(`${apiBase()}/api/auth/session`, { headers: baseHeaders });
    const csrf = (await session.json() as { csrf_token: string }).csrf_token;
    const revoked = await ownerB.context.request.post(`${apiBase()}/api/auth/sessions/revoke-all`, {
      headers: { ...baseHeaders, "X-DocuMind-CSRF": csrf },
    });
    expect(revoked.status()).toBe(204);
    await expect(ownerB.page.locator(".inline-error")).toBeVisible({ timeout: 10_000 });
    await ownerB.context.request.post(`${apiBase()}/api/auth/login`, {
      headers: baseHeaders, data: { username: ownerB.username, password: ownerB.password },
    }).then((response) => expect(response.ok()).toBeTruthy());
    await ownerB.page.reload();
    await waitForConversationReady(ownerB.page);
    await expect.poll(async () => (await usage(ownerB)).queued_generation_calls).toBe(0);

    const queueEvents: number[] = [];
    ownerB.page.on("response", async (response) => {
      if (!response.url().endsWith("/api/chat")) return;
      try {
        const body = await response.text();
        for (const block of body.split(/\r?\n\r?\n/)) {
          if (!block.startsWith("event: usage")) continue;
          const json = block.split(/\r?\n/).find((line) => line.startsWith("data:"))?.slice(5).trim();
          if (json) queueEvents.push(Number((JSON.parse(json) as { queue_wait_duration_ms?: number }).queue_wait_duration_ms ?? 0));
        }
      } catch { /* The browser may close a response while final cleanup is running. */ }
    });
    await ownerB.page.getByRole("textbox", { name: "Message DocuMind AI" }).fill("Reply exactly: queued execution recovered.");
    await ownerB.page.getByRole("textbox", { name: "Message DocuMind AI" }).press("Enter");
    await expect(ownerB.page.getByRole("status").filter({ hasText: "Waiting for local model capacity" })).toBeVisible({ timeout: 20_000 });
    await expect.poll(async () => (await usage(ownerB)).queued_generation_calls).toBe(1);

    await expect(ownerA.page.locator(".message-row.assistant").last().locator(".telemetry-pills")).toBeVisible({ timeout: 100_000 });
    await expect(ownerB.page.getByText("queued execution recovered.", { exact: true })).toBeVisible({ timeout: 100_000 });
    await expect.poll(async () => (await usage(ownerA)).active_generation_calls).toBe(0);
    await expect.poll(async () => (await usage(ownerB)).queued_generation_calls).toBe(0);
    const positiveWaits = queueEvents.filter((duration) => duration > 0);
    expect(positiveWaits.length).toBeGreaterThan(0);
    console.log("Measured two-owner queue wait duration(s), ms:", positiveWaits);
  } finally {
    for (const owner of owners) {
      try {
        const headers = await getSyntheticAuthHeaders(owner.context.request);
        const history = await owner.context.request.get(`${apiBase()}/api/conversations?assistant=general&limit=100`, { headers });
        for (const item of (await history.json() as { items: { id: string }[] }).items) {
          await owner.context.request.delete(`${apiBase()}/api/conversations/general/${encodeURIComponent(item.id)}`, { headers });
        }
      } catch { /* Revoked sessions are reauthenticated below when possible. */ }
      await owner.context.close();
    }
  }
});
