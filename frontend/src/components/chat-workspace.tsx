"use client";

import { FormEvent, useCallback, useEffect, useMemo, useRef, useState } from "react";
import ReactMarkdown from "react-markdown";
import rehypeHighlight from "rehype-highlight";
import rehypeSanitize from "rehype-sanitize";
import remarkGfm from "remark-gfm";
import {
  ArrowDown, ArrowRight, Check, Copy, Plus, Send, ShieldCheck, Trash2,
  Sparkles, Square, PencilLine,
} from "lucide-react";
import { ApiError, cancelExecution, getHealth, getResourceUsage, streamChat, type ApiMessage, type Health, type ResourceUsage } from "@/lib/api";
import { DocuMindLogo } from "@/components/brand/documind-logo";
import { BranchSwitcher } from "@/components/chat/branch-switcher";
import { ContextMeter } from "@/components/chat/context-meter";
import { InferenceMetrics } from "@/components/chat/inference-metrics";
import { LocalSessionStatus } from "@/components/chat/local-session-status";
import { ArtifactDrawer } from "@/components/artifacts/artifact-drawer";
import { calculateContextBudget } from "@/lib/chat/context-budget";
import {
  addMessage, conversationTokens, createConversation, getActivePath, pathToApiMessages,
  selectSibling, siblingPosition, updateMessage,
} from "@/lib/chat/conversation-tree";
import type { ConversationTree } from "@/lib/chat/types";
import { parseArtifacts } from "@/lib/artifacts/parser";
import { useSessionState } from "@/lib/session-context";
import { WorkspaceShell } from "@/components/workspace-shell";
import { useConversationAutoFollow } from "@/components/chat/use-conversation-auto-follow";
import { submitOnEnter } from "@/lib/chat/submit-on-enter";
import { conversationsApi } from "@/lib/conversations-api";

const starters = [
  { label: "Think through an idea", text: "Help me think through an idea and turn it into a clear plan." },
  { label: "Explain something", text: "Explain how async programming works using a small practical example." },
  { label: "Write with clarity", text: "Help me rewrite a paragraph so it is clear, concise, and natural." },
  { label: "Create a plan", text: "Help me make a practical plan for an upcoming project." },
  { label: "Learn something new", text: "Teach me a new concept with a simple example and a short practice question." },
];

export function ChatWorkspace() {
  const sessionState = useSessionState();
  const { general: session, persistence } = sessionState;
  const { conversations, setConversations, activeId, setActiveId, generating, setGenerating, editing, setEditing, artifact, setArtifact } = session;
  const input = session.draft;
  const setInput = session.setDraft;
  const [health, setHealth] = useState<Health | null>(null);
  const [dark, setDark] = useState(false);
  const [copied, setCopied] = useState<string | null>(null);
  const [storageError, setStorageError] = useState(false);
  const [requestError, setRequestError] = useState<string | null>(null);
  const [resourceUsage, setResourceUsage] = useState<ResourceUsage | null>(null);
  const [waitingForCapacity, setWaitingForCapacity] = useState(false);
  const textarea = useRef<HTMLTextAreaElement>(null);
  const scrollArea = useRef<HTMLDivElement>(null);
  const submissionLock = useRef(false);
  const activeExecutionRequest = useRef<string | null>(null);
  const active = conversations.find((chat) => chat.id === activeId) ?? null;
  const activePath = useMemo(() => active ? getActivePath(active) : [], [active]);
  const latestMessage = activePath.at(-1);
  const scrollVersion = `${activePath.length}:${latestMessage?.id ?? "welcome"}:${latestMessage?.state ?? ""}:${latestMessage?.content ?? ""}`;
  const { contentRef: scrollContentRef, showJump: showScrollJump, jumpToLatest, resumeFollowing,
    onScroll: onConversationScroll, onWheel: onConversationWheel, onTouchStart: onConversationTouchStart,
    onPointerDown: onConversationPointerDown, onKeyDown: onConversationKeyDown } = useConversationAutoFollow({ areaRef: scrollArea, conversationKey: activeId ?? "general:welcome", contentVersion: scrollVersion, memory: session.scrollMemory });
  const lastAssistant = [...activePath].reverse().find((message) => message.role === "assistant");
  const promptEstimate = health ? conversationTokens(active ?? createConversation(), health.system_prompt_estimated_tokens, input) : new TextEncoder().encode(input).length;
  const activeMessages = active ? getActivePath(active) : [];
  const utf8 = (value: string) => new TextEncoder().encode(value).length;
  const contextBudget = calculateContextBudget(
    promptEstimate,
    health?.context_length ?? 4096,
    health?.max_output_tokens ?? 1024,
    { system: health?.system_prompt_estimated_tokens ?? 0, history: activeMessages.reduce((sum, node) => sum + utf8(node.content), 0), evidence: 0, input: utf8(input), tools: 0 },
    health?.context_safety_margin_percent ?? 8,
  );
  const actualPromptTokens = input.trim() ? null : lastAssistant?.metrics?.prompt_tokens;
  const usageMessages = activePath.filter((node) => node.role === "assistant" && node.metrics);
  const usagePromptTokens = usageMessages.reduce((sum, node) => sum + (node.metrics?.prompt_tokens ?? 0), 0);
  const usageOutputTokens = usageMessages.reduce((sum, node) => sum + (node.metrics?.generated_tokens ?? 0), 0);
  const visibleArtifacts = useMemo(
    () => activePath.flatMap((node) => node.role === "assistant" ? parseArtifacts(node.content, node.id) : []),
    [activePath],
  );

  useEffect(() => {
    const refresh = () => getHealth().then(setHealth).catch(() => setHealth(null));
    refresh();
    const timer = window.setInterval(refresh, 15000);
    return () => window.clearInterval(timer);
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    void getResourceUsage(controller.signal).then(setResourceUsage).catch(() => undefined);
    return () => controller.abort();
  }, []);

  useEffect(() => {
    document.documentElement.dataset.theme = dark ? "dark" : "light";
  }, [dark]);

  useEffect(() => {
    const initial = window.setTimeout(() => { try { setDark(window.localStorage?.getItem("documind-theme") === "dark"); } catch { setDark(false); } }, 0);
    return () => window.clearTimeout(initial);
  }, []);

  const updateTree = useCallback((conversationId: string, transform: (tree: ConversationTree) => ConversationTree) => {
    setConversations((items) => items.map((tree) => tree.id === conversationId ? transform(tree) : tree));
  }, [setConversations]);

  const makeConversation = useCallback(() => {
    const conversation = createConversation();
    setConversations((items) => [conversation, ...items]);
    setActiveId(conversation.id);
    setArtifact(null);
    window.setTimeout(() => textarea.current?.focus(), 0);
  }, [setConversations, setActiveId, setArtifact]);

  const removeConversation = async (id: string) => {
    if (!window.confirm("Delete this conversation and its saved usage history? Uploaded documents will remain.")) return;
    try {
      await persistence.deleteConversation("general", id);
      if (activeId === id) {
        const next = conversations.find((item) => item.id !== id);
        if (next) setActiveId(next.id);
        else makeConversation();
      }
    } catch { setStorageError(true); }
  };

  useEffect(() => {
    const onShortcut = (event: globalThis.KeyboardEvent) => {
      if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === "k") {
        event.preventDefault();
        makeConversation();
      }
    };
    window.addEventListener("keydown", onShortcut);
    return () => window.removeEventListener("keydown", onShortcut);
  }, [makeConversation]);

  const generate = (conversationId: string, parentId: string | null, apiMessages: ApiMessage[], baseTree?: ConversationTree) => {
    setRequestError(null);
    if (generating || submissionLock.current) return false;
    const assistantId = crypto.randomUUID();
    const aborter = new AbortController();
    if (!session.beginGeneration({ conversationId, nodeId: assistantId, controller: aborter })) return false;
    submissionLock.current = true;
    setGenerating(true);
    const withAssistant = baseTree
      ? addMessage(baseTree, "assistant", "", parentId, { id: assistantId, state: "streaming" })
      : null;
    const requestTree = withAssistant ?? (() => {
      const current = conversations.find((tree) => tree.id === conversationId);
      return current ? addMessage(current, "assistant", "", parentId, { id: assistantId, state: "streaming" }) : null;
    })();
    if (withAssistant) {
      setConversations((items) => items.some((tree) => tree.id === conversationId)
        ? items.map((tree) => tree.id === conversationId ? withAssistant : tree)
        : [withAssistant, ...items]);
    } else {
      updateTree(conversationId, (tree) => addMessage(tree, "assistant", "", parentId, { id: assistantId, state: "streaming" }));
    }
    void (async () => {
      let requestId: string | null = null;
      let modelName: string | null = null;
      let completedSnapshot: ConversationTree | null = null;
      try {
        if (!requestTree) throw new Error("Conversation could not be prepared for local storage.");
        await persistence.persistNow("general", requestTree, { draft: "", status: "streaming", idempotency_key: assistantId });
        await streamChat(apiMessages, aborter.signal, (event) => {
          if (event.type === "started") { requestId = event.request_id; modelName = event.model; activeExecutionRequest.current = event.request_id; }
          if (event.type === "activity") {
            if (["workflow_admission", "inference_admission"].includes(event.node) && event.status === "started") setWaitingForCapacity(true);
            if (["workflow_admission", "inference_admission"].includes(event.node) && event.status === "completed") setWaitingForCapacity(false);
            if (event.node === "model_inference") setWaitingForCapacity(false);
          }
          if (event.type === "usage") {
            void getResourceUsage().then(setResourceUsage).catch(() => undefined);
          }
          if (event.type === "delta") {
            updateTree(conversationId, (tree) => updateMessage(tree, assistantId, { content: (tree.nodes[assistantId]?.content ?? "") + event.text }));
          } else if (event.type === "completed") {
            completedSnapshot = updateMessage(requestTree, assistantId, { state: undefined, content: event.message.content, metrics: event.metrics });
            updateTree(conversationId, (tree) => updateMessage(tree, assistantId, { state: undefined, content: event.message.content, metrics: event.metrics }));
            if (requestId && modelName) void conversationsApi.recordUsage("general", conversationId, { request_id: requestId, model: modelName, strategy: "standard", duration_ms: event.metrics.backend_inference_duration_ms, time_to_first_token_ms: event.metrics.time_to_first_token_ms, actual_input_tokens: event.metrics.prompt_tokens, actual_output_tokens: event.metrics.generated_tokens, model_calls: 1, tool_calls: 0, completion_status: "completed" }).catch(() => undefined);
          }
        }, conversationId, parentId ?? undefined, assistantId);
        if (completedSnapshot) {
          try {
            await persistence.persistNow("general", completedSnapshot, { draft: "", status: "completed" });
          } catch {
            setStorageError(true);
          }
        }
      } catch (error) {
        if (aborter.signal.aborted) {
          updateTree(conversationId, (tree) => updateMessage(tree, assistantId, { state: "stopped" }));
        } else {
          updateTree(conversationId, (tree) => updateMessage(tree, assistantId, { state: "error" }));
          if (error instanceof ApiError) setRequestError(error.message);
          if (error instanceof Error && error.message.toLowerCase().includes("storage")) setStorageError(true);
          if (!(error instanceof ApiError)) console.error("Chat request failed", error instanceof Error ? error.name : "UnknownError");
        }
      } finally {
        setWaitingForCapacity(false);
        session.finishGeneration(assistantId);
        activeExecutionRequest.current = null;
        submissionLock.current = false;
        setGenerating(false);
      }
    })();
    return true;
  };

  const submit = (text = input) => {
    const content = text.trim();
    if (!content || generating) return;
    if (!persistence.ready) { setStorageError(true); return; }
    const conversation = active ?? createConversation();
    const parentId = getActivePath(conversation).at(-1)?.id ?? null;
    const userId = crypto.randomUUID();
    const updated = addMessage(conversation, "user", content, parentId, { id: userId });
    if (!generate(conversation.id, userId, pathToApiMessages(updated), updated)) return;
    resumeFollowing();
    setActiveId(conversation.id);
    setArtifact(null);
    setInput("");
    if (textarea.current) textarea.current.style.height = "auto";
    requestAnimationFrame(() => textarea.current?.focus());
  };

  const stop = () => {
    if (activeExecutionRequest.current) void cancelExecution(activeExecutionRequest.current).catch(() => undefined);
    session.stopGeneration();
  };

  const regenerate = (nodeId: string) => {
    if (!active || generating) return;
    const node = active.nodes[nodeId];
    if (!node || node.role !== "assistant" || !node.parentId) return;
    const apiMessages = pathToApiMessages(active, node.parentId);
    setArtifact(null);
    generate(active.id, node.parentId, apiMessages);
  };

  const startEditedBranch = (nodeId: string) => {
    if (!active || !editing || generating) return;
    const original = active.nodes[nodeId];
    const content = editing.value.trim();
    if (!original || original.role !== "user" || !content) return;
    const editedId = crypto.randomUUID();
    const updated = addMessage(active, "user", content, original.parentId, { id: editedId });
    if (!generate(active.id, editedId, pathToApiMessages(updated), updated)) return;
    setEditing(null);
    setArtifact(null);
  };

  const retry = (nodeId: string) => regenerate(nodeId);

  const switchBranch = (tree: ConversationTree, nodeId: string, direction: -1 | 1) => {
    if (generating) return;
    const siblings = siblingPosition(tree, nodeId);
    const nextId = siblings.ids[siblings.index + direction];
    if (!nextId) return;
    setArtifact(null);
    updateTree(tree.id, (current) => selectSibling(current, nodeId, nextId));
  };

  const onSubmit = (event: FormEvent) => { event.preventDefault(); submit(); };
  const resize = () => {
    const element = textarea.current;
    if (!element) return;
    element.style.height = "auto";
    element.style.height = `${Math.min(element.scrollHeight, 180)}px`;
  };
  const copy = async (key: string, value: string) => {
    try {
      await navigator.clipboard.writeText(value);
      setCopied(key);
      window.setTimeout(() => setCopied(null), 1600);
    } catch { setCopied(null); }
  };
  const toggleTheme = () => setDark((value) => { const next = !value; try { window.localStorage?.setItem("documind-theme", next ? "dark" : "light"); } catch { /* Storage can be unavailable in restricted browser contexts. */ } return next; });

  return (
    <WorkspaceShell active="general" title={active?.title ?? "General Assistant"} dark={dark} onToggleTheme={toggleTheme} actions={<LocalSessionStatus health={health} />} sidebarContent={<>
      <button className="new-chat shell-new-chat" onClick={makeConversation} aria-label="New conversation" title="New conversation"><Plus size={17} /><span>New conversation</span></button>
      {persistence.migrationAvailable && <div className="conversation-migration-notice"><p>{persistence.migrationMessage}</p><button type="button" onClick={() => void persistence.importBrowserHistory()}>Import browser history</button></div>}
      <div className="sidebar-section-label">CONVERSATION HISTORY</div>
      <nav className="chat-list" aria-label="Conversation history">
          {conversations.map((chat) => (
            <div key={chat.id} className={`chat-list-row ${activeId === chat.id ? "selected" : ""}`}>
              <button className={`chat-list-item ${activeId === chat.id ? "selected" : ""}`} onClick={() => { setActiveId(chat.id); setArtifact(null); }} title={chat.title} aria-label={chat.title}>
                <span className="chat-list-dot" aria-hidden="true" /><span className="chat-list-title">{chat.title}</span>
              </button>
              <button className="conversation-delete" aria-label={`Delete conversation ${chat.title}`} title="Delete conversation" onClick={() => void removeConversation(chat.id)}><Trash2 size={14} /></button>
            </div>
          ))}
          {!conversations.length && <p className="sidebar-empty">Your conversations will appear here.</p>}
      </nav>
    </>}>
      <>
        {storageError && <div className="workspace-status" role="alert">The conversation could not be saved locally, so generation was stopped. Check the local backend and try again.</div>}
        <div className={`conversation-scroll ${activePath.length ? "has-messages" : ""}`} ref={scrollArea} role="region" aria-label="Conversation history" tabIndex={0} onScroll={onConversationScroll} onWheel={onConversationWheel} onTouchStart={onConversationTouchStart} onPointerDown={onConversationPointerDown} onKeyDown={onConversationKeyDown}>
          {activePath.length ? (
            <div className="message-column" ref={scrollContentRef}>
              {activePath.map((message) => {
                const siblings = siblingPosition(active!, message.id);
                const messageArtifacts = message.role === "assistant" ? parseArtifacts(message.content, message.id) : [];
                return (
                  <article className={`message-row ${message.role}`} key={message.id} data-testid={`message-${message.role}`}>
                    {message.role === "assistant" && <div className="assistant-avatar"><DocuMindLogo size={26} variant="icon" decorative /></div>}
                    <div className="message-content">
                      {message.role === "user" ? (
                        editing?.nodeId === message.id ? (
                          <div className="edit-message-form">
                            <textarea aria-label="Edit message" value={editing.value} maxLength={12000} onChange={(event) => setEditing({ ...editing, value: event.target.value })} />
                            <div><button onClick={() => startEditedBranch(message.id)} disabled={!editing.value.trim() || generating}>Submit as new branch</button><button onClick={() => setEditing(null)}>Cancel</button></div>
                          </div>
                        ) : <div className="user-bubble">{message.content}</div>
                      ) : (
                        <>
                          <div className="assistant-markdown">
                            {message.content ? <ReactMarkdown remarkPlugins={[remarkGfm]} rehypePlugins={[rehypeHighlight, rehypeSanitize]} components={{
                              pre({ children }) { return <>{children}</>; },
                              code({ children, className, ...props }) {
                                const block = Boolean(className);
                                if (!block) return <code className="inline-code" {...props}>{children}</code>;
                                const value = String(children).replace(/\n$/, "");
                                const language = className?.replace("language-", "") ?? "text";
                                return <div className="code-card"><div className="code-header"><span>{language}</span><button onClick={() => copy(`code-${message.id}-${value.length}`, value)} aria-label="Copy code"><Copy size={13} />Copy</button></div><pre><code className={className} {...props}>{children}</code></pre></div>;
                              },
                            }}>{message.content}</ReactMarkdown> : message.state === "streaming" ? <span className="thinking-dots" role="status" aria-label="Generating response"><i /><i /><i /></span> : null}
                          </div>
                          {message.state === "streaming" && <span className="streaming-label" role="status" aria-live="polite">Thinking through your request…</span>}
                          {message.state === "stopped" && <span className="message-note">Generation stopped</span>}
                          {message.state === "error" && <div className="inline-error"><span>{requestError ?? "The response could not be completed."}</span><button onClick={() => retry(message.id)} disabled={generating}>Try again</button></div>}
                          {messageArtifacts.length > 0 && <div className="artifact-links" aria-label="Response artifacts">{messageArtifacts.map((item) => <button key={item.id} onClick={() => setArtifact(item)}>Open {item.language} in preview</button>)}</div>}
                        </>
                      )}
                      <div className="message-tools">
                        <button onClick={() => copy(`message-${message.id}`, message.content)} aria-label={message.role === "user" ? "Copy message" : "Copy response"}>{copied === `message-${message.id}` ? <Check size={14} /> : <Copy size={14} />}<span>{copied === `message-${message.id}` ? "Copied" : "Copy"}</span></button>
                        {message.role === "user" && !message.state && <button onClick={() => setEditing({ nodeId: message.id, value: message.content })} disabled={generating} aria-label="Edit and branch from this message"><PencilLine size={14} /><span>Edit as branch</span></button>}
                        {message.role === "assistant" && !message.state && <button onClick={() => regenerate(message.id)} disabled={generating} aria-label="Regenerate response"><Sparkles size={14} /><span>Regenerate</span></button>}
                        {message.role === "assistant" && <InferenceMetrics metrics={message.metrics} />}
                      </div>
                      <BranchSwitcher index={siblings.index} total={siblings.total} disabled={generating} onPrevious={() => switchBranch(active!, message.id, -1)} onNext={() => switchBranch(active!, message.id, 1)} />
                    </div>
                  </article>
                );
              })}
              {!!usageMessages.length && <div className="conversation-usage-summary" aria-label="Conversation usage summary">{usageMessages.length} completed inference{usageMessages.length === 1 ? "" : "s"} · {usagePromptTokens} provider-reported input tokens · {usageOutputTokens} provider-reported output tokens</div>}
            </div>
          ) : (
            <div className="welcome" data-testid="welcome" ref={scrollContentRef}>
              <DocuMindLogo size={72} variant="icon" className="welcome-logo" decorative />
              <p className="eyebrow">GENERAL ASSISTANT</p>
              <h1>What can I help you with today?</h1>
              <p className="welcome-tagline">A private assistant for everyday questions and ideas.</p>
              <p className="welcome-subtitle">Your conversation is answered by the local model. History is stored by this device’s local backend.</p>
              <div className="starter-grid">{starters.map((starter, index) => <button className="starter-card" key={starter.label} onClick={() => submit(starter.text)}><span className={`starter-icon starter-${index}`}><Sparkles size={16} /></span><span>{starter.label}</span><ArrowRight size={15} className="starter-arrow" /></button>)}</div>
              {!health?.ollama_available && <div className="welcome-warning"><span className="status-dot offline" /> Ollama is disconnected. Start it locally, then refresh status.</div>}
            </div>
          )}
        </div>
        <div className="composer-area">
          {showScrollJump && activePath.length ? <button className="jump-latest" onClick={jumpToLatest} aria-label="Jump to latest" title="Jump to latest">Jump to latest <ArrowDown size={15} aria-hidden="true" /></button> : null}
          {generating && <div className="composer-resource-status" role="status" aria-live="polite">{waitingForCapacity ? "Waiting for local model capacity…" : "Using local model resources…"}</div>}
          <ContextMeter budget={contextBudget} actualPromptTokens={actualPromptTokens} />
          <form className="composer" onSubmit={onSubmit}>
            <textarea ref={textarea} value={input} onChange={(event) => { setInput(event.target.value); resize(); }} onKeyDown={submitOnEnter} placeholder="Message DocuMind…" aria-label="Message DocuMind AI" rows={1} maxLength={12000} />
            {generating ? <button type="button" className="send-button stop-button" onClick={stop} aria-label="Stop generation" title="Stop generation"><Square size={14} fill="currentColor" /></button> : <button type="submit" className="send-button" disabled={!input.trim() || !persistence.ready} aria-label="Send message"><Send size={17} /></button>}
          </form>
          <div className="composer-hint"><span data-testid="conversation-storage-status" role="status" data-state={persistence.ready ? "ready" : "checking"}><ShieldCheck size={12} />{persistence.ready ? " Conversation history stored in this device’s local backend" : persistence.migrationAvailable ? " Import browser history before continuing" : " Checking local conversation history…"}</span>{resourceUsage && <span className="composer-quota-status" aria-label="Daily local usage">Today {resourceUsage.requests_used}/{resourceUsage.requests_limit} requests · {resourceUsage.tokens_consumed + resourceUsage.tokens_reserved}/{resourceUsage.tokens_limit} estimated tokens</span>}<span>Enter to send <b>·</b> Shift + Enter for a new line</span></div>
        </div>
      <ArtifactDrawer artifact={artifact && visibleArtifacts.some((item) => item.id === artifact.id) ? artifact : null} copied={copied === `artifact-${artifact?.id}`} onCopy={() => artifact && copy(`artifact-${artifact.id}`, artifact.content)} onClose={() => setArtifact(null)} />
      </>
    </WorkspaceShell>
  );
}
