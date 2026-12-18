import type { ConversationTree, MessageNode } from "@/lib/chat/types";
import type { AnswerMode } from "@/lib/documents-api";

export const CONVERSATION_STORAGE_KEY = "documind-conversations-v1";
const STORAGE_VERSION = 1;

export type PersistedConversations = {
  general: { items: ConversationTree[]; activeId: string | null; draft: string };
  document: {
    items: ConversationTree[];
    activeId: string | null;
    draft: string;
    selectedByConversation: Record<string, string[]>;
    pendingAutoSelectByConversation: Record<string, string[]>;
    mode: AnswerMode;
    strategy: "hybrid" | "semantic" | "keyword";
    topK: number;
  };
};

type Envelope = { version: number; savedAt: string; state: PersistedConversations };

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function isConversation(value: unknown): value is ConversationTree {
  if (!isRecord(value) || typeof value.id !== "string" || typeof value.title !== "string" || !isRecord(value.nodes)) return false;
  if (!Array.isArray(value.rootMessageIds) || !(value.selectedRootId === null || typeof value.selectedRootId === "string")) return false;
  return value.rootMessageIds.every((id) => typeof id === "string") && Object.values(value.nodes).every((node) => isRecord(node)
    && typeof node.id === "string"
    && (node.parentId === null || typeof node.parentId === "string")
    && typeof node.conversationId === "string"
    && (node.role === "user" || node.role === "assistant")
    && typeof node.content === "string"
    && typeof node.createdAt === "string"
    && Array.isArray(node.childIds)
    && node.childIds.every((id) => typeof id === "string")
    && (node.selectedChildId === null || typeof node.selectedChildId === "string"));
}

function restoreConversation(value: ConversationTree): ConversationTree {
  const nodes = Object.fromEntries(Object.entries(value.nodes).map(([id, node]) => {
    const restored: MessageNode = { ...node, state: node.state === "streaming" ? "stopped" : node.state };
    return [id, restored];
  }));
  return { ...value, nodes };
}

function stringArrayMap(value: unknown): Record<string, string[]> {
  if (!isRecord(value)) return {};
  return Object.fromEntries(Object.entries(value).filter(([, ids]) => Array.isArray(ids) && ids.every((id) => typeof id === "string")) as [string, string[]][]);
}

function conversationList(value: unknown): ConversationTree[] {
  return Array.isArray(value) ? value.filter(isConversation).map(restoreConversation) : [];
}

export function readPersistedConversations(storage: Storage | undefined): PersistedConversations | null {
  if (!storage) return null;
  try {
    const raw = storage.getItem(CONVERSATION_STORAGE_KEY);
    if (!raw) return null;
    const envelope: unknown = JSON.parse(raw);
    if (!isRecord(envelope) || envelope.version !== STORAGE_VERSION || !isRecord(envelope.state)) return null;
    const state = envelope.state;
    const general = isRecord(state.general) ? state.general : {};
    const document = isRecord(state.document) ? state.document : {};
    const items = conversationList(document.items);
    const activeId = typeof document.activeId === "string" && items.some((item) => item.id === document.activeId)
      ? document.activeId
      : items[0]?.id ?? null;
    const generalItems = conversationList(general.items);
    const generalActiveId = typeof general.activeId === "string" && generalItems.some((item) => item.id === general.activeId)
      ? general.activeId
      : generalItems[0]?.id ?? null;
    // Preserve existing user overrides when reading pre-Auto v1 snapshots.
    const documentMode: AnswerMode = document.mode === "agentic" || document.mode === "standard" || document.mode === "auto"
      ? document.mode
      : "standard";
    const strategy = document.strategy === "semantic" || document.strategy === "keyword" ? document.strategy : "hybrid";
    const topK = typeof document.topK === "number" && Number.isInteger(document.topK) ? Math.max(1, Math.min(10, document.topK)) : 4;
    return {
      general: { items: generalItems, activeId: generalActiveId, draft: typeof general.draft === "string" ? general.draft : "" },
      document: {
        items, activeId,
        draft: typeof document.draft === "string" ? document.draft : "",
        selectedByConversation: stringArrayMap(document.selectedByConversation),
        pendingAutoSelectByConversation: stringArrayMap(document.pendingAutoSelectByConversation),
        mode: documentMode,
        strategy,
        topK,
      },
    };
  } catch {
    return null;
  }
}

export function writePersistedConversations(storage: Storage | undefined, state: PersistedConversations): boolean {
  if (!storage) return false;
  try {
    const envelope: Envelope = { version: STORAGE_VERSION, savedAt: new Date().toISOString(), state };
    storage.setItem(CONVERSATION_STORAGE_KEY, JSON.stringify(envelope));
    return true;
  } catch {
    return false;
  }
}
