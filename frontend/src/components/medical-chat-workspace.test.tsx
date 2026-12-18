import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { MedicalChatWorkspace } from "@/components/medical-chat-workspace";
import { MedicalChatStreamError, type MedicalStreamEvent } from "@/lib/medical-chat-api";
import { medicalQuestionCodePointLength, normalizeMedicalQuestion } from "@/lib/medical-question";

const { runtimeFetch, streamMedicalChat, cancelMedicalExecution } = vi.hoisted(() => ({
  runtimeFetch: vi.fn(), streamMedicalChat: vi.fn(), cancelMedicalExecution: vi.fn(),
}));
vi.mock("@/lib/runtime-api", () => ({ runtimeFetch }));
vi.mock("@/lib/medical-chat-api", async (importOriginal) => ({
  ...await importOriginal<typeof import("@/lib/medical-chat-api")>(),
  streamMedicalChat,
  cancelMedicalExecution,
}));

function response(body: unknown) { return Response.json(body); }

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason?: unknown) => void;
  const promise = new Promise<T>((resolvePromise, rejectPromise) => {
    resolve = resolvePromise;
    reject = rejectPromise;
  });
  return { promise, resolve, reject };
}

function documentRows(recordId: string, count = 1) {
  return Array.from({ length: count }, (_, index) => ({
    document_id: `${recordId}-doc-${index + 1}`, record_id: recordId,
    original_filename: `${recordId}-report-${index + 1}.pdf`, file_type: "pdf",
    processing_status: "ready", index_status: "ready", index_progress: 100, index_error_code: null,
  }));
}

function twoCollectionRecords() {
  return response({ records: [
    { record_id: "collection-a", document_count: 1, report_count: 1 },
    { record_id: "collection-b", document_count: 2, report_count: 2 },
  ] });
}

describe("Medical document chat", () => {
  const onViewSource = vi.fn();
  beforeEach(() => {
    onViewSource.mockReset();
    cancelMedicalExecution.mockReset().mockResolvedValue(undefined);
    streamMedicalChat.mockReset();
    streamMedicalChat.mockImplementation(async (body: { record_id: string; conversation_id: string | null }, _signal: AbortSignal, onEvent: (event: unknown) => void) => {
      const response = await runtimeFetch("/api/medical/chat/stream", {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
      }) as Response;
      const payload = await response.json().catch(() => null) as Record<string, unknown> | null;
      if (!response.ok || !payload) throw new Error((payload?.error as { message?: string } | undefined)?.message ?? "The Medical answer could not be started.");
      const conversationId = typeof payload.conversation_id === "string" ? payload.conversation_id : body.conversation_id ?? "chat-a";
      const started = { type: "started", request_id: "synthetic-execution", conversation_id: conversationId, record_id: body.record_id, model: "synthetic-model" };
      onEvent(started);
      const completed = { type: "completed", request_id: "synthetic-execution", conversation_id: conversationId,
        record_id: body.record_id, answer: { answer: String(payload.answer ?? ""), citations: payload.citations ?? [], insufficient_evidence: Boolean(payload.insufficient_evidence) } };
      onEvent(completed);
      return completed;
    });
    runtimeFetch.mockImplementation(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith("/api/medical/laboratory/records")) return response({ records: [{ record_id: "collection-a", document_count: 1, report_count: 1 }] });
      if (url.includes("/documents/workspace")) return response({ documents: [{
        document_id: "doc-a", record_id: "collection-a", original_filename: "synthetic-lab.pdf", file_type: "pdf",
        processing_status: "ready", index_status: "ready", index_progress: 100, index_error_code: null,
      }] });
      if (url.includes("/chat/conversations") && init?.method !== "POST") return response({ conversations: [] });
      if (url.endsWith("/api/medical/chat/stream")) return response({
        conversation_id: "chat-a", answer: "The report lists sodium at 140 mmol/L [S1].", citations: [{
          citation_id: "S1", chunk_id: "chunk-a", document_id: "doc-a", filename: "synthetic-lab.pdf",
          page_number: 1, section_heading: "Synthetic results", source_label: "Page 1",
        }], insufficient_evidence: false,
      });
      throw new Error(`Unexpected request ${url}`);
    });
  });

  it("asks a question and opens the cited source", async () => {
    render(<MedicalChatWorkspace enabled readiness="ready" onViewSource={onViewSource} />);
    expect(await screen.findByText("1 document is ready for questions.")).toBeVisible();
    const composer = await screen.findByRole("textbox", { name: "Ask about your medical documents" });
    expect(composer).toBeEnabled();
    fireEvent.change(composer, { target: { value: "What sodium value is shown?" } });
    fireEvent.click(screen.getByRole("button", { name: "Send question" }));

    expect(await screen.findByText("The report lists sodium at 140 mmol/L [S1].")).toBeVisible();
    fireEvent.click(screen.getByRole("button", { name: "S1 · synthetic-lab.pdf · page 1" }));
    expect(onViewSource).toHaveBeenCalledWith({
      document_id: "doc-a", original_filename: "synthetic-lab.pdf", file_type: "pdf", page_number: 1,
    });
    await waitFor(() => expect(runtimeFetch).toHaveBeenCalledWith("/api/medical/chat/stream", expect.objectContaining({ method: "POST" })));
  });

  it("marks a saved citation unavailable after its source is deleted from the collection", async () => {
    let sourceAvailable = true;
    runtimeFetch.mockImplementation(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith("/api/medical/laboratory/records")) return response({ records: [{ record_id: "collection-a", document_count: 1, report_count: 1 }] });
      if (url.includes("/documents/workspace")) return response({ documents: sourceAvailable ? [{
        document_id: "doc-a", record_id: "collection-a", original_filename: "synthetic-lab.pdf", file_type: "pdf",
        processing_status: "ready", index_status: "ready", index_progress: 100, index_error_code: null,
      }] : [] });
      if (url.includes("/chat/conversations/chat-a")) return response({ messages: [{
        message_id: "message-a", role: "assistant", content: "Synthetic answer [S1].", citations: [{
          citation_id: "S1", chunk_id: "chunk-a", document_id: "doc-a", filename: "synthetic-lab.pdf",
          page_number: 1, section_heading: null, source_label: "Page 1",
        }],
      }] });
      if (url.includes("/chat/conversations")) return response({ conversations: [{ conversation_id: "chat-a", title: "Synthetic previous chat", updated_at: "2026-12-15" }] });
      throw new Error(`Unexpected request ${url}`);
    });

    render(<MedicalChatWorkspace enabled readiness="ready" onViewSource={onViewSource} />);
    fireEvent.click(await screen.findByRole("button", { name: "Synthetic previous chat" }));
    expect(await screen.findByText("Synthetic answer [S1].")).toBeVisible();

    sourceAvailable = false;
    window.dispatchEvent(new Event("documind:medical-documents-changed"));
    expect(await screen.findByText("S1 · synthetic-lab.pdf · source no longer available")).toBeVisible();
    expect(onViewSource).not.toHaveBeenCalled();
  });

  it("keeps saved conversation history accessible when deletion leaves the collection empty", async () => {
    runtimeFetch.mockImplementation(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith("/api/medical/laboratory/records")) return response({ records: [{
        record_id: "empty-history", document_count: 0, report_count: 0, conversation_count: 1,
      }] });
      if (url.includes("/documents/workspace")) return response({ documents: [] });
      if (url.endsWith("/chat/conversations?record_id=empty-history")) return response({ conversations: [{
        conversation_id: "saved-chat", title: "Saved synthetic conversation", updated_at: "2026-12-15",
      }] });
      if (url.includes("/chat/conversations/saved-chat")) return response({ messages: [{
        message_id: "saved-message", role: "assistant", content: "Earlier synthetic answer [S1].", citations: [{
          citation_id: "S1", chunk_id: "old-chunk", document_id: "deleted-document", filename: "deleted-lab.pdf",
          page_number: 1, section_heading: null, source_label: "Page 1",
        }],
      }] });
      throw new Error(`Unexpected request ${url}`);
    });

    render(<MedicalChatWorkspace enabled readiness="ready" onViewSource={onViewSource} />);
    fireEvent.click(await screen.findByRole("button", { name: "Saved synthetic conversation" }));
    expect(await screen.findByText("Earlier synthetic answer [S1].")).toBeVisible();
    expect(screen.getByText("S1 · deleted-lab.pdf · source no longer available")).toBeVisible();
    expect(screen.getByText(/deleted sources are excluded from new answers/i)).toBeVisible();
    expect(onViewSource).not.toHaveBeenCalled();
  });

  it("explains an unavailable embedding model instead of showing a generic chat outage", async () => {
    render(<MedicalChatWorkspace enabled readiness="embedding_model_unavailable" onViewSource={onViewSource} />);

    expect(await screen.findByText(/local Nomic embedding model is unavailable/i)).toBeVisible();
    expect(screen.queryByText(/temporarily unavailable/i)).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Send question" })).toBeDisabled();
  });

  it("offers the supported retry action for a ready document with failed indexing", async () => {
    runtimeFetch.mockImplementation(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith("/api/medical/laboratory/records")) return response({ records: [{ record_id: "collection-a", document_count: 1, report_count: 1 }] });
      if (url.includes("/documents/workspace")) return response({ documents: [{
        document_id: "doc-a", record_id: "collection-a", original_filename: "synthetic-lab.pdf", file_type: "pdf",
        processing_status: "ready", index_status: "failed", index_progress: 0, index_error_code: "indexing_failed",
      }] });
      if (url.includes("/documents/doc-a/index") && init?.method === "POST") return response({ document_id: "doc-a", status: "queued" });
      if (url.includes("/chat/conversations")) return response({ conversations: [] });
      throw new Error(`Unexpected request ${url}`);
    });

    render(<MedicalChatWorkspace enabled readiness="ready" onViewSource={onViewSource} />);
    fireEvent.click(await screen.findByRole("button", { name: "Retry indexing" }));

    await waitFor(() => expect(runtimeFetch).toHaveBeenCalledWith("/api/medical/documents/doc-a/index", expect.objectContaining({ method: "POST" })));
  });

  it("counts pasted Medical question code points and blocks input over the retrieval limit", async () => {
    render(<MedicalChatWorkspace enabled readiness="ready" onViewSource={onViewSource} />);
    const composer = await screen.findByRole("textbox", { name: "Ask about your medical documents" });
    const longQuestion = "a".repeat(513);
    fireEvent.change(composer, { target: { value: longQuestion } });

    expect(screen.getByText("513 / 512 characters")).toBeVisible();
    expect(composer).toHaveValue(longQuestion);
    expect(screen.getByRole("button", { name: "Send question" })).toBeDisabled();
    expect(runtimeFetch).not.toHaveBeenCalledWith("/api/medical/chat/stream", expect.anything());
  });

  it("counts emoji and combining marks using Unicode code points", async () => {
    render(<MedicalChatWorkspace enabled readiness="ready" onViewSource={onViewSource} />);
    expect(await screen.findByText("1 document is ready for questions.")).toBeVisible();
    const composer = await screen.findByRole("textbox", { name: "Ask about your medical documents" });
    const question = `${"😀".repeat(256)}${"e\u0301".repeat(128)}`;
    fireEvent.change(composer, { target: { value: question } });

    expect(screen.getByText("512 / 512 characters")).toBeVisible();
    expect(screen.getByRole("button", { name: "Send question" })).toBeEnabled();
  });

  it("matches Python whitespace trimming without changing interior whitespace", () => {
    expect(normalizeMedicalQuestion("\u001c  first\nsecond  \u001c")).toBe("first\nsecond");
    expect(normalizeMedicalQuestion("\ufeffquestion\ufeff")).toBe("\ufeffquestion\ufeff");
    expect(medicalQuestionCodePointLength("😀e\u0301")).toBe(3);
  });

  it("shows safe provider guidance, retains the draft, and does not auto-retry", async () => {
    streamMedicalChat.mockRejectedValue(new MedicalChatStreamError(
      "The local answer model timed out. Your question is preserved; try again later.", false, "provider_timeout",
    ));

    render(<MedicalChatWorkspace enabled readiness="ready" onViewSource={onViewSource} />);
    expect(await screen.findByText("1 document is ready for questions.")).toBeVisible();
    const composer = await screen.findByRole("textbox", { name: "Ask about your medical documents" });
    fireEvent.change(composer, { target: { value: "Synthetic question to retry" } });
    fireEvent.click(screen.getByRole("button", { name: "Send question" }));

    expect(await screen.findByRole("alert")).toHaveTextContent(/local answer model timed out/i);
    expect(composer).toHaveValue("Synthetic question to retry");
    expect(streamMedicalChat).toHaveBeenCalledTimes(1);
    fireEvent.click(screen.getByRole("button", { name: "Send question" }));
    await waitFor(() => expect(streamMedicalChat).toHaveBeenCalledTimes(2));
  });

  it("does not apply an answer after collection A → B → A, and keeps a newer draft", async () => {
    const answer = deferred<Response>();
    runtimeFetch.mockImplementation(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith("/api/medical/laboratory/records")) return twoCollectionRecords();
      if (url.includes("/documents/workspace")) {
        const recordId = url.includes("collection-b") ? "collection-b" : "collection-a";
        return response({ documents: documentRows(recordId, recordId === "collection-b" ? 2 : 1) });
      }
      if (url.includes("/chat/conversations") && init?.method !== "POST") return response({ conversations: [] });
      if (url.endsWith("/api/medical/chat/stream") && init?.method === "POST") return answer.promise;
      throw new Error(`Unexpected request ${url}`);
    });

    render(<MedicalChatWorkspace enabled readiness="ready" onViewSource={onViewSource} />);
    fireEvent.click(await screen.findByRole("button", { name: /Collection with 1 document/ }));
    expect(await screen.findByText("1 document is ready for questions.")).toBeVisible();
    const composer = screen.getByRole("textbox", { name: "Ask about your medical documents" });
    fireEvent.change(composer, { target: { value: "Question from collection A" } });
    fireEvent.click(screen.getByRole("button", { name: "Send question" }));
    await waitFor(() => expect(runtimeFetch.mock.calls.some(([url, init]) => String(url).endsWith("/api/medical/chat/stream") && init?.method === "POST")).toBe(true));

    fireEvent.click(screen.getByRole("button", { name: /Collection with 2 documents/ }));
    expect(await screen.findByText("2 documents are ready for questions.")).toBeVisible();
    fireEvent.change(composer, { target: { value: "New draft in collection B" } });
    fireEvent.click(screen.getByRole("button", { name: /Collection with 1 document/ }));
    expect(await screen.findByText("1 document is ready for questions.")).toBeVisible();

    await act(async () => answer.resolve(response({
      conversation_id: "stale-chat-a", answer: "Stale answer from A [S1].", citations: [{
        citation_id: "S1", chunk_id: "chunk-a", document_id: "collection-a-doc-1",
        filename: "collection-a-report-1.pdf", page_number: 1, section_heading: null, source_label: "Page 1",
      }], insufficient_evidence: false,
    })));

    expect(screen.queryByText("Stale answer from A [S1].")).not.toBeInTheDocument();
    expect(composer).toHaveValue("New draft in collection B");
    expect(screen.queryByRole("button", { name: /S1 · collection-a/ })).not.toBeInTheDocument();
  });

  it("isolates pending answers from a newly opened conversation and New chat", async () => {
    const answers = [deferred<Response>(), deferred<Response>()];
    let answerIndex = 0;
    const submittedConversationIds: Array<string | null> = [];
    const histories: Record<string, ReturnType<typeof deferred<Response>>> = {
      "chat-one": deferred<Response>(), "chat-two": deferred<Response>(),
    };
    const historyRequests = { "chat-one": 0, "chat-two": 0 };
    const storedHistory: Record<string, Array<{
      message_id: string; role: "user" | "assistant"; content: string; citations: never[];
    }>> = { "chat-one": [], "chat-two": [] };
    runtimeFetch.mockImplementation(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith("/api/medical/laboratory/records")) return twoCollectionRecords();
      if (url.includes("/documents/workspace")) return response({ documents: documentRows("collection-a") });
      if (url.includes("/chat/conversations/") && url.includes("?record_id=")) {
        const id = url.includes("chat-one") ? "chat-one" : "chat-two";
        historyRequests[id] += 1;
        if (historyRequests[id] > 1) return response({ messages: storedHistory[id] });
        return histories[id].promise;
      }
      if (url.includes("/chat/conversations") && init?.method !== "POST") return response({ conversations: [
        { conversation_id: "chat-one", title: "Conversation one", updated_at: "2026-12-15" },
        { conversation_id: "chat-two", title: "Conversation two", updated_at: "2026-12-15" },
      ] });
      if (url.endsWith("/api/medical/chat/stream") && init?.method === "POST") {
        const payload = JSON.parse(String(init.body)) as { conversation_id: string | null };
        submittedConversationIds.push(payload.conversation_id);
        if (answerIndex < answers.length) return answers[answerIndex++].promise;
        return response({ conversation_id: "chat-new", answer: "Answer in new chat", citations: [], insufficient_evidence: false });
      }
      throw new Error(`Unexpected request ${url}`);
    });

    render(<MedicalChatWorkspace enabled readiness="ready" onViewSource={onViewSource} />);
    fireEvent.click(await screen.findByRole("button", { name: /Collection with 1 document/ }));
    expect(await screen.findByText("1 document is ready for questions.")).toBeVisible();
    fireEvent.click(await screen.findByRole("button", { name: "Conversation one" }));
    storedHistory["chat-one"] = [{ message_id: "one-history", role: "assistant", content: "Existing one", citations: [] }];
    await act(async () => histories["chat-one"].resolve(response({ messages: storedHistory["chat-one"] })));
    fireEvent.change(screen.getByRole("textbox", { name: "Ask about your medical documents" }), { target: { value: "Pending in one" } });
    fireEvent.click(screen.getByRole("button", { name: "Send question" }));

    fireEvent.click(screen.getByRole("button", { name: "Conversation two" }));
    storedHistory["chat-two"] = [{ message_id: "two-history", role: "assistant", content: "Existing two", citations: [] }];
    await act(async () => histories["chat-two"].resolve(response({ messages: storedHistory["chat-two"] })));
    expect(await screen.findByText("Existing two")).toBeVisible();
    storedHistory["chat-one"] = [...storedHistory["chat-one"],
      { message_id: "late-user", role: "user", content: "Pending in one", citations: [] },
      { message_id: "late-answer", role: "assistant", content: "Late answer in one", citations: [] },
    ];
    await act(async () => answers[0].resolve(response({
      conversation_id: "chat-one", answer: "Late answer in one", citations: [], insufficient_evidence: false,
    })));
    expect(screen.queryByText("Late answer in one")).not.toBeInTheDocument();
    expect(screen.getByText("Existing two")).toBeVisible();
    fireEvent.click(screen.getByRole("button", { name: "Conversation one" }));
    expect(await screen.findByText("Late answer in one")).toBeVisible();
    expect(screen.getByText("Existing one")).toBeVisible();

    fireEvent.click(screen.getByRole("button", { name: "Conversation two" }));
    expect(await screen.findByText("Existing two")).toBeVisible();
    fireEvent.change(screen.getByRole("textbox", { name: "Ask about your medical documents" }), { target: { value: "Pending in two" } });
    fireEvent.click(screen.getByRole("button", { name: "Send question" }));
    fireEvent.click(screen.getByRole("button", { name: /New chat/ }));
    await act(async () => answers[1].resolve(response({
      conversation_id: "chat-two", answer: "Late answer in two", citations: [], insufficient_evidence: false,
    })));
    expect(screen.queryByText("Late answer in two")).not.toBeInTheDocument();
    expect(screen.queryByText("Existing two")).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Send question" }));
    expect(await screen.findByText("Answer in new chat")).toBeVisible();
    expect(submittedConversationIds).toEqual(["chat-one", "chat-two", null]);
  });

  it("keeps the latest collection documents and conversation list when older reads finish last", async () => {
    const documentReads = [deferred<Response>(), deferred<Response>()];
    const conversationReads = [deferred<Response>(), deferred<Response>()];
    let documentIndex = 0;
    let conversationIndex = 0;
    runtimeFetch.mockImplementation((input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith("/api/medical/laboratory/records")) return Promise.resolve(twoCollectionRecords());
      if (url.includes("/documents/workspace")) return documentReads[documentIndex++].promise;
      if (url.includes("/chat/conversations?record_id=")) return conversationReads[conversationIndex++].promise;
      throw new Error(`Unexpected request ${url}`);
    });

    render(<MedicalChatWorkspace enabled readiness="ready" onViewSource={onViewSource} />);
    fireEvent.click(await screen.findByRole("button", { name: /Collection with 1 document/ }));
    await waitFor(() => expect(documentIndex).toBe(1));
    fireEvent.click(screen.getByRole("button", { name: /Collection with 2 documents/ }));
    await waitFor(() => expect(documentIndex).toBe(2));

    await act(async () => {
      documentReads[0].resolve(response({ documents: documentRows("collection-a") }));
      conversationReads[0].resolve(response({ conversations: [
        { conversation_id: "chat-a", title: "Stale collection A history", updated_at: "2026-12-15" },
      ] }));
    });
    expect(screen.getByText("Loading collection documents…")).toBeVisible();
    expect(screen.getByText("Loading conversation history…")).toBeVisible();
    expect(screen.queryByText("collection-a-report-1.pdf")).not.toBeInTheDocument();

    await act(async () => {
      documentReads[1].resolve(response({ documents: documentRows("collection-b", 2) }));
      conversationReads[1].resolve(response({ conversations: [
        { conversation_id: "chat-b", title: "Collection B history", updated_at: "2026-12-15" },
      ] }));
    });
    expect(await screen.findByText("2 documents are ready for questions.")).toBeVisible();
    expect(await screen.findByRole("button", { name: "Collection B history" })).toBeVisible();
    expect(screen.getByText("2 documents are ready for questions.")).toBeVisible();
    expect(screen.queryByText("collection-a-report-1.pdf")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Collection B history" })).toBeVisible();
    expect(screen.queryByRole("button", { name: "Stale collection A history" })).not.toBeInTheDocument();
  });

  it("does not surface a failed document read after switching collections", async () => {
    const staleDocuments = deferred<Response>();
    runtimeFetch.mockImplementation((input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith("/api/medical/laboratory/records")) return Promise.resolve(twoCollectionRecords());
      if (url.includes("/documents/workspace")) return url.includes("collection-a")
        ? staleDocuments.promise : Promise.resolve(response({ documents: documentRows("collection-b", 2) }));
      if (url.includes("/chat/conversations")) return Promise.resolve(response({ conversations: [] }));
      throw new Error(`Unexpected request ${url}`);
    });
    render(<MedicalChatWorkspace enabled readiness="ready" onViewSource={onViewSource} />);
    fireEvent.click(await screen.findByRole("button", { name: /Collection with 1 document/ }));
    await waitFor(() => expect(runtimeFetch.mock.calls.filter(([url]) => String(url).includes("/documents/workspace"))).toHaveLength(1));
    fireEvent.click(screen.getByRole("button", { name: /Collection with 2 documents/ }));
    expect(await screen.findByText("2 documents are ready for questions.")).toBeVisible();
    await act(async () => staleDocuments.reject(new Error("stale collection A failure")));
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    expect(screen.getByText("2 documents are ready for questions.")).toBeVisible();
  });

  it("uses only the latest conversation history response", async () => {
    const histories = { one: deferred<Response>(), two: deferred<Response>() };
    runtimeFetch.mockImplementation((input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith("/api/medical/laboratory/records")) return Promise.resolve(response({ records: [{ record_id: "collection-a", document_count: 1, report_count: 1 }] }));
      if (url.includes("/documents/workspace")) return Promise.resolve(response({ documents: documentRows("collection-a") }));
      if (url.includes("/chat/conversations/") && url.includes("?record_id=")) return url.includes("chat-one") ? histories.one.promise : histories.two.promise;
      if (url.includes("/chat/conversations")) return Promise.resolve(response({ conversations: [
        { conversation_id: "chat-one", title: "Conversation one", updated_at: "2026-12-15" },
        { conversation_id: "chat-two", title: "Conversation two", updated_at: "2026-12-15" },
      ] }));
      throw new Error(`Unexpected request ${url}`);
    });

    render(<MedicalChatWorkspace enabled readiness="ready" onViewSource={onViewSource} />);
    expect(await screen.findByRole("button", { name: "Conversation one" })).toBeVisible();
    fireEvent.click(screen.getByRole("button", { name: "Conversation one" }));
    fireEvent.click(screen.getByRole("button", { name: "Conversation two" }));
    await act(async () => histories.two.resolve(response({ messages: [
      { message_id: "two", role: "assistant", content: "Only conversation two", citations: [] },
    ] })));
    expect(await screen.findByText("Only conversation two")).toBeVisible();
    await act(async () => histories.one.resolve(response({ messages: [
      { message_id: "one", role: "assistant", content: "Stale conversation one", citations: [] },
    ] })));
    expect(screen.getByText("Only conversation two")).toBeVisible();
    expect(screen.queryByText("Stale conversation one")).not.toBeInTheDocument();
  });

  it("submits only once when the form receives rapid repeated submit events", async () => {
    const answer = deferred<Response>();
    let chatRequests = 0;
    runtimeFetch.mockImplementation((input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith("/api/medical/laboratory/records")) return Promise.resolve(response({ records: [{ record_id: "collection-a", document_count: 1, report_count: 1 }] }));
      if (url.includes("/documents/workspace")) return Promise.resolve(response({ documents: documentRows("collection-a") }));
      if (url.includes("/chat/conversations")) return Promise.resolve(response({ conversations: [] }));
      if (url.endsWith("/api/medical/chat/stream")) {
        chatRequests += 1;
        return chatRequests === 1 ? answer.promise : Promise.resolve(response({
          conversation_id: "chat-a", answer: "Second synthetic answer", citations: [], insufficient_evidence: false,
        }));
      }
      throw new Error(`Unexpected request ${url}`);
    });
    render(<MedicalChatWorkspace enabled readiness="ready" onViewSource={onViewSource} />);
    expect(await screen.findByText("1 document is ready for questions.")).toBeVisible();
    const composer = screen.getByRole("textbox", { name: "Ask about your medical documents" });
    fireEvent.change(composer, { target: { value: "Synthetic question" } });
    const form = composer.closest("form");
    expect(form).not.toBeNull();
    act(() => {
      fireEvent.submit(form!);
      fireEvent.submit(form!);
    });
    await waitFor(() => expect(runtimeFetch.mock.calls.filter(([url]) => String(url).endsWith("/api/medical/chat/stream"))).toHaveLength(1));
    await act(async () => answer.resolve(response({ conversation_id: "chat-a", answer: "Synthetic answer", citations: [], insufficient_evidence: false })));
    expect(await screen.findByText("Synthetic answer")).toBeVisible();
    fireEvent.change(composer, { target: { value: "A later question" } });
    fireEvent.click(screen.getByRole("button", { name: "Send question" }));
    expect(await screen.findByText("Second synthetic answer")).toBeVisible();
    expect(chatRequests).toBe(2);
  });

  it("waits for the terminal cancellation event and preserves a newer draft", async () => {
    const terminal = deferred<Extract<MedicalStreamEvent, { type: "completed" | "cancelled" }>>();
    streamMedicalChat.mockImplementation(async (_body, _signal, onEvent) => {
      onEvent({ type: "started", request_id: "server-execution", conversation_id: "chat-a", record_id: "collection-a", model: "synthetic" });
      return terminal.promise;
    });
    render(<MedicalChatWorkspace enabled readiness="ready" onViewSource={onViewSource} />);
    expect(await screen.findByText("1 document is ready for questions.")).toBeVisible();
    const composer = await screen.findByRole("textbox", { name: "Ask about your medical documents" });
    fireEvent.change(composer, { target: { value: "Original synthetic question" } });
    fireEvent.click(screen.getByRole("button", { name: "Send question" }));
    await waitFor(() => expect(streamMedicalChat).toHaveBeenCalledTimes(1));
    fireEvent.change(composer, { target: { value: "Newer draft must remain" } });
    fireEvent.click(await screen.findByRole("button", { name: "Stop" }));

    await waitFor(() => expect(cancelMedicalExecution).toHaveBeenCalledWith("server-execution"));
    expect(screen.queryByText(/Stopped\. No incomplete Medical conversation turn/)).not.toBeInTheDocument();
    expect(screen.getByText(/Stop requested; waiting for a confirmed/)).toBeVisible();
    await act(async () => terminal.resolve({ type: "cancelled", request_id: "server-execution" }));

    expect(await screen.findByText(/Stopped\. No incomplete Medical conversation turn was saved/)).toBeVisible();
    expect(composer).toHaveValue("Newer draft must remain");
    expect(screen.queryByText("Original synthetic question")).not.toBeInTheDocument();
  });

  it("shows the completed saved answer when generation wins a stop race", async () => {
    const terminal = deferred<Extract<MedicalStreamEvent, { type: "completed" | "cancelled" }>>();
    streamMedicalChat.mockImplementation(async (_body, _signal, onEvent) => {
      onEvent({ type: "started", request_id: "server-execution", conversation_id: "chat-a", record_id: "collection-a", model: "synthetic" });
      return terminal.promise;
    });
    render(<MedicalChatWorkspace enabled readiness="ready" onViewSource={onViewSource} />);
    expect(await screen.findByText("1 document is ready for questions.")).toBeVisible();
    const composer = await screen.findByRole("textbox", { name: "Ask about your medical documents" });
    fireEvent.change(composer, { target: { value: "Synthetic question" } });
    fireEvent.click(screen.getByRole("button", { name: "Send question" }));
    fireEvent.click(await screen.findByRole("button", { name: "Stop" }));
    await waitFor(() => expect(cancelMedicalExecution).toHaveBeenCalledWith("server-execution"));
    await act(async () => terminal.resolve({
      type: "completed", request_id: "server-execution", conversation_id: "chat-a", record_id: "collection-a",
      answer: { answer: "The saved synthetic answer.", citations: [], insufficient_evidence: false },
    }));

    expect(await screen.findByText("The saved synthetic answer.")).toBeVisible();
    expect(screen.getByText(/answer completed before the stop request took effect/i)).toBeVisible();
    expect(runtimeFetch.mock.calls.filter(([url]) => String(url).endsWith("/api/medical/chat/stream"))).toHaveLength(0);
  });

  it("keeps monitoring the answer when the Stop endpoint fails", async () => {
    const terminal = deferred<Extract<MedicalStreamEvent, { type: "completed" | "cancelled" }>>();
    cancelMedicalExecution.mockRejectedValue(new Error("Stop was not confirmed."));
    streamMedicalChat.mockImplementation(async (_body, _signal, onEvent) => {
      onEvent({ type: "started", request_id: "server-execution", conversation_id: "chat-a", record_id: "collection-a", model: "synthetic" });
      return terminal.promise;
    });
    render(<MedicalChatWorkspace enabled readiness="ready" onViewSource={onViewSource} />);
    expect(await screen.findByText("1 document is ready for questions.")).toBeVisible();
    const composer = await screen.findByRole("textbox", { name: "Ask about your medical documents" });
    fireEvent.change(composer, { target: { value: "Synthetic question" } });
    fireEvent.click(screen.getByRole("button", { name: "Send question" }));
    fireEvent.click(await screen.findByRole("button", { name: "Stop" }));

    expect(await screen.findByText(/Stop is not confirmed\. The original answer stream is still being monitored/)).toBeVisible();
    expect(composer).toBeEnabled();
    await act(async () => terminal.resolve({
      type: "completed", request_id: "server-execution", conversation_id: "chat-a", record_id: "collection-a",
      answer: { answer: "Answer completed after the failed Stop request.", citations: [], insufficient_evidence: false },
    }));
    expect(await screen.findByText("Answer completed after the failed Stop request.")).toBeVisible();
  });

  it("keeps an interrupted existing-chat draft uncertain despite older identical history and requires explicit retry choice", async () => {
    const questionText = "What does the report say?";
    const newerDraft = "A newer draft during history reconciliation";
    const pendingHistory = deferred<Response>();
    let existingHistoryReads = 0;
    const priorMessages = [
      { message_id: "old-user", role: "user" as const, content: questionText, citations: [] },
      { message_id: "old-answer", role: "assistant" as const, content: "An older answer.", citations: [] },
    ];
    runtimeFetch.mockImplementation(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith("/api/medical/laboratory/records")) return response({ records: [{ record_id: "collection-a", document_count: 1, report_count: 1 }] });
      if (url.includes("/documents/workspace")) return response({ documents: documentRows("collection-a") });
      if (url.includes("/chat/conversations/chat-existing")) {
        existingHistoryReads += 1;
        return existingHistoryReads === 1 ? response({ messages: priorMessages })
          : existingHistoryReads === 2 ? pendingHistory.promise : response({ messages: priorMessages });
      }
      if (url.includes("/chat/conversations/chat-other")) return response({ messages: [
        { message_id: "other-history", role: "assistant", content: "Other conversation history.", citations: [] },
      ] });
      if (url.includes("/chat/conversations")) return response({ conversations: [{
        conversation_id: "chat-existing", title: "Earlier conversation", updated_at: "2026-12-15",
      }, { conversation_id: "chat-other", title: "Other conversation", updated_at: "2026-12-15" }] });
      throw new Error(`Unexpected request ${url}`);
    });
    streamMedicalChat.mockImplementationOnce(async (_body, _signal, onEvent) => {
      onEvent({ type: "started", request_id: "uncertain-execution", conversation_id: "chat-existing", record_id: "collection-a", model: "synthetic" });
      throw new MedicalChatStreamError("Connection interrupted", true, "connection_lost");
    });
    streamMedicalChat.mockImplementationOnce(async (_body, _signal, onEvent) => {
      onEvent({ type: "started", request_id: "retry-execution", conversation_id: "chat-existing", record_id: "collection-a", model: "synthetic" });
      return { type: "completed", request_id: "retry-execution", conversation_id: "chat-existing", record_id: "collection-a",
        answer: { answer: "Answer after explicit retry.", citations: [], insufficient_evidence: false } };
    });

    render(<MedicalChatWorkspace enabled readiness="ready" onViewSource={onViewSource} />);
    expect(await screen.findByText("1 document is ready for questions.")).toBeVisible();
    fireEvent.click(await screen.findByRole("button", { name: "Earlier conversation" }));
    expect(await screen.findByText("An older answer.")).toBeVisible();
    const composer = screen.getByRole("textbox", { name: "Ask about your medical documents" });
    fireEvent.change(composer, { target: { value: questionText } });
    fireEvent.click(screen.getByRole("button", { name: "Send question" }));

    await waitFor(() => expect(existingHistoryReads).toBe(2));
    fireEvent.change(composer, { target: { value: newerDraft } });
    fireEvent.click(screen.getByRole("button", { name: "Other conversation" }));
    expect(await screen.findByText("Other conversation history.")).toBeVisible();
    await act(async () => pendingHistory.resolve(response({ messages: priorMessages })));
    expect(screen.queryByText("An older answer.")).not.toBeInTheDocument();
    expect(screen.getByText("Other conversation history.")).toBeVisible();
    expect(composer).toHaveValue(newerDraft);
    expect(screen.getByRole("button", { name: /Enable retry/ })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Refresh conversation history" })).toBeVisible();
    expect(streamMedicalChat).toHaveBeenCalledTimes(1);

    fireEvent.click(screen.getByRole("button", { name: "Refresh conversation history" }));
    expect(await screen.findByText(/history was refreshed, but it cannot identify this request's persistence/i)).toBeVisible();
    expect(composer).toHaveValue(newerDraft);
    expect(streamMedicalChat).toHaveBeenCalledTimes(1);

    fireEvent.click(screen.getByRole("button", { name: "Earlier conversation" }));
    expect(await screen.findByText("An older answer.")).toBeVisible();
    expect(screen.getByRole("button", { name: /Enable retry/ })).toBeEnabled();
    fireEvent.click(screen.getByRole("button", { name: /Enable retry/ }));
    expect(await screen.findByText(/No request was sent/i)).toBeVisible();
    expect(composer).toHaveValue(newerDraft);
    expect(streamMedicalChat).toHaveBeenCalledTimes(1);
    fireEvent.click(screen.getByRole("button", { name: "Send question" }));
    expect(await screen.findByText("Answer after explicit retry.")).toBeVisible();
    expect(streamMedicalChat.mock.calls[1][0]).toMatchObject({ question: newerDraft, conversation_id: "chat-existing" });
    expect(streamMedicalChat).toHaveBeenCalledTimes(2);
  });

  it("does not guess or activate a new conversation after interrupted new-chat execution", async () => {
    runtimeFetch.mockImplementation(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith("/api/medical/laboratory/records")) return response({ records: [{ record_id: "collection-a", document_count: 1, report_count: 1 }] });
      if (url.includes("/documents/workspace")) return response({ documents: documentRows("collection-a") });
      if (url.includes("/chat/conversations")) return response({ conversations: [] });
      throw new Error(`Unexpected request ${url}`);
    });
    streamMedicalChat.mockImplementationOnce(async (_body, _signal, onEvent) => {
      onEvent({ type: "started", request_id: "new-chat-execution", conversation_id: "server-created-chat", record_id: "collection-a", model: "synthetic" });
      throw new MedicalChatStreamError("Connection interrupted", true, "connection_lost");
    });
    render(<MedicalChatWorkspace enabled readiness="ready" onViewSource={onViewSource} />);
    expect(await screen.findByText("1 document is ready for questions.")).toBeVisible();
    const composer = await screen.findByRole("textbox", { name: "Ask about your medical documents" });
    fireEvent.change(composer, { target: { value: "New conversation question" } });
    fireEvent.click(screen.getByRole("button", { name: "Send question" }));

    expect(await screen.findByText(/outcome remains uncertain/i)).toBeVisible();
    expect(composer).toHaveValue("New conversation question");
    expect(screen.queryByText(/server-created-chat/)).not.toBeInTheDocument();
    expect(document.querySelector(".medical-chat-message.user")).not.toBeInTheDocument();
    expect(streamMedicalChat).toHaveBeenCalledTimes(1);
  });

  it("retains uncertainty and draft after history failure and does not overwrite a newer draft", async () => {
    let failHistory = false;
    runtimeFetch.mockImplementation(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith("/api/medical/laboratory/records")) return response({ records: [{ record_id: "collection-a", document_count: 1, report_count: 1 }] });
      if (url.includes("/documents/workspace")) return response({ documents: documentRows("collection-a") });
      if (url.includes("/chat/conversations")) {
        if (failHistory) throw new Error("Synthetic history unavailable");
        return response({ conversations: [] });
      }
      throw new Error(`Unexpected request ${url}`);
    });
    streamMedicalChat.mockImplementationOnce(async (_body, _signal, onEvent) => {
      onEvent({ type: "started", request_id: "uncertain-new", conversation_id: "unknown-chat", record_id: "collection-a", model: "synthetic" });
      failHistory = true;
      throw new MedicalChatStreamError("Connection interrupted", true, "connection_lost");
    });

    render(<MedicalChatWorkspace enabled readiness="ready" onViewSource={onViewSource} />);
    expect(await screen.findByText("1 document is ready for questions.")).toBeVisible();
    const composer = screen.getByRole("textbox", { name: "Ask about your medical documents" });
    fireEvent.change(composer, { target: { value: "Question whose outcome is unknown" } });
    fireEvent.click(screen.getByRole("button", { name: "Send question" }));
    expect(await screen.findByText(/outcome remains uncertain/i)).toBeVisible();
    fireEvent.change(composer, { target: { value: "Newer draft entered during reconciliation" } });
    fireEvent.click(screen.getByRole("button", { name: "Refresh conversation history" }));

    expect(await screen.findByText(/history could not be refreshed/i)).toBeVisible();
    expect(composer).toHaveValue("Newer draft entered during reconciliation");
    expect(screen.getByRole("button", { name: /Enable retry/ })).toBeVisible();
    expect(streamMedicalChat).toHaveBeenCalledTimes(1);
  });

  it("does not issue follow-up reads when an Ask AI request resolves after unmount", async () => {
    const answer = deferred<Response>();
    runtimeFetch.mockImplementation((input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith("/api/medical/laboratory/records")) return Promise.resolve(response({ records: [{ record_id: "collection-a", document_count: 1, report_count: 1 }] }));
      if (url.includes("/documents/workspace")) return Promise.resolve(response({ documents: documentRows("collection-a") }));
      if (url.includes("/chat/conversations")) return Promise.resolve(response({ conversations: [] }));
      if (url.endsWith("/api/medical/chat/stream")) return answer.promise;
      throw new Error(`Unexpected request ${url}`);
    });
    const view = render(<MedicalChatWorkspace enabled readiness="ready" onViewSource={onViewSource} />);
    expect(await screen.findByText("1 document is ready for questions.")).toBeVisible();
    fireEvent.change(screen.getByRole("textbox", { name: "Ask about your medical documents" }), { target: { value: "Pending synthetic question" } });
    fireEvent.click(screen.getByRole("button", { name: "Send question" }));
    await waitFor(() => expect(runtimeFetch.mock.calls.filter(([url]) => String(url).endsWith("/api/medical/chat/stream"))).toHaveLength(1));
    const requestCount = runtimeFetch.mock.calls.length;
    view.unmount();
    await act(async () => answer.resolve(response({ conversation_id: "chat-a", answer: "Late after unmount", citations: [], insufficient_evidence: false })));
    expect(runtimeFetch).toHaveBeenCalledTimes(requestCount);
  });
});
