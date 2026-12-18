import { expect, getSyntheticAuthHeaders, screenshotDirectory, test, waitForConversationReady } from "./test";
import type { Locator, Page } from "@playwright/test";
import { mkdir } from "node:fs/promises";
import { join } from "node:path";
import { randomUUID } from "node:crypto";

const metrics = { backend_inference_duration_ms: 18, end_to_end_request_duration_ms: 31, time_to_first_token_ms: 8, model_load_duration_ms: null, generated_tokens: 6, prompt_tokens: 9, tokens_per_second: 333 };

test("0. Local account UI supports registration, logout, sign-in, password visibility, and theme", async ({ browser }) => {
  const context = await browser.newContext({ storageState: { cookies: [], origins: [] } });
  const page = await context.newPage();
  try {
    await page.goto("/");
    await expect(page.getByRole("heading", { name: "Welcome back" })).toBeVisible();
    const output = screenshotDirectory("phase5_1", "authentication");
    await mkdir(output, { recursive: true });
    await page.screenshot({ path: join(output, "login-desktop.png"), fullPage: true });
    await page.getByRole("button", { name: "Switch to dark theme" }).click();
    await expect(page.locator("html")).toHaveAttribute("data-theme", "dark");
    await page.getByRole("button", { name: "Switch to light theme" }).click();
    await page.getByRole("button", { name: "Create an account" }).click();
    await expect(page.getByRole("heading", { name: "Create your account" })).toBeVisible();
    const username = `synthetic-${randomUUID().slice(0, 12)}`;
    await page.getByLabel("Username").fill(username);
    await page.locator("#auth-password").fill("synthetic-auth-password-123");
    await page.getByRole("button", { name: "Show password" }).click();
    await expect(page.locator("#auth-password")).toHaveAttribute("type", "text");
    await page.getByRole("button", { name: "Hide password" }).click();
    await page.getByRole("button", { name: "Create account" }).click();
    await expect(page.getByRole("heading", { name: "Welcome to DocuMind AI." })).toBeVisible();
    await page.locator(".account-menu summary").click();
    await page.getByRole("button", { name: "Sign out" }).click();
    await expect(page.getByRole("heading", { name: "Welcome back" })).toBeVisible();
    await page.getByLabel("Username").fill(username);
    await page.locator("#auth-password").fill("synthetic-auth-password-123");
    await page.getByRole("button", { name: "Sign in" }).click();
    await expect(page.getByRole("heading", { name: "Welcome to DocuMind AI." })).toBeVisible();
  } finally {
    await context.close();
  }
});

async function mockChat(page: Page, response = "A concise synthetic answer.", delay = 0) {
  await page.route("**/api/chat", async (route) => {
    if (delay) await new Promise((resolve) => setTimeout(resolve, delay));
    await route.fulfill({ status: 200, contentType: "text/event-stream", body: `event: started\ndata: {"request_id":"ui-redesign","model":"qwen3.5:9b"}\n\nevent: delta\ndata: ${JSON.stringify({ text: response })}\n\nevent: completed\ndata: ${JSON.stringify({ message: { role: "assistant", content: response }, metrics })}\n\n` });
  });
}

async function installSyntheticStreamingChat(page: Page, slowPrompt: string, longResponse: string) {
  await page.unroute("**/api/chat");
  await page.addInitScript(({ slowPrompt: selectedPrompt, longResponse: response, metrics: chatMetrics }) => {
    const originalFetch = window.fetch.bind(window);
    window.fetch = async (input, init) => {
      const url = input instanceof Request ? input.url : String(input);
      if (new URL(url, location.href).pathname.endsWith("/api/chat")) {
        const body = JSON.parse(String(init?.body ?? "{}")) as { messages?: { content: string }[] };
        const answer = body.messages?.at(-1)?.content === selectedPrompt ? response : "A quick synthetic answer.";
        const parts = answer === response ? Array.from({ length: 12 }, (_, index) => answer.slice(Math.floor(index * answer.length / 12), Math.floor((index + 1) * answer.length / 12))) : [answer];
        const encoder = new TextEncoder();
        const stream = new ReadableStream({ start(controller) {
          controller.enqueue(encoder.encode('event: started\ndata: {"request_id":"synthetic-stream","model":"qwen3.5:9b"}\n\n'));
          let index = 0;
          const push = () => {
            if (index < parts.length) {
              controller.enqueue(encoder.encode(`event: delta\ndata: ${JSON.stringify({ text: parts[index] })}\n\n`));
              index += 1;
              if (index < parts.length) { window.setTimeout(push, 160); return; }
            }
            controller.enqueue(encoder.encode(`event: completed\ndata: ${JSON.stringify({ message: { role: "assistant", content: answer }, metrics: chatMetrics })}\n\n`));
            controller.close();
          };
          window.setTimeout(push, 160);
        } });
        return new Response(stream, { status: 200, headers: { "Content-Type": "text/event-stream" } });
      }
      return originalFetch(input, init);
    };
  }, { slowPrompt, longResponse, metrics });
}

async function installSyntheticStreamingRag(page: Page, delay = 140) {
  await page.unroute("**/api/rag/chat");
  await page.addInitScript(({ documentId, source, ragTelemetry, chunkDelay }) => {
    const originalFetch = window.fetch.bind(window);
    window.fetch = async (input, init) => {
      const url = input instanceof Request ? input.url : String(input);
      if (new URL(url, location.href).pathname.endsWith("/api/rag/chat")) {
        const request = JSON.parse(String(init?.body ?? "{}")) as { question: string; mode: "auto" | "standard" | "agentic"; strategy: string };
        const observedModes = JSON.parse(window.sessionStorage.getItem("ui-test-answer-modes") ?? "[]") as string[];
        window.sessionStorage.setItem("ui-test-answer-modes", JSON.stringify([...observedModes, request.mode]));
        const executedMode = request.mode === "agentic" ? "agentic" : "standard";
        const answerText = `${request.mode === "agentic" ? "Agentic" : "Standard"} synthetic answer grounded in the selected source.\n\n${"Synthetic evidence line supports this local fixture. ".repeat(72)}\n\nSTREAM_END_MARKER [S1]`;
        const routingReason = request.mode === "auto" ? "straightforward_supported_question" : request.mode === "agentic" ? "manual_override_deep_analysis" : "manual_override_quick_answer";
        const modeTelemetry = { ...ragTelemetry, requested_mode: request.mode, routing_reason: routingReason, execution_mode: executedMode };
        const answer = { answer: answerText, citations: [{ citation_id: "S1", chunk_id: source.chunk_id, document_id: documentId, filename: source.filename, page_number: null, section_heading: null, source_label: source.source_label }], insufficient_evidence: false, citation_ids_validated: true, claim_support_semantically_verified: false, retrieval: { query: request.question, document_ids: [documentId], strategy: request.strategy, results: [source], candidates: [source], telemetry: modeTelemetry, score_note: "Synthetic streaming fixture." }, telemetry: { ...modeTelemetry, tool_call_count: request.mode === "agentic" ? 2 : 0, graph_step_count: request.mode === "agentic" ? 4 : 0 } };
        const parts = Array.from({ length: 12 }, (_, index) => answerText.slice(Math.floor(index * answerText.length / 12), Math.floor((index + 1) * answerText.length / 12)));
        const holdOpenUntilCancelled = request.question.startsWith("Cancel this synthetic Agentic RAG response");
        const encoder = new TextEncoder();
        const stream = new ReadableStream({ start(controller) {
          const signal = init?.signal;
          let timer: number | undefined;
          let cancelled = false;
          signal?.addEventListener("abort", () => {
            cancelled = true;
            if (timer !== undefined) window.clearTimeout(timer);
            controller.error(new DOMException("Aborted", "AbortError"));
          }, { once: true });
          controller.enqueue(encoder.encode(`event: activity\ndata: ${JSON.stringify({ node: "retrieval", status: "completed", detail: `Checked selected synthetic source for ${request.mode}.` })}\n\n`));
          controller.enqueue(encoder.encode(`event: activity\ndata: ${JSON.stringify({ node: "adaptive_routing", status: "completed", detail: `${request.mode === "auto" ? "Auto selected" : "Manual override selected"} ${routingReason.replaceAll("_", " ")}; using ${executedMode === "agentic" ? "Deep analysis" : "Quick answer"}.` })}\n\n`));
          let index = 0;
          const push = () => {
            if (cancelled) return;
            if (index < parts.length) {
              controller.enqueue(encoder.encode(`event: delta\ndata: ${JSON.stringify({ text: parts[index] })}\n\n`));
              index += 1;
              if (index < parts.length) { timer = window.setTimeout(push, chunkDelay); return; }
            }
            if (holdOpenUntilCancelled) {
              timer = window.setTimeout(push, chunkDelay);
              return;
            }
            controller.enqueue(encoder.encode(`event: completed\ndata: ${JSON.stringify({ answer, request_id: "synthetic-rag-stream" })}\n\n`));
            controller.close();
          };
          timer = window.setTimeout(push, chunkDelay);
        } });
        return new Response(stream, { status: 200, headers: { "Content-Type": "text/event-stream" } });
      }
      return originalFetch(input, init);
    };
  }, { documentId: docId, source: evidence, ragTelemetry: telemetry, chunkDelay: delay });
}

async function scrollUpAsUser(scrollArea: Locator, distance: number) {
  await scrollArea.evaluate((element, amount) => {
    element.dispatchEvent(new WheelEvent("wheel", { deltaY: -amount, bubbles: true }));
    element.scrollTop = Math.max(0, element.scrollTop - amount);
    element.dispatchEvent(new Event("scroll", { bubbles: true }));
  }, distance);
}

let docId = "a".repeat(32);
const evidence = { citation_id: "S1", chunk_id: "synthetic-ui-chunk-0000000000000000", document_id: docId, filename: "synthetic-fixture.txt", page_number: null, section_heading: null, source_label: "Section 1", content: "Synthetic policy: a review window of 14 days applies after delivery. This fixture is fabricated for user interface tests.", semantic_similarity: 0.81, cosine_distance: 0.19, keyword_score: 1, semantic_rank: 1, keyword_rank: 1, hybrid_rank: 1, included_in_context: true, exclusion_reason: null };
const telemetry = { strategy: "hybrid", query_embedding_duration_ms: 5, database_retrieval_duration_ms: 3, candidate_chunk_count: 1, selected_chunk_count: 1, context_assembly_duration_ms: 1, estimated_context_tokens: 190, prompt_tokens: 46, generated_tokens: 14, time_to_first_token_ms: 10, tokens_per_second: 55, total_request_duration_ms: 22, execution_mode: "standard" };
const retrieval = { query: "review window", document_ids: [docId], strategy: "hybrid", results: [evidence], candidates: [evidence], telemetry, score_note: "Synthetic scores rank results and are not certainty." };
const answer = { answer: "The review window is 14 days [S1].", citations: [{ citation_id: "S1", chunk_id: evidence.chunk_id, document_id: docId, filename: evidence.filename, page_number: null, section_heading: null, source_label: "Section 1" }], insufficient_evidence: false, citation_ids_validated: true, claim_support_semantically_verified: false, retrieval, telemetry };

async function mockDocuments(page: Page, options: { indexed?: boolean } = {}) {
  const apiBase = process.env.DOCUMIND_TEST_API_URL ?? "http://127.0.0.1:8002";
  const upload = await page.request.post(`${apiBase}/api/documents/upload`, {
    headers: await getSyntheticAuthHeaders(page.request),
    multipart: { files: { name: "synthetic-ui-fixture.txt", mimeType: "text/plain", buffer: Buffer.from("Synthetic user interface fixture; review window is fourteen days.", "utf8") } },
  });
  if (!upload.ok()) throw new Error("Could not create synthetic owned document fixture.");
  const uploaded = await upload.json() as { documents: { id: string }[] };
  docId = uploaded.documents[0].id;
  evidence.document_id = docId;
  retrieval.document_ids = [docId];
  retrieval.results[0].document_id = docId;
  retrieval.candidates[0].document_id = docId;
  answer.citations[0].document_id = docId;
  answer.retrieval.document_ids = [docId];
  const indexed = options.indexed ?? true;
  let indexing = false;
  await page.route("**/api/documents?limit=100", (route) => route.fulfill({ json: { documents: [{ id: docId, original_filename: "synthetic-fixture.txt", file_type: "txt", file_size: 160, processing_status: "ready", extraction_status: "ready", summary_status: "not_started", page_count: null, extracted_char_count: 120, chunk_count: 1, uploaded_at: "2026-12-07", extraction_warnings: [] }], total: 1 } }));
  await page.route("**/api/rag/status", (route) => route.fulfill({ json: { available: true, embedding_model: "nomic-embed-text:latest" } }));
  await page.route("**/api/health", (route) => route.fulfill({ json: { status: "ok", backend_available: true, ollama_available: true, configured_model: "qwen3.5:9b", model_available: true, version: "ui-test", context_length: 4096, max_output_tokens: 1024, system_prompt_estimated_tokens: 100 } }));
  await page.route(`**/api/rag/documents/${docId}/index`, (route) => route.fulfill({ json: { document_id: docId, status: indexed ? "ready" : indexing ? "indexing" : "not_indexed", progress: indexed ? 100 : indexing ? 42 : 0, indexed_at: null, chunk_count: indexed ? 1 : 0, error_code: null, job_id: "synthetic-index" } }));
  await page.route("**/api/rag/documents/*/index", async (route) => {
    if (route.request().method() === "POST") { indexing = true; await route.fulfill({ status: 202, json: { job_id: "synthetic-index", status: "queued" } }); return; }
    await route.fallback();
  });
  await page.route("**/api/rag/search", (route) => route.fulfill({ json: retrieval }));
  await page.route("**/api/rag/chat", async (route) => {
    const body = `event: activity\ndata: {"node":"retrieval","status":"completed","detail":"Checked the selected synthetic source."}\n\nevent: delta\ndata: ${JSON.stringify({ text: answer.answer })}\n\nevent: completed\ndata: ${JSON.stringify({ answer, request_id: "synthetic-ui" })}\n\n`;
    await route.fulfill({ status: 200, contentType: "text/event-stream", body });
  });
}

async function openSources(page: Page) {
  await page.getByRole("tab", { name: "Open Sources panel" }).click();
  await expect(page.getByRole("tabpanel", { name: "Open Sources panel" })).toBeVisible();
}

test("1. Home presents exactly four purpose-specific assistant worlds", async ({ page }) => {
  await page.goto("/");
  await expect(page.getByRole("heading", { name: "Welcome to DocuMind AI." })).toBeVisible();
  await expect(page.getByTestId("assistant-card")).toHaveCount(4);
  await expect(page.getByRole("link", { name: "Medical Assistant" })).toContainText("PREVIEW · NOT OPERATIONAL");
  await expect(page.getByRole("link", { name: "Finance Assistant" })).toContainText("PREVIEW · NOT OPERATIONAL");
  await expect(page.getByRole("link", { name: "Medical Assistant" })).toHaveAccessibleDescription(/Understand your medical information.*PREVIEW · NOT OPERATIONAL/);
  await expect(page.getByText("Medical Assistant and Finance Assistant are previews and do not process records.")).toBeVisible();
});

test("2. Each world opens from Home and offers a return path without cross-world navigation", async ({ page }) => {
  await page.goto("/");
  await page.getByRole("link", { name: "Medical Assistant" }).click();
  await expect(page.getByRole("heading", { name: "Medical Assistant" })).toBeVisible();
  await expect(page.locator(".preview-status")).toContainText("PREVIEW · NOT OPERATIONAL");
  for (const section of ["Medical chat · Preview", "My reports · Preview", "Lab results · Preview", "Health timeline · Preview", "Compare reports · Preview", "Appointment preparation · Preview"]) {
    await expect(page.getByRole("link", { name: section })).toBeVisible();
  }
  await expect(page.getByRole("textbox")).toHaveCount(0);
  await expect(page.locator('input[type="file"]')).toHaveCount(0);
  await expect(page.getByText("No sample results shown")).toBeVisible();
  await expect(page.getByText("Empty preview · no records stored")).toBeVisible();
  await expect(page.getByRole("link", { name: "Finance Assistant" })).toHaveCount(0);
  await page.getByRole("link", { name: "Back to Home" }).click();
  await page.getByRole("link", { name: "Finance Assistant" }).click();
  await expect(page.getByRole("heading", { name: "Finance Assistant" })).toBeVisible();
  await expect(page.getByText("UNDER DEVELOPMENT")).toBeVisible();
  await expect(page.getByText(/stores no financial data and displays no sample balances or calculations/)).toBeVisible();
  await expect(page.getByText("₹75,000")).toHaveCount(0);
  await expect(page.getByText("₹35,000")).toHaveCount(0);
  await expect(page.getByText("₹25,000")).toHaveCount(0);
  await page.getByRole("link", { name: "Back to Home" }).click();
  await page.getByRole("link", { name: "General Assistant" }).click(); await waitForConversationReady(page);
  await expect(page.getByRole("textbox", { name: "Message DocuMind AI" })).toBeVisible();
  await expect(page.getByRole("link", { name: "Document Chat" })).toHaveCount(0);
});

test("3. General Chat keeps its composer visible in the initial viewport", async ({ page }) => {
  await page.goto("/general"); await waitForConversationReady(page);
  // Backend history is intentionally persistent across page loads; start a
  // fresh conversation explicitly so this layout assertion stays independent
  // from any preceding synthetic persistence case in the same test runtime.
  await page.getByRole("button", { name: "New conversation" }).click();
  await expect(page.getByRole("heading", { name: "What can I help you with today?" })).toBeVisible();
  await expect(page.getByRole("textbox", { name: "Message DocuMind AI" })).toBeInViewport();
  await expect(page.locator(".telemetry-pills")).toHaveCount(0);
});

test("3b. General conversation history survives a browser refresh", async ({ page }) => {
  await page.addInitScript(() => {
    if (sessionStorage.getItem("documind-test-storage-reset")) return;
    localStorage.removeItem("documind-conversations-v1");
    sessionStorage.setItem("documind-test-storage-reset", "1");
  });
  await mockChat(page, "A synthetic answer restored after refresh.");
  await page.goto("/general"); await waitForConversationReady(page);
  await page.getByRole("button", { name: "New conversation" }).click();
  const composer = page.getByRole("textbox", { name: "Message DocuMind AI" });
  await composer.fill("Synthetic persistence question");
  await composer.press("Enter");
  await expect(page.getByText("A synthetic answer restored after refresh.")).toBeVisible();
  await expect.poll(async () => {
    const apiBase = process.env.DOCUMIND_TEST_API_URL ?? "http://127.0.0.1:8002";
    const response = await page.request.get(`${apiBase}/api/conversations?assistant=general&limit=100`, { headers: await getSyntheticAuthHeaders(page.request) });
    const payload = await response.json() as { items: { conversation: { nodes: Record<string, { content: string }> } }[] };
    return payload.items.some((item) => Object.values(item.conversation.nodes).some((node) => node.content.includes("Synthetic persistence question")));
  }).toBe(true);
  expect(await page.evaluate(() => localStorage.getItem("documind-conversations-v1"))).toBeNull();
  await page.reload();
  await expect(page.getByRole("navigation", { name: "Conversation history" })).toContainText("Synthetic persistence question");
  await expect(page.getByText("A synthetic answer restored after refresh.")).toBeVisible();
  await expect(composer).toBeInViewport();
});

test("3a. Empty Document Library explains automatic document preparation", async ({ page }) => {
  await page.route("**/api/documents?limit=100", (route) => route.fulfill({ json: { documents: [], total: 0 } }));
  await page.goto("/documents");
  await expect(page.getByText("No documents yet")).toBeVisible();
  await expect(page.getByText("Upload → Process → Prepare for chat → Ask")).toBeVisible();
  const upload = page.getByText("Upload your first document");
  await expect(upload).toBeVisible();
  const fileInput = upload.locator("input[type=file]");
  await expect(fileInput).toHaveAttribute("accept", ".pdf,.docx,.txt");
  await expect(fileInput).toHaveAttribute("multiple", "");
  await expect(page.getByText(/prepares it for chat automatically/)).toBeVisible();
});

test("4. General Chat contains message scrolling inside the workspace", async ({ page }) => {
  await page.goto("/general"); await waitForConversationReady(page);
  const dimensions = await page.evaluate(() => ({ body: document.documentElement.scrollHeight, viewport: innerHeight, workspace: document.querySelector(".workspace")!.clientHeight }));
  expect(dimensions.body).toBeLessThanOrEqual(dimensions.viewport + 1);
  expect(dimensions.workspace).toBe(dimensions.viewport);
});

test("5. Sidebar can collapse without obscuring the conversation", async ({ page }) => {
  await page.goto("/general"); await waitForConversationReady(page);
  const collapse = page.getByRole("button", { name: "Collapse sidebar" });
  await expect(collapse).toHaveAttribute("title", "Collapse sidebar");
  await expect(collapse).toHaveAttribute("aria-expanded", "true");
  await expect(page.getByRole("link", { name: "Back to Home" })).toBeVisible();
  await expect(page.getByRole("link", { name: "Back to Home" })).toHaveAttribute("href", "/");
  await collapse.focus();
  await expect(collapse).toBeFocused();
  await page.keyboard.press("Enter");
  await expect(page.locator(".sidebar")).toHaveClass(/collapsed/);
  await expect(page.getByRole("button", { name: "Expand sidebar" })).toHaveAttribute("aria-expanded", "false");
  await expect(page.getByRole("textbox", { name: "Message DocuMind AI" })).toBeVisible();
});

test("5a. The collapsed brand symbol expands all four assistant worlds without navigating", async ({ page }) => {
  for (const route of ["/general", "/document-chat", "/health", "/finance"]) {
    await page.goto(route);
    const brandLink = page.getByRole("link", { name: "DocuMind AI home" });
    await expect(brandLink).toContainText("DocuMind AI");
    const collapse = page.getByRole("button", { name: "Collapse sidebar" });
    await expect(collapse).toHaveAttribute("aria-expanded", "true");
    await expect(collapse).toHaveAttribute("aria-controls", "workspace-navigation");
    await collapse.click();

    const logo = page.getByRole("button", { name: "Expand sidebar" });
    await expect(logo).toHaveAttribute("title", "Expand sidebar");
    await expect(logo).toHaveAttribute("aria-expanded", "false");
    await expect(logo).toHaveAttribute("aria-controls", "workspace-navigation");
    await expect(logo.locator(".documind-logo.brand-icon")).toBeVisible();
    await expect(logo.locator(".logo-wordmark")).toHaveCount(0);
    await expect(page.locator(".sidebar-collapse")).toHaveCount(0);
    await expect.poll(() => page.locator(".app-sidebar").evaluate((element) => element.getBoundingClientRect().width)).toBeLessThanOrEqual(90);
    const horizontalOffset = await logo.evaluate((element) => {
      const button = element.getBoundingClientRect();
      const row = element.parentElement!.getBoundingClientRect();
      return Math.abs((button.left + button.width / 2) - (row.left + row.width / 2));
    });
    expect(horizontalOffset).toBeLessThanOrEqual(1);
    await expect(page.getByRole("link", { name: "Back to Home" })).toHaveAttribute("href", "/");
    expect(await page.evaluate(() => location.pathname)).toBe(route);

    await logo.click();
    expect(await page.evaluate(() => location.pathname)).toBe(route);
    await expect(page.getByRole("button", { name: "Collapse sidebar" })).toHaveAttribute("aria-expanded", "true");
    await expect(page.getByRole("link", { name: "DocuMind AI home" })).toContainText("DocuMind AI");
  }
});

test("5b. Keyboard expansion preserves focus, drafts, conversations, and composer visibility", async ({ page }) => {
  await mockChat(page, "A short synthetic reply.");
  await page.goto("/general"); await waitForConversationReady(page);
  const general = page.getByRole("textbox", { name: "Message DocuMind AI" });
  await general.fill("A synthetic question before collapsing");
  await general.press("Enter");
  await expect(page.getByText("A short synthetic reply.")).toBeVisible();
  await general.fill("Keep this general draft");
  const collapse = page.getByRole("button", { name: "Collapse sidebar" });
  await collapse.focus();
  await page.keyboard.press("Space");
  const expandLogo = page.getByRole("button", { name: "Expand sidebar" });
  await expect(expandLogo).toBeFocused();
  await expect(general).toBeInViewport();
  await expect(general).toHaveValue("Keep this general draft");
  await expect(page.getByTestId("message-assistant").filter({ hasText: "A short synthetic reply." })).toContainText("A short synthetic reply.");
  await page.keyboard.press("Enter");
  await expect(page.getByRole("button", { name: "Collapse sidebar" })).toBeFocused();
  await expect(general).toHaveValue("Keep this general draft");

  await page.goto("/document-chat"); await waitForConversationReady(page);
  const documentDraft = page.getByRole("textbox", { name: "Ask your documents" });
  await documentDraft.fill("Keep this document question draft");
  await page.getByRole("button", { name: "Collapse sidebar" }).click();
  await page.getByRole("button", { name: "Expand sidebar" }).click();
  await expect(documentDraft).toBeInViewport();
  await expect(documentDraft).toHaveValue("Keep this document question draft");
});

test("6. Mobile navigation is scoped to a world and restores focus on Escape", async ({ page }) => {
  test.setTimeout(30_000);
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto("/general"); await waitForConversationReady(page);
  await page.getByRole("button", { name: "Open navigation" }).click();
  await expect(page.getByRole("link", { name: "Document Chat" })).toHaveCount(0);
  await page.keyboard.press("Escape");
  await expect(page.locator(".app-sidebar")).not.toHaveClass(/mobile-open/);
  await expect(page.getByRole("button", { name: "Open navigation" })).toBeFocused();
});

test("7. Theme choice stays consistent when returning Home and entering another world", async ({ page }) => {
  await page.goto("/general"); await waitForConversationReady(page);
  await page.getByRole("button", { name: "Switch to dark theme" }).first().click();
  await expect(page.locator("html")).toHaveAttribute("data-theme", "dark");
  await page.getByRole("link", { name: "Back to Home" }).click();
  await page.getByRole("link", { name: "Document Assistant" }).click(); await waitForConversationReady(page);
  await expect(page.locator("html")).toHaveAttribute("data-theme", "dark");
  await page.getByRole("button", { name: "Switch to light theme" }).first().click();
  await expect(page.locator("html")).toHaveAttribute("data-theme", "light");
});

test("8. Enter submits while Shift+Enter adds a line", async ({ page }) => {
  await mockChat(page);
  await page.goto("/general"); await waitForConversationReady(page);
  const composer = page.getByRole("textbox", { name: "Message DocuMind AI" });
  await composer.fill("first line");
  await composer.press("Shift+Enter");
  await expect(composer).toHaveValue("first line\n");
  await composer.fill("Send this synthetic prompt");
  await composer.press("Enter");
  await expect(page.getByText("A concise synthetic answer.")).toBeVisible();
});

test("9. Long Markdown and code do not cause horizontal page overflow", async ({ page }) => {
  const long = `A synthetic response with a long word ${"unbrokensynthetictext".repeat(80)}\n\n\`\`\`text\n${"long-code-token".repeat(50)}\n\`\`\``;
  await mockChat(page, long);
  await page.goto("/general"); await waitForConversationReady(page);
  await page.getByRole("textbox", { name: "Message DocuMind AI" }).fill("Show a long safe code sample");
  await page.getByRole("textbox", { name: "Message DocuMind AI" }).press("Enter");
  await expect(page.locator(".code-card")).toBeVisible();
  const sizes = await page.evaluate(() => ({ page: document.documentElement.scrollWidth, viewport: innerWidth, code: document.querySelector(".code-card")!.getBoundingClientRect().width }));
  expect(sizes.page).toBeLessThanOrEqual(sizes.viewport);
  expect(sizes.code).toBeLessThan(sizes.viewport);
});

test("10. New streamed messages keep the transcript pinned to the latest turn", async ({ page }) => {
  await mockChat(page, "Pinned synthetic answer.");
  await page.goto("/general"); await waitForConversationReady(page);
  await page.getByRole("textbox", { name: "Message DocuMind AI" }).fill("Keep the latest turn in view");
  await page.getByRole("textbox", { name: "Message DocuMind AI" }).press("Enter");
  await expect(page.getByText("Pinned synthetic answer.")).toBeVisible();
  const pinned = await page.locator(".conversation-scroll").evaluate((el) => el.scrollHeight - el.scrollTop - el.clientHeight);
  expect(pinned).toBeLessThan(100);
});

test("10a. General streaming pauses for manual reading, jumps back, and follows the next turn", async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  const longAnswer = `Streaming synthetic answer.\n\n${"Generated fixture text remains visible while the response grows. ".repeat(75)}\n\nSTREAM_END_MARKER`;
  await installSyntheticStreamingChat(page, "Slow synthetic stream", longAnswer);
  await page.goto("/general"); await waitForConversationReady(page);
  const composer = page.getByRole("textbox", { name: "Message DocuMind AI" });
  const scrollArea = page.locator(".conversation-scroll");
  await composer.fill("Slow synthetic stream");
  await composer.press("Enter");
  await expect(composer).toBeFocused();
  await expect.poll(() => scrollArea.evaluate((element) => element.scrollHeight - element.clientHeight)).toBeGreaterThan(100);
  const bottomBeforeReading = await scrollArea.evaluate((element) => element.scrollTop);
  await scrollUpAsUser(scrollArea, 360);
  await expect.poll(() => scrollArea.evaluate((element) => element.scrollTop)).toBeLessThan(bottomBeforeReading - 80);
  const readingPosition = await scrollArea.evaluate((element) => element.scrollTop);
  await expect(page.getByText("STREAM_END_MARKER").last()).toBeVisible();
  await expect(page.getByRole("button", { name: "Jump to latest" })).toBeVisible();
  await expect.poll(() => scrollArea.evaluate((element, position) => Math.abs(element.scrollTop - position), readingPosition)).toBeLessThan(5);
  const screenshots = screenshotDirectory("phase5_1", "chat-composer-auto-follow");
  await mkdir(screenshots, { recursive: true });
  await page.screenshot({ path: join(screenshots, "general-paused-stream.png"), fullPage: true });
  await page.getByRole("button", { name: "Jump to latest" }).click();
  await expect.poll(() => scrollArea.evaluate((element) => element.scrollHeight - element.scrollTop - element.clientHeight)).toBeLessThan(5);
  await expect(page.getByRole("button", { name: "Jump to latest" })).toHaveCount(0);

  await scrollUpAsUser(scrollArea, 260);
  await expect(page.getByRole("button", { name: "Jump to latest" })).toBeVisible();
  await composer.fill("Follow-up synthetic question"); await composer.press("Enter");
  await expect(page.getByRole("button", { name: "Jump to latest" })).toHaveCount(0);
  await expect(page.getByText("A quick synthetic answer.")).toBeVisible();
  await expect.poll(() => scrollArea.evaluate((element) => element.scrollHeight - element.scrollTop - element.clientHeight)).toBeLessThan(5);
  await expect(composer).toBeInViewport();
});

test("10b. Standard and Agentic RAG stream, preserve manual reading, and restore following on send", async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await mockDocuments(page);
  await installSyntheticStreamingRag(page, 130);
  await page.goto("/document-chat"); await waitForConversationReady(page);
  await openSources(page);
  await page.getByRole("checkbox", { name: /synthetic-fixture\.txt/ }).check();
  const composer = page.getByRole("textbox", { name: "Ask your documents" });
  const scrollArea = page.locator(".rag-content-scroll");
  await composer.fill("Follow a synthetic standard answer"); await composer.press("Enter");
  await expect.poll(() => scrollArea.evaluate((element) => element.scrollHeight - element.clientHeight)).toBeGreaterThan(100);
  const bottomBeforeReading = await scrollArea.evaluate((element) => element.scrollTop);
  await scrollUpAsUser(scrollArea, 340);
  await expect.poll(() => scrollArea.evaluate((element) => element.scrollTop)).toBeLessThan(bottomBeforeReading - 80);
  const readingPosition = await scrollArea.evaluate((element) => element.scrollTop);
  await expect(page.getByText("STREAM_END_MARKER")).toBeVisible();
  await expect(page.getByRole("button", { name: "Jump to latest" })).toBeVisible();
  await expect.poll(() => scrollArea.evaluate((element, position) => Math.abs(element.scrollTop - position), readingPosition)).toBeLessThan(40);

  await page.getByRole("tab", { name: "Open Evidence panel" }).click();
  const panelPosition = await scrollArea.evaluate((element) => element.scrollTop);
  await page.getByRole("button", { name: "Close context panel" }).click();
  await expect.poll(() => scrollArea.evaluate((element, position) => Math.abs(element.scrollTop - position), panelPosition)).toBeLessThan(8);
  await page.getByRole("button", { name: "Jump to latest" }).click();
  await expect.poll(() => scrollArea.evaluate((element) => element.scrollHeight - element.scrollTop - element.clientHeight)).toBeLessThan(5);
  await expect(page.getByRole("button", { name: "Regenerate" }).last()).toBeVisible();

  await scrollUpAsUser(scrollArea, 260);
  await expect(page.getByRole("button", { name: "Jump to latest" })).toBeVisible();
  await page.getByLabel("Answer style", { exact: true }).selectOption("agentic");
  await composer.fill("Follow a synthetic agentic answer"); await composer.press("Enter");
  await expect(page.getByRole("button", { name: "Jump to latest" })).toHaveCount(0);
  await page.getByRole("tab", { name: "Open Agent Activity panel" }).click();
  await expect(page.getByText("Checked selected synthetic source for agentic.")).toBeVisible();
  await expect(page.getByRole("button", { name: "Regenerate" }).last()).toBeVisible();
  await expect.poll(() => scrollArea.evaluate((element) => element.scrollHeight - element.scrollTop - element.clientHeight)).toBeLessThan(5);
  await expect(composer).toBeInViewport();
  const screenshots = screenshotDirectory("phase5_1", "chat-composer-auto-follow");
  await mkdir(screenshots, { recursive: true });
  await page.screenshot({ path: join(screenshots, "rag-agentic-following.png"), fullPage: true });

  await scrollUpAsUser(scrollArea, 260);
  await expect(page.getByRole("button", { name: "Jump to latest" })).toBeVisible();
  await composer.fill("Cancel this synthetic Agentic RAG response"); await composer.press("Enter");
  await expect(page.getByRole("button", { name: "Jump to latest" })).toHaveCount(0);
  await page.getByRole("button", { name: "Stop" }).click();
  await expect(page.getByRole("status").filter({ hasText: "Generation stopped." })).toBeVisible();
  await expect.poll(() => scrollArea.evaluate((element) => element.scrollHeight - element.scrollTop - element.clientHeight)).toBeLessThan(5);
});

test("10c. Auto is the default answer style and preserves both manual overrides", async ({ page }) => {
  await mockDocuments(page);
  await installSyntheticStreamingRag(page, 10);
  // This case verifies the fresh-workspace default. A previous RAG workflow
  // may still have a synthetic backend snapshot settling, so clear this
  // disposable assistant history explicitly as well as its browser copy.
  const apiBase = process.env.DOCUMIND_TEST_API_URL ?? "http://127.0.0.1:8002";
  const headers = await getSyntheticAuthHeaders(page.request);
  const history = await page.request.get(`${apiBase}/api/conversations?assistant=document&limit=100`, { headers });
  expect(history.ok()).toBe(true);
  for (const item of (await history.json() as { items: { id: string }[] }).items) {
    const removed = await page.request.delete(`${apiBase}/api/conversations/document/${encodeURIComponent(item.id)}`, { headers });
    expect([204, 404]).toContain(removed.status());
  }
  await page.addInitScript(() => {
    localStorage.removeItem("documind-conversations-v1");
    localStorage.removeItem("documind-conversations-import-state-v1");
  });
  await page.goto("/document-chat"); await waitForConversationReady(page);
  const style = page.getByLabel("Answer style", { exact: true });
  await expect(style).toHaveValue("auto");
  await expect(style.locator("option")).toHaveText(["Auto", "Quick answer", "Deep analysis"]);
  await openSources(page);
  await page.getByRole("checkbox", { name: /synthetic-fixture\.txt/ }).check();
  const composer = page.getByRole("textbox", { name: "Ask your documents" });
  for (const [mode, question] of [["auto", "Auto synthetic query"], ["standard", "Quick synthetic query"], ["agentic", "Deep synthetic query"]]) {
    await style.selectOption(mode);
    await composer.fill(question);
    await composer.press("Enter");
    await expect(page.locator(".rag-turn.assistant").last()).toContainText("synthetic answer");
    await expect(page.getByRole("button", { name: "Regenerate" }).last()).toBeVisible();
  }
  expect(await page.evaluate(() => JSON.parse(window.sessionStorage.getItem("ui-test-answer-modes") ?? "[]"))).toEqual(["auto", "standard", "agentic"]);
  await page.getByRole("tab", { name: "Open Technical details panel" }).click();
  await expect(page.getByText("Deep analysis override · executed Deep analysis")).toBeVisible();
  const directory = screenshotDirectory("phase5_1", "adaptive-rag");
  await mkdir(directory, { recursive: true });
  await page.screenshot({ path: join(directory, "answer-style-auto-and-routing.png"), fullPage: true });
});

test("11. Manually scrolling up exposes a jump-to-latest control", async ({ page }) => {
  await mockChat(page, "Answer with enough content to produce several visible lines.\n\n" + "Synthetic scroll content. ".repeat(260));
  await page.goto("/general"); await waitForConversationReady(page);
  await page.getByRole("textbox", { name: "Message DocuMind AI" }).fill("Make a long response");
  await page.getByRole("textbox", { name: "Message DocuMind AI" }).press("Enter");
  await expect(page.locator(".message-row.assistant .assistant-markdown").last()).toContainText("Synthetic scroll content.");
  const scrollArea = page.locator(".conversation-scroll");
  await expect.poll(() => scrollArea.evaluate((el) => el.scrollHeight - el.clientHeight)).toBeGreaterThan(0);
  await expect(page.getByRole("button", { name: "Jump to latest" })).toHaveCount(0);
  await scrollUpAsUser(scrollArea, 500);
  await expect(page.getByRole("button", { name: "Jump to latest" })).toBeVisible();
  await page.getByRole("button", { name: "Jump to latest" }).click();
  await expect(page.getByRole("button", { name: "Jump to latest" })).toHaveCount(0);
});

test("12. Twenty alternating turns do not push the composer below the viewport", async ({ page }) => {
  await mockChat(page, "Short synthetic reply.");
  await page.goto("/general"); await waitForConversationReady(page);
  await page.getByRole("button", { name: "New conversation" }).click();
  const composer = page.getByRole("textbox", { name: "Message DocuMind AI" });
  for (let turn = 0; turn < 10; turn += 1) {
    await composer.fill(`Synthetic follow-up ${turn + 1}`);
    await composer.press("Enter");
    await expect(page.getByTestId("message-user")).toHaveCount(turn + 1);
    await expect(page.getByTestId("message-assistant")).toHaveCount(turn + 1);
    await expect(page.getByText("Short synthetic reply.").last()).toBeVisible();
    await expect(page.getByRole("button", { name: "Regenerate response" }).last()).toBeVisible();
  }
  expect(await page.getByTestId("message-user").count()).toBe(10);
  expect(await page.getByTestId("message-assistant").count()).toBe(10);
  await expect(composer).toBeInViewport();
});

test("13. Stop generation remains available while the stream is pending", async ({ page }) => {
  await mockChat(page, "Delayed response after cancellation.", 1200);
  await page.goto("/general"); await waitForConversationReady(page);
  await page.getByRole("textbox", { name: "Message DocuMind AI" }).fill("Stop this delayed synthetic response");
  await page.getByRole("textbox", { name: "Message DocuMind AI" }).press("Enter");
  await page.getByRole("button", { name: "Stop generation" }).click();
  await expect(page.getByText("Generation stopped")).toBeVisible();
});

test("14. Editing a user turn creates a sibling conversation branch", async ({ page }) => {
  await mockChat(page, "Branched synthetic answer.");
  await page.goto("/general"); await waitForConversationReady(page);
  await page.getByRole("button", { name: "New conversation" }).click();
  const input = page.getByRole("textbox", { name: "Message DocuMind AI" });
  await input.fill("Original synthetic question"); await input.press("Enter");
  await expect(page.getByText("Branched synthetic answer.")).toBeVisible();
  await page.getByRole("button", { name: "Edit and branch from this message" }).last().click();
  await page.getByRole("textbox", { name: "Edit message" }).fill("Edited synthetic question");
  await page.getByRole("button", { name: "Submit as new branch" }).click();
  await expect(page.getByLabel("Conversation branch")).toHaveText("2 / 2");
});

test("15. Artifact preview stays a text-only drawer and closes with Escape", async ({ page }) => {
  await mockChat(page, "```html\n<script>unsafe()</script>\n<p>safe preview text</p>\n```");
  await page.goto("/general"); await waitForConversationReady(page);
  await page.getByRole("textbox", { name: "Message DocuMind AI" }).fill("Create an example artifact");
  await page.getByRole("textbox", { name: "Message DocuMind AI" }).press("Enter");
  await page.getByRole("button", { name: "Open html in preview" }).click();
  await expect(page.getByTestId("artifact-preview")).toContainText("<script>");
  await expect(page.getByTestId("artifact-preview").locator("script")).toHaveCount(0);
  await page.keyboard.press("Escape");
  await expect(page.getByRole("dialog")).toHaveCount(0);
});

test("16. Document Chat keeps its composer in view with the source list open", async ({ page }) => {
  await mockDocuments(page);
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.goto("/document-chat"); await waitForConversationReady(page);
  await page.getByRole("button", { name: "New chat" }).click();
  await openSources(page);
  const composer = page.getByRole("textbox", { name: "Ask your documents" });
  const transcript = page.locator(".rag-content-scroll");
  await expect(composer).toBeInViewport();
  const overflow = await transcript.evaluate((el) => el.scrollHeight > el.clientHeight);
  expect(overflow).toBe(false);
  await transcript.evaluate((el) => { el.scrollTop = el.scrollHeight; });
  await expect(composer).toBeInViewport();
});

test("17. Source search announces an empty state when nothing matches", async ({ page }) => {
  await mockDocuments(page);
  await page.goto("/document-chat"); await waitForConversationReady(page);
  await openSources(page);
  await page.getByRole("textbox", { name: "Search documents" }).fill("no-such-synthetic-file");
  await expect(page.getByText(/No documents match/)).toBeVisible();
});

test("18. Evidence inspection opens without moving the fixed composer", async ({ page }) => {
  await mockDocuments(page);
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.goto("/document-chat"); await waitForConversationReady(page);
  await openSources(page);
  await page.getByRole("checkbox", { name: /synthetic-fixture.txt/ }).check();
  await page.getByRole("textbox", { name: "Ask your documents" }).fill("What is the review window?");
  await page.getByRole("tab", { name: "Open Technical details panel" }).click();
  await page.getByRole("button", { name: "Preview sources" }).click();
  const composer = page.getByRole("textbox", { name: "Ask your documents" });
  const before = await composer.boundingBox();
  await expect(page.getByRole("button", { name: /S1 · Used in answer/ })).toBeVisible();
  const after = await composer.boundingBox();
  expect(Math.abs((after?.y ?? 0) - (before?.y ?? 0))).toBeLessThan(6);
});

test("19. Agent activity disclosure can expand without covering the composer", async ({ page }) => {
  await mockDocuments(page);
  await page.goto("/document-chat"); await waitForConversationReady(page);
  await openSources(page);
  await page.getByLabel("Answer style", { exact: true }).selectOption("agentic");
  await page.getByRole("checkbox", { name: /synthetic-fixture.txt/ }).check();
  await page.getByRole("textbox", { name: "Ask your documents" }).fill("What is the review window?");
  await page.getByRole("button", { name: "Send question" }).click();
  await page.getByRole("tab", { name: "Open Agent Activity panel" }).click();
  await expect(page.getByText("Checked the selected synthetic source.")).toBeVisible();
  await page.getByRole("button", { name: "Switch to dark theme" }).first().click();
  await expect(page.getByRole("textbox", { name: "Ask your documents" })).toBeInViewport();
});

test("20. Retrieval evidence displays citation details in an accessible dialog", async ({ page }) => {
  await mockDocuments(page);
  await page.goto("/document-chat"); await waitForConversationReady(page);
  await page.getByRole("button", { name: "New chat" }).click();
  await openSources(page);
  await page.getByRole("checkbox", { name: /synthetic-fixture.txt/ }).check();
  await page.getByRole("textbox", { name: "Ask your documents" }).fill("What is the review window?");
  await page.getByRole("button", { name: "Send question" }).click();
  await expect(page.getByRole("button", { name: "[S1]" })).toBeVisible();
  await page.getByRole("button", { name: "[S1]" }).click();
  await expect(page.getByRole("dialog", { name: "Source passage" })).toContainText("14 days");
  await page.getByRole("button", { name: "Close passage" }).click();
});

test("21. Document Chat preserves its draft and source scope across Home", async ({ page }) => {
  await mockDocuments(page);
  await page.goto("/document-chat"); await waitForConversationReady(page);
  await openSources(page);
  await page.getByRole("checkbox", { name: /synthetic-fixture.txt/ }).check();
  const ask = page.getByRole("textbox", { name: "Ask your documents" });
  await ask.fill("Keep this synthetic draft");
  await page.getByRole("link", { name: "Back to Home" }).click();
  await page.getByRole("link", { name: "Document Assistant" }).click(); await waitForConversationReady(page);
  await openSources(page);
  await expect(page.getByRole("checkbox", { name: /synthetic-fixture.txt/ })).toBeChecked();
  await expect(page.getByRole("textbox", { name: "Ask your documents" })).toHaveValue("Keep this synthetic draft");
});

test("22. Mobile Document Chat exposes selectable sources and a usable composer", async ({ page }) => {
  test.setTimeout(30_000);
  await mockDocuments(page);
  await page.setViewportSize({ width: 375, height: 812 });
  await page.goto("/document-chat"); await waitForConversationReady(page);
  await openSources(page);
  const closeNavigation = page.getByRole("button", { name: "Close navigation" });
  const sidebarClasses = await page.locator(".app-sidebar").getAttribute("class");
  if (sidebarClasses?.includes("mobile-open")) await closeNavigation.click({ force: true });
  const source = page.getByRole("checkbox", { name: /synthetic-fixture.txt/ });
  await source.check({ timeout: 5_000 });
  await expect(source).toBeChecked({ timeout: 5_000 });
  const ask = page.getByRole("textbox", { name: "Ask your documents" });
  await ask.fill("Mobile synthetic question", { timeout: 5_000 });
  await expect(page.getByRole("button", { name: "Send question" })).toBeEnabled({ timeout: 5_000 });
  await expect(ask).toBeInViewport({ timeout: 5_000 });
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(375);
});

test("23. Library uses only Document Assistant navigation and shared theme controls", async ({ page }) => {
  await page.goto("/documents");
  await expect(page.getByRole("link", { name: "Document Library" })).toHaveAttribute("aria-current", "page");
  await expect(page.getByRole("link", { name: "General Assistant" })).toHaveCount(0);
  await expect(page.getByRole("button", { name: "Switch to dark theme" })).toBeVisible();
  await page.getByRole("button", { name: "Switch to dark theme" }).click();
  await expect(page.locator("html")).toHaveAttribute("data-theme", "dark");
});

test("24. Reported indexing progress remains readable without moving the composer", async ({ page }) => {
  await mockDocuments(page, { indexed: false });
  await page.goto("/document-chat"); await waitForConversationReady(page);
  await openSources(page);
  const source = page.getByRole("checkbox", { name: /synthetic-fixture.txt/ });
  await source.check();
  await page.getByRole("button", { name: "Prepare for chat" }).click();
  await expect(page.getByText(/Preparing this document for chat/)).toBeVisible();
  await expect(page.getByText("Preparing for chat · 42%", { exact: true })).toBeVisible();
  await expect(page.getByRole("textbox", { name: "Ask your documents" })).toBeInViewport();
});

test("25. Save screenshots for Home and all worlds in both themes", async ({ page }) => {
  const output = screenshotDirectory("phase5_1", "four-worlds");
  await mkdir(output, { recursive: true });
  await mockDocuments(page);
  for (const [path, name] of [["/", "home"], ["/general", "general-assistant"], ["/documents", "library"], ["/document-chat", "document-chat"], ["/health", "health-preview"], ["/finance", "finance-preview"]] as const) {
    await page.setViewportSize({ width: 1440, height: 900 });
    await page.goto(path);
    const themeButton = page.locator('button[aria-label^="Switch to"]:visible').first();
    await expect(themeButton).toBeVisible();
    await expect.poll(() => page.evaluate(() => {
      const dark = document.documentElement.dataset.theme === "dark";
      const expected = dark ? "Switch to light theme" : "Switch to dark theme";
      return Array.from(document.querySelectorAll<HTMLButtonElement>('button[aria-label^="Switch to"]'))
        .some((button) => button.getClientRects().length > 0 && button.getAttribute("aria-label") === expected);
    })).toBe(true);
    if (await page.locator("html").getAttribute("data-theme") !== "light") {
      await themeButton.click({ force: true });
      await expect(page.locator("html")).toHaveAttribute("data-theme", "light");
    }
    await page.screenshot({ path: join(output, `${name}-light.png`), fullPage: true });
    await themeButton.click({ force: true });
    await expect(page.locator("html")).toHaveAttribute("data-theme", "dark");
    await page.screenshot({ path: join(output, `${name}-dark.png`), fullPage: true });
  }
});

test("26. Home route aliases, history navigation, and previews produce no browser errors", async ({ page }) => {
  const errors: string[] = [];
  page.on("console", (message) => { if (message.type() === "error") errors.push(message.text()); });
  page.on("pageerror", (error) => errors.push(error.message));
  await mockDocuments(page);
  await page.goto("/");
  await expect(page.getByRole("heading", { name: "Welcome to DocuMind AI." })).toBeVisible();
  await page.goto("/general"); await waitForConversationReady(page);
  await page.goto("/document-assistant");
  await expect(page).toHaveURL(/\/document-chat$/);
  await page.goto("/documents");
  await expect(page.getByText("synthetic-fixture.txt", { exact: true })).toBeVisible();
  await page.goto("/document-chat"); await waitForConversationReady(page);
  await expect(page.getByRole("heading", { name: "What would you like to discover?" })).toBeVisible();
  await page.goto("/health");
  await page.goto("/finance");
  expect(errors).toEqual([]);
});

test("27. Health and Finance previews cannot collect sensitive records or submit fake analysis", async ({ page }) => {
  for (const path of ["/health", "/finance"]) {
    await page.goto(path);
    await expect(page.getByText("PREVIEW · NOT OPERATIONAL")).toBeVisible();
    await expect(page.locator('input[type="file"]')).toHaveCount(0);
    await expect(page.getByRole("textbox")).toHaveCount(0);
    await expect(page.getByRole("button", { name: /analy[sz]e|calculate|submit/i })).toHaveCount(0);
  }
});

test("28. Home, General, and preview routes fit the requested responsive viewport matrix", async ({ page }) => {
  await mockDocuments(page);
  const sizes = [[375, 667], [390, 844], [768, 1024], [1024, 768], [1280, 600], [1280, 720], [1280, 800], [1366, 768], [1440, 900], [1920, 1080]];
  for (const [width, height] of sizes) {
    await page.setViewportSize({ width, height });
    for (const path of ["/", "/general", "/document-chat", "/documents", "/health", "/finance"]) {
      await page.goto(path);
      if (path === "/") await expect(page.getByRole("heading", { name: "Welcome to DocuMind AI." })).toBeVisible();
      const overflow = await page.evaluate(() => document.documentElement.scrollWidth > innerWidth);
      expect(overflow, `${path} at ${width}x${height} should not overflow horizontally`).toBe(false);
      if (path === "/" && width >= 1024) {
        const layout = await page.evaluate(() => ({
          viewport: innerHeight,
          documentHeight: Math.max(document.documentElement.scrollHeight, document.body.scrollHeight),
          required: [".home-header", ".home-intro", ".world-grid", ".home-footer"].map((selector) => {
            const rect = document.querySelector(selector)!.getBoundingClientRect();
            return { top: rect.top, bottom: rect.bottom, left: rect.left, right: rect.right, height: rect.height };
          }),
          cards: [...document.querySelectorAll("[data-testid=assistant-card]")].map((element) => {
            const rect = element.getBoundingClientRect();
            return { top: rect.top, bottom: rect.bottom, left: rect.left, right: rect.right, width: rect.width, height: rect.height };
          }),
        }));
        expect(layout.documentHeight, `Home at ${width}x${height} should fit without page scrolling`).toBeLessThanOrEqual(layout.viewport + 1);
        expect(layout.cards, `Home cards at ${width}x${height} should fit on screen`).toHaveLength(4);
        for (const rect of [...layout.required, ...layout.cards]) {
          expect(rect.top, `element top at ${width}x${height}`).toBeGreaterThanOrEqual(0);
          expect(rect.bottom, `element bottom at ${width}x${height}`).toBeLessThanOrEqual(height + 1);
          expect(rect.left, `element left at ${width}x${height}`).toBeGreaterThanOrEqual(0);
          expect(rect.right, `element right at ${width}x${height}`).toBeLessThanOrEqual(width + 1);
          expect(rect.height, `element visible at ${width}x${height}`).toBeGreaterThan(0);
        }
      }
      if (path === "/general") await expect(page.getByRole("textbox", { name: "Message DocuMind AI" })).toBeInViewport();
      if (path === "/document-chat") await expect(page.getByRole("textbox", { name: "Ask your documents" })).toBeInViewport();
    }
  }
});

test("29. Capture the requested Phase 4.1 review states with synthetic content", async ({ page }) => {
  const output = screenshotDirectory("phase5_1", "four-worlds");
  await mkdir(output, { recursive: true });
  await mockDocuments(page);
  const capture = async (name: string, fullPage = false) => page.screenshot({ path: join(output, `${name}.png`), fullPage });

  await page.setViewportSize({ width: 1440, height: 900 });
  await page.goto("/"); await capture("home-desktop-light", true);
  await page.setViewportSize({ width: 390, height: 844 }); await page.goto("/"); await capture("home-mobile-light", true);

  await page.setViewportSize({ width: 1440, height: 900 });
  await mockChat(page, "This is a synthetic streamed answer for the Phase 4.1 review capture.", 1800);
  await page.goto("/general"); await waitForConversationReady(page); await capture("general-welcome", true);
  const generalInput = page.getByRole("textbox", { name: "Message DocuMind AI" });
  await generalInput.fill("Show a synthetic streaming state"); await generalInput.press("Enter");
  await expect(page.getByRole("button", { name: "Stop generation" })).toBeVisible(); await capture("general-streaming");
  await expect(page.getByText("This is a synthetic streamed answer for the Phase 4.1 review capture.")).toBeVisible(); await capture("general-conversation");
  await page.setViewportSize({ width: 390, height: 844 }); await page.goto("/general"); await waitForConversationReady(page); await capture("general-mobile", true);
  await page.setViewportSize({ width: 1440, height: 900 }); await page.goto("/general"); await waitForConversationReady(page);
  await page.getByRole("button", { name: "Collapse sidebar" }).click();
  await expect.poll(() => page.locator(".app-sidebar").evaluate((element) => element.getBoundingClientRect().width)).toBeLessThanOrEqual(90);
  await capture("workspace-sidebar-collapsed");

  await page.setViewportSize({ width: 1440, height: 900 }); await page.goto("/health"); await capture("health-overview", true);
  await page.locator("#reports").scrollIntoViewIfNeeded(); await capture("health-reports-preview");
  await page.locator("#timeline").scrollIntoViewIfNeeded(); await capture("health-timeline-preview");
  await page.setViewportSize({ width: 390, height: 844 }); await page.goto("/health"); await capture("health-mobile", true);

  await page.setViewportSize({ width: 1440, height: 900 }); await page.goto("/document-chat"); await waitForConversationReady(page); await capture("document-chat-welcome", true);
  await openSources(page); await capture("document-sources-panel");
  await page.getByRole("checkbox", { name: /synthetic-fixture.txt/ }).check();
  await page.getByRole("textbox", { name: "Ask your documents" }).fill("What is the synthetic review window?");
  await page.getByRole("tab", { name: "Open Technical details panel" }).click();
  await page.getByRole("button", { name: "Preview sources" }).click(); await expect(page.getByRole("button", { name: /S1 · Used in answer/ })).toBeVisible(); await capture("document-evidence-panel");
  await page.getByRole("tab", { name: "Open Agent Activity panel" }).click();
  await page.getByLabel("Answer style", { exact: true }).selectOption("agentic");
  await page.getByRole("textbox", { name: "Ask your documents" }).fill("What is the review window?");
  await page.getByRole("button", { name: "Send question" }).click();
  await expect(page.getByText("Checked the selected synthetic source.")).toBeVisible(); await capture("document-agent-activity-panel");
  await page.setViewportSize({ width: 390, height: 844 }); await page.goto("/document-chat"); await waitForConversationReady(page); await openSources(page); await capture("document-chat-mobile", true);

  await page.route("**/api/documents?limit=100", (route) => route.fulfill({ json: { documents: [], total: 0 } }));
  await page.setViewportSize({ width: 1440, height: 900 }); await page.goto("/documents"); await expect(page.getByText("No documents yet")).toBeVisible(); await capture("document-library-empty-upload", true); await capture("document-library", true);
  await page.setViewportSize({ width: 390, height: 844 }); await page.goto("/documents"); await capture("document-library-empty-upload-mobile", true); await capture("document-library-mobile", true);

  await page.setViewportSize({ width: 1440, height: 900 }); await page.goto("/finance"); await capture("finance-overview-preview", true);
  await page.locator("#loans").scrollIntoViewIfNeeded(); await capture("finance-loans-preview");
  await page.setViewportSize({ width: 390, height: 844 }); await page.goto("/finance"); await capture("finance-mobile", true);
});

test("30. General drafts survive returning Home and re-entering the same world", async ({ page }) => {
  await page.goto("/general"); await waitForConversationReady(page);
  const composer = page.getByRole("textbox", { name: "Message DocuMind AI" });
  await composer.fill("A safe synthetic draft that stays in General");
  await page.getByRole("link", { name: "Back to Home" }).click();
  await page.getByRole("link", { name: "General Assistant" }).click(); await waitForConversationReady(page);
  await expect(page.getByRole("textbox", { name: "Message DocuMind AI" })).toHaveValue("A safe synthetic draft that stays in General");
});

test("31. Mobile navigation traps focus and restores it after Escape", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto("/general"); await waitForConversationReady(page);
  const opener = page.getByRole("button", { name: "Open navigation" });
  await opener.click();
  await expect(page.getByRole("dialog", { name: "General Assistant navigation" })).toBeVisible();
  const first = page.getByRole("link", { name: "DocuMind AI home" });
  await expect(first).toBeFocused();
  await page.keyboard.press("Shift+Tab");
  await expect(page.getByRole("button", { name: "Switch to dark theme" })).toBeFocused();
  await page.keyboard.press("Tab");
  await expect(first).toBeFocused();
  await page.keyboard.press("Escape");
  await expect(opener).toBeFocused();
});

test("32. Document context tabs and mobile panel support keyboard dismissal", async ({ page }) => {
  await mockDocuments(page);
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto("/document-chat"); await waitForConversationReady(page);
  const sourcesTab = page.getByRole("tab", { name: "Open Sources panel" });
  await openSources(page);
  const close = page.getByRole("button", { name: "Close context panel" });
  await expect(close).toBeFocused();
  await page.keyboard.press("Shift+Tab");
  const panel = page.getByRole("tabpanel", { name: "Open Sources panel" });
  const lastFocusable = panel.locator("a[href],button:not([disabled]),input:not([disabled]),select:not([disabled])").last();
  await expect(lastFocusable).toBeFocused();
  await page.keyboard.press("Tab");
  await expect(close).toBeFocused();
  await page.keyboard.press("Escape");
  await expect(sourcesTab).toBeFocused();
  await expect(page.getByRole("tabpanel")).toHaveCount(0);
  await sourcesTab.press("ArrowRight");
  const activityTab = page.getByRole("tab", { name: "Open Agent Activity panel" });
  await expect(activityTab).toHaveAttribute("aria-selected", "true");
  await expect(page.getByRole("tabpanel", { name: "Open Agent Activity panel" })).toBeVisible();
  await expect(page.getByRole("button", { name: "Close context panel" })).toBeFocused();
  await page.keyboard.press("Escape");
  await expect(activityTab).toBeFocused();
});

test("33. Reduced-motion preference disables animated transitions", async ({ page }) => {
  await page.emulateMedia({ reducedMotion: "reduce" });
  await page.goto("/");
  const duration = await page.getByTestId("assistant-card").first().evaluate((element) => getComputedStyle(element).transitionDuration);
  expect(Number.parseFloat(duration)).toBeLessThan(0.001);
});

test("34. Home brand lockup shows one product name and all cards have accessible navigation names", async ({ page }) => {
  await page.route("**/api/health", (route) => route.fulfill({ json: { status: "ok", backend_available: true, ollama_available: true, configured_model: "qwen3.5:9b", model_available: true, version: "ui-test", context_length: 4096, max_output_tokens: 1024, system_prompt_estimated_tokens: 100 } }));
  await page.goto("/");
  const brand = page.getByRole("link", { name: "DocuMind AI Home" });
  await expect(brand).toBeVisible();
  await expect(brand.locator(".logo-lockup strong")).toHaveText("DocuMind AI");
  const brandText = await brand.innerText();
  expect(brandText.match(/DocuMind AI/g)).toHaveLength(1);
  await expect(page.getByRole("heading", { name: "One intelligent platform. Four specialized worlds." })).toBeVisible();
  await expect(page.getByRole("link", { name: "General Assistant" })).toBeVisible();
  await expect(page.getByRole("link", { name: "Medical Assistant" })).toContainText("PREVIEW · NOT OPERATIONAL");
  await expect(page.getByRole("link", { name: "Document Assistant" })).toBeVisible();
  await expect(page.getByRole("link", { name: "Finance Assistant" })).toContainText("PREVIEW · NOT OPERATIONAL");
  await page.goto("/settings");
  const settingsBrand = page.locator(".settings-header > a").first();
  await expect(settingsBrand).toBeVisible();
  expect((await settingsBrand.innerText()).match(/DocuMind AI/g)).toHaveLength(1);
  await page.goto("/");
  await expect(page.getByTestId("home-runtime-status")).toHaveAttribute("data-runtime-state", "online");
  await expect(page.getByTestId("home-runtime-status")).toContainText("qwen3.5:9b");
});

test("35. Home explains checking, offline, unavailable-model, and unavailable-backend states", async ({ page }) => {
  const online = { status: "ok", backend_available: true, ollama_available: true, configured_model: "qwen3.5:9b", model_available: true, version: "ui-test", context_length: 4096, max_output_tokens: 1024, system_prompt_estimated_tokens: 100 };
  let payload: typeof online = online;
  let abort = false;
  let releaseHealth!: () => void;
  let hold = true;
  const waitForHealth = new Promise<void>((resolve) => { releaseHealth = resolve; });
  await page.route("**/api/health", async (route) => {
    if (hold) await waitForHealth;
    if (abort) { await route.abort(); return; }
    await route.fulfill({ json: payload });
  });
  await page.goto("/");
  await expect(page.getByTestId("home-runtime-status")).toHaveAttribute("data-runtime-state", "checking");
  hold = false; releaseHealth();
  await expect(page.getByTestId("home-runtime-status")).toHaveAttribute("data-runtime-state", "online");

  payload = { ...online, ollama_available: false, model_available: false };
  await page.reload();
  await expect(page.getByTestId("home-runtime-status")).toHaveAttribute("data-runtime-state", "ollama-offline");
  await expect(page.getByTestId("home-runtime-status")).toContainText("Start the local Ollama service");

  payload = { ...online, model_available: false };
  await page.reload();
  await expect(page.getByTestId("home-runtime-status")).toHaveAttribute("data-runtime-state", "model-unavailable");
  await expect(page.getByTestId("home-runtime-status")).toContainText("qwen3.5:9b");

  payload = { ...online, backend_available: false, ollama_available: false, model_available: false };
  await page.reload();
  await expect(page.getByTestId("home-runtime-status")).toHaveAttribute("data-runtime-state", "backend-unavailable");
  await expect(page.getByTestId("home-runtime-status")).toContainText("Start the local DocuMind backend");

  abort = true;
  await page.reload();
  await expect(page.getByTestId("home-runtime-status")).toHaveAttribute("data-runtime-state", "backend-unavailable");
});

test("36. Capture matched before-and-after Home views in both themes", async ({ page }) => {
  const output = screenshotDirectory("phase5_1", "home-refinement");
  await mkdir(output, { recursive: true });
  await page.route("**/api/health", (route) => route.fulfill({ json: { status: "ok", backend_available: true, ollama_available: true, configured_model: "qwen3.5:9b", model_available: true, version: "ui-test", context_length: 4096, max_output_tokens: 1024, system_prompt_estimated_tokens: 100 } }));
  for (const [width, height] of [[1440, 900], [1280, 600]] as const) {
    await page.setViewportSize({ width, height });
    await page.goto("/");
    await expect(page.getByTestId("home-runtime-status")).toHaveAttribute("data-runtime-state", "online");
    await page.screenshot({ path: join(output, `home-${width}x${height}-light.png`), fullPage: true });
    await page.getByRole("button", { name: "Switch to dark theme" }).click();
    await expect(page.locator("html")).toHaveAttribute("data-theme", "dark");
    await expect(page.locator(".world-card").first()).toHaveCSS("background-color", "rgb(21, 33, 49)");
    await expect(page.locator(".world-card h3").first()).toHaveCSS("color", "rgb(236, 245, 247)");
    await page.screenshot({ path: join(output, `home-${width}x${height}-dark.png`), fullPage: true });
    await page.getByRole("button", { name: "Switch to light theme" }).click();
  }
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto("/");
  await page.screenshot({ path: join(output, "home-390x844-light.png"), fullPage: true });
});

test("37. Home stays reachable at a zoom-equivalent viewport and enlarged text size", async ({ page }) => {
  await page.setViewportSize({ width: 640, height: 450 });
  await page.goto("/");
  await expect(page.getByRole("heading", { name: "Welcome to DocuMind AI." })).toBeVisible();
  await expect(page.getByTestId("assistant-card")).toHaveCount(4);
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(640);
  for (const card of await page.getByTestId("assistant-card").all()) {
    await card.scrollIntoViewIfNeeded();
    await expect(card).toBeInViewport();
  }
  await page.locator(".home-footer").scrollIntoViewIfNeeded();
  await expect(page.locator(".home-footer")).toBeInViewport();

  await page.setViewportSize({ width: 1280, height: 600 });
  await page.goto("/");
  const selectors = [".logo-lockup strong", ".logo-lockup small", ".home-runtime-copy strong", ".home-runtime-copy small", ".home-eyebrow", ".home-intro h1", ".home-intro h2", ".home-intro p", ".world-state", ".world-card h3", ".world-card p", ".world-card-action", ".home-footer"];
  const rules = await page.evaluate((targets) => targets.flatMap((selector) => {
    const element = document.querySelector(selector);
    if (!element) return [];
    const size = Number.parseFloat(getComputedStyle(element).fontSize);
    return [`${selector}{font-size:${size * 1.5}px!important}`];
  }), selectors);
  await page.addStyleTag({ content: rules.length ? rules.join("\n") : ":root { font-size: 150% !important; }" });
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(1280);
  for (const card of await page.getByTestId("assistant-card").all()) {
    await card.scrollIntoViewIfNeeded();
    await expect(card).toBeInViewport();
    const bounds = await card.boundingBox();
    expect(bounds?.x).toBeGreaterThanOrEqual(0);
    expect((bounds?.x ?? 0) + (bounds?.width ?? 0)).toBeLessThanOrEqual(1280);
  }
  await page.locator(".home-footer").scrollIntoViewIfNeeded();
  await expect(page.locator(".home-footer")).toBeInViewport();
});
