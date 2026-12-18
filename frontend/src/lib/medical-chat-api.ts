import { runtimeFetch } from "@/lib/runtime-api";

export type MedicalStreamEvent =
  | { type: "started"; request_id: string; conversation_id: string; record_id: string; model: string }
  | { type: "activity"; node: string; status: string; detail?: string }
  | { type: "usage" }
  | { type: "delta"; text: string }
  | { type: "completed"; request_id: string; conversation_id: string; record_id: string; answer: MedicalAnswer }
  | { type: "cancelled"; request_id: string; message?: string }
  | { type: "error"; request_id?: string; code: string; message: string };

export type MedicalAnswer = {
  answer: string;
  citations: Array<{ citation_id: string; chunk_id: string; document_id: string; filename: string; page_number: number | null; section_heading: string | null; source_label: string }>;
  insufficient_evidence: boolean;
};

export class MedicalChatStreamError extends Error {
  constructor(message: string, readonly uncertain: boolean, readonly code = "stream_failed") {
    super(message);
    this.name = "MedicalChatStreamError";
  }
}

const SAFE_START_ERRORS: Record<string, string> = {
  invalid_request: "Enter a Medical question of 1 to 512 characters.",
  authentication_required: "Your sign-in session expired. Sign in again to continue.",
  session_expired: "Your sign-in session expired. Sign in again to continue.",
  medical_collection_not_found: "The selected Medical collection is unavailable.",
  empty_collection: "Upload and index a document in this collection before asking a question.",
  indexing_not_ready: "Finish indexing every document in this collection before asking.",
  vector_database_unavailable: "Local vector search is unavailable. Check the isolated PostgreSQL service.",
  embedding_model_unavailable: "The local Nomic embedding model is unavailable. Verify Ollama before retrying.",
  embedding_provider_unavailable: "The local embedding service is unavailable. Check Ollama, then try again.",
  embedding_timeout: "The local embedding service timed out. Your question is preserved; try again later.",
  provider_unavailable: "The local answer model is unavailable. Check Ollama and the configured model.",
  model_unavailable: "The configured local answer model is unavailable. Check Ollama and try again.",
  provider_timeout: "The local answer model timed out. Your question is preserved; try again later.",
  execution_timeout: "The Medical answer exceeded its time limit. Your question is preserved.",
  execution_cancelled: "Medical answering was cancelled. No incomplete turn was saved.",
  inference_busy: "The local model is busy. Your question is preserved; try again shortly.",
  queue_capacity_exceeded: "Local assistant capacity is full. Your question is preserved; try again shortly.",
};

function parseBlock(block: string): MedicalStreamEvent | null {
  let eventName = "message";
  const data: string[] = [];
  for (const line of block.split(/\r?\n/)) {
    if (!line || line.startsWith(":")) continue;
    const separator = line.indexOf(":");
    const field = separator < 0 ? line : line.slice(0, separator);
    const value = separator < 0 ? "" : line.slice(separator + 1).replace(/^ /, "");
    if (field === "event") eventName = value;
    if (field === "data") data.push(value);
  }
  if (!data.length) return null;
  if (!["started", "delta", "activity", "usage", "completed", "cancelled", "error"].includes(eventName)) return null;
  let payload: Record<string, unknown>;
  try {
    payload = JSON.parse(data.join("\n")) as Record<string, unknown>;
  } catch {
    throw new MedicalChatStreamError("The answer stream was interrupted. Checking saved conversation history…", true, "malformed_stream");
  }
  if (eventName === "started" && typeof payload.request_id === "string"
    && typeof payload.conversation_id === "string" && typeof payload.record_id === "string") {
    return { type: "started", request_id: payload.request_id, conversation_id: payload.conversation_id,
      record_id: payload.record_id, model: typeof payload.model === "string" ? payload.model : "" };
  }
  if (eventName === "delta" && typeof payload.text === "string") return { type: "delta", text: payload.text };
  if (eventName === "activity" && typeof payload.node === "string" && typeof payload.status === "string") {
    return { type: "activity", node: payload.node, status: payload.status,
      detail: typeof payload.detail === "string" ? payload.detail : undefined };
  }
  if (eventName === "usage") return { type: "usage" };
  if (eventName === "completed" && typeof payload.request_id === "string"
    && typeof payload.conversation_id === "string" && typeof payload.record_id === "string"
    && typeof payload.answer === "object" && payload.answer !== null) {
    return { type: "completed", request_id: payload.request_id, conversation_id: payload.conversation_id,
      record_id: payload.record_id, answer: payload.answer as MedicalAnswer };
  }
  if (eventName === "cancelled" && typeof payload.request_id === "string") {
    return { type: "cancelled", request_id: payload.request_id,
      message: typeof payload.message === "string" ? payload.message : undefined };
  }
  if (eventName === "error" && typeof payload.code === "string" && typeof payload.message === "string") {
    return { type: "error", request_id: typeof payload.request_id === "string" ? payload.request_id : undefined,
      code: payload.code, message: payload.message };
  }
  return null;
}

export async function streamMedicalChat(
  body: { question: string; record_id: string; conversation_id: string | null },
  signal: AbortSignal,
  onEvent: (event: MedicalStreamEvent) => void,
): Promise<Extract<MedicalStreamEvent, { type: "completed" | "cancelled" }>> {
  let response: Response;
  try {
    response = await runtimeFetch("/api/medical/chat/stream", {
      method: "POST", headers: { "Content-Type": "application/json", Accept: "text/event-stream" },
      body: JSON.stringify(body), signal,
    });
  } catch {
    throw new MedicalChatStreamError("The answer connection was interrupted. Checking saved conversation history…", true, "connection_lost");
  }
  if (!response.ok) {
    const payload = await response.json().catch(() => null) as { error?: { code?: string; message?: string } } | null;
    const code = payload?.error?.code ?? "request_failed";
    throw new MedicalChatStreamError(SAFE_START_ERRORS[code] ?? "The Medical answer could not be started safely.", false, code);
  }
  if (!response.body) throw new MedicalChatStreamError("The answer stream was unavailable. Checking saved conversation history…", true, "stream_unavailable");

  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  let terminal: Extract<MedicalStreamEvent, { type: "completed" | "cancelled" }> | null = null;
  let executionIdentity: { request_id: string; conversation_id: string; record_id: string } | null = null;
  const uncertainProtocol = () => new MedicalChatStreamError(
    "The answer stream returned inconsistent execution details. Its outcome remains uncertain; check history before deciding whether to retry.",
    true,
    "execution_identity_mismatch",
  );
  const consume = (block: string) => {
    const item = parseBlock(block);
    if (!item) return;
    if (item.type === "started") {
      if (item.record_id !== body.record_id
        || (body.conversation_id !== null && item.conversation_id !== body.conversation_id)
        || (executionIdentity !== null && (executionIdentity.request_id !== item.request_id
          || executionIdentity.conversation_id !== item.conversation_id || executionIdentity.record_id !== item.record_id))) {
        throw uncertainProtocol();
      }
      executionIdentity = { request_id: item.request_id, conversation_id: item.conversation_id, record_id: item.record_id };
    } else if (item.type === "completed") {
      if (!executionIdentity || item.request_id !== executionIdentity.request_id
        || item.conversation_id !== executionIdentity.conversation_id || item.record_id !== executionIdentity.record_id
        || item.record_id !== body.record_id) throw uncertainProtocol();
    } else if (item.type === "cancelled") {
      if (!executionIdentity || item.request_id !== executionIdentity.request_id) throw uncertainProtocol();
    } else if (item.type === "error") {
      if (!executionIdentity || (item.request_id !== undefined && item.request_id !== executionIdentity.request_id)) {
        throw uncertainProtocol();
      }
    }
    onEvent(item);
    if (item.type === "error") throw new MedicalChatStreamError(item.message, false, item.code);
    if (item.type === "completed" || item.type === "cancelled") terminal = item;
  };
  try {
    while (!terminal) {
      const chunk = await reader.read();
      if (chunk.done) break;
      buffer += decoder.decode(chunk.value, { stream: true });
      let boundary = buffer.search(/\r?\n\r?\n/);
      while (boundary >= 0 && !terminal) {
        const delimiter = buffer.slice(boundary).match(/^\r?\n\r?\n/)?.[0] ?? "\n\n";
        consume(buffer.slice(0, boundary));
        buffer = buffer.slice(boundary + delimiter.length);
        boundary = buffer.search(/\r?\n\r?\n/);
      }
    }
  } catch (error) {
    await reader.cancel().catch(() => undefined);
    if (error instanceof MedicalChatStreamError) throw error;
    throw new MedicalChatStreamError("The answer connection was interrupted. Checking saved conversation history…", true, "connection_lost");
  } finally {
    reader.releaseLock();
  }
  if (!terminal) throw new MedicalChatStreamError("The answer stream ended before its outcome was confirmed. Checking saved conversation history…", true, "terminal_event_missing");
  return terminal;
}

export async function cancelMedicalExecution(requestId: string): Promise<void> {
  const response = await runtimeFetch(`/api/medical/executions/${encodeURIComponent(requestId)}/cancel`, { method: "POST" });
  if (response.status === 202) return;
  const payload = await response.json().catch(() => null) as { error?: { message?: string } } | null;
  throw new Error(payload?.error?.message ?? "The Medical stop request could not be confirmed.");
}
