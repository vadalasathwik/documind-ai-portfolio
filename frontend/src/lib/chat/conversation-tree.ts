import type { ApiPath, ConversationTree, MessageNode } from "./types";
import type { Role } from "@/lib/api";

export const createConversation = (): ConversationTree => ({
  id: crypto.randomUUID(), title: "New conversation", nodes: {}, rootMessageIds: [], selectedRootId: null,
});

export function getActivePath(conversation: ConversationTree): MessageNode[] {
  const path: MessageNode[] = [];
  let cursor = conversation.selectedRootId;
  const seen = new Set<string>();
  while (cursor && !seen.has(cursor)) {
    seen.add(cursor);
    const node = conversation.nodes[cursor];
    if (!node) break;
    path.push(node);
    cursor = node.selectedChildId;
  }
  return path;
}

export function pathToApiMessages(conversation: ConversationTree, throughNodeId?: string): ApiPath {
  const path = getActivePath(conversation);
  const endIndex = throughNodeId ? path.findIndex((node) => node.id === throughNodeId) : path.length - 1;
  const selected = throughNodeId ? path.slice(0, endIndex + 1) : path;
  let start = Math.max(0, selected.length - 16);
  let userTurns = 0;
  for (let index = selected.length - 1; index >= 0; index -= 1) {
    if (selected[index].role === "user" && ++userTurns === 8) { start = index; break; }
  }
  if (selected.length && selected[start]?.role === "assistant") start += 1;
  const messages = selected.slice(start)
    .filter((node) => node.state !== "error" && !(node.role === "assistant" && !node.content.trim()))
    .map(({ role, content }) => ({ role, content }));
  // A stopped empty reply can leave its user prompt immediately before the
  // next prompt. Drop that incomplete turn so provider history stays valid.
  while (messages.length > 1 && messages.at(-1)?.role === "user" && messages.at(-2)?.role === "user") {
    messages.splice(messages.length - 2, 1);
  }
  return messages;
}

export function addMessage(
  conversation: ConversationTree,
  role: Role,
  content: string,
  parentId: string | null,
  options: Partial<Pick<MessageNode, "state" | "metrics" | "sourceDocumentIds" | "rag">> & { id?: string } = {},
): ConversationTree {
  const id = options.id ?? crypto.randomUUID();
  const node: MessageNode = {
    id, parentId, conversationId: conversation.id, role, content, createdAt: new Date().toISOString(),
    childIds: [], selectedChildId: null, state: options.state, metrics: options.metrics,
    sourceDocumentIds: options.sourceDocumentIds, rag: options.rag,
  };
  const nodes = { ...conversation.nodes, [id]: node };
  let rootMessageIds = conversation.rootMessageIds;
  let selectedRootId = conversation.selectedRootId;
  if (parentId) {
    const parent = nodes[parentId];
    if (parent) nodes[parentId] = { ...parent, childIds: [...parent.childIds, id], selectedChildId: id };
  } else {
    rootMessageIds = [...rootMessageIds, id];
    selectedRootId = id;
  }
  const title = conversation.title === "New conversation" && role === "user" && !parentId
    ? content.slice(0, 42)
    : conversation.title;
  return { ...conversation, title, nodes, rootMessageIds, selectedRootId };
}

export function updateMessage(
  conversation: ConversationTree,
  nodeId: string,
  update: Partial<Pick<MessageNode, "content" | "state" | "metrics" | "sourceDocumentIds" | "rag">>,
): ConversationTree {
  const node = conversation.nodes[nodeId];
  if (!node) return conversation;
  return { ...conversation, nodes: { ...conversation.nodes, [nodeId]: { ...node, ...update } } };
}

export function siblingIds(conversation: ConversationTree, nodeId: string): string[] {
  const node = conversation.nodes[nodeId];
  if (!node) return [];
  return node.parentId ? conversation.nodes[node.parentId]?.childIds ?? [] : conversation.rootMessageIds;
}

export function selectSibling(conversation: ConversationTree, nodeId: string, siblingId: string): ConversationTree {
  const siblings = siblingIds(conversation, nodeId);
  if (!siblings.includes(siblingId)) return conversation;
  const node = conversation.nodes[nodeId];
  if (!node.parentId) return { ...conversation, selectedRootId: siblingId };
  const parent = conversation.nodes[node.parentId];
  if (!parent) return conversation;
  return { ...conversation, nodes: { ...conversation.nodes, [parent.id]: { ...parent, selectedChildId: siblingId } } };
}

export function siblingPosition(conversation: ConversationTree, nodeId: string): { index: number; total: number; ids: string[] } {
  const ids = siblingIds(conversation, nodeId);
  return { index: ids.indexOf(nodeId), total: ids.length, ids };
}

export function conversationTokens(conversation: ConversationTree, systemPromptEstimate: number, currentInput = ""): number {
  const encoder = new TextEncoder();
  const historyBytes = getActivePath(conversation).reduce((sum, node) => sum + encoder.encode(node.content).length, 0);
  return systemPromptEstimate + historyBytes + encoder.encode(currentInput).length;
}
