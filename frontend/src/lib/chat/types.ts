import type { ApiMessage, Metrics, Role } from "@/lib/api";
import type { RagAnswer } from "@/lib/documents-api";

export type GenerationState = "streaming" | "stopped" | "error";

export type MessageNode = {
  id: string;
  parentId: string | null;
  conversationId: string;
  role: Role;
  content: string;
  createdAt: string;
  state?: GenerationState;
  metrics?: Metrics;
  sourceDocumentIds?: string[];
  rag?: RagAnswer;
  childIds: string[];
  selectedChildId: string | null;
};

export type ConversationTree = {
  id: string;
  title: string;
  nodes: Record<string, MessageNode>;
  rootMessageIds: string[];
  selectedRootId: string | null;
};

export type ActiveGeneration = { conversationId: string; nodeId: string; controller: AbortController };

export type ApiPath = ApiMessage[];
