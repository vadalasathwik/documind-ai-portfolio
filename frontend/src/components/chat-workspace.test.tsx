import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ChatWorkspace } from "./chat-workspace";
import { SessionProvider } from "@/lib/session-context";

vi.mock("@/lib/conversations-api", () => ({ conversationsApi: { list: async () => ({ items: [], total: 0 }), save: async () => ({}), remove: async () => undefined, recordUsage: async () => undefined, import: async () => ({ imported: 0, already_imported: false }) } }));

const renderWorkspace = () => render(<SessionProvider><ChatWorkspace /></SessionProvider>);

function eventStream(text: string) {
  const encoder = new TextEncoder();
  const events = [
    `event: started\ndata: {"request_id":"r1","model":"qwen3.5:9b"}\n\n`,
    `event: delta\ndata: {"text":${JSON.stringify(text)}}\n\n`,
    `event: completed\ndata: {"message":{"role":"assistant","content":${JSON.stringify(text)}},"metrics":{"backend_inference_duration_ms":1120,"end_to_end_request_duration_ms":1300,"time_to_first_token_ms":250,"model_load_duration_ms":100,"generated_tokens":4,"prompt_tokens":9,"tokens_per_second":3.6}}\n\n`,
  ];
  return new Response(new ReadableStream({ start(controller) { events.forEach((event) => controller.enqueue(encoder.encode(event))); controller.close(); } }), { status: 200 });
}

describe("ChatWorkspace", () => {
  beforeEach(() => {
    vi.stubGlobal("fetch", vi.fn().mockImplementation((input: RequestInfo | URL) => {
      if (String(input).endsWith("/api/runtime")) return Promise.resolve(Response.json({ environment: "testing", isolated: true, rag_enabled: true, runtime_id: "unit-test" }));
      if (String(input).endsWith("/api/runtime")) return Promise.resolve(Response.json({ environment: "testing", isolated: true, rag_enabled: true, runtime_id: "unit-test" }));
      if (String(input).endsWith("/api/health")) return Promise.resolve(Response.json({ status: "ok", backend_available: true, ollama_available: true, configured_model: "qwen3.5:9b", model_available: true, version: "0.1.0", context_length: 4096, max_output_tokens: 1024, system_prompt_estimated_tokens: 96 }));
      if (String(input).endsWith("/api/resources/usage")) return Promise.resolve(Response.json({ window: "utc_day", requests_used: 0, requests_limit: 100, tokens_consumed: 0, tokens_reserved: 0, tokens_limit: 50000 }));
      return Promise.resolve(eventStream("A local answer."));
    }));
  });

  it("submits a prompt and renders streamed markdown response", async () => {
    renderWorkspace();
    const user = userEvent.setup();
    await user.type(screen.getByRole("textbox", { name: "Message DocuMind AI" }), "Explain this concept");
    await user.keyboard("{Enter}");
    expect(await screen.findByText("A local answer.")).toBeInTheDocument();
    expect(screen.getAllByText("Explain this concept")).toHaveLength(3);
    expect(screen.getByText(/4 tokens/)).toBeInTheDocument();
  });

  it("does not submit whitespace or IME composition and sends only once for repeated Enter", async () => {
    renderWorkspace();
    const composer = screen.getByRole("textbox", { name: "Message DocuMind AI" });
    await waitFor(() => expect(screen.getByTestId("conversation-storage-status")).toHaveAttribute("data-state", "ready"));
    fireEvent.change(composer, { target: { value: "   " } });
    fireEvent.keyDown(composer, { key: "Enter", code: "Enter" });
    expect(composer).toHaveValue("   ");
    expect(vi.mocked(fetch).mock.calls.filter(([input]) => String(input).endsWith("/api/chat"))).toHaveLength(0);

    fireEvent.change(composer, { target: { value: "A composed synthetic prompt" } });
    fireEvent.keyDown(composer, { key: "Enter", code: "Enter", isComposing: true, keyCode: 229 });
    expect(composer).toHaveValue("A composed synthetic prompt");
    expect(vi.mocked(fetch).mock.calls.filter(([input]) => String(input).endsWith("/api/chat"))).toHaveLength(0);

    await waitFor(() => expect(screen.getByRole("button", { name: "Send message" })).toBeEnabled());
    fireEvent.keyDown(composer, { key: "Enter", code: "Enter" });
    fireEvent.keyDown(composer, { key: "Enter", code: "Enter", repeat: true });
    await screen.findByText("A local answer.");
    expect(vi.mocked(fetch).mock.calls.filter(([input]) => String(input).endsWith("/api/chat"))).toHaveLength(1);
    expect(screen.getAllByTestId("message-user")).toHaveLength(1);
  });

  it("creates a new chat and keeps conversation navigation in the session", async () => {
    renderWorkspace();
    const user = userEvent.setup();
    await user.type(screen.getByRole("textbox", { name: "Message DocuMind AI" }), "First question");
    await user.keyboard("{Enter}");
    await screen.findByText("A local answer.");
    await user.click(screen.getByRole("button", { name: "New conversation" }));
    expect(screen.getByTestId("welcome")).toBeInTheDocument();
    expect(screen.getByRole("navigation", { name: "Conversation history" })).toHaveTextContent("First question");
  });

  it("sends the full conversation history on a follow-up", async () => {
    renderWorkspace();
    const user = userEvent.setup();
    const composer = screen.getByRole("textbox", { name: "Message DocuMind AI" });
    await user.type(composer, "First question");
    await user.keyboard("{Enter}");
    await screen.findByText("A local answer.");
    await user.type(composer, "Follow-up question");
    await user.keyboard("{Enter}");
    await waitFor(() => expect(vi.mocked(fetch).mock.calls.filter(([input]) => String(input).endsWith("/api/chat"))).toHaveLength(2));
    const chatCall = vi.mocked(fetch).mock.calls.filter(([input]) => String(input).endsWith("/api/chat")).at(-1);
    const body = JSON.parse(String(chatCall?.[1]?.body)) as { messages: { role: string; content: string }[] };
    expect(body.messages.map((message) => message.role)).toEqual(["user", "assistant", "user"]);
  });

  it("regenerates a completed assistant response", async () => {
    renderWorkspace();
    const user = userEvent.setup();
    await user.type(screen.getByRole("textbox", { name: "Message DocuMind AI" }), "Please answer");
    await user.keyboard("{Enter}");
    await screen.findByText("A local answer.");
    await user.click(screen.getByRole("button", { name: "Regenerate response" }));
    await waitFor(() => expect(vi.mocked(fetch).mock.calls.filter(([input]) => String(input).endsWith("/api/chat"))).toHaveLength(2));
    expect(await screen.findByText("A local answer.")).toBeInTheDocument();
  });

  it("edits a user prompt into a new branch and switches without losing the original", async () => {
    renderWorkspace();
    const user = userEvent.setup();
    const composer = screen.getByRole("textbox", { name: "Message DocuMind AI" });
    await user.type(composer, "Original question");
    await user.keyboard("{Enter}");
    await screen.findByText("A local answer.");

    await user.click(screen.getByRole("button", { name: "Edit and branch from this message" }));
    const edit = screen.getByRole("textbox", { name: "Edit message" });
    await user.clear(edit);
    await user.type(edit, "Edited question");
    await user.click(screen.getByRole("button", { name: "Submit as new branch" }));
    await waitFor(() => expect(vi.mocked(fetch).mock.calls.filter(([input]) => String(input).endsWith("/api/chat"))).toHaveLength(2));
    await screen.findByText("A local answer.");

    const calls = vi.mocked(fetch).mock.calls.filter(([input]) => String(input).endsWith("/api/chat"));
    const editedRequest = JSON.parse(String(calls[1][1]?.body)) as { messages: { role: string; content: string }[] };
    expect(editedRequest.messages.map((message) => message.content)).toEqual(["Edited question"]);
    expect(screen.getByLabelText("Conversation branch")).toHaveTextContent("2 / 2");
    await user.click(screen.getByRole("button", { name: "Previous branch" }));
    await waitFor(() => expect(screen.getByTestId("message-user")).toHaveTextContent("Original question"));
    expect(screen.getByLabelText("Conversation branch")).toHaveTextContent("1 / 2");
  });

  it("opens a fenced artifact in a safe preview and closes with Escape", async () => {
    vi.mocked(fetch).mockImplementation((input: RequestInfo | URL) => {
      if (String(input).endsWith("/api/runtime")) return Promise.resolve(Response.json({ environment: "testing", isolated: true, rag_enabled: true, runtime_id: "unit-test" }));
      if (String(input).endsWith("/api/health")) return Promise.resolve(Response.json({ status: "ok", backend_available: true, ollama_available: true, configured_model: "qwen3.5:9b", model_available: true, version: "0.1.0", context_length: 4096, max_output_tokens: 1024, system_prompt_estimated_tokens: 96 }));
      return Promise.resolve(eventStream("```python\nprint('safe')\n~~~\n```"));
    });
    renderWorkspace();
    const user = userEvent.setup();
    await user.type(screen.getByRole("textbox", { name: "Message DocuMind AI" }), "Give me code");
    await user.keyboard("{Enter}");
    await user.click(await screen.findByRole("button", { name: "Open python in preview" }));
    expect(screen.getByRole("dialog", { name: "PYTHON artifact 1" })).toBeInTheDocument();
    expect(screen.getByTestId("artifact-preview")).toHaveTextContent("~~~");
    await user.keyboard("{Escape}");
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
  });

  it("shows a retry action after a request error", async () => {
    let failChat = true;
    vi.mocked(fetch).mockImplementation((input: RequestInfo | URL) => {
      if (String(input).endsWith("/api/runtime")) return Promise.resolve(Response.json({ environment: "testing", isolated: true, rag_enabled: true, runtime_id: "unit-test" }));
      if (String(input).endsWith("/api/health")) return Promise.resolve(Response.json({ status: "ok", backend_available: true, ollama_available: true, configured_model: "qwen3.5:9b", model_available: true, version: "0.1.0", context_length: 4096, max_output_tokens: 1024, system_prompt_estimated_tokens: 96 }));
      if (String(input).endsWith("/api/resources/usage")) return Promise.resolve(Response.json({ window: "utc_day", requests_used: 0, requests_limit: 100, tokens_consumed: 0, tokens_reserved: 0, tokens_limit: 50000 }));
      if (failChat) {
        failChat = false;
        return Promise.resolve(Response.json({ error: { message: "Unavailable", code: "provider_unavailable" } }, { status: 503 }));
      }
      return Promise.resolve(eventStream("A local answer."));
    });
    renderWorkspace();
    const user = userEvent.setup();
    await user.type(screen.getByRole("textbox", { name: "Message DocuMind AI" }), "Hello");
    await user.keyboard("{Enter}");
    expect(await screen.findByText("Unavailable")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByText("A local answer.")).toBeInTheDocument();
  });

  it("stops an in-flight stream and keeps the partial answer", async () => {
    vi.mocked(fetch).mockImplementation((input: RequestInfo | URL, init?: RequestInit) => {
      if (String(input).endsWith("/api/runtime")) return Promise.resolve(Response.json({ environment: "testing", isolated: true, rag_enabled: true, runtime_id: "unit-test" }));
      if (String(input).endsWith("/api/health")) return Promise.resolve(Response.json({ status: "ok", backend_available: true, ollama_available: true, configured_model: "qwen3.5:9b", model_available: true, version: "0.1.0", context_length: 4096, max_output_tokens: 1024, system_prompt_estimated_tokens: 96 }));
      const encoder = new TextEncoder();
      const signal = init?.signal;
      return Promise.resolve(new Response(new ReadableStream({
        start(stream) {
          stream.enqueue(encoder.encode("event: started\ndata: {\"request_id\":\"r1\",\"model\":\"qwen\"}\n\n"));
          stream.enqueue(encoder.encode("event: delta\ndata: {\"text\":\"Partial answer\"}\n\n"));
          signal?.addEventListener("abort", () => stream.error(new DOMException("Aborted", "AbortError")), { once: true });
        },
      })));
    });
    renderWorkspace();
    const user = userEvent.setup();
    await user.type(screen.getByRole("textbox", { name: "Message DocuMind AI" }), "A long prompt");
    await user.keyboard("{Enter}");
    expect(await screen.findByText("Partial answer")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Stop generation" }));
    expect(await screen.findByText("Generation stopped")).toBeInTheDocument();
    expect(screen.getByText("Partial answer")).toBeInTheDocument();
  });

  it("gives all visible controls accessible names", () => {
    const { container } = render(<SessionProvider><ChatWorkspace /></SessionProvider>);
    const unnamed = [...container.querySelectorAll("button")].filter((button) => !button.getAttribute("aria-label") && !button.textContent?.trim());
    expect(unnamed).toEqual([]);
  });

  it("switches between light and dark themes", async () => {
    const getItem = vi.fn(() => null);
    Object.defineProperty(window, "localStorage", { configurable: true, value: { getItem, setItem: vi.fn() } });
    document.documentElement.dataset.theme = "light";
    renderWorkspace();
    await waitFor(() => expect(getItem).toHaveBeenCalledWith("documind-theme"));
    const toggle = screen.getAllByRole("button", { name: /Switch to dark theme/ })[0];
    fireEvent.click(toggle);
    await waitFor(() => expect(document.documentElement.dataset.theme).toBe("dark"));
    expect(screen.getAllByRole("button", { name: /Switch to light theme/ })).toHaveLength(1);
  });
});
