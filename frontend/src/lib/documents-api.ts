import { runtimeFetch, runtimeUrl } from "@/lib/runtime-api";

export type Doc = { id: string; original_filename: string; file_type: string; file_size: number; processing_status: string; extraction_status: string; summary_status: string; page_count: number | null; extracted_char_count: number; chunk_count: number; uploaded_at: string; extraction_warnings: string[]; index_status: RagIndexState["status"]; index_progress: number; index_error_code: string | null };
export type Summary = { id: string; mode: string; content: string; source_references: string[]; created_at: string };
export type DocumentJob = { id: string; document_id: string; kind: "process" | "summary"; mode: string | null; status: "queued" | "processing" | "ready" | "failed" | "cancelled"; progress: number; error_code: string | null; created_at: string; updated_at: string };
export type RagIndexState = { document_id: string; status: "not_indexed" | "queued" | "indexing" | "ready" | "failed" | "cancelled" | "stale"; progress: number; indexed_at: string | null; chunk_count: number; error_code: string | null; job_id: string | null };
export type RagEvidence = { citation_id: string; chunk_id: string; document_id: string; filename: string; page_number: number | null; section_heading: string | null; source_label: string; content: string; semantic_similarity: number | null; cosine_distance: number | null; keyword_score: number | null; semantic_rank: number | null; keyword_rank: number | null; hybrid_rank: number | null; included_in_context: boolean; exclusion_reason: string | null };
export type AnswerMode = "auto" | "standard" | "agentic";
export type RagTelemetry = { strategy: string; query_embedding_duration_ms: number | null; database_retrieval_duration_ms: number; candidate_chunk_count: number; selected_chunk_count: number; context_assembly_duration_ms: number | null; estimated_context_tokens: number | null; estimated_system_tokens?: number | null; estimated_history_tokens?: number | null; estimated_evidence_tokens?: number | null; estimated_user_input_tokens?: number | null; estimated_tool_context_tokens?: number | null; estimated_input_tokens?: number | null; actual_provider_input_tokens?: number | null; output_tokens?: number | null; reserved_output_tokens?: number | null; retrieved_evidence_tokens?: number | null; conversation_history_tokens?: number | null; cumulative_model_call_tokens?: number | null; requested_mode?: AnswerMode | null; routing_reason?: string | null; routing_complexity?: "low" | "medium" | "high" | null; evidence_coverage?: number | null; prompt_tokens: number | null; generated_tokens: number | null; workflow_reported_prompt_tokens?: number | null; workflow_reported_generated_tokens?: number | null; workflow_token_counts_complete?: boolean | null; time_to_first_token_ms: number | null; tokens_per_second: number | null; total_request_duration_ms: number | null; queue_wait_duration_ms?: number | null; routing_duration_ms?: number | null; tool_execution_duration_ms?: number | null; validation_duration_ms?: number | null; model_load_duration_ms?: number | null; prompt_evaluation_duration_ms?: number | null; answer_generation_duration_ms?: number | null; execution_mode?: "standard" | "agentic"; tool_call_count?: number | null; reformulation_count?: number | null; graph_step_count?: number | null; model_call_count?: number | null; claim_support_status?: string | null };
export type RagSearch = { query: string; document_ids: string[]; strategy: string; results: RagEvidence[]; candidates: RagEvidence[]; telemetry: RagTelemetry; score_note: string };
export type RagAnswer = { answer: string; citations: { citation_id: string; chunk_id: string; document_id: string; filename: string; page_number: number | null; section_heading: string | null; source_label: string }[]; insufficient_evidence: boolean; citation_ids_validated: boolean; claim_support_semantically_verified: false; retrieval: RagSearch; telemetry: RagTelemetry; request_id?: string };
export type AgentActivity = { node?: string; status?: string; detail?: string };

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await runtimeFetch(path, init);
  const body = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(body.detail?.message ?? body.detail ?? "The document request failed.");
  return body as T;
}

export const documentsApi = {
  list: () => request<{ documents: Doc[]; total: number }>("/api/documents?limit=100"),
  upload: (files: File[]) => { const form = new FormData(); files.forEach((file) => form.append("files", file)); return request<{ documents: Doc[]; issues: { filename: string; message: string }[] }>("/api/documents/upload", { method: "POST", body: form }); },
  sections: (id: string) => request<{ sections: { id: string; source_label: string; text: string; page_number: number | null; heading: string | null }[] }>(`/api/documents/${id}/sections?limit=100`),
  detail: (id: string) => request<{ document: Doc; jobs: DocumentJob[] }>(`/api/documents/${id}`),
  summaries: (id: string) => request<{ summaries: Summary[] }>(`/api/documents/${id}/summaries`),
  summarize: (id: string, mode: string) => request<{ job_id: string }>(`/api/documents/${id}/summary`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ mode }) }),
  job: (id: string) => request<DocumentJob>(`/api/documents/jobs/${id}`),
  retry: (id: string) => request<{ job_id: string }>(`/api/documents/${id}/retry`, { method: "POST" }),
  cancel: (id: string) => request<{ job_id: string }>(`/api/documents/${id}/cancel`, { method: "POST" }),
  cancelJob: (id: string) => request<{ job_id: string }>(`/api/documents/jobs/${id}/cancel`, { method: "POST" }),
  remove: (id: string) => request<void>(`/api/documents/${id}`, { method: "DELETE" }),
  downloadUrl: (id: string) => runtimeUrl(`/api/documents/${id}/download`),
  ragStatus: () => request<{ available: boolean; embedding_model: string; error_code?: string }>("/api/rag/status"),
  indexState: (id: string) => request<RagIndexState>(`/api/rag/documents/${id}/index`),
  index: (id: string, force = false) => request<{ job_id: string | null; status: string }>(`/api/rag/documents/${id}/index`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ force }) }),
  cancelIndex: (jobId: string) => request<{ job_id: string; status: string }>(`/api/rag/jobs/${jobId}/cancel`, { method: "POST" }),
  search: (query: string, document_ids: string[], strategy: string, top_k = 4) => request<RagSearch>("/api/rag/search", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ query, document_ids, strategy, top_k }) }),
};

export async function streamRagChat(query: string, document_ids: string[], strategy: string, top_k: number, history: { role: "user" | "assistant"; content: string }[], signal: AbortSignal, onDelta: (text: string) => void, mode: AnswerMode = "auto", conversation_id?: string, active_branch_id?: string, onActivity?: (activity: AgentActivity) => void, onStarted?: (requestId: string) => void): Promise<RagAnswer> {
  const response = await runtimeFetch(`/api/rag/chat`, { method: "POST", headers: { "Content-Type": "application/json", Accept: "text/event-stream" }, body: JSON.stringify({ question: query, document_ids, strategy, top_k, history, stream: true, mode, conversation_id, active_branch_id }), signal });
  if (!response.ok) { const body = await response.json().catch(() => ({})); throw new Error(body.error?.message ?? body.detail?.message ?? "Document Chat could not start."); }
  if (!response.body) throw new Error("The browser could not read the response stream.");
  const reader = response.body.getReader(); const decoder = new TextDecoder(); let buffer = ""; let answer: RagAnswer | null = null;
  const consume = (block: string) => {
    const lines = block.split(/\r?\n/); const name = lines.find((line) => line.startsWith("event:"))?.slice(6).trim(); const raw = lines.filter((line) => line.startsWith("data:")).map((line) => line.slice(5).trim()).join("\n");
    if (!raw) return;
    const data = JSON.parse(raw) as { text?: string; message?: string; answer?: RagAnswer; request_id?: string; error?: { message?: string }; node?: string; status?: string; detail?: string };
    if (name === "started" && data.request_id) onStarted?.(data.request_id);
    if (name === "delta" && data.text) onDelta(data.text);
    if (name === "completed" && data.answer) answer = { ...data.answer, request_id: data.request_id };
    if (name === "activity") onActivity?.({ node: data.node, status: data.status, detail: data.detail });
    if (name === "error") throw new Error(data.message ?? data.error?.message ?? "Document Chat failed.");
  };
  try {
    while (true) { const { done, value } = await reader.read(); buffer += decoder.decode(value, { stream: !done }); let match: RegExpMatchArray | null; while ((match = /\r?\n\r?\n/.exec(buffer))) { const at = match.index ?? buffer.length; consume(buffer.slice(0, at)); buffer = buffer.slice(at + match[0].length); } if (done) break; }
    if (buffer.trim()) consume(buffer);
  } finally { reader.releaseLock(); }
  if (!answer) throw new Error("The stream ended before the evidence report arrived.");
  return answer;
}
