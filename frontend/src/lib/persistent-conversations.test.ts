import { describe, expect, it } from "vitest";
import { addMessage, createConversation } from "@/lib/chat/conversation-tree";
import { readPersistedConversations, writePersistedConversations, type PersistedConversations } from "./persistent-conversations";

describe("persistent conversation snapshots", () => {
  it("restores branches, citations, source scope and retrieval preferences", () => {
    const conversation = createConversation();
    let branched = addMessage(conversation, "user", "Synthetic question", null);
    const userId = branched.rootMessageIds[0];
    branched = addMessage(branched, "assistant", "Synthetic cited answer", userId, {
      rag: { citations: [{ citation_id: "S1", chunk_id: "synthetic-chunk", document_id: "synthetic-doc", filename: "invented.pdf", page_number: 1, section_heading: "Methods", source_label: "Page 1" }] } as never,
      sourceDocumentIds: ["synthetic-doc"],
    });
    branched = addMessage(branched, "assistant", "Alternative synthetic answer", userId, { state: "streaming" });
    const state: PersistedConversations = {
      general: { items: [], activeId: null, draft: "" },
      document: {
        items: [branched], activeId: branched.id, draft: "draft stays here",
        selectedByConversation: { [branched.id]: ["synthetic-doc"] }, pendingAutoSelectByConversation: {},
        mode: "agentic", strategy: "semantic", topK: 7,
      },
    };
    expect(writePersistedConversations(window.localStorage, state)).toBe(true);
    const restored = readPersistedConversations(window.localStorage);

    expect(restored?.document.activeId).toBe(branched.id);
    expect(restored?.document.items[0].nodes[userId].childIds).toHaveLength(2);
    const citationNode = Object.values(restored!.document.items[0].nodes).find((node) => node.role === "assistant" && node.content === "Synthetic cited answer");
    expect(citationNode?.sourceDocumentIds).toEqual(["synthetic-doc"]);
    expect((citationNode?.rag as { citations: Array<{ citation_id: string }> }).citations[0].citation_id).toBe("S1");
    expect(restored?.document).toMatchObject({ draft: "draft stays here", mode: "agentic", strategy: "semantic", topK: 7, selectedByConversation: { [branched.id]: ["synthetic-doc"] } });
    expect(Object.values(restored!.document.items[0].nodes).find((node) => node.content === "Alternative synthetic answer")?.state).toBe("stopped");
  });

  it("ignores corrupt or incompatible saved data without throwing", () => {
    window.localStorage.setItem("documind-conversations-v1", "not json");
    expect(readPersistedConversations(window.localStorage)).toBeNull();
    window.localStorage.setItem("documind-conversations-v1", JSON.stringify({ version: 44, state: {} }));
    expect(readPersistedConversations(window.localStorage)).toBeNull();
  });
});
