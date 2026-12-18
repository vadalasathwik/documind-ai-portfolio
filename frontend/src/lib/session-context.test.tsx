import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { useState } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { SessionProvider, useSessionState } from "./session-context";
import { addMessage } from "@/lib/chat/conversation-tree";
import { conversationsApi } from "@/lib/conversations-api";

function SessionProbe() {
  const session = useSessionState();
  const [saveMessage, setSaveMessage] = useState("");
  return <>
    <button onClick={() => {
      const withUser = addMessage(session.document.tree!, "user", "Persist this synthetic question", null);
      const userId = withUser.rootMessageIds[0];
      const conversation = addMessage(withUser, "assistant", "Persist cited synthetic answer", userId, {
        rag: { citations: [{ citation_id: "S1" }] } as never,
      });
      session.document.setTree(conversation);
      session.document.setSelected(["synthetic-doc"]);
      session.document.setStrategy("semantic");
      session.document.setTopK(7);
      session.document.setMode("agentic");
    }}>Save synthetic state</button>
    <button onClick={() => void session.persistence.persistNow("document", session.document.tree!).then(() => setSaveMessage("saved"), (error: Error) => setSaveMessage(error.message))}>Attempt backend save</button>
    <output data-testid="save-result">{saveMessage}</output>
    <output data-testid="restored-document">{JSON.stringify({
      tree: session.document.tree,
      selected: session.document.selected,
      strategy: session.document.strategy,
      topK: session.document.topK,
      mode: session.document.mode,
    })}</output>
  </>;
}

describe("SessionProvider persistence", () => {
  afterEach(() => { window.localStorage.removeItem("documind-conversations-v1"); vi.restoreAllMocks(); });

  it("restores Document Chat state after the provider is recreated", async () => {
    let saved: Record<string, unknown> | null = null;
    vi.spyOn(conversationsApi, "list").mockImplementation(async (assistant) => ({ items: assistant === "document" && saved ? [saved] : [], total: saved ? 1 : 0 } as never));
    const save = vi.spyOn(conversationsApi, "save").mockImplementation(async (assistant, conversation, options = {}) => {
      saved = { id: conversation.id, assistant, title: conversation.title, updated_at: "synthetic", conversation,
        preferences: options.preferences ?? {}, selected_document_ids: options.selected_document_ids ?? [], draft: options.draft ?? "", status: options.status ?? "completed" };
      return saved as never;
    });
    const first = render(<SessionProvider><SessionProbe /></SessionProvider>);
    await screen.findByRole("button", { name: "Save synthetic state" });
    fireEvent.click(screen.getByRole("button", { name: "Save synthetic state" }));
    await waitFor(() => expect(save.mock.calls.some((call) => call[0] === "document" && Object.values(call[1].nodes).some((node) => node.content === "Persist cited synthetic answer"))).toBe(true));
    first.unmount();

    render(<SessionProvider><SessionProbe /></SessionProvider>);
    await waitFor(() => expect(screen.getByTestId("restored-document")).toHaveTextContent('"strategy":"semantic"'));
    const restored = JSON.parse(screen.getByTestId("restored-document").textContent ?? "{}") as {
      selected: string[]; strategy: string; topK: number; mode: string; tree: { nodes: Record<string, { content: string }> };
    };
    expect(restored.selected).toEqual(["synthetic-doc"]);
    expect(restored).toMatchObject({ strategy: "semantic", topK: 7, mode: "agentic" });
    expect(Object.values(restored.tree.nodes).some((node) => node.content === "Persist cited synthetic answer")).toBe(true);
  });

  it("blocks direct inference persistence until backend history checks complete", async () => {
    const list = vi.spyOn(conversationsApi, "list").mockReturnValue(new Promise(() => undefined));
    const save = vi.spyOn(conversationsApi, "save").mockResolvedValue({} as never);
    render(<SessionProvider><SessionProbe /></SessionProvider>);
    fireEvent.click(await screen.findByRole("button", { name: "Attempt backend save" }));
    await waitFor(() => expect(screen.getByTestId("save-result")).toHaveTextContent("Conversation storage is not ready"));
    expect(list).toHaveBeenCalled();
    expect(save).not.toHaveBeenCalled();
    list.mockRestore();
    save.mockRestore();
  });
});
