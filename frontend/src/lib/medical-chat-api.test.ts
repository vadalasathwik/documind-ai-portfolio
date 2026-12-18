import { beforeEach, describe, expect, it, vi } from "vitest";
import { runtimeFetch } from "@/lib/runtime-api";
import { cancelMedicalExecution, streamMedicalChat } from "@/lib/medical-chat-api";

vi.mock("@/lib/runtime-api", () => ({ runtimeFetch: vi.fn() }));

function sse(...events: Array<[string, Record<string, unknown>]>): Response {
  const body = events.map(([name, data]) => `event: ${name}\ndata: ${JSON.stringify(data)}\n\n`).join("");
  return new Response(body, { headers: { "Content-Type": "text/event-stream" } });
}

function chunkedSse(chunks: string[]): Response {
  const encoder = new TextEncoder();
  return new Response(new ReadableStream<Uint8Array>({
    start(controller) { for (const chunk of chunks) controller.enqueue(encoder.encode(chunk)); controller.close(); },
  }), { headers: { "Content-Type": "text/event-stream" } });
}

describe("Medical chat SSE contract", () => {
  const fetchMock = vi.mocked(runtimeFetch);
  const body = { question: "Synthetic question", record_id: "synthetic-record", conversation_id: null };
  const started = { request_id: "execution-1", conversation_id: "conversation-1", record_id: "synthetic-record", model: "synthetic-model" };

  beforeEach(() => fetchMock.mockReset());

  it("requires a matching server execution ID before accepting completion", async () => {
    fetchMock.mockResolvedValue(sse(
      ["started", started],
      ["delta", { text: "Synthetic answer" }],
      ["completed", { request_id: "execution-1", conversation_id: "conversation-1", record_id: "synthetic-record", answer: { answer: "Synthetic answer", citations: [], insufficient_evidence: false } }],
    ));
    const seen: string[] = [];
    const result = await streamMedicalChat(body, new AbortController().signal, (event) => seen.push(event.type));
    expect(result.type).toBe("completed");
    expect(seen).toEqual(["started", "delta", "completed"]);
    expect(fetchMock).toHaveBeenCalledWith("/api/medical/chat/stream", expect.objectContaining({
      method: "POST", body: JSON.stringify(body),
    }));
  });

  it("reports confirmed cancellation only from the terminal stream event", async () => {
    fetchMock.mockResolvedValue(sse(["started", started], ["cancelled", { request_id: "execution-1" }]));
    const result = await streamMedicalChat(body, new AbortController().signal, () => undefined);
    expect(result.type).toBe("cancelled");
  });

  it("marks malformed and incomplete streams as uncertain", async () => {
    fetchMock.mockResolvedValueOnce(new Response("event: started\ndata: {broken}\n\n"));
    await expect(streamMedicalChat(body, new AbortController().signal, () => undefined))
      .rejects.toMatchObject({ uncertain: true, code: "malformed_stream" });
    fetchMock.mockResolvedValueOnce(sse(["started", started], ["delta", { text: "partial" }]));
    await expect(streamMedicalChat(body, new AbortController().signal, () => undefined))
      .rejects.toMatchObject({ uncertain: true, code: "terminal_event_missing" });
  });

  it("decodes Unicode split across chunks and accepts multiple events in one chunk", async () => {
    const answer = "తెలుగు report 😀 supports the result";
    const frame = `event: started\ndata: ${JSON.stringify(started)}\n\nevent: delta\ndata: ${JSON.stringify({ text: answer })}\n\nevent: completed\ndata: ${JSON.stringify({
      request_id: "execution-1", conversation_id: "conversation-1", record_id: "synthetic-record",
      answer: { answer, citations: [], insufficient_evidence: false },
    })}\n\n`;
    const bytes = new TextEncoder().encode(frame);
    const split = bytes.findIndex((byte, index) => byte >= 0x80 && index + 1 < bytes.length) + 1;
    fetchMock.mockResolvedValue(new Response(new ReadableStream<Uint8Array>({
      start(controller) { controller.enqueue(bytes.slice(0, split)); controller.enqueue(bytes.slice(split, split + 19)); controller.enqueue(bytes.slice(split + 19)); controller.close(); },
    })));
    const seen: string[] = [];
    const result = await streamMedicalChat(body, new AbortController().signal, (event) => seen.push(event.type));
    expect(result.type).toBe("completed");
    if (result.type === "completed") expect(result.answer.answer).toBe(answer);
    expect(seen).toEqual(["started", "delta", "completed"]);
  });

  it("rejects mismatched execution or record identities before exposing the event", async () => {
    const seen: string[] = [];
    fetchMock.mockResolvedValueOnce(sse(["started", { ...started, record_id: "another-record" }]));
    await expect(streamMedicalChat(body, new AbortController().signal, (event) => seen.push(event.type)))
      .rejects.toMatchObject({ uncertain: true, code: "execution_identity_mismatch" });
    expect(seen).toEqual([]);

    fetchMock.mockResolvedValueOnce(sse(["started", started], ["completed", {
      request_id: "unexpected-execution", conversation_id: "conversation-1", record_id: "synthetic-record",
      answer: { answer: "must not render", citations: [], insufficient_evidence: false },
    }]));
    await expect(streamMedicalChat(body, new AbortController().signal, (event) => seen.push(event.type)))
      .rejects.toMatchObject({ uncertain: true, code: "execution_identity_mismatch" });
    expect(seen).toEqual(["started"]);

    fetchMock.mockResolvedValueOnce(sse(["started", started], ["completed", {
      request_id: "execution-1", conversation_id: "conversation-1", record_id: "another-record",
      answer: { answer: "must not render", citations: [], insufficient_evidence: false },
    }]));
    await expect(streamMedicalChat(body, new AbortController().signal, () => undefined))
      .rejects.toMatchObject({ uncertain: true, code: "execution_identity_mismatch" });

    const existingConversationBody = { ...body, conversation_id: "authorized-conversation" };
    fetchMock.mockResolvedValueOnce(sse(["started", { ...started, conversation_id: "different-conversation" }]));
    await expect(streamMedicalChat(existingConversationBody, new AbortController().signal, () => undefined))
      .rejects.toMatchObject({ uncertain: true, code: "execution_identity_mismatch" });
    fetchMock.mockResolvedValueOnce(sse(["started", started], ["completed", {
      request_id: "execution-1", conversation_id: "different-conversation", record_id: "synthetic-record",
      answer: { answer: "wrong conversation", citations: [], insufficient_evidence: false },
    }]));
    await expect(streamMedicalChat(body, new AbortController().signal, () => undefined))
      .rejects.toMatchObject({ uncertain: true, code: "execution_identity_mismatch" });
  });

  it("ignores unknown events, rejects malformed known frames, and preserves the first terminal", async () => {
    fetchMock.mockResolvedValueOnce(sse(
      ["unknown-event", { arbitrary: true }], ["started", started],
      ["completed", { request_id: "execution-1", conversation_id: "conversation-1", record_id: "synthetic-record", answer: { answer: "first", citations: [], insufficient_evidence: false } }],
      ["cancelled", { request_id: "execution-1" }],
    ));
    const result = await streamMedicalChat(body, new AbortController().signal, () => undefined);
    expect(result.type).toBe("completed");
    if (result.type === "completed") expect(result.answer.answer).toBe("first");

    fetchMock.mockResolvedValueOnce(new Response("event: started\ndata: {broken}\n\n"));
    await expect(streamMedicalChat(body, new AbortController().signal, () => undefined))
      .rejects.toMatchObject({ uncertain: true, code: "malformed_stream" });
  });

  it("treats interrupted streams and terminals without a start identity as uncertain", async () => {
    fetchMock.mockResolvedValueOnce(chunkedSse([`event: started\ndata: ${JSON.stringify(started)}\n\n`, "event: delta\ndata: {\"text\":\"partial\"}\n\n"]));
    await expect(streamMedicalChat(body, new AbortController().signal, () => undefined))
      .rejects.toMatchObject({ uncertain: true, code: "terminal_event_missing" });
    fetchMock.mockResolvedValueOnce(sse(["completed", {
      request_id: "execution-1", conversation_id: "conversation-1", record_id: "synthetic-record",
      answer: { answer: "unstarted", citations: [], insufficient_evidence: false },
    }]));
    await expect(streamMedicalChat(body, new AbortController().signal, () => undefined))
      .rejects.toMatchObject({ uncertain: true, code: "execution_identity_mismatch" });
  });

  it("keeps pre-stream HTTP validation failures definite", async () => {
    fetchMock.mockResolvedValue(Response.json({ error: { code: "invalid_request", message: "Question is invalid." } }, { status: 422 }));
    await expect(streamMedicalChat(body, new AbortController().signal, () => undefined))
      .rejects.toMatchObject({ uncertain: false, code: "invalid_request" });
  });

  it("accepts only the explicit cancellation acknowledgement and surfaces failure", async () => {
    fetchMock.mockResolvedValueOnce(new Response(null, { status: 202 }));
    await expect(cancelMedicalExecution("server-id")).resolves.toBeUndefined();
    expect(fetchMock).toHaveBeenCalledWith("/api/medical/executions/server-id/cancel", { method: "POST" });
    fetchMock.mockResolvedValueOnce(Response.json({ error: { message: "Execution is finalizing." } }, { status: 409 }));
    await expect(cancelMedicalExecution("server-id")).rejects.toThrow("Execution is finalizing.");
  });
});
