import { runtimeFetch } from "@/lib/runtime-api";
import type { ConversationTree } from "@/lib/chat/types";

export type StoredConversation = {
  id: string;
  assistant: "general" | "document";
  title: string;
  updated_at: string;
  conversation: ConversationTree;
  preferences: Record<string, unknown>;
  selected_document_ids: string[];
  draft: string;
  status: "pending" | "streaming" | "completed" | "stopped" | "interrupted" | "failed";
};

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await runtimeFetch(path, init);
  if (!response.ok) throw new Error("Conversation storage could not be reached.");
  if (response.status === 204) return undefined as T;
  return response.json() as Promise<T>;
}

export const conversationsApi = {
  list: (assistant: "general" | "document") => request<{ items: StoredConversation[]; total: number }>(`/api/conversations?assistant=${assistant}&limit=100`),
  save: (assistant: "general" | "document", conversation: ConversationTree, options: { preferences?: Record<string, unknown>; selected_document_ids?: string[]; draft?: string; status?: StoredConversation["status"]; idempotency_key?: string } = {}) =>
    request<StoredConversation>(`/api/conversations/${assistant}/${encodeURIComponent(conversation.id)}`, {
      method: "PUT", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ assistant, conversation, preferences: options.preferences ?? {}, selected_document_ids: options.selected_document_ids ?? [], draft: options.draft ?? "", status: options.status ?? "completed", idempotency_key: options.idempotency_key }),
    }),
  remove: (assistant: "general" | "document", id: string) => request<void>(`/api/conversations/${assistant}/${encodeURIComponent(id)}`, { method: "DELETE" }),
  recordUsage: (assistant: "general" | "document", id: string, value: Record<string, unknown>) => request<void>(`/api/conversations/${assistant}/${encodeURIComponent(id)}/usage`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(value) }),
  import: (payload: Record<string, unknown>) => request<{ imported: number; already_imported: boolean }>("/api/conversations/import", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload) }),
};
