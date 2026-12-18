import { expect, test as base, devices } from "@playwright/test";
import type { Page } from "@playwright/test";
import { randomUUID } from "node:crypto";
import { join, resolve } from "node:path";

export function screenshotDirectory(...segments: string[]): string {
  const root = process.env.DOCUMIND_SCREENSHOT_ROOT ?? resolve(process.cwd(), "..", "docs", "screenshots");
  return join(root, ...segments);
}

const runtimeUrl = `${process.env.DOCUMIND_TEST_API_URL ?? "http://127.0.0.1:8002"}/api/runtime`;

async function authHeaders(request: import("@playwright/test").APIRequestContext): Promise<Record<string, string>> {
  const apiBase = process.env.DOCUMIND_TEST_API_URL ?? "http://127.0.0.1:8002";
  const origin = process.env.PLAYWRIGHT_BASE_URL ?? "http://127.0.0.1:3002";
  const runtimeResponse = await request.get(`${apiBase}/api/runtime`);
  const runtimeId = (await runtimeResponse.json() as { runtime_id: string }).runtime_id;
  const base = { Origin: origin, "X-DocuMind-Runtime-ID": runtimeId };
  const session = await request.get(`${apiBase}/api/auth/session`, { headers: base });
  if (!session.ok()) throw new Error("Could not read synthetic browser session.");
  const csrf = (await session.json() as { csrf_token: string | null }).csrf_token;
  if (!csrf) throw new Error("Synthetic browser session has no CSRF token.");
  return { ...base, "X-DocuMind-CSRF": csrf };
}

async function clearSyntheticConversations(request: import("@playwright/test").APIRequestContext, headers: Record<string, string>, requiredEmptyPasses = 3): Promise<void> {
  const apiBase = process.env.DOCUMIND_TEST_API_URL ?? "http://127.0.0.1:8002";
  let emptyPasses = 0;
  for (let attempt = 0; attempt < requiredEmptyPasses * 3 && emptyPasses < requiredEmptyPasses; attempt += 1) {
    for (const assistant of ["general", "document"] as const) {
      const history = await request.get(`${apiBase}/api/conversations?assistant=${assistant}&limit=100`, { headers });
      if (!history.ok()) throw new Error(`Could not list synthetic ${assistant} history during isolation.`);
      for (const conversation of (await history.json() as { items: { id: string }[] }).items) {
        const removed = await request.delete(`${apiBase}/api/conversations/${assistant}/${encodeURIComponent(conversation.id)}`, { headers });
        if (![204, 404].includes(removed.status())) throw new Error(`Could not remove synthetic ${assistant} history during isolation.`);
      }
    }
    await new Promise((resolve) => setTimeout(resolve, 200));
    const totals = await Promise.all((["general", "document"] as const).map(async (assistant) => {
      const response = await request.get(`${apiBase}/api/conversations?assistant=${assistant}&limit=1`, { headers });
      if (!response.ok()) throw new Error(`Could not verify synthetic ${assistant} history isolation.`);
      return (await response.json() as { total: number }).total;
    }));
    emptyPasses = totals.every((total) => total === 0) ? emptyPasses + 1 : 0;
  }
  if (emptyPasses < requiredEmptyPasses) throw new Error("Synthetic conversations continued to reappear after cleanup.");
}

async function clearSyntheticDocuments(request: import("@playwright/test").APIRequestContext, headers: Record<string, string>): Promise<void> {
  const apiBase = process.env.DOCUMIND_TEST_API_URL ?? "http://127.0.0.1:8002";
  const response = await request.get(`${apiBase}/api/documents?limit=100`, { headers });
  if (!response.ok()) throw new Error("Could not list synthetic documents during cleanup.");
  const library = await response.json() as { documents: { id: string; original_filename: string }[] };
  for (const document of library.documents.filter((item) => item.original_filename.startsWith("synthetic-") || item.original_filename.startsWith("fictional-"))) {
    const removed = await request.delete(`${apiBase}/api/documents/${document.id}`, { headers });
    if (![204, 404].includes(removed.status())) throw new Error(`Could not remove synthetic document ${document.original_filename} (${removed.status()}).`);
  }
}

export const test = base.extend({
  // Keep local/session storage and device state isolated even when the runner
  // reuses its browser process between sequential cases.
  context: async ({ browser }, supplyFixture, testInfo) => {
    const context = await browser.newContext({ ...devices["Desktop Chrome"], storageState: { cookies: [], origins: [] } });
    const apiBase = process.env.DOCUMIND_TEST_API_URL ?? "http://127.0.0.1:8002";
    const origin = process.env.PLAYWRIGHT_BASE_URL ?? "http://127.0.0.1:3002";
    const runtimeResponse = await context.request.get(`${apiBase}/api/runtime`);
    const runtimeId = (await runtimeResponse.json() as { runtime_id: string }).runtime_id;
    const registration = await context.request.post(`${apiBase}/api/auth/register`, {
      headers: { Origin: origin, "X-DocuMind-Runtime-ID": runtimeId },
      data: { username: `synthetic-${randomUUID().slice(0, 20)}`, password: "synthetic-e2e-password-123" },
    });
    if (!registration.ok()) throw new Error("Could not create a synthetic browser account for this test context.");
    if (!testInfo.title.includes("legacy browser history imports only after consent")) {
      await context.addInitScript((testId: string) => {
        // The browser may run this once on an opaque about:blank document,
        // where sessionStorage is intentionally unavailable.
        if (location.origin === "null") return;
        const marker = "documind-e2e-clean-context-v1";
        if (sessionStorage.getItem(marker) !== testId) {
          localStorage.clear();
          sessionStorage.setItem(marker, testId);
        }
      }, testInfo.testId);
    }
    await supplyFixture(context);
    await context.close();
  },
  page: async ({ context }, supplyPage) => {
    await supplyPage(await context.newPage());
  },
});

export async function waitForConversationReady(page: Page): Promise<void> {
  await expect(page.getByTestId("conversation-storage-status")).toHaveAttribute("data-state", "ready", { timeout: 20_000 });
}

test.beforeEach(async ({ context }) => {
  // Wait for requests from the closed page in the previous test to drain before
  // clearing the shared synthetic SQLite fixture.
  await new Promise((resolve) => setTimeout(resolve, 500));
  const request = context.request;
  const response = await request.get(runtimeUrl);
  expect(response.ok(), "synthetic backend runtime identity must respond").toBe(true);
  expect(await response.json()).toMatchObject({
    environment: "testing",
    isolated: true,
    rag_enabled: true,
  });
  const runtimeId = (await response.json() as { runtime_id?: string }).runtime_id;
  expect(typeof runtimeId, "synthetic backend runtime must expose an opaque runtime identity").toBe("string");
  // This runtime is dedicated synthetic storage; keep tests independent even
  // if a delayed request arrives from the previous closed context.
  const headers = await authHeaders(request);
  await clearSyntheticConversations(request, headers, 8);
  await clearSyntheticDocuments(request, headers);
});

test.afterEach(async ({ context }) => {
  // Close all test tabs before deleting backend fixtures so a delayed save from
  // a still-open page cannot recreate a conversation after cleanup.
  await Promise.all(context.pages().map((page) => page.close()));
  // Let the final autosave/checkpoint from a freshly reloaded page settle
  // before deleting its synthetic fixtures. In particular, backend-managed
  // snapshots can still be in flight when the test itself has passed.
  await new Promise((resolve) => setTimeout(resolve, 1500));
  const request = context.request;
  const response = await request.get(runtimeUrl);
  if (!response.ok()) throw new Error("Synthetic backend runtime identity disappeared during cleanup.");
  const runtimeId = (await response.json() as { runtime_id?: string }).runtime_id;
  if (!runtimeId) throw new Error("Synthetic backend runtime identity is missing during cleanup.");
  const headers = await authHeaders(request);
  await clearSyntheticConversations(request, headers, 8);
  await clearSyntheticDocuments(request, headers);
});

export { expect };
export { authHeaders as getSyntheticAuthHeaders };
