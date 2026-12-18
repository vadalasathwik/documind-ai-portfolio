import { expect, screenshotDirectory, test, waitForConversationReady } from "./test";
import { mkdir } from "node:fs/promises";
import { join } from "node:path";
import { randomUUID } from "node:crypto";
import { getSyntheticAuthHeaders } from "./test";

test.skip(process.env.DOCUMIND_LIVE_MODEL !== "1", "Opt in to a real local Ollama/Qwen inference check.");

function syntheticPdf(text: string): Buffer {
  const stream = `BT /F1 12 Tf 72 720 Td (${text}) Tj ET\n`;
  const objects = [
    "<< /Type /Catalog /Pages 2 0 R >>",
    "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
    "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
    "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    `<< /Length ${Buffer.byteLength(stream, "ascii")} >>\nstream\n${stream}endstream`,
  ];
  let body = "%PDF-1.4\n";
  const offsets = [0];
  for (const [index, object] of objects.entries()) {
    offsets.push(Buffer.byteLength(body, "ascii"));
    body += `${index + 1} 0 obj\n${object}\nendobj\n`;
  }
  const crossReferenceOffset = Buffer.byteLength(body, "ascii");
  body += `xref\n0 ${objects.length + 1}\n0000000000 65535 f \n`;
  for (const offset of offsets.slice(1)) body += `${String(offset).padStart(10, "0")} 00000 n \n`;
  body += `trailer\n<< /Size ${objects.length + 1} /Root 1 0 R >>\nstartxref\n${crossReferenceOffset}\n%%EOF\n`;
  return Buffer.from(body, "ascii");
}

test("General Assistant streams a real local Qwen answer with provider telemetry", async ({ page }) => {
  const errors: string[] = [];
  page.on("console", (message) => { if (message.type() === "error") errors.push(message.text()); });
  page.on("pageerror", (error) => errors.push(error.message));
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.goto("/general");
  await waitForConversationReady(page);

  const composer = page.getByRole("textbox", { name: "Message DocuMind AI" });
  await composer.fill("In one short paragraph, explain how photosynthesis turns sunlight into chemical energy and name the roles of water and carbon dioxide.");
  await composer.press("Enter");

  const assistant = page.locator(".message-row.assistant").last();
  await assistant.locator(".telemetry-pills").waitFor({ state: "visible", timeout: 180_000 });
  const answer = await assistant.locator(".assistant-markdown").innerText();
  expect(answer.trim().length).toBeGreaterThan(80);
  expect(await assistant.locator(".telemetry-pills").innerText()).toMatch(/\d+ tokens/);

  const output = screenshotDirectory("phase5_1", "four-worlds");
  await mkdir(output, { recursive: true });
  await page.screenshot({ path: join(output, "general-assistant-real-local-qwen.png"), fullPage: true });
  expect(errors).toEqual([]);
});

test("two synthetic owners each run real Qwen and cannot see the other's conversation", async ({ browser }) => {
  const apiBase = process.env.DOCUMIND_TEST_API_URL ?? "http://127.0.0.1:8002";
  const origin = process.env.PLAYWRIGHT_BASE_URL ?? "http://127.0.0.1:3002";
  const runtimeResponse = await browser.newContext({ storageState: { cookies: [], origins: [] } });
  const runtime = await runtimeResponse.request.get(`${apiBase}/api/runtime`);
  const runtimeId = (await runtime.json() as { runtime_id: string }).runtime_id;
  await runtimeResponse.close();

  const owners = await Promise.all(["A", "B"].map(async (label) => {
    const context = await browser.newContext({ storageState: { cookies: [], origins: [] } });
    const username = `synthetic-${label.toLowerCase()}-${randomUUID().slice(0, 12)}`;
    const baseHeaders = { Origin: origin, "X-DocuMind-Runtime-ID": runtimeId };
    const registration = await context.request.post(`${apiBase}/api/auth/register`, {
      headers: baseHeaders,
      data: { username, password: "synthetic-owner-password-123" },
    });
    expect(registration.ok()).toBeTruthy();
    return { label, username, context, page: await context.newPage(), baseHeaders };
  }));
  try {
    for (const owner of owners) {
      const errors: string[] = [];
      owner.page.on("console", (message) => { if (message.type() === "error") errors.push(message.text()); });
      owner.page.on("pageerror", (error) => errors.push(error.message));
      await owner.page.goto("/general");
      await waitForConversationReady(owner.page);
      await owner.page.getByRole("textbox", { name: "Message DocuMind AI" }).fill("In one sentence, say what sunlight supplies during photosynthesis.");
      await owner.page.getByRole("textbox", { name: "Message DocuMind AI" }).press("Enter");
      const assistant = owner.page.locator(".message-row.assistant").last();
      await assistant.locator(".telemetry-pills").waitFor({ state: "visible", timeout: 180_000 });
      expect((await assistant.locator(".assistant-markdown").innerText()).trim().length).toBeGreaterThan(30);
      expect(errors).toEqual([]);
      if (owner.label === "A") {
        const otherHistory = await owners[1].context.request.get(`${apiBase}/api/conversations?assistant=general`, { headers: owners[1].baseHeaders });
        expect((await otherHistory.json() as { items: unknown[] }).items).toHaveLength(0);
      }
    }
    const histories = await Promise.all(owners.map(async (owner) => {
      const response = await owner.context.request.get(`${apiBase}/api/conversations?assistant=general`, { headers: owner.baseHeaders });
      expect(response.ok()).toBeTruthy();
      return (await response.json() as { items: { id: string }[] }).items;
    }));
    expect(histories.map((items) => items.length)).toEqual([1, 1]);
    expect(histories[0][0].id).not.toBe(histories[1][0].id);
  } finally {
    for (const owner of owners) {
      try {
        const headers = await getSyntheticAuthHeaders(owner.context.request);
        const history = await owner.context.request.get(`${apiBase}/api/conversations?assistant=general`, { headers });
        for (const item of (await history.json() as { items: { id: string }[] }).items) {
          await owner.context.request.delete(`${apiBase}/api/conversations/general/${encodeURIComponent(item.id)}`, { headers });
        }
      } finally {
        await owner.context.close();
      }
    }
  }
});

test("synthetic PDF passes through extraction, Nomic, pgvector retrieval, and grounded Qwen answer", async ({ page, browser }) => {
  const errors: string[] = [];
  page.on("console", (message) => { if (message.type() === "error") errors.push(message.text()); });
  page.on("pageerror", (error) => errors.push(error.message));
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.goto("/documents");
  const input = page.locator('input[type="file"]').first();
  await input.setInputFiles({
    name: "synthetic-phase51-proof.pdf",
    mimeType: "application/pdf",
    buffer: syntheticPdf("Synthetic lab note: the verification phrase for project Zephyr Pine is BLUE-ORCHID-742. This is fictional test evidence only."),
  });
  await expect(page.getByRole("heading", { name: "synthetic-phase51-proof.pdf" })).toBeVisible();
  await expect(page.getByRole("button", { name: /synthetic-phase51-proof/ })).toContainText(/ready/i, { timeout: 90_000 });
  const apiBase = process.env.DOCUMIND_TEST_API_URL ?? "http://127.0.0.1:8002";
  const origin = process.env.PLAYWRIGHT_BASE_URL ?? "http://127.0.0.1:3002";
  const ownedDocuments = await page.request.get(`${apiBase}/api/documents?limit=100`, { headers: await getSyntheticAuthHeaders(page.request) });
  const documentId = ((await ownedDocuments.json()) as { documents: { id: string; original_filename: string }[] }).documents.find((doc) => doc.original_filename === "synthetic-phase51-proof.pdf")?.id;
  expect(documentId).toMatch(/^[0-9a-f]{32}$/);
  const headers = await getSyntheticAuthHeaders(page.request);
  for (const mode of ["standard", "agentic", "auto"] as const) {
    const response = await page.request.post(`${apiBase}/api/rag/chat`, {
      headers: { ...headers, Accept: "text/event-stream" },
      data: {
        question: "What is the verification phrase for synthetic project Zephyr Pine? Answer only from the PDF and cite the source.",
        document_ids: [documentId], strategy: "hybrid", top_k: 4, history: [], stream: true, mode,
      },
    });
    expect(response.ok(), `${mode} should stream a local grounded answer`).toBeTruthy();
    const body = await response.text();
    const completed = body.split(/\r?\n\r?\n/).find((block) => block.startsWith("event: completed"));
    expect(completed, `${mode} should complete without a stream error`).toBeTruthy();
    const payload = JSON.parse(completed!.split(/\r?\n/).find((line) => line.startsWith("data:"))!.slice(5).trim()) as { answer: { answer: string; citations: unknown[]; telemetry: { model_load_duration_ms?: number | null; time_to_first_token_ms?: number | null; tokens_per_second?: number | null; total_request_duration_ms?: number | null; query_embedding_duration_ms?: number | null; database_retrieval_duration_ms?: number | null } } };
    expect(payload.answer.answer).toContain("BLUE-ORCHID-742");
    expect(payload.answer.citations.length).toBeGreaterThan(0);
    console.log(`Measured ${mode} RAG: ${JSON.stringify(payload.answer.telemetry)}`);
    expect(body).not.toContain('event: error');
  }
  const otherContext = await browser.newContext({ storageState: { cookies: [], origins: [] } });
  try {
    const runtimeResponse = await otherContext.request.get(`${apiBase}/api/runtime`);
    const runtimeId = (await runtimeResponse.json() as { runtime_id: string }).runtime_id;
    const baseHeaders = { Origin: origin, "X-DocuMind-Runtime-ID": runtimeId };
    const registration = await otherContext.request.post(`${apiBase}/api/auth/register`, {
      headers: baseHeaders,
      data: { username: `synthetic-rag-${randomUUID().slice(0, 12)}`, password: "synthetic-rag-isolation-password-123" },
    });
    expect(registration.ok()).toBeTruthy();
    const csrf = (await registration.json() as { csrf_token: string }).csrf_token;
    for (const strategy of ["semantic", "keyword", "hybrid"] as const) {
      const response = await otherContext.request.post(`${apiBase}/api/rag/search`, {
        headers: { ...baseHeaders, "X-DocuMind-CSRF": csrf },
        data: { query: "BLUE-ORCHID-742", document_ids: [documentId], strategy, top_k: 4 },
      });
      expect(response.status()).toBe(404);
      expect((await response.json() as { error: { code: string } }).error.code).toBe("document_not_found");
    }
  } finally {
    await otherContext.close();
  }
  await page.goto("/document-chat");
  await waitForConversationReady(page);
  await page.getByRole("tab", { name: "Open Sources panel" }).click();
  await page.getByRole("checkbox", { name: /synthetic-phase51-proof\.pdf/ }).check();
  await page.getByRole("textbox", { name: "Ask your documents" }).fill("What is the verification phrase for synthetic project Zephyr Pine? Answer from the selected PDF and cite the evidence.");
  await page.getByRole("button", { name: "Send question" }).click();
  const answer = page.locator(".rag-turn.assistant").last();
  await expect(answer).toContainText("BLUE-ORCHID-742", { timeout: 180_000 });
  await expect(page.getByRole("button", { name: "[S1]" })).toBeVisible();
  await page.getByRole("tab", { name: "Open Technical details panel" }).click();
  await expect(page.getByLabel("Conversation usage summary")).toContainText("provider-reported input tokens");
  const screenshotDir = screenshotDirectory("phase5_2");
  await mkdir(screenshotDir, { recursive: true });
  await page.screenshot({ path: join(screenshotDir, "document-assistant-live-synthetic.png"), fullPage: true });
  expect(errors).toEqual([]);
});
