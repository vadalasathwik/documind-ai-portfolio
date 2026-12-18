import { runtimeFetch } from "@/lib/runtime-api";

export type Role = "user" | "assistant";
export type ApiMessage = { role: Role; content: string };
export type Metrics = {
  backend_inference_duration_ms: number | null;
  end_to_end_request_duration_ms: number | null;
  client_request_duration_ms?: number | null;
  time_to_first_token_ms: number | null;
  client_time_to_first_token_ms?: number | null;
  model_load_duration_ms: number | null;
  generated_tokens: number | null;
  prompt_tokens: number | null;
  tokens_per_second: number | null;
  queue_wait_duration_ms?: number | null;
};
export type StreamEvent =
  | { type: "started"; request_id: string; model: string }
  | { type: "activity"; node: string; status: string; detail?: string }
  | { type: "usage"; model_calls: number; estimated_input_tokens: number; actual_provider_input_tokens: number | null; output_tokens: number | null; reserved_input_tokens: number; reserved_output_tokens: number; remaining_model_calls: number; remaining_input_tokens: number; remaining_output_tokens: number; queue_wait_duration_ms: number; embedding_calls: number; estimated_embedding_input_tokens: number; graph_steps: number; retrieval_rounds: number; reformulations: number }
  | { type: "delta"; text: string }
  | { type: "completed"; message: ApiMessage; metrics: Metrics }
  | { type: "error"; code: string; message: string; request_id: string };

export type ResourceUsage = {
  window: "utc_day";
  requests_used: number;
  requests_limit: number;
  tokens_consumed: number;
  tokens_reserved: number;
  tokens_limit: number;
  active_generation_calls: number;
  queued_generation_calls: number;
  active_workflows: number;
  queued_workflows: number;
};

export async function getResourceUsage(signal?: AbortSignal): Promise<ResourceUsage> {
  const response = await runtimeFetch("/api/resources/usage", { signal, cache: "no-store" });
  if (!response.ok) throw new ApiError("Resource status is unavailable.");
  return response.json() as Promise<ResourceUsage>;
}

export async function cancelExecution(requestId: string): Promise<void> {
  await runtimeFetch(`/api/executions/${encodeURIComponent(requestId)}/cancel`, { method: "POST" });
}

export type Health = {
  status: "ok";
  backend_available: boolean;
  ollama_available: boolean;
  configured_model: string;
  model_available: boolean;
  version: string;
  context_length: number;
  max_output_tokens: number;
  context_safety_margin_percent?: number;
  system_prompt_estimated_tokens: number;
};

export class ApiError extends Error {
  constructor(message: string, readonly code = "request_failed") {
    super(message);
    this.name = "ApiError";
  }
}

export async function getHealth(signal?: AbortSignal): Promise<Health> {
  const response = await runtimeFetch("/api/health", { signal, cache: "no-store" });
  if (!response.ok) throw new ApiError("Backend health check failed.");
  return response.json() as Promise<Health>;
}

function parseSseBlock(block: string): { event: string; data: string } | null {
  let event = "message";
  const data: string[] = [];
  for (const line of block.split(/\r?\n/)) {
    if (!line || line.startsWith(":")) continue;
    const colon = line.indexOf(":");
    const field = colon === -1 ? line : line.slice(0, colon);
    const value = colon === -1 ? "" : line.slice(colon + 1).replace(/^ /, "");
    if (field === "event") event = value;
    if (field === "data") data.push(value);
  }
  return data.length ? { event, data: data.join("\n") } : null;
}

export async function streamChat(
  messages: ApiMessage[],
  signal: AbortSignal,
  onEvent: (event: StreamEvent) => void,
  conversationId?: string,
  activeBranchId?: string,
  responseMessageId?: string,
): Promise<void> {
  const requestStartedAt = performance.now();
  const response = await runtimeFetch("/api/chat", {
    method: "POST",
    headers: { "Content-Type": "application/json", Accept: "text/event-stream" },
    body: JSON.stringify({ messages, stream: true, conversation_id: conversationId, active_branch_id: activeBranchId, response_message_id: responseMessageId }),
    signal,
  });
  if (!response.ok) {
    const payload = (await response.json().catch(() => null)) as { error?: { message?: string; code?: string } } | null;
    throw new ApiError(payload?.error?.message ?? "The response could not be started.", payload?.error?.code);
  }
  if (!response.body) throw new ApiError("The browser could not read the response stream.");

  let firstVisibleTokenAt: number | null = null;
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  let completed = false;
  const consume = (block: string) => {
    const parsed = parseSseBlock(block);
    if (!parsed) return;
    let data: Record<string, unknown>;
    try {
      data = JSON.parse(parsed.data) as Record<string, unknown>;
    } catch {
      throw new ApiError("The server sent an invalid stream event.", "invalid_stream");
    }
    if (parsed.event === "delta" && typeof data.text === "string" && data.text.trim().length > 0 && firstVisibleTokenAt === null) {
      firstVisibleTokenAt = performance.now();
    }
    if (parsed.event === "completed") {
      completed = true;
      if (data.metrics && typeof data.metrics === "object") {
        const metrics = data.metrics as Metrics;
        data.metrics = {
          ...metrics,
          client_time_to_first_token_ms: firstVisibleTokenAt === null ? null : Math.round(firstVisibleTokenAt - requestStartedAt),
          client_request_duration_ms: Math.round(performance.now() - requestStartedAt),
        };
      }
    }
    onEvent({ type: parsed.event, ...data } as StreamEvent);
    if (parsed.event === "error") {
      throw new ApiError(String(data.message ?? "Generation failed."), String(data.code ?? "inference_failed"));
    }
  };

  try {
    while (true) {
      const { done, value } = await reader.read();
      buffer += decoder.decode(value, { stream: !done });
      let separator: RegExpMatchArray | null;
      while ((separator = /\r?\n\r?\n/.exec(buffer))) {
        const index = separator.index ?? buffer.length;
        const block = buffer.slice(0, index);
        buffer = buffer.slice(index + separator[0].length);
        consume(block);
      }
      if (done) break;
    }
    if (buffer.trim()) consume(buffer);
  } finally {
    reader.releaseLock();
  }
  if (!completed) throw new ApiError("The response stream ended before completion.", "incomplete_stream");
}
