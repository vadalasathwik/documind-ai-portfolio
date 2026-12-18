import { describe, expect, it, vi } from "vitest";
import { streamChat } from "./api";

function sseResponse(chunks: string[]) {
  const encoder = new TextEncoder();
  const stream = new ReadableStream<Uint8Array>({
    start(controller) {
      for (const chunk of chunks) controller.enqueue(encoder.encode(chunk));
      controller.close();
    },
  });
  return new Response(stream, { status: 200, headers: { "Content-Type": "text/event-stream" } });
}

describe("streamChat", () => {
  it("parses events split across arbitrary network chunks", async () => {
    vi.stubGlobal("performance", { now: vi.fn().mockReturnValueOnce(10).mockReturnValueOnce(210).mockReturnValueOnce(510) });
    vi.stubGlobal("fetch", vi.fn((input: RequestInfo | URL) => String(input).endsWith("/api/runtime")
      ? Promise.resolve(Response.json({ environment: "testing", isolated: true, rag_enabled: true, runtime_id: "unit-test" }))
      : Promise.resolve(sseResponse([
      "event: sta", "rted\ndata: {\"request_id\":\"r1\",\"model\":\"qwen\"}\r\n\r\nevent: delta\r", "\ndata: {\"text\":\"Hi\"}\n\nevent: completed\ndata: {\"message\":{\"role\":\"assistant\",\"content\":\"Hi\"},\"metrics\":{\"backend_inference_duration_ms\":400,\"end_to_end_request_duration_ms\":450,\"time_to_first_token_ms\":190,\"model_load_duration_ms\":null,\"generated_tokens\":1,\"prompt_tokens\":2,\"tokens_per_second\":1}}\n\n",
    ]))));
    const events: import("./api").StreamEvent[] = [];
    await streamChat([{ role: "user", content: "hello" }], new AbortController().signal, (event) => events.push(event));
    expect(events.map((event) => event.type)).toEqual(["started", "delta", "completed"]);
    const completed = events.at(-1);
    expect(completed?.type === "completed" && completed.metrics.client_time_to_first_token_ms).toBe(200);
    expect(completed?.type === "completed" && completed.metrics.client_request_duration_ms).toBe(500);
    expect(completed?.type === "completed" && completed.metrics.prompt_tokens).toBe(2);
  });

  it("keeps unavailable metrics null and does not invent defaults", async () => {
    vi.stubGlobal("fetch", vi.fn((input: RequestInfo | URL) => String(input).endsWith("/api/runtime")
      ? Promise.resolve(Response.json({ environment: "testing", isolated: true, rag_enabled: true, runtime_id: "unit-test" }))
      : Promise.resolve(sseResponse([
      `event: delta\ndata: {"text":"ok"}\n\nevent: completed\ndata: {"message":{"role":"assistant","content":"ok"},"metrics":{"backend_inference_duration_ms":null,"end_to_end_request_duration_ms":null,"time_to_first_token_ms":null,"model_load_duration_ms":null,"generated_tokens":null,"prompt_tokens":null,"tokens_per_second":null}}\n\n`,
    ]))));
    const events: import("./api").StreamEvent[] = [];
    await streamChat([{ role: "user", content: "hello" }], new AbortController().signal, (event) => events.push(event));
    const completed = events.at(-1);
    expect(completed?.type === "completed" && completed.metrics.tokens_per_second).toBeNull();
  });
});
