import { describe, expect, it } from "vitest";
import { addMessage, createConversation, getActivePath, pathToApiMessages, selectSibling, siblingPosition } from "./conversation-tree";
import type { RagAnswer } from "@/lib/documents-api";

describe("conversation tree", () => {
  it("keeps edited and regenerated siblings while sending only the selected path", () => {
    let tree = createConversation();
    tree = addMessage(tree, "user", "Original question", null, { id: "u1" });
    tree = addMessage(tree, "assistant", "Original answer", "u1", { id: "a1" });
    tree = addMessage(tree, "user", "Edited question", null, { id: "u2" });
    tree = addMessage(tree, "assistant", "Edited answer", "u2", { id: "a2" });

    expect(tree.nodes.u1.content).toBe("Original question");
    expect(pathToApiMessages(tree).map(({ content }) => content)).toEqual(["Edited question", "Edited answer"]);
    expect(siblingPosition(tree, "u2")).toMatchObject({ index: 1, total: 2 });

    tree = selectSibling(tree, "u2", "u1");
    expect(getActivePath(tree).map(({ content }) => content)).toEqual(["Original question", "Original answer"]);
  });

  it("supports response alternatives and truncating a request path at a user node", () => {
    let tree = createConversation();
    tree = addMessage(tree, "user", "Question", null, { id: "u1" });
    tree = addMessage(tree, "assistant", "First", "u1", { id: "a1" });
    tree = addMessage(tree, "assistant", "Second", "u1", { id: "a2" });
    expect(pathToApiMessages(tree, "u1")).toEqual([{ role: "user", content: "Question" }]);
    tree = selectSibling(tree, "a2", "a1");
    expect(pathToApiMessages(tree).map(({ content }) => content)).toEqual(["Question", "First"]);
  });

  it("omits an empty stopped assistant turn and its unanswered prompt from later inference history", () => {
    let tree = createConversation();
    tree = addMessage(tree, "user", "First queued question", null, { id: "u1" });
    tree = addMessage(tree, "assistant", "", "u1", { id: "a1", state: "stopped" });
    tree = addMessage(tree, "user", "Next question", "a1", { id: "u2" });

    expect(pathToApiMessages(tree)).toEqual([{ role: "user", content: "Next question" }]);
  });

  it("keeps selected source scope and evidence metadata on response branches", () => {
    let tree = createConversation();
    const first = { citation_ids_validated: true, citations: [{ citation_id: "S1", chunk_id: "chunk-a" }] } as unknown as RagAnswer;
    const second = { citation_ids_validated: true, citations: [{ citation_id: "S1", chunk_id: "chunk-b" }] } as unknown as RagAnswer;
    tree = addMessage(tree, "user", "Question", null, { id: "u1", sourceDocumentIds: ["doc-a"] });
    tree = addMessage(tree, "assistant", "Answer from A", "u1", { id: "a1", sourceDocumentIds: ["doc-a"], rag: first });
    tree = addMessage(tree, "assistant", "Answer from B", "u1", { id: "a2", sourceDocumentIds: ["doc-a"], rag: second });
    expect(getActivePath(tree).at(-1)?.rag?.citations[0].chunk_id).toBe("chunk-b");
    tree = selectSibling(tree, "a2", "a1");
    expect(getActivePath(tree).map(({ content }) => content)).toEqual(["Question", "Answer from A"]);
    expect(getActivePath(tree)[0].sourceDocumentIds).toEqual(["doc-a"]);
    expect(getActivePath(tree)[1].rag?.citations[0].chunk_id).toBe("chunk-a");
    expect(pathToApiMessages(tree).map(({ content }) => content)).toEqual(["Question", "Answer from A"]);
  });

  it("sends only the latest eight user turns from the active branch", () => {
    let tree = createConversation();
    let parent: string | null = null;
    for (let turn = 0; turn < 10; turn += 1) {
      const userId = `u${turn}`;
      const answerId = `a${turn}`;
      tree = addMessage(tree, "user", `Question ${turn}`, parent, { id: userId });
      tree = addMessage(tree, "assistant", `Answer ${turn}`, userId, { id: answerId });
      parent = answerId;
    }
    const messages = pathToApiMessages(tree);
    expect(messages).toHaveLength(16);
    expect(messages[0].content).toBe("Question 2");
  });
});
