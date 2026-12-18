import { expect, getSyntheticAuthHeaders, test, waitForConversationReady } from "./test";

test("local browser chat receives a real streamed Ollama answer", async ({ page }) => {
  const consoleErrors: string[] = [];
  page.on("console", (message) => { if (message.type() === "error") consoleErrors.push(message.text()); });
  page.on("pageerror", (error) => consoleErrors.push(error.message));
  await page.goto("/");
  await expect(page).toHaveTitle("DocuMind AI");
  expect((await page.request.get("/icon.svg")).ok()).toBeTruthy();
  expect((await page.request.get("/apple-touch-icon.svg")).ok()).toBeTruthy();
  await expect(page.getByText("Your knowledge. Your AI. Your privacy.")).toBeVisible();
  await expect(page.getByTestId("home-runtime-status")).toHaveAttribute("data-runtime-state", "online", { timeout: 20_000 });
  await page.getByRole("link", { name: "General Assistant" }).click();
  await waitForConversationReady(page);
  await page.getByRole("textbox", { name: "Message DocuMind AI" }).fill("Reply with exactly: local chat ready");
  await page.getByRole("textbox", { name: "Message DocuMind AI" }).press("Enter");
  await expect(page.getByText(/local chat ready/i).last()).toBeVisible({ timeout: 100_000 });
  await expect(page.locator(".message-row.assistant").last().getByRole("button", { name: "Regenerate response" })).toBeVisible({ timeout: 100_000 });
  await expect(page.getByRole("button", { name: "Stop generation" })).toHaveCount(0);
  await expect(page.locator(".telemetry-pills").last()).toContainText("tokens");
  await expect.poll(async () => {
    const apiBase = process.env.DOCUMIND_TEST_API_URL ?? "http://127.0.0.1:8002";
    const runtime = await page.request.get(`${apiBase}/api/runtime`);
    const runtimeId = (await runtime.json() as { runtime_id: string }).runtime_id;
    const history = await page.request.get(`${apiBase}/api/conversations?assistant=general&limit=100`, { headers: { "X-DocuMind-Runtime-ID": runtimeId } });
    const items = (await history.json() as { items: { status: string; conversation: { nodes: Record<string, { content: string; state?: string }> } }[] }).items;
    return items.find((item) => Object.values(item.conversation.nodes).some((node) => node.content === "local chat ready"))?.status;
  }).toBe("completed");
  console.log(`Measured local inference: ${await page.locator(".telemetry-pills").last().textContent()}`);
  expect(consoleErrors).toEqual([]);
});

test("General Assistant drafts, branches and artifacts survive workspace navigation and refresh", async ({ page }) => {
  const consoleErrors: string[] = [];
  page.on("console", (message) => { if (message.type() === "error") consoleErrors.push(message.text()); });
  page.on("pageerror", (error) => consoleErrors.push(error.message));
  const firstAnswer = "This session survived a route change.\n```text\nartifact kept in memory\n```";
  const branchAnswer = "The sibling response is saved.\n```text\nartifact kept in memory\n```";
  await page.addInitScript(({ first, branch }) => {
    const originalFetch = window.fetch.bind(window);
    let requestCount = 0;
    window.fetch = async (input, init) => {
      const url = input instanceof Request ? input.url : String(input);
      if (!new URL(url, location.href).pathname.endsWith("/api/chat")) return originalFetch(input, init);
      requestCount += 1;
      window.sessionStorage.setItem("e2e-chat-request-count", String(requestCount));
      const answer = requestCount === 1 ? first : branch;
      const metrics = { backend_inference_duration_ms: 40, end_to_end_request_duration_ms: 55, time_to_first_token_ms: 15, model_load_duration_ms: null, generated_tokens: 7, prompt_tokens: 5, tokens_per_second: 175 };
      const events = [
        `event: started\ndata: {"request_id":"session-test","model":"qwen3.5:9b"}\n\n`,
        `event: delta\ndata: ${JSON.stringify({ text: answer })}\n\n`,
        `event: completed\ndata: ${JSON.stringify({ message: { role: "assistant", content: answer }, metrics })}\n\n`,
      ];
      const encoder = new TextEncoder();
      const body = new ReadableStream<Uint8Array>({
        start(controller) {
          let index = 0;
          const push = () => {
            controller.enqueue(encoder.encode(events[index++]));
            if (index < events.length) window.setTimeout(push, 40);
            else controller.close();
          };
          window.setTimeout(push, 40);
        },
      });
      return new Response(body, { status: 200, headers: { "Content-Type": "text/event-stream" } });
    };
  }, { first: firstAnswer, branch: branchAnswer });

  await page.goto("/");
  await page.getByRole("link", { name: "General Assistant" }).click();
  await waitForConversationReady(page);
  const composer = page.getByRole("textbox", { name: "Message DocuMind AI" });
  await composer.fill("An unsent draft must survive navigation.");
  await page.getByRole("link", { name: "Back to Home" }).click();
  await page.getByRole("link", { name: "Document Assistant" }).click();
  await expect(page.getByRole("heading", { name: "Document Chat" })).toBeVisible();
  await page.getByRole("link", { name: "Back to Home" }).click();
  await page.getByRole("link", { name: "General Assistant" }).click();
  await expect(page.getByRole("textbox", { name: "Message DocuMind AI" })).toHaveValue("An unsent draft must survive navigation.");

  await composer.fill("Summarize this synthetic session state.");
  await composer.press("Enter");
  await expect(page.getByRole("button", { name: "Stop generation" })).toBeVisible();
  await expect(page.getByText("This session survived a route change.")).toBeVisible();
  await expect.poll(() => page.evaluate(() => window.sessionStorage.getItem("e2e-chat-request-count"))).toBe("1");
  await expect(page.getByText("7 tokens")).toBeVisible();
  const generalTextSizes = await page.evaluate(() => [
    getComputedStyle(document.querySelector(".telemetry-pill")!).fontSize,
    getComputedStyle(document.querySelector(".context-meter-label")!).fontSize,
    getComputedStyle(document.querySelector(".context-meter-count")!).fontSize,
  ].map((size) => Number.parseFloat(size)));
  expect(generalTextSizes.every((size) => size >= 11)).toBe(true);

  await page.getByRole("button", { name: "Edit and branch from this message" }).last().click();
  await page.getByRole("textbox", { name: "Edit message" }).fill("A sibling branch also survives.");
  await page.getByRole("button", { name: "Submit as new branch" }).click();
  await expect(page.getByLabel("Conversation branch")).toHaveText("2 / 2");
  await expect.poll(() => page.evaluate(() => window.sessionStorage.getItem("e2e-chat-request-count"))).toBe("2");
  await expect(page.getByText("The sibling response is saved.")).toBeVisible();
  await expect(page.locator(".message-row.assistant").filter({ hasText: "The sibling response is saved." }).locator(".telemetry-pills")).toBeVisible();
  await expect(page.locator(".message-row.assistant").last().getByRole("button", { name: "Regenerate response" })).toBeVisible();
  await expect.poll(async () => {
    const runtime = await page.request.get(`${process.env.DOCUMIND_TEST_API_URL ?? "http://127.0.0.1:8002"}/api/runtime`);
    const runtimeId = (await runtime.json() as { runtime_id: string }).runtime_id;
    const history = await page.request.get(`${process.env.DOCUMIND_TEST_API_URL ?? "http://127.0.0.1:8002"}/api/conversations?assistant=general&limit=100`, { headers: { "X-DocuMind-Runtime-ID": runtimeId } });
    const conversations = (await history.json() as { items: { status: string; conversation: { nodes: Record<string, { content: string }> } }[] }).items;
    return conversations.find((item) => Object.values(item.conversation.nodes).some((node) => node.content.includes("The sibling response is saved.")))?.status;
  }).toBe("completed");
  await expect(page.getByRole("button", { name: "Open text in preview" }).last()).toBeVisible();
  await page.getByRole("button", { name: "Open text in preview" }).last().click();
  await expect(page.getByTestId("artifact-preview")).toContainText("artifact kept in memory");
  await page.getByRole("button", { name: "Close artifact preview" }).click();

  await page.getByRole("link", { name: "Back to Home" }).click();
  await page.getByRole("link", { name: "Document Assistant" }).click();
  await page.getByRole("link", { name: "Back to Home" }).click();
  await page.getByRole("link", { name: "General Assistant" }).click();
  await expect(page.getByLabel("Conversation branch")).toHaveText("2 / 2");
  await expect(page.getByText("The sibling response is saved.")).toBeVisible();
  await expect(page.getByRole("button", { name: "Open text in preview" }).last()).toBeVisible();
  await page.getByRole("button", { name: "Open text in preview" }).last().click();
  await expect(page.getByTestId("artifact-preview")).toContainText("artifact kept in memory");
  await page.getByRole("button", { name: "Close artifact preview" }).click();
  await expect.poll(async () => {
    const apiBase = process.env.DOCUMIND_TEST_API_URL ?? "http://127.0.0.1:8002";
    const response = await page.request.get(`${apiBase}/api/conversations?assistant=general&limit=100`, { headers: await getSyntheticAuthHeaders(page.request) });
    const payload = await response.json() as { items: { conversation: { nodes: Record<string, { content: string }> } }[] };
    return payload.items.some((item) => Object.values(item.conversation.nodes).some((node) => node.content.includes("A sibling branch also survives.")));
  }).toBe(true);
  await page.reload();
  await waitForConversationReady(page);
  await expect(page.getByLabel("Conversation branch")).toHaveText("2 / 2");
  await expect(page.getByText("The sibling response is saved.")).toBeVisible();
  await expect(page.getByRole("button", { name: "Open text in preview" }).last()).toBeVisible();
  await expect.poll(() => page.evaluate(() => window.sessionStorage.getItem("e2e-chat-request-count"))).toBe("2");
  expect(consoleErrors).toEqual([]);
});

test("stop cancels the active local generation", async ({ page }) => {
  await page.goto("/");
  await expect(page.getByTestId("home-runtime-status")).toHaveAttribute("data-runtime-state", "online", { timeout: 20_000 });
  await page.getByRole("link", { name: "General Assistant" }).click();
  await waitForConversationReady(page);
  await page.getByRole("textbox", { name: "Message DocuMind AI" }).fill("Write a detailed 12 paragraph story about a lighthouse keeper discovering a hidden map.");
  await page.getByRole("textbox", { name: "Message DocuMind AI" }).press("Enter");
  await expect(page.locator(".message-row.assistant .assistant-markdown").last()).not.toBeEmpty({ timeout: 30_000 });
  await page.getByRole("button", { name: "Stop generation" }).click();
  await expect(page.getByText("Generation stopped")).toBeVisible();
});

test("sidebar navigation and responsive mobile menu work", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto("/general");
  await waitForConversationReady(page);
  await page.getByRole("button", { name: "Open navigation" }).click();
  await expect(page.getByRole("navigation", { name: "Conversation history" })).toBeVisible();
  await page.getByRole("button", { name: "Close navigation" }).click();
  await expect(page.getByRole("complementary", { name: "General Assistant navigation" })).toBeVisible();
});

test("artifact drawer previews generated code as non-executable text", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.route("**/api/chat", async (route) => {
    const text = "```python\nprint('preview safe')\n```";
    await route.fulfill({
      status: 200,
      contentType: "text/event-stream",
      body: `event: started\ndata: {"request_id":"playwright","model":"qwen3.5:9b"}\n\nevent: delta\ndata: ${JSON.stringify({ text })}\n\nevent: completed\ndata: ${JSON.stringify({ message: { role: "assistant", content: text }, metrics: { backend_inference_duration_ms: 10, end_to_end_request_duration_ms: 12, time_to_first_token_ms: 4, model_load_duration_ms: null, generated_tokens: 6, prompt_tokens: 3, tokens_per_second: 4 } })}\n\n`,
    });
  });
  await page.goto("/general");
  await waitForConversationReady(page);
  await page.getByRole("textbox", { name: "Message DocuMind AI" }).fill("Show code");
  await page.getByRole("textbox", { name: "Message DocuMind AI" }).press("Enter");
  await page.getByRole("button", { name: "Open python in preview" }).waitFor({ timeout: 100_000 });
  await page.getByRole("button", { name: "Open python in preview" }).click();
  await expect(page.getByRole("dialog", { name: "PYTHON artifact 1" })).toBeVisible();
  await expect(page.getByTestId("artifact-preview")).toContainText("print('preview safe')");
  await page.keyboard.press("Escape");
  await expect(page.getByRole("dialog")).toHaveCount(0);
});

test("Document Chat keeps selected scope and evidence on answer branches through refresh", async ({ page }) => {
  const apiBase = process.env.DOCUMIND_TEST_API_URL ?? "http://127.0.0.1:8002";
  const upload = await page.request.post(`${apiBase}/api/documents/upload`, {
    headers: await getSyntheticAuthHeaders(page.request),
    multipart: { files: { name: "synthetic-fixture.txt", mimeType: "text/plain", buffer: Buffer.from("Synthetic policy: the review window is 14 calendar days after delivery.", "utf8") } },
  });
  expect(upload.ok()).toBeTruthy();
  const uploaded = await upload.json() as { documents: { id: string }[] };
  const docId = uploaded.documents[0].id;
  const evidence = { citation_id: "S1", chunk_id: "synthetic-chunk-000000000000000000", document_id: docId, filename: "synthetic-fixture.txt", page_number: null, section_heading: null, source_label: "Section 1", content: "Synthetic policy: the review window is 14 calendar days after delivery.", semantic_similarity: 0.73, cosine_distance: 0.27, keyword_score: 1, semantic_rank: 1, keyword_rank: 1, hybrid_rank: 1, included_in_context: true, exclusion_reason: null };
  const metrics = { strategy: "hybrid", query_embedding_duration_ms: 8, database_retrieval_duration_ms: 4, candidate_chunk_count: 1, selected_chunk_count: 1, context_assembly_duration_ms: 1, estimated_context_tokens: 420, prompt_tokens: 90, generated_tokens: 10, time_to_first_token_ms: 40, tokens_per_second: 25, total_request_duration_ms: 80 };
  const retrieval = { query: "review window", document_ids: [docId], strategy: "hybrid", results: [evidence], candidates: [evidence], telemetry: metrics, score_note: "Scores rank results; they are not calibrated confidence probabilities." };
  const ragAnswer = { answer: "The review window is 14 calendar days [S1].", citations: [{ citation_id: "S1", chunk_id: evidence.chunk_id, document_id: docId, filename: evidence.filename, page_number: null, section_heading: null, source_label: "Section 1" }], insufficient_evidence: false, citation_ids_validated: true, claim_support_semantically_verified: false, retrieval, telemetry: metrics };
  let indexed = true;
  await page.route("**/api/documents?limit=100", (route) => route.fulfill({ json: { documents: [{ id: docId, original_filename: "synthetic-fixture.txt", file_type: "txt", file_size: 180, processing_status: "ready", extraction_status: "ready", summary_status: "not_started", page_count: null, extracted_char_count: 100, chunk_count: 1, uploaded_at: "2026-12-07", extraction_warnings: [] }], total: 1 } }));
  await page.route("**/api/rag/status", (route) => route.fulfill({ json: { available: true, embedding_model: "nomic-embed-text:latest" } }));
  await page.route("**/api/health", (route) => route.fulfill({ json: { status: "ok", backend_available: true, ollama_available: true, configured_model: "qwen3.5:9b", model_available: true, version: "0.1", context_length: 4096, max_output_tokens: 1024, system_prompt_estimated_tokens: 100 } }));
  await page.route(`**/api/rag/documents/${docId}/index`, (route) => route.fulfill({ json: { document_id: docId, status: indexed ? "ready" : "not_indexed", progress: indexed ? 100 : 0, indexed_at: null, chunk_count: indexed ? 1 : 0, error_code: null, job_id: null } }));
  await page.route("**/api/rag/documents/*/index", async (route) => { if (route.request().method() === "POST") { indexed = true; await route.fulfill({ status: 202, json: { job_id: "synthetic-index-job", status: "queued" } }); return; } await route.fallback(); });
  await page.route("**/api/rag/chat", async (route) => {
    await new Promise((resolve) => setTimeout(resolve, 500));
    await route.fulfill({ status: 200, contentType: "text/event-stream", body: `event: started\ndata: {"request_id":"synthetic","mode":"document_chat"}\n\nevent: delta\ndata: {"text":${JSON.stringify(ragAnswer.answer)}}\n\nevent: completed\ndata: ${JSON.stringify({ message: { role: "assistant", content: ragAnswer.answer }, answer: ragAnswer, request_id: "synthetic" })}\n\n` });
  });

  await page.goto("/document-chat");
  await waitForConversationReady(page);
  await page.getByRole("tab", { name: "Open Sources panel" }).click();
  await expect(page.getByText("synthetic-fixture.txt")).toBeVisible();
  await page.getByRole("checkbox").check();
  await expect(page.getByText(/synthetic-fixture\.txt.*Ready/)).toBeVisible({ timeout: 10_000 });
  await page.getByRole("textbox", { name: "Ask your documents" }).fill("What is the review window?");
  await page.getByRole("button", { name: "Send question" }).click();
  await expect(page.getByRole("button", { name: "Stop" })).toBeVisible();
  await expect(page.locator(".rag-turn.assistant p").last()).toContainText("The review window is 14 calendar days");
  await page.getByRole("link", { name: "Document Library" }).click();
  await expect(page.getByRole("heading", { name: "Document Library" })).toBeVisible();
  await page.getByRole("link", { name: "Document Chat" }).click();
  await expect(page.locator(".rag-turn.assistant p").last()).toContainText("The review window is 14 calendar days");
  await expect(page.getByText("Citation IDs validated against included evidence")).toBeVisible();
  await page.getByRole("button", { name: "[S1]" }).click();
  await expect(page.getByRole("dialog", { name: "Source passage" })).toContainText("14 calendar days");
  await page.getByRole("button", { name: "Close passage" }).click();
  await page.getByRole("button", { name: "Regenerate" }).click();
  await expect(page.getByRole("button", { name: "Previous branch" })).toBeEnabled();
  await page.getByRole("button", { name: "Previous branch" }).click();
  await expect(page.getByRole("button", { name: "[S1]" })).toBeVisible();
  await page.getByRole("tab", { name: "Open Technical details panel" }).click();
  await page.getByLabel("Question matching").selectOption("semantic");
  await page.getByLabel("Source passages").selectOption("2");
  await page.getByRole("textbox", { name: "Ask your documents" }).fill("A follow-up draft should survive route changes.");
  await expect(page.getByRole("link", { name: "Document Library" })).toBeVisible();
  await page.getByRole("link", { name: "Document Library" }).click();
  await page.getByRole("link", { name: "Document Chat" }).click();
  await page.getByRole("tab", { name: "Open Sources panel" }).click();
  await expect(page.getByRole("checkbox")).toBeChecked();
  await page.getByRole("tab", { name: "Open Technical details panel" }).click();
  await expect(page.getByLabel("Question matching")).toHaveValue("semantic");
  await expect(page.getByLabel("Source passages")).toHaveValue("2");
  await expect(page.getByRole("textbox", { name: "Ask your documents" })).toHaveValue("A follow-up draft should survive route changes.");
  await expect(page.getByRole("button", { name: "Next branch" })).toBeEnabled();
  const runtime = await page.request.get(`${apiBase}/api/runtime`);
  const runtimeHeaders = { "X-DocuMind-Runtime-ID": (await runtime.json() as { runtime_id: string }).runtime_id };
  await expect.poll(async () => {
    const response = await page.request.get(`${apiBase}/api/conversations?assistant=document&limit=100`, { headers: { ...runtimeHeaders, ...(await getSyntheticAuthHeaders(page.request)) } });
    const payload = await response.json() as { items: { selected_document_ids: string[]; preferences: Record<string, unknown>; draft: string; conversation: unknown }[] };
    const item = payload.items.find((candidate) => candidate.selected_document_ids.includes(docId));
    return item ? { selected: item.selected_document_ids.includes(docId), strategy: item.preferences.strategy, topK: item.preferences.topK,
      draft: item.draft, hasCitation: JSON.stringify(item.conversation).includes("citation_id"), hasBranch: JSON.stringify(item.conversation).includes("Next branch") } : null;
  }).toMatchObject({ selected: true, strategy: "semantic", topK: 2, draft: "A follow-up draft should survive route changes.", hasCitation: true });
  await page.reload();
  await waitForConversationReady(page);
  await page.getByRole("tab", { name: "Open Sources panel" }).click();
  await expect(page.getByRole("checkbox")).toBeChecked();
  await page.getByRole("tab", { name: "Open Technical details panel" }).click();
  await expect(page.getByLabel("Question matching")).toHaveValue("semantic");
  await expect(page.getByLabel("Source passages")).toHaveValue("2");
  await expect(page.getByRole("textbox", { name: "Ask your documents" })).toHaveValue("A follow-up draft should survive route changes.");
  await expect(page.getByRole("button", { name: "Next branch" })).toBeEnabled();
  await expect(page.getByRole("button", { name: "[S1]" })).toBeVisible();
});
