import { expect, test, type Page } from "@playwright/test";
import { randomUUID } from "node:crypto";

const apiUrl = process.env.DOCUMIND_MEDICAL_API_URL!;
const providerUrl = process.env.DOCUMIND_SYNTHETIC_PROVIDER_URL!;
const labText = "SYNTHETIC LABORATORY REPORT\nReport date: 2026-12-01\nSodium: 140 mmol/L (reference interval 135-145 mmol/L).";

function pdf(text: string): Buffer {
  const escaped = text.replaceAll("\\", "\\\\").replaceAll("(", "\\(").replaceAll(")", "\\)");
  const stream = `BT /F1 12 Tf 72 720 Td (${escaped}) Tj ET`;
  const objects = [
    "<< /Type /Catalog /Pages 2 0 R >>",
    "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
    "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
    "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    `<< /Length ${Buffer.byteLength(stream)} >>\nstream\n${stream}\nendstream`,
  ];
  let body = "%PDF-1.4\n";
  const offsets = [0];
  objects.forEach((object, index) => {
    offsets.push(Buffer.byteLength(body));
    body += `${index + 1} 0 obj\n${object}\nendobj\n`;
  });
  const xref = Buffer.byteLength(body);
  body += `xref\n0 ${objects.length + 1}\n0000000000 65535 f \n`;
  for (const offset of offsets.slice(1)) body += `${offset.toString().padStart(10, "0")} 00000 n \n`;
  body += `trailer\n<< /Size ${objects.length + 1} /Root 1 0 R >>\nstartxref\n${xref}\n%%EOF\n`;
  return Buffer.from(body, "ascii");
}

async function register(page: Page): Promise<void> {
  await page.goto("/");
  await expect(page.getByRole("heading", { name: "Welcome back" })).toBeVisible();
  await page.getByRole("button", { name: "Create an account" }).click();
  await page.getByLabel("Username").fill(`synthetic-d2a-${randomUUID().slice(0, 12)}`);
  await page.locator("#auth-password").fill("synthetic-d2a-password-123");
  await page.getByRole("button", { name: "Create account" }).click();
  await expect(page.getByRole("heading", { name: "Welcome to DocuMind AI." })).toBeVisible();
}

async function openMedical(page: Page, section: "Documents" | "Ask AI" = "Documents"): Promise<void> {
  if (new URL(page.url()).pathname !== "/health") {
    await page.getByRole("link", { name: "Medical Assistant" }).click();
    await expect(page.getByText("SYNTHETIC DEVELOPMENT · LIMITED", { exact: true }).first()).toBeVisible();
  }
  await page.getByRole("link", { name: section }).click();
}

async function uploadPdf(page: Page, filename: string, expectedReadyCount = 1, reportText = labText): Promise<void> {
  const input = page.locator('input[type="file"]');
  await input.setInputFiles({ name: filename, mimeType: "application/pdf", buffer: pdf(reportText) });
  await page.getByLabel(`Document type for ${filename}`).selectOption("laboratory");
  await page.getByRole("button", { name: "Upload documents", exact: true }).click();
  let lastProjection: unknown;
  try {
    await expect.poll(async () => page.evaluate(async ({ base, control, filename }) => {
    const runtime = await fetch(`${base}/api/runtime`).then((response) => response.json()) as { runtime_id: string };
    const headers = { "X-DocuMind-Runtime-ID": runtime.runtime_id };
    const docs = await fetch(`${base}/api/medical/documents/workspace`, { credentials: "include", headers })
      .then((response) => response.json()) as { documents: Array<{ document_id: string; record_id: string; original_filename: string; index_status: string }> };
    const doc = docs.documents.find((item) => item.original_filename === filename);
    if (!doc) return { document_found: false };
    const result = await fetch(`${control}/medical-projection?record_id=${doc.record_id}`, { credentials: "include", headers })
      .then((response) => response.json()) as {
        sources: Array<{ document_id: string; processing_status: string; sqlite_index_status: string; local_checksum_matches: boolean }>;
        projections: Array<{ document_id: string; status: string; ready: boolean; source_checksum_matches: boolean; model_version_matches: boolean; chunk_count: number; embedding_count: number; current_model_embedding_count: number; sqlite_chunk_count: number }>;
        indexer: { ready: boolean; model_version_available: boolean; worker_started: boolean; worker_done: boolean; queue_size: number; scheduled_jobs: number };
        provider: { embed_calls: number };
      };
    const source = result.sources.find((item) => item.document_id === doc.document_id);
    const projection = result.projections.find((item) => item.document_id === doc.document_id);
    const state = { document_found: true, api_index_status: doc.index_status,
      processing_status: source?.processing_status, sqlite_index_status: source?.sqlite_index_status,
      projection_status: projection?.status, projection_ready: projection?.ready,
      source_checksum_matches: source?.local_checksum_matches,
      projection_checksum_matches: projection?.source_checksum_matches,
      model_version_matches: projection?.model_version_matches,
      projection_chunk_count: projection?.chunk_count,
      projection_embedding_count: projection?.embedding_count,
      projection_current_model_embedding_count: projection?.current_model_embedding_count,
      sqlite_chunk_count: projection?.sqlite_chunk_count,
      indexer: result.indexer, embed_calls: result.provider.embed_calls };
    return state;
  }, { base: apiUrl, control: providerUrl, filename }), { timeout: 30_000, intervals: [100, 250, 500, 1000] })
      .toMatchObject({ processing_status: "ready", sqlite_index_status: "ready", projection_status: "ready", projection_ready: true });
  } catch (error) {
    lastProjection = await page.evaluate(async ({ base, control, filename }) => {
      const runtime = await fetch(`${base}/api/runtime`).then((response) => response.json()) as { runtime_id: string };
      const headers = { "X-DocuMind-Runtime-ID": runtime.runtime_id };
      const docs = await fetch(`${base}/api/medical/documents/workspace`, { credentials: "include", headers })
        .then((response) => response.json()) as { documents: Array<{ original_filename: string; record_id: string }> };
      const doc = docs.documents.find((item) => item.original_filename === filename);
      if (!doc) return { document_found: false };
      return fetch(`${control}/medical-projection?record_id=${doc.record_id}`, { credentials: "include", headers })
        .then((response) => response.json());
    }, { base: apiUrl, control: providerUrl, filename });
    console.log("Synthetic indexing diagnostic:", JSON.stringify(lastProjection));
    throw error;
  }
  // Match the rendered status badge exactly. A partial text match also sees the
  // static explanation that indexed documents are "available to Ask AI".
  await expect(page.getByText("Available to Ask AI", { exact: true })).toHaveCount(expectedReadyCount, { timeout: 120_000 });
}

async function controlProvider(delayMs: number): Promise<void> {
  const response = await fetch(`${providerUrl}/control`, {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ delay_ms: delayMs }),
  });
  expect(response.ok).toBeTruthy();
}

type ProviderStats = {
  embed_calls: number;
  chat_started: number;
  chat_completed: number;
  chat_interrupted: number;
  active_streams: number;
  quota_finalized: Record<string, number>;
};

async function providerStats(): Promise<ProviderStats> {
  const response = await fetch(`${providerUrl}/state`);
  return await response.json() as ProviderStats;
}

type RuntimeStats = {
  active_executions: number;
  workflow: { active: number; queued: number };
  inference: { active: number; queued: number };
};

async function runtimeStats(): Promise<RuntimeStats> {
  const response = await fetch(`${providerUrl}/runtime-state`);
  expect(response.ok).toBeTruthy();
  return await response.json() as RuntimeStats;
}

async function waitForExecutionResourcesReleased(): Promise<void> {
  let latest = await runtimeStats();
  try {
    await expect.poll(async () => {
      latest = await runtimeStats();
      return latest.active_executions === 0 && latest.workflow.active === 0
        && latest.workflow.queued === 0 && latest.inference.active === 0
        && latest.inference.queued === 0;
    }).toBe(true);
  } catch (error) {
    throw new Error(`${String(error)} Execution resource state: ${JSON.stringify(latest)}`);
  }
}

async function waitForProviderActive(): Promise<void> {
  let latest = await providerStats();
  try {
    await expect.poll(async () => {
      latest = await providerStats();
      return latest.active_streams;
    }).toBeGreaterThan(0);
  } catch (error) {
    throw new Error(`${String(error)} Synthetic provider state: ${JSON.stringify(latest)}; execution state: ${JSON.stringify(await runtimeStats())}`);
  }
}

async function sendQuestion(page: Page, question: string): Promise<void> {
  const streamResponse = page.waitForResponse((response) => response.url().includes("/api/medical/chat/stream"));
  await page.locator("#medical-question").fill(question);
  await page.getByRole("button", { name: "Send question" }).click();
  const response = await streamResponse;
  expect(response.status()).toBe(200);
  await expect(page.locator("article.medical-chat-message.assistant").last()).toContainText("synthetic report states Sodium is 140 mmol/L");
}

test("Medical source deletion remains unavailable while cleanup retries and disables historical citations", async ({ page }) => {
  test.setTimeout(90_000);
  await register(page);
  await openMedical(page);
  await page.getByRole("button", { name: "Create synthetic record" }).click();
  await uploadPdf(page, "synthetic-deletion-lab.pdf");
  await openMedical(page, "Ask AI");
  const question = "What does the synthetic laboratory report dated 2026-12-01 say about Sodium 140 mmol/L?";
  await sendQuestion(page, question);
  const citation = page.locator("article.medical-chat-message.assistant").last()
    .getByRole("button", { name: /S\d+ · synthetic-deletion-lab\.pdf/ });
  await expect(citation).toBeVisible();
  await citation.click();
  const viewer = page.getByRole("dialog", { name: "synthetic-deletion-lab.pdf" });
  await expect(viewer).toBeVisible();
  await expect(viewer.getByTitle("Original document: synthetic-deletion-lab.pdf")).toBeVisible();
  await viewer.getByRole("button", { name: "Close original document" }).click();
  const identity = await page.evaluate(async (base) => {
    const runtime = await fetch(`${base}/api/runtime`).then((response) => response.json()) as { runtime_id: string };
    const headers = { "X-DocuMind-Runtime-ID": runtime.runtime_id };
    const response = await fetch(`${base}/api/medical/documents/workspace`, { credentials: "include", headers });
    const body = await response.json() as { documents: Array<{ document_id: string; record_id: string; original_filename: string }> };
    const source = body.documents.find((item) => item.original_filename === "synthetic-deletion-lab.pdf");
    if (!source) throw new Error("Synthetic deletion source is missing.");
    return source;
  }, apiUrl);
  await expect.poll(async () => page.evaluate(async ({ base, recordId }) => {
    const runtime = await fetch(`${base}/api/runtime`).then((response) => response.json()) as { runtime_id: string };
    const response = await fetch(`${base}/api/medical/chat/conversations?record_id=${encodeURIComponent(recordId)}`, {
      credentials: "include", headers: { "X-DocuMind-Runtime-ID": runtime.runtime_id },
    });
    const body = await response.json() as { conversations: Array<{ conversation_id: string }> };
    return body.conversations.length;
  }, { base: apiUrl, recordId: identity.record_id })).toBeGreaterThan(0);

  const injected = await page.request.post(`${providerUrl}/fail-next-medical-projection-cleanup`);
  expect(injected.ok()).toBeTruthy();
  await page.getByRole("link", { name: "Documents" }).click();
  page.once("dialog", (dialog) => void dialog.accept());
  await page.getByRole("button", { name: "Delete synthetic-deletion-lab.pdf" }).click();
  await expect(page.locator(".medical-feedback[role='status']")).toContainText("Deletion of synthetic-deletion-lab.pdf is pending");
  const row = page.locator(".medical-library-row").filter({ hasText: "synthetic-deletion-lab.pdf" });
  await expect(row).toContainText("Deletion pending");
  await expect(row.getByRole("button", { name: "Retry deletion cleanup synthetic-deletion-lab.pdf" })).toBeVisible();

  await page.getByRole("link", { name: "Ask AI" }).click();
  await expect(page.getByRole("navigation", { name: "Conversation history" })).toBeVisible();
  await page.getByRole("navigation", { name: "Conversation history" }).getByRole("button").first().click();
  await expect(page.locator(".medical-chat-citation-unavailable")).toContainText("source no longer available");

  await page.getByRole("link", { name: "Documents" }).click();
  page.once("dialog", (dialog) => void dialog.accept());
  await row.getByRole("button", { name: "Retry deletion cleanup synthetic-deletion-lab.pdf" }).click();
  await expect(page.locator(".medical-library-row").filter({ hasText: "synthetic-deletion-lab.pdf" })).toHaveCount(0);
  const projection = await page.evaluate(async ({ base, control, recordId }) => {
    const runtime = await fetch(`${base}/api/runtime`).then((response) => response.json()) as { runtime_id: string };
    const headers = { "X-DocuMind-Runtime-ID": runtime.runtime_id };
    const response = await fetch(`${control}/medical-projection?record_id=${encodeURIComponent(recordId)}`, { credentials: "include", headers });
    return await response.json() as { sources: Array<{ document_id: string }>; projections: Array<{ document_id: string }> };
  }, { base: apiUrl, control: providerUrl, recordId: identity.record_id });
  expect(projection.sources.some((source) => source.document_id === identity.document_id)).toBe(false);
  expect(projection.projections.some((item) => item.document_id === identity.document_id)).toBe(false);
});

test("Medical SSE answer, citations, collection boundaries, refresh persistence, and owner isolation", async ({ page, browser }) => {
  test.setTimeout(300_000);
  const errors: string[] = [];
  page.on("pageerror", (error) => errors.push(error.message));
  page.on("console", (message) => { if (message.type() === "error") errors.push(message.text()); });
  const runtime = await page.request.get(`${apiUrl}/api/runtime`);
  expect(await runtime.json()).toMatchObject({ environment: "testing", isolated: true, rag_enabled: true });

  await register(page);
  await openMedical(page);
  await page.getByRole("button", { name: "Create synthetic record" }).click();
  await uploadPdf(page, "synthetic-lab-a.pdf");
  const projection = await page.evaluate(async ({ base, control }) => {
    const runtime = await fetch(`${base}/api/runtime`).then((response) => response.json()) as { runtime_id: string };
    const headers = { "X-DocuMind-Runtime-ID": runtime.runtime_id };
    const records = await fetch(`${base}/api/medical/laboratory/records`, { credentials: "include", headers })
      .then((response) => response.json()) as { records: Array<{ record_id: string; document_count: number }> };
    const record = records.records.find((item) => item.document_count > 0)!;
    const details = await fetch(`${control}/medical-projection?record_id=${record.record_id}`, { credentials: "include", headers })
      .then((response) => response.json()) as { sources: Array<{ processing_status: string; sqlite_index_status: string }>; projections: Array<{ status: string; ready: boolean }> };
    return { sources: details.sources.map((item) => [item.processing_status, item.sqlite_index_status]),
      projections: details.projections.map((item) => [item.status, item.ready]) };
  }, { base: apiUrl, control: providerUrl });
  expect(projection).toEqual({ sources: [["ready", "ready"]], projections: [["ready", true]] });
  await openMedical(page, "Ask AI");
  await expect(page.getByText("1 document is ready for questions.")).toBeVisible();
  // Include the fixture's dated analyte/value terms so its deterministic hash
  // embedding crosses the same evidence gate without weakening that gate.
  await sendQuestion(page, "What does the synthetic laboratory report dated 2026-12-01 say about Sodium 140 mmol/L?");
  const assistant = page.locator("article.medical-chat-message.assistant").last();
  await expect(assistant.getByRole("button", { name: /S1 · synthetic-lab-a\.pdf/ })).toBeVisible();
  const originalResponsePromise = page.waitForResponse((response) =>
    response.url().includes("/api/medical/documents/") && response.url().endsWith("/download"));
  await assistant.getByRole("button", { name: /S1 · synthetic-lab-a\.pdf/ }).click();
  const originalResponse = await originalResponsePromise;
  expect(originalResponse.status()).toBe(200);
  expect(originalResponse.headers()["content-type"]).toContain("application/pdf");
  expect((await originalResponse.body()).toString("latin1")).toContain("Sodium: 140 mmol/L");
  await expect(page.locator(".medical-document-viewer")).toBeVisible();
  await expect(page.getByTitle("Original document: synthetic-lab-a.pdf")).toBeVisible();
  await page.reload();
  await page.getByRole("link", { name: "Ask AI" }).click();
  await page.getByRole("navigation", { name: "Conversation history" }).getByRole("button").first().click();
  await expect(page.locator("article.medical-chat-message.assistant").last()).toContainText("Sodium is 140 mmol/L");

  const firstOwner = await page.evaluate(async (base) => {
    const runtime = await fetch(`${base}/api/runtime`).then((r) => r.json()) as { runtime_id: string };
    const headers = { "X-DocuMind-Runtime-ID": runtime.runtime_id };
    const [recordsResponse, docsResponse] = await Promise.all([
      fetch(`${base}/api/medical/laboratory/records`, { credentials: "include", headers }),
      fetch(`${base}/api/medical/documents/workspace`, { credentials: "include", headers }),
    ]);
    const records = await recordsResponse.json() as { records: Array<{ record_id: string; document_count: number }> };
    const docs = await docsResponse.json() as { documents: Array<{ document_id: string; record_id: string }> };
    const record = records.records.find((item) => item.document_count > 0)!;
    const conversationsResponse = await fetch(`${base}/api/medical/chat/conversations?record_id=${record.record_id}`, { credentials: "include", headers });
    const conversations = await conversationsResponse.json() as { conversations: Array<{ conversation_id: string }> };
    return { recordId: record.record_id, documentId: docs.documents.find((item) => item.record_id === record.record_id)!.document_id,
      conversationId: conversations.conversations[0].conversation_id };
  }, apiUrl);

  await page.getByRole("link", { name: "Documents" }).click();
  await page.getByRole("button", { name: "Create new collection" }).click();
  await page.getByText("Other empty collections (1)", { exact: true }).click();
  await page.getByRole("group", { name: "Choose an empty document collection" }).getByRole("button").first().click();
  await uploadPdf(page, "synthetic-lab-b.pdf", 2, labText.replace("2026-12-01", "2026-12-02"));
  const collectionIndexes = await page.evaluate(async ({ base, firstRecordId }) => {
    const runtime = await fetch(`${base}/api/runtime`).then((response) => response.json()) as { runtime_id: string };
    const headers = { "X-DocuMind-Runtime-ID": runtime.runtime_id };
    const [recordsResponse, documentsResponse] = await Promise.all([
      fetch(`${base}/api/medical/laboratory/records`, { credentials: "include", headers }),
      fetch(`${base}/api/medical/documents/workspace`, { credentials: "include", headers }),
    ]);
    const records = await recordsResponse.json() as { records: Array<{ record_id: string; document_count: number }> };
    const documents = await documentsResponse.json() as { documents: Array<{ record_id: string; original_filename: string }> };
    const populatedRecordIds = records.records.filter((record) => record.document_count > 0).map((record) => record.record_id);
    const secondRecordId = documents.documents.find((document) => document.original_filename === "synthetic-lab-b.pdf")?.record_id;
    return {
      first: populatedRecordIds.indexOf(firstRecordId),
      second: secondRecordId ? populatedRecordIds.indexOf(secondRecordId) : -1,
      populatedRecordIds,
    };
  }, { base: apiUrl, firstRecordId: firstOwner.recordId });
  expect(collectionIndexes.first).toBeGreaterThanOrEqual(0);
  expect(collectionIndexes.second).toBeGreaterThanOrEqual(0);
  expect(collectionIndexes.second).not.toBe(collectionIndexes.first);
  await page.getByRole("link", { name: "Ask AI" }).click();
  const collections = page.locator(".medical-chat-records button");
  await expect(collections).toHaveCount(2);
  await collections.nth(collectionIndexes.second).click();
  await expect(page.locator(".medical-chat-message.assistant")).toHaveCount(0);
  await sendQuestion(page, "What does the synthetic laboratory report dated 2026-12-02 say about Sodium 140 mmol/L?");
  await collections.nth(collectionIndexes.first).click();
  await page.getByRole("navigation", { name: "Conversation history" }).getByRole("button").first().click();
  await expect(page.locator("article.medical-chat-message.assistant").last()).toContainText("Sodium is 140 mmol/L");

  const context = await browser.newContext({ storageState: { cookies: [], origins: [] } });
  const other = await context.newPage();
  await register(other);
  const foreign = await other.evaluate(async ({ base, recordId, documentId, conversationId }) => {
    const runtime = await fetch(`${base}/api/runtime`).then((r) => r.json()) as { runtime_id: string };
    const headers = { "X-DocuMind-Runtime-ID": runtime.runtime_id };
    const [record, document, conversation] = await Promise.all([
      fetch(`${base}/api/medical/records/${recordId}/understanding`, { credentials: "include", headers }),
      fetch(`${base}/api/medical/documents/${documentId}`, { credentials: "include", headers }),
      fetch(`${base}/api/medical/chat/conversations/${conversationId}?record_id=${recordId}`, { credentials: "include", headers }),
    ]);
    return [record.status, document.status, conversation.status];
  }, { base: apiUrl, ...firstOwner });
  expect(foreign).toEqual([404, 404, 404]);
  await context.close();
  expect(errors).toEqual([]);
});

test("Stop and actual page disconnect interrupt generation, preserve turns, and release capacity", async ({ page, context }) => {
  test.setTimeout(300_000);
  await register(page);
  await openMedical(page);
  await page.getByRole("button", { name: "Create synthetic record" }).click();
  await uploadPdf(page, "synthetic-cancel-lab.pdf");
  await openMedical(page, "Ask AI");
  const groundedQuestion = "What does the synthetic laboratory report dated 2026-12-01 say about Sodium 140 mmol/L?";
  await sendQuestion(page, groundedQuestion);
  const completedUserTurns = await page.locator("article.medical-chat-message.user").count();

  const beforeStop = await providerStats();
  await controlProvider(3500);
  await page.locator("#medical-question").fill(groundedQuestion);
  await page.getByRole("button", { name: "Send question" }).click();
  await page.getByRole("button", { name: "Stop" }).waitFor({ state: "visible" });
  await page.getByRole("button", { name: "Stop" }).click();
  await expect(page.getByRole("status").filter({ hasText: "Stopped. No incomplete Medical conversation turn was saved" })).toBeVisible();
  await expect(page.locator("#medical-question")).toHaveValue(groundedQuestion);
  await expect(page.locator("article.medical-chat-message.user")).toHaveCount(completedUserTurns);
  await expect.poll(async () => (await providerStats()).chat_interrupted).toBeGreaterThan(0);
  await expect.poll(async () => (await providerStats()).quota_finalized.cancelled ?? 0)
    .toBeGreaterThan(beforeStop.quota_finalized.cancelled ?? 0);
  await waitForExecutionResourcesReleased();

  const before = await providerStats();
  await controlProvider(3500);
  await page.locator("#medical-question").fill(groundedQuestion);
  await page.getByRole("button", { name: "Send question" }).click();
  await waitForProviderActive();
  await page.close();
  await expect.poll(async () => (await providerStats()).chat_interrupted).toBeGreaterThan(before.chat_interrupted);
  await expect.poll(async () => (await providerStats()).quota_finalized.cancelled ?? 0)
    .toBeGreaterThan(before.quota_finalized.cancelled ?? 0);
  await waitForExecutionResourcesReleased();

  const reopened = await context.newPage();
  await reopened.goto("/");
  await openMedical(reopened, "Ask AI");
  await reopened.getByRole("navigation", { name: "Conversation history" }).getByRole("button").first().click();
  await expect(reopened.locator("article.medical-chat-message.user")).toHaveCount(completedUserTurns);
  await sendQuestion(reopened, groundedQuestion);
});

test("Medical cancellation is owner- and domain-scoped for active executions", async ({ page, browser }) => {
  test.setTimeout(240_000);
  await register(page);
  await openMedical(page);
  await page.getByRole("button", { name: "Create synthetic record" }).click();
  await uploadPdf(page, "synthetic-scope-lab.pdf");
  const identity = await page.evaluate(async (base) => {
    const runtime = await fetch(`${base}/api/runtime`).then((r) => r.json()) as { runtime_id: string };
    const headers = { "X-DocuMind-Runtime-ID": runtime.runtime_id };
    const response = await fetch(`${base}/api/medical/laboratory/records`, { credentials: "include", headers });
    return (await response.json() as { records: Array<{ record_id: string; document_count: number }> }).records.find((item) => item.document_count > 0)!.record_id;
  }, apiUrl);
  const started = async (domain: "medical" | "general") => page.evaluate(async ({ base, provider, recordId, domain }) => {
    await fetch(`${provider}/control`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ delay_ms: 3500 }) });
    const runtime = await fetch(`${base}/api/runtime`).then((r) => r.json()) as { runtime_id: string };
    const session = await fetch(`${base}/api/auth/session`, { credentials: "include", headers: { "X-DocuMind-Runtime-ID": runtime.runtime_id } }).then((r) => r.json()) as { csrf_token: string };
    const controller = new AbortController();
    const path = domain === "medical" ? "/api/medical/chat/stream" : "/api/chat";
    const payload = domain === "medical" ? { record_id: recordId,
      question: "What does the synthetic laboratory report dated 2026-12-01 say about Sodium 140 mmol/L?" }
      : { messages: [{ role: "user", content: "Controlled synthetic general question." }], stream: true };
    const response = await fetch(`${base}${path}`, { method: "POST", credentials: "include", signal: controller.signal,
      headers: { "Content-Type": "application/json", "X-DocuMind-Runtime-ID": runtime.runtime_id, "X-DocuMind-CSRF": session.csrf_token },
      body: JSON.stringify(payload) });
    if (!response.ok || !response.body) throw new Error(`synthetic stream setup failed: ${response.status}`);
    const reader = response.body.getReader();
    let resolveStarted!: (value: string) => void;
    const started = new Promise<string>((resolve) => { resolveStarted = resolve; });
    const pending = { controller, reader, task: Promise.resolve() };
    (window as Window & { __testPending?: typeof pending }).__testPending = pending;
    pending.task = (async () => {
      const decoder = new TextDecoder();
      let buffer = "";
      while (true) {
        const chunk = await reader.read();
        if (chunk.done) return;
        buffer += decoder.decode(chunk.value, { stream: true });
        const boundary = buffer.indexOf("\n\n");
        if (boundary < 0) continue;
        const block = buffer.slice(0, boundary);
        buffer = buffer.slice(boundary + 2);
        const data = block.split("\n").find((line) => line.startsWith("data: "))?.slice(6);
        if (data) {
          const event = JSON.parse(data) as { request_id?: string };
          if (event.request_id) resolveStarted(event.request_id);
        }
      }
    })().catch(() => undefined);
    return await started;
  }, { base: apiUrl, provider: providerUrl, recordId: identity, domain });

  const foreignContext = await browser.newContext({ storageState: { cookies: [], origins: [] } });
  const foreignPage = await foreignContext.newPage();
  await register(foreignPage);
  const beforeMedicalCancellation = await providerStats();
  const medicalId = await started("medical");
  await waitForProviderActive();
  const foreignStatus = await foreignPage.evaluate(async ({ base, requestId }) => {
    const runtime = await fetch(`${base}/api/runtime`).then((r) => r.json()) as { runtime_id: string };
    const session = await fetch(`${base}/api/auth/session`, { credentials: "include", headers: { "X-DocuMind-Runtime-ID": runtime.runtime_id } }).then((r) => r.json()) as { csrf_token: string };
    return (await fetch(`${base}/api/medical/executions/${requestId}/cancel`, { method: "POST", credentials: "include",
      headers: { "X-DocuMind-Runtime-ID": runtime.runtime_id, "X-DocuMind-CSRF": session.csrf_token } })).status;
  }, { base: apiUrl, requestId: medicalId });
  expect(foreignStatus).toBe(404);
  expect((await providerStats()).active_streams).toBe(1);
  await page.evaluate(() => (window as Window & { __testPending?: { controller: AbortController } }).__testPending?.controller.abort());
  await expect.poll(async () => (await providerStats()).chat_interrupted).toBeGreaterThan(beforeMedicalCancellation.chat_interrupted);
  await expect.poll(async () => (await providerStats()).quota_finalized.cancelled ?? 0)
    .toBeGreaterThan(beforeMedicalCancellation.quota_finalized.cancelled ?? 0);

  const beforeGeneralCancellation = await providerStats();
  const generalId = await started("general");
  const domainStatus = await page.evaluate(async ({ base, requestId }) => {
    const runtime = await fetch(`${base}/api/runtime`).then((r) => r.json()) as { runtime_id: string };
    const session = await fetch(`${base}/api/auth/session`, { credentials: "include", headers: { "X-DocuMind-Runtime-ID": runtime.runtime_id } }).then((r) => r.json()) as { csrf_token: string };
    return (await fetch(`${base}/api/medical/executions/${requestId}/cancel`, { method: "POST", credentials: "include",
      headers: { "X-DocuMind-Runtime-ID": runtime.runtime_id, "X-DocuMind-CSRF": session.csrf_token } })).status;
  }, { base: apiUrl, requestId: generalId });
  expect(domainStatus).toBe(404);
  expect((await providerStats()).active_streams).toBe(1);
  const ownerCancel = await page.evaluate(async ({ base, requestId }) => {
    const runtime = await fetch(`${base}/api/runtime`).then((r) => r.json()) as { runtime_id: string };
    const session = await fetch(`${base}/api/auth/session`, { credentials: "include", headers: { "X-DocuMind-Runtime-ID": runtime.runtime_id } }).then((r) => r.json()) as { csrf_token: string };
    return (await fetch(`${base}/api/executions/${requestId}/cancel`, { method: "POST", credentials: "include",
      headers: { "X-DocuMind-Runtime-ID": runtime.runtime_id, "X-DocuMind-CSRF": session.csrf_token } })).status;
  }, { base: apiUrl, requestId: generalId });
  expect(ownerCancel).toBe(204);
  await expect.poll(async () => (await providerStats()).chat_interrupted).toBeGreaterThan(beforeGeneralCancellation.chat_interrupted);
  await expect.poll(async () => (await providerStats()).quota_finalized.cancelled ?? 0)
    .toBeGreaterThan(beforeGeneralCancellation.quota_finalized.cancelled ?? 0);
  await foreignContext.close();
});

test("missing terminal event stays uncertain and never auto-retries", async ({ page }) => {
  test.setTimeout(240_000);
  await register(page);
  await openMedical(page);
  await page.getByRole("button", { name: "Create synthetic record" }).click();
  await uploadPdf(page, "synthetic-uncertain-lab.pdf");
  await openMedical(page, "Ask AI");
  let interrupted = false;
  await page.route("**/api/medical/chat/stream", async (route) => {
    const response = await route.fetch();
    const text = await response.text();
    const blocks = text.split(/\r?\n\r?\n/).filter((block) => !/^event: completed\r?\n/m.test(block));
    interrupted = true;
    await route.fulfill({ response, body: blocks.join("\n\n"), headers: { ...response.headers(), "content-length": String(Buffer.byteLength(blocks.join("\n\n"))) } });
  });
  const question = "Keep my draft when the terminal event is missing.";
  await page.locator("#medical-question").fill(question);
  await page.getByRole("button", { name: "Send question" }).click();
  await expect(page.getByRole("button", { name: "Enable retry (may duplicate an answer)" })).toBeVisible();
  await expect(page.getByText(/answer outcome is uncertain/i)).toBeVisible();
  await expect(page.locator("#medical-question")).toHaveValue(question);
  expect(interrupted).toBe(true);
  const before = await providerStats();
  expect(await providerStats()).toMatchObject({ chat_started: before.chat_started, chat_completed: before.chat_completed });
  await page.getByRole("button", { name: "Enable retry (may duplicate an answer)" }).click();
  await expect(page.locator("#medical-question")).toHaveValue(question);
  expect(await providerStats()).toMatchObject({ chat_started: before.chat_started, chat_completed: before.chat_completed });
});
