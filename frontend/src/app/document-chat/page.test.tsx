import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import DocumentChatPage from "./page";
import { SessionProvider } from "@/lib/session-context";

vi.mock("@/lib/conversations-api", () => ({ conversationsApi: { list: async () => ({ items: [], total: 0 }), save: async () => ({}), remove: async () => undefined, recordUsage: async () => undefined, import: async () => ({ imported: 0, already_imported: false }) } }));

afterEach(() => { cleanup(); vi.restoreAllMocks(); });

const doc = { id: "a".repeat(32), original_filename: "synthetic-fixture.txt", file_type: "txt", file_size: 200, processing_status: "ready", extraction_status: "ready", summary_status: "not_started", page_count: null, extracted_char_count: 150, chunk_count: 1, uploaded_at: "2026-01-01", extraction_warnings: [] };

describe("Document Chat source picker", () => {
  it("submits Enter in Standard and Agentic RAG after request initiation, keeping Shift+Enter multiline", async () => {
    const calls: Array<{ body: Record<string, unknown>; method: string }> = [];
    const telemetry = { strategy: "hybrid", query_embedding_duration_ms: 1, database_retrieval_duration_ms: 2, candidate_chunk_count: 1, selected_chunk_count: 1, context_assembly_duration_ms: 1, estimated_context_tokens: 80, prompt_tokens: 30, generated_tokens: 6, time_to_first_token_ms: 2, tokens_per_second: 50, total_request_duration_ms: 4 };
    const answer = { answer: "Synthetic grounded answer [S1].", citations: [], insufficient_evidence: false, citation_ids_validated: true, claim_support_semantically_verified: false, retrieval: { query: "question", document_ids: [doc.id], strategy: "hybrid", results: [], candidates: [], telemetry, score_note: "Synthetic fixture." }, telemetry };
    vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input); const method = init?.method ?? "GET";
      if (url.endsWith("/api/runtime")) return Response.json({ environment: "testing", isolated: true, rag_enabled: true, runtime_id: "unit-test" });
      if (url.endsWith("/api/documents?limit=100")) return Response.json({ documents: [doc], total: 1 });
      if (url.endsWith("/api/rag/status")) return Response.json({ available: true, embedding_model: "nomic-embed-text:latest" });
      if (url.endsWith("/api/health")) return Response.json({ context_length: 4096, max_output_tokens: 1024 });
      if (url.endsWith(`/api/rag/documents/${doc.id}/index`)) return Response.json({ document_id: doc.id, status: "ready", progress: 100, indexed_at: null, chunk_count: 1, error_code: null, job_id: null });
      if (url.endsWith("/api/rag/chat")) {
        const body = JSON.parse(String(init?.body)) as Record<string, unknown>;
        calls.push({ body, method });
        const encoder = new TextEncoder();
        const stream = new ReadableStream({ start(controller) { controller.enqueue(encoder.encode(`event: delta\ndata: ${JSON.stringify({ text: answer.answer })}\n\n`)); controller.enqueue(encoder.encode(`event: completed\ndata: ${JSON.stringify({ answer, request_id: "synthetic-unit" })}\n\n`)); controller.close(); } });
        return new Response(stream, { status: 200, headers: { "Content-Type": "text/event-stream" } });
      }
      throw new Error(`Unexpected test request ${method} ${url}`);
    }));
    render(<SessionProvider><DocumentChatPage /></SessionProvider>);
    fireEvent.click(screen.getByRole("tab", { name: "Open Sources panel" }));
    await screen.findByText(/Ready · 1 passages/);
    fireEvent.click(screen.getByRole("checkbox", { name: /synthetic-fixture\.txt/ }));
    const composer = screen.getByRole("textbox", { name: "Ask your documents" });
    fireEvent.change(composer, { target: { value: "First synthetic question" } });
    fireEvent.keyDown(composer, { key: "Enter", code: "Enter", shiftKey: true });
    expect(calls).toHaveLength(0);
    fireEvent.keyDown(composer, { key: "Enter", code: "Enter" });
    await screen.findByText("Synthetic grounded answer [S1].");
    await waitFor(() => expect(calls).toHaveLength(1));
    await waitFor(() => expect(screen.getByLabelText("Answer style")).toBeEnabled());
    expect(calls[0].body).toMatchObject({ mode: "auto", document_ids: [doc.id] });
    fireEvent.change(screen.getByLabelText("Answer style"), { target: { value: "agentic" } });
    fireEvent.change(composer, { target: { value: "Second synthetic question" } });
    fireEvent.keyDown(composer, { key: "Enter", code: "Enter" });
    await waitFor(() => expect(calls).toHaveLength(2));
    await waitFor(() => expect(screen.getByLabelText("Answer style")).toBeEnabled());
    expect(calls[1].body).toMatchObject({ mode: "agentic", document_ids: [doc.id] });
  });

  it("auto-selects a composer upload only after indexing is ready and preserves the draft", async () => {
    const calls: Array<{ url: string; method: string }> = [];
    vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input); const method = init?.method ?? "GET"; calls.push({ url, method });
      if (url.endsWith("/api/runtime")) return Response.json({ environment: "testing", isolated: true, rag_enabled: true, runtime_id: "unit-test" });
      if (url.endsWith("/api/documents?limit=100")) return Response.json({ documents: [doc], total: 1 });
      if (url.endsWith("/api/documents/upload") && method === "POST") return Response.json({ documents: [{ ...doc, processing_status: "preparing" }], issues: [] });
      if (url.endsWith("/api/rag/status")) return Response.json({ available: true, embedding_model: "nomic-embed-text:latest" });
      if (url.endsWith("/api/health")) return Response.json({ context_length: 4096, max_output_tokens: 1024 });
      if (url.endsWith(`/api/rag/documents/${doc.id}/index`)) return Response.json({ document_id: doc.id, status: "ready", progress: 100, indexed_at: null, chunk_count: 1, error_code: null, job_id: null });
      if (url.endsWith("/api/rag/search")) return Response.json({ query: "review window", document_ids: [doc.id], strategy: "hybrid", results: [], candidates: [], telemetry: { strategy: "hybrid", query_embedding_duration_ms: 1, database_retrieval_duration_ms: 2, candidate_chunk_count: 0, selected_chunk_count: 0, context_assembly_duration_ms: null, estimated_context_tokens: null, prompt_tokens: null, generated_tokens: null, time_to_first_token_ms: null, tokens_per_second: null, total_request_duration_ms: 3 }, score_note: "Scores rank results; they are not calibrated confidence probabilities." });
      throw new Error(`Unexpected test request ${method} ${url}`);
    }));
    render(<SessionProvider><DocumentChatPage /></SessionProvider>);
    fireEvent.click(screen.getByRole("tab", { name: "Open Sources panel" }));
    await screen.findByText("synthetic-fixture.txt");
    fireEvent.change(screen.getByRole("textbox", { name: "Ask your documents" }), { target: { value: "What is the review window?" } });
    fireEvent.change(screen.getByLabelText("Upload documents"), { target: { files: [new File(["Invented local UI fixture."], "synthetic-fixture.txt", { type: "text/plain" })] } });
    await waitFor(() => expect(calls.some((call) => call.url.endsWith("/api/documents/upload"))).toBe(true));
    await waitFor(() => expect(screen.getByRole("button", { name: "Send question" })).toBeEnabled(), { timeout: 7000 });
    expect(calls.some((call) => call.url.includes(`/api/rag/documents/${doc.id}/index`) && call.method === "POST")).toBe(false);
    expect(screen.getByRole("textbox", { name: "Ask your documents" })).toHaveValue("What is the review window?");
    expect(screen.getByRole("checkbox", { name: /synthetic-fixture\.txt/ })).toBeChecked();
    fireEvent.click(screen.getByRole("tab", { name: "Open Technical details panel" }));
    fireEvent.click(screen.getByRole("button", { name: /Preview sources/ }));
    await waitFor(() => expect(calls.some((call) => call.url.endsWith("/api/rag/search"))).toBe(true));
  });

  it("keeps source selection isolated when switching Document Chat conversations", async () => {
    vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith("/api/runtime")) return Response.json({ environment: "testing", isolated: true, rag_enabled: true, runtime_id: "unit-test" });
      if (url.endsWith("/api/documents?limit=100")) return Response.json({ documents: [doc], total: 1 });
      if (url.endsWith("/api/rag/status")) return Response.json({ available: true, embedding_model: "nomic-embed-text:latest" });
      if (url.endsWith("/api/health")) return Response.json({ context_length: 4096, max_output_tokens: 1024 });
      if (url.endsWith(`/api/rag/documents/${doc.id}/index`)) return Response.json({ document_id: doc.id, status: "ready", progress: 100, indexed_at: null, chunk_count: 1, error_code: null, job_id: null });
      throw new Error(`Unexpected test request ${url}`);
    }));
    render(<SessionProvider><DocumentChatPage /></SessionProvider>);
    fireEvent.click(screen.getByRole("tab", { name: "Open Sources panel" }));
    const source = await screen.findByRole("checkbox", { name: /synthetic-fixture\.txt/ });
    fireEvent.click(source);
    expect(source).toBeChecked();
    fireEvent.click(screen.getByRole("button", { name: "New chat" }));
    fireEvent.click(screen.getByRole("tab", { name: "Open Sources panel" }));
    expect(screen.getByRole("checkbox", { name: /synthetic-fixture\.txt/ })).not.toBeChecked();
    fireEvent.click(screen.getByRole("button", { name: "Open conversation 2: New conversation" }));
    fireEvent.click(screen.getByRole("tab", { name: "Open Sources panel" }));
    expect(screen.getByRole("checkbox", { name: /synthetic-fixture\.txt/ })).toBeChecked();
    fireEvent.click(screen.getByRole("button", { name: "Open conversation 1: New conversation" }));
    fireEvent.click(screen.getByRole("tab", { name: "Open Sources panel" }));
    expect(screen.getByRole("checkbox", { name: /synthetic-fixture\.txt/ })).not.toBeChecked();
  });
});
