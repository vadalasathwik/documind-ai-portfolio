"use client";

import Link from "next/link";
import { ChangeEvent, FormEvent, useCallback, useEffect, useMemo, useRef, useState } from "react";
import ReactMarkdown from "react-markdown";
import rehypeHighlight from "rehype-highlight";
import rehypeSanitize from "rehype-sanitize";
import remarkGfm from "remark-gfm";
import { Activity, ArrowDown, BarChart3, Database, FileSearch, LoaderCircle, Paperclip, Plus, RefreshCw, Send, ShieldCheck, Trash2, X } from "lucide-react";
import { WorkspaceShell } from "@/components/workspace-shell";
import { useConversationAutoFollow } from "@/components/chat/use-conversation-auto-follow";
import { submitOnEnter } from "@/lib/chat/submit-on-enter";
import { AgentActivity, Doc, documentsApi, RagIndexState, streamRagChat } from "@/lib/documents-api";
import { cancelExecution, getHealth, type Health } from "@/lib/api";
import type { MessageNode } from "@/lib/chat/types";
import { addMessage, getActivePath, selectSibling, siblingPosition, updateMessage } from "@/lib/chat/conversation-tree";
import { useSessionState } from "@/lib/session-context";
import { conversationsApi } from "@/lib/conversations-api";
type RetrievalStrategy = "hybrid" | "semantic" | "keyword";
export default function DocumentChatPage() {
  const sessionState = useSessionState();
  const { document: session, persistence } = sessionState;
  const [docs, setDocs] = useState<Doc[]>([]);
  const { selected, setSelected, strategy, setStrategy, topK, setTopK, sourceFilter, setSourceFilter, draft, setDraft,
    tree, setTree, conversations: savedConversations, newConversation, selectConversation, editing, setEditing, search, setSearch, busy, setBusy, message, setMessage, drawer, setDrawer,
    focusEvidence, setFocusEvidence, pendingAutoSelect, setPendingAutoSelect, beginRequest, finishRequest, stopRequest } = session;
  const { mode, setMode } = session;
  const scrollArea = useRef<HTMLDivElement>(null);
  const [states, setStates] = useState<Record<string, RagIndexState>>({});
  const [available, setAvailable] = useState<boolean | null>(null);
  const [health, setHealth] = useState<Health | null>(null);
  const [dark, setDark] = useState(false);
  const [activities, setActivities] = useState<AgentActivity[]>([]);
  const activeExecutionRequest = useRef<string | null>(null);
  const [panelTab, setPanelTab] = useState<"sources" | "activity" | "evidence" | "technical">("sources");
  const [uploading, setUploading] = useState(false);
  const panelTrigger = useRef<HTMLButtonElement | null>(null);
  const evidenceTrigger = useRef<HTMLElement | null>(null);
  const uploadInput = useRef<HTMLInputElement>(null);
  const autoSelectIntent = useRef(new Set<string>());
  const conversationId = tree?.id;
  const autoSelectKey = (documentId: string) => `${conversationId ?? ""}:${documentId}`;
  const selectedReady = useMemo(() => selected.length > 0 && selected.every((id) => docs.some((doc) => doc.id === id && doc.processing_status === "ready") && states[id]?.status === "ready"), [selected, states, docs]);
  const activePath = useMemo(() => tree ? getActivePath(tree) : [], [tree]);
  const latestTurn = activePath.at(-1);
  const scrollVersion = `${activePath.length}:${latestTurn?.id ?? "welcome"}:${latestTurn?.state ?? ""}:${latestTurn?.content ?? ""}:${busy}:${message}`;
  const { contentRef: scrollContentRef, showJump: showScrollJump, jumpToLatest, resumeFollowing,
    onScroll: onConversationScroll, onWheel: onConversationWheel, onTouchStart: onConversationTouchStart,
    onPointerDown: onConversationPointerDown, onKeyDown: onConversationKeyDown } = useConversationAutoFollow({ areaRef: scrollArea, conversationKey: tree?.id ?? "document:welcome", contentVersion: scrollVersion, memory: session.scrollMemory });
  const activeAnswer = useMemo(() => { const lastAssistant = [...activePath].reverse().find((node) => node.role === "assistant"); return lastAssistant?.rag ?? null; }, [activePath]);

  const refresh = useCallback(async () => {
    try {
      const [library, status, runtime] = await Promise.all([documentsApi.list(), documentsApi.ragStatus(), getHealth().catch(() => null)]);
      setDocs(library.documents); setAvailable(status.available);
      setMessage((current) => current === "Failed to fetch" || current === "Could not connect to the local document service." ? "" : current);
      setHealth(runtime);
      const libraryIds = new Set(library.documents.map((doc) => doc.id));
      setSelected((current) => current.filter((id) => libraryIds.has(id)));
      const readyDocs = library.documents.filter((doc) => doc.extraction_status === "ready" && ["ready", "preparing", "failed", "cancelled"].includes(doc.processing_status));
      const pairs = await Promise.all(readyDocs.map(async (doc) => { try { return [doc.id, await documentsApi.indexState(doc.id)] as const; } catch { return [doc.id, { document_id: doc.id, status: "not_indexed", progress: 0, indexed_at: null, chunk_count: 0, error_code: null, job_id: null } as RagIndexState] as const; } }));
      const nextStates = Object.fromEntries(pairs) as Record<string, RagIndexState>;
      setStates(nextStates);
      const completed = pendingAutoSelect.filter((id) => nextStates[id]?.status === "ready" && autoSelectIntent.current.has(`${conversationId ?? ""}:${id}`));
      if (completed.length) {
        setPendingAutoSelect((current) => current.filter((id) => !completed.includes(id)));
        setSelected((current) => [...new Set([...current, ...completed])]);
        completed.forEach((id) => autoSelectIntent.current.delete(`${conversationId ?? ""}:${id}`));
        setMessage(completed.length === 1 ? "Document indexed and selected. You can ask a question now." : `${completed.length} documents indexed and selected. You can ask a question now.`);
      }
    } catch (error) { setMessage(error instanceof Error ? error.message : "Could not connect to the local document service."); }
  }, [conversationId, pendingAutoSelect, setPendingAutoSelect, setMessage, setSelected]);

  useEffect(() => { const initial = window.setTimeout(() => void refresh(), 0); const timer = window.setInterval(() => void refresh(), 4000); return () => { window.clearTimeout(initial); window.clearInterval(timer); }; }, [refresh]);
  useEffect(() => { const initial = window.setTimeout(() => { let value = false; try { value = window.localStorage?.getItem("documind-theme") === "dark"; } catch { /* Storage can be unavailable. */ } setDark(value); document.documentElement.dataset.theme = value ? "dark" : "light"; }, 0); return () => window.clearTimeout(initial); }, []);
  useEffect(() => {
    if (!drawer) return;
    const panel = document.querySelector<HTMLElement>(".rag-context-panel");
    const close = panel?.querySelector<HTMLButtonElement>(".context-panel-close");
    const mobile = window.matchMedia("(max-width: 760px)").matches;
    if (mobile) close?.focus();
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") { setDrawer(false); requestAnimationFrame(() => panelTrigger.current?.focus()); }
      if (!mobile || event.key !== "Tab" || !panel) return;
      const focusable = Array.from(panel.querySelectorAll<HTMLElement>("a[href],button:not([disabled]),input:not([disabled]),select:not([disabled])"));
      if (!focusable.length) return;
      if (event.shiftKey && document.activeElement === focusable[0]) { event.preventDefault(); focusable.at(-1)?.focus(); }
      else if (!event.shiftKey && document.activeElement === focusable.at(-1)) { event.preventDefault(); focusable[0].focus(); }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [drawer, setDrawer]);
  useEffect(() => {
    if (!focusEvidence) return;
    const dialog = document.querySelector<HTMLElement>(".rag-passage-modal");
    const close = dialog?.querySelector<HTMLButtonElement>(".rag-modal-close");
    close?.focus();
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") setFocusEvidence(null);
      if (event.key === "Tab" && dialog) {
        const focusable = Array.from(dialog.querySelectorAll<HTMLElement>("button:not([disabled]),a[href]"));
        if (event.shiftKey && document.activeElement === focusable[0]) { event.preventDefault(); focusable.at(-1)?.focus(); }
        else if (!event.shiftKey && document.activeElement === focusable.at(-1)) { event.preventDefault(); focusable[0]?.focus(); }
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => { window.removeEventListener("keydown", onKeyDown); requestAnimationFrame(() => { if (evidenceTrigger.current?.isConnected) evidenceTrigger.current.focus(); }); };
  }, [focusEvidence, setFocusEvidence]);

  const toggle = (id: string) => {
    if (selected.includes(id)) {
      autoSelectIntent.current.delete(autoSelectKey(id));
      setPendingAutoSelect((current) => current.filter((item) => item !== id));
      setSelected((current) => current.filter((item) => item !== id));
    } else {
      setSelected((current) => [...new Set([...current, id])]);
    }
  };
  const index = async (id: string, force = false) => {
    setMessage("");
    try {
      const result = await documentsApi.index(id, force);
      if (result.status === "ready") {
        autoSelectIntent.current.delete(autoSelectKey(id));
        setPendingAutoSelect((current) => current.filter((item) => item !== id));
        setSelected((current) => current.includes(id) ? current : [...current, id]);
        setMessage("Document is ready and selected.");
      }
      else {
        autoSelectIntent.current.add(autoSelectKey(id));
        setPendingAutoSelect((current) => [...new Set([...current, id])]);
        setSelected((current) => current.includes(id) ? current : [...current, id]);
        setStates((prev) => ({ ...prev, [id]: { ...(prev[id] ?? { document_id: id, indexed_at: null, chunk_count: 0, error_code: null }), status: result.status as RagIndexState["status"], progress: result.status === "indexing" ? 1 : 0, job_id: result.job_id } }));
        setMessage("Preparing this document for chat. Your question will stay here until it is ready.");
      }
      void refresh();
    }
    catch (error) { setMessage(error instanceof Error ? error.message : "Document preparation could not start."); }
  };
  const uploadDocuments = async (event: ChangeEvent<HTMLInputElement>) => {
    const files = Array.from(event.target.files ?? []);
    event.target.value = "";
    if (!files.length) return;
    setUploading(true);
    setMessage("");
    try {
      const result = await documentsApi.upload(files);
      const acceptedIds = result.documents.map((doc) => doc.id);
      acceptedIds.forEach((id) => autoSelectIntent.current.add(autoSelectKey(id)));
      if (acceptedIds.length) {
        setSelected((current) => [...new Set([...current, ...acceptedIds])]);
        setPendingAutoSelect((current) => [...new Set([...current, ...acceptedIds])]);
      }
      const issues = result.issues.map((item) => `${item.filename}: ${item.message}`);
      const accepted = acceptedIds.length ? `${acceptedIds.length} document${acceptedIds.length === 1 ? "" : "s"} added. Preparing ${acceptedIds.length === 1 ? "it" : "them"} for this conversation.` : "";
      setMessage([accepted, ...issues].filter(Boolean).join(" ") || "No files were added.");
      await refresh();
    } catch (error) {
      setMessage(error instanceof Error ? error.message : "Upload failed. Your question is still in the composer.");
    } finally {
      setUploading(false);
    }
  };
  const newChat = () => {
    newConversation();
    setDraft(""); setEditing(null); setSearch(null); setMessage(""); setActivities([]); setDrawer(false);
  };
  const deleteConversation = async (id: string) => {
    if (!window.confirm("Delete this conversation and its saved usage history? Uploaded documents will remain.")) return;
    try {
      await persistence.deleteConversation("document", id);
      if (tree?.id === id) {
        const next = savedConversations.find((item) => item.id !== id);
        if (next) selectConversation(next.id);
        else newChat();
      }
    } catch { setMessage("Could not delete the saved conversation. It remains available in history."); }
  };
  const inspect = async () => {
    const query = draft.trim();
    if (!query || !selectedReady || busy) return;
    setBusy(true); setMessage("");
    try { setSearch(await documentsApi.search(query, selected, strategy, topK)); setPanelTab("evidence"); setDrawer(true); }
    catch (error) { setMessage(error instanceof Error ? error.message : "Retrieval inspection failed."); }
    finally { setBusy(false); }
  };
  const startAnswer = (userNode: MessageNode, assistantNodeId: string, history: { role: "user" | "assistant"; content: string }[], answerStrategy = strategy, answerTopK = topK, pendingTree?: import("@/lib/chat/types").ConversationTree) => {
    const scope = userNode.sourceDocumentIds ?? [];
    const controller = new AbortController();
    if (!beginRequest(controller)) return false;
    resumeFollowing();
    setMessage(""); setBusy(true); setSearch(null); setFocusEvidence(null); setActivities([]);
    void (async () => {
      try {
        if (!pendingTree) throw new Error("Conversation could not be prepared for local storage.");
        await persistence.persistNow("document", pendingTree, { selected: scope, draft: "", status: "streaming", preferences: { mode, strategy: answerStrategy, topK: answerTopK }, idempotency_key: assistantNodeId });
        const result = await streamRagChat(userNode.content, scope, answerStrategy, answerTopK, history.slice(-8), controller.signal, (delta) => setTree((current) => current ? updateMessage(current, assistantNodeId, { content: (current.nodes[assistantNodeId]?.content ?? "") + delta }) : current), mode, tree?.id, assistantNodeId, (activity) => setActivities((items) => {
          const index = items.findIndex((item) => item.node === activity.node);
          if (index < 0) return [...items, activity];
          const updated = [...items]; updated[index] = activity; return updated;
        }), (requestId) => { activeExecutionRequest.current = requestId; });
        if (result.request_id && health?.configured_model) void conversationsApi.recordUsage("document", pendingTree.id, { request_id: result.request_id, model: health.configured_model, strategy: result.telemetry.execution_mode ?? "standard", duration_ms: result.telemetry.total_request_duration_ms, time_to_first_token_ms: result.telemetry.time_to_first_token_ms, actual_input_tokens: result.telemetry.actual_provider_input_tokens, actual_output_tokens: result.telemetry.output_tokens, estimated_input_tokens: result.telemetry.estimated_input_tokens, model_calls: result.telemetry.model_call_count, tool_calls: result.telemetry.tool_call_count, completion_status: "completed" }).catch(() => undefined);
        setTree((current) => current ? updateMessage(current, assistantNodeId, { state: undefined, content: result.answer, rag: result, sourceDocumentIds: [...scope] }) : current);
        setSearch(result.retrieval);
      } catch (error) {
        setTree((current) => current ? updateMessage(current, assistantNodeId, { state: controller.signal.aborted ? "stopped" : "error" }) : current);
        setMessage(error instanceof Error && !controller.signal.aborted ? error.message : "Generation stopped.");
      } finally { activeExecutionRequest.current = null; finishRequest(controller); setBusy(false); }
    })();
    return true;
  };

  const submit = (event: FormEvent) => {
    event.preventDefault(); const text = (editing?.value ?? draft).trim();
    if (!text || busy || !tree) return;
    if (!persistence.ready) { setMessage(persistence.migrationMessage || "Conversation storage is not ready yet."); return; }
    const previousPath = getActivePath(tree);
    const editingNode = editing ? tree.nodes[editing.nodeId] : null;
    const scope = editingNode?.sourceDocumentIds ?? [...selected];
    if (!scope.length || scope.some((id) => states[id]?.status !== "ready")) { setMessage("One or more sources from this branch are no longer indexed. Select ready sources before asking."); return; }
    const parentId = editingNode ? editingNode.parentId : previousPath.at(-1)?.id ?? null;
    const history = editingNode ? previousPath.slice(0, previousPath.findIndex((node) => node.id === editingNode.id)) : previousPath;
    const userNodeId = crypto.randomUUID(); const assistantNodeId = crypto.randomUUID();
    const userTree = addMessage(tree, "user", text, parentId, { id: userNodeId, sourceDocumentIds: scope });
    const actualUser = userTree.nodes[userNodeId];
    const assistantTree = addMessage(userTree, "assistant", "", actualUser.id, { id: assistantNodeId, state: "streaming", sourceDocumentIds: scope });
    if (!startAnswer(actualUser, assistantNodeId, history.map(({ role, content }) => ({ role, content })), strategy, topK, assistantTree)) return;
    setTree(assistantTree); setDraft(""); setEditing(null); setSearch(null);
  };

  const regenerate = async (assistantNode: MessageNode) => {
    if (!tree || busy || !assistantNode.parentId) return;
    const userNode = tree.nodes[assistantNode.parentId];
    if (!userNode || userNode.role !== "user") return;
    const path = getActivePath(tree); const userIndex = path.findIndex((node) => node.id === userNode.id);
    const newNodeId = crypto.randomUUID();
    const branch = addMessage(tree, "assistant", "", userNode.id, { id: newNodeId, state: "streaming", sourceDocumentIds: userNode.sourceDocumentIds });
    const priorStrategy = (assistantNode.rag?.retrieval.strategy as RetrievalStrategy | undefined) ?? strategy;
    const priorTopK = assistantNode.rag?.retrieval.results.length || topK;
    if (!startAnswer(userNode, newNodeId, path.slice(0, userIndex).map(({ role, content }) => ({ role, content })), priorStrategy, priorTopK, branch)) return;
    setTree(branch); setSearch(null);
  };

  const switchBranch = (node: MessageNode, direction: -1 | 1) => {
    if (!tree || busy) return;
    const position = siblingPosition(tree, node.id); const sibling = position.ids[position.index + direction];
    if (sibling) setTree(selectSibling(tree, node.id, sibling));
  };
  const stop = () => {
    if (activeExecutionRequest.current) void cancelExecution(activeExecutionRequest.current).catch(() => undefined);
    stopRequest();
  };

  const themeToggle = () => { const next = !dark; setDark(next); document.documentElement.dataset.theme = next ? "dark" : "light"; try { window.localStorage?.setItem("documind-theme", next ? "dark" : "light"); } catch { /* Storage can be unavailable. */ } };
  const evidence = (activeAnswer?.retrieval ?? search)?.candidates ?? [];
  const telemetry = activeAnswer?.telemetry ?? search?.telemetry;
  const waitingForCapacity = busy && activities.some((activity) => ["workflow_admission", "inference_admission"].includes(activity.node ?? "") && activity.status === "started");
  const answeredTurns = activePath.filter((node) => node.role === "assistant" && node.rag).map((node) => node.rag!.telemetry);
  const documentInputTokens = answeredTurns.reduce((sum, item) => sum + (item.workflow_reported_prompt_tokens ?? item.actual_provider_input_tokens ?? 0), 0);
  const documentOutputTokens = answeredTurns.reduce((sum, item) => sum + (item.workflow_reported_generated_tokens ?? item.output_tokens ?? 0), 0);
  const sourceDocs = docs.filter((doc) => doc.original_filename.toLowerCase().includes(sourceFilter.toLowerCase()));
  const readySourceIds = docs.filter((doc) => doc.processing_status === "ready" && (states[doc.id]?.status ?? doc.index_status) === "ready").map((doc) => doc.id);
  const prepareLabel = (doc: Doc) => {
    const state = states[doc.id];
    const status = state?.status ?? doc.index_status;
    if (doc.processing_status === "queued" || doc.processing_status === "processing") return "Processing document";
    if (doc.processing_status === "preparing" || status === "queued" || status === "indexing") return "Preparing for chat";
    if (doc.processing_status === "failed" || doc.processing_status === "cancelled" || status === "failed" || status === "cancelled") return "Failed · retry available";
    if (status === "stale") return "Index out of date";
    if (status === "ready" && doc.processing_status === "ready") return "Ready";
    if (doc.processing_status === "ready") return "Not prepared for chat";
    return "Processing";
  };
  const retryDocument = async (doc: Doc) => {
    if (doc.extraction_status === "ready") { await index(doc.id, (states[doc.id]?.status ?? doc.index_status) === "stale"); return; }
    try { await documentsApi.retry(doc.id); setMessage("Processing retry queued."); void refresh(); }
    catch (error) { setMessage(error instanceof Error ? error.message : "Processing retry could not start."); }
  };
  const selectAllReady = () => setSelected((current) => [...new Set([...current, ...readySourceIds])]);
  const unselectAll = () => {
    pendingAutoSelect.forEach((id) => autoSelectIntent.current.delete(autoSelectKey(id)));
    setPendingAutoSelect([]);
    setSelected([]);
  };
  const askGuidance = selected.length === 0
    ? "Choose documents in Sources or attach files here. New uploads prepare automatically."
    : !selectedReady
      ? "Preparing selected documents. Your question stays in the composer until they are ready."
      : "Only your selected documents are included in the answer.";
  const conversationLabel = (conversation: NonNullable<typeof tree>) => getActivePath(conversation).find((node) => node.role === "user")?.content.trim().slice(0, 34) || "New conversation";
  return <WorkspaceShell active="document-chat" title="Document Chat" dark={dark} onToggleTheme={themeToggle} sidebarContent={<section className="document-conversation-list" aria-label="Document conversations">{persistence.migrationAvailable && <div className="conversation-migration-notice"><p>{persistence.migrationMessage}</p><button type="button" onClick={() => void persistence.importBrowserHistory()}>Import browser history</button></div>}<div className="document-conversation-heading">Recent chats <span>{savedConversations.length}</span></div>{savedConversations.map((conversation, index) => {
      const label = conversationLabel(conversation);
      return <div className="document-conversation-row" key={conversation.id}>
        <button type="button" className="document-conversation-entry" aria-current={conversation.id === tree?.id ? "true" : undefined} aria-label={`Open conversation ${index + 1}: ${label}`} title={label} onClick={() => { if (conversation.id !== tree?.id) { selectConversation(conversation.id); setEditing(null); setSearch(null); setMessage(""); setActivities([]); setDrawer(false); } }}>{label}{index === 0 && !getActivePath(conversation).length ? " · New" : ""}</button>
        <button type="button" className="conversation-delete" aria-label={`Delete conversation ${label}`} title="Delete conversation" onClick={() => void deleteConversation(conversation.id)}><Trash2 size={14} /></button>
      </div>;
    })}</section>}>
    <div className="rag-page-content">
    <section className="agent-mode-bar" aria-label="Document answer preference"><label htmlFor="answer-mode">Answer style</label><select id="answer-mode" aria-label="Answer style" value={mode} onChange={(event) => setMode(event.target.value as typeof mode)} disabled={busy}><option value="auto">Auto</option><option value="standard">Quick answer</option><option value="agentic">Deep analysis</option></select><span>{mode === "auto" ? "Adapts to the question" : mode === "agentic" ? "More thorough source review" : "A direct answer from your sources"}</span><button className="rag-new-chat" type="button" onClick={newChat}><Plus size={15} /> New chat</button><div className="rag-context-tabs" role="tablist" aria-label="Document context panel">{(["sources", "activity", "evidence", "technical"] as const).map((tab, index) => { const label = tab === "technical" ? "Technical details" : tab === "activity" ? "Agent Activity" : tab === "evidence" ? "Evidence" : "Sources"; return <button key={tab} id={`context-tab-${tab}`} role="tab" aria-controls="document-context-panel" aria-selected={panelTab === tab} tabIndex={panelTab === tab ? 0 : -1} onClick={(event) => { panelTrigger.current = event.currentTarget; setPanelTab(tab); setDrawer(true); }} onKeyDown={(event) => { if (event.key !== "ArrowRight" && event.key !== "ArrowLeft" && event.key !== "Home" && event.key !== "End") return; event.preventDefault(); const nextIndex = event.key === "Home" ? 0 : event.key === "End" ? 3 : (index + (event.key === "ArrowRight" ? 1 : 3)) % 4; const nextTab = (["sources", "activity", "evidence", "technical"] as const)[nextIndex]; const nextButton = document.getElementById(`context-tab-${nextTab}`); if (nextButton instanceof HTMLButtonElement) panelTrigger.current = nextButton; setPanelTab(nextTab); setDrawer(true); nextButton?.focus(); }} aria-label={`Open ${label} panel`}>{tab === "sources" ? <><Database size={14} /> Sources <b>{selected.length}</b></> : tab === "activity" ? <><Activity size={14} /> Activity {activities.length ? <b>{activities.length}</b> : null}</> : tab === "evidence" ? <><FileSearch size={14} /> Evidence</> : <><BarChart3 size={14} /> Details</>}</button>; })}</div></section>
    <div className={`rag-layout ${drawer ? "has-context-panel" : ""}`}>
      <section className="rag-center"><div className="rag-content-scroll" ref={scrollArea} role="region" aria-label="Document conversation history" tabIndex={0} onScroll={onConversationScroll} onWheel={onConversationWheel} onTouchStart={onConversationTouchStart} onPointerDown={onConversationPointerDown} onKeyDown={onConversationKeyDown}><div className="rag-scroll-content" ref={scrollContentRef}><div className="rag-heading"><span className="rag-kicker">DOCUMENT ASSISTANT</span><h1>What would you like to discover?</h1><p>Ask a question about the documents you select. Answers include supporting passages and citations.</p></div>
        {uploading && <p role="status" className="rag-message">Uploading your documents…</p>}
        {message && <p role="status" className="rag-message">{message}</p>}{busy && <p role="status" className="rag-progress">Retrieving selected passages and preparing the grounded response…</p>}
        {!activePath.length ? <div className="rag-welcome"><div className="rag-shield"><ShieldCheck size={25} /></div><h2>Answers grounded in your sources</h2><p>Only selected documents can inform an answer. Each result shows where it came from and why it was chosen.</p></div> : <div className="rag-transcript">{activePath.map((turn) => { const branch = tree ? siblingPosition(tree, turn.id) : { index: 0, total: 1 }; return <article className={`rag-turn ${turn.role}`} key={turn.id}><strong>{turn.role === "user" ? "You" : "DocuMind"}</strong>{turn.role === "assistant" && turn.content ? <div className="assistant-markdown rag-answer-markdown"><ReactMarkdown remarkPlugins={[remarkGfm]} rehypePlugins={[rehypeHighlight, rehypeSanitize]}>{turn.content}</ReactMarkdown></div> : <p>{turn.content || (busy ? "Retrieving evidence and generating…" : "")}</p>}{turn.role === "assistant" && busy && activePath.at(-1)?.id === turn.id && turn.content && <small className="rag-provisional">Provisional answer · validating citations…</small>}{turn.role === "assistant" && (turn.rag?.citations?.length ?? 0) > 0 ? <div className="rag-citation-links">{turn.rag!.citations.map((citation) => { const source = turn.rag?.retrieval.results.find((item) => item.chunk_id === citation.chunk_id); return <button className="rag-inline-citation" key={citation.citation_id} aria-label={`[${citation.citation_id}]`} title={`${citation.filename} · ${citation.source_label}`} onClick={(event) => { if (source) { evidenceTrigger.current = event.currentTarget; setFocusEvidence(source); setPanelTab("evidence"); setDrawer(true); } }}>[{citation.citation_id}]</button>; })}</div> : null}{turn.role === "user" && <div className="rag-turn-actions"><button onClick={() => { setEditing({ nodeId: turn.id, value: turn.content }); setDraft(turn.content); }}>Edit question</button>{turn.sourceDocumentIds?.map((id) => <span key={id}>{docs.find((doc) => doc.id === id)?.original_filename ?? "Selected source"}</span>)}</div>}{turn.role === "assistant" && turn.content && !busy && <div className="rag-turn-actions"><button onClick={() => void regenerate(turn)}>Regenerate</button>{turn.rag && <span>{turn.rag.citations.length} citations · {turn.rag.retrieval.strategy}</span>}</div>}{branch.total > 1 && <div className="rag-branch-switch"><button aria-label="Previous branch" disabled={branch.index === 0 || busy} onClick={() => switchBranch(turn, -1)}>‹</button><span>{branch.index + 1} / {branch.total}</span><button aria-label="Next branch" disabled={branch.index === branch.total - 1 || busy} onClick={() => switchBranch(turn, 1)}>›</button></div>}</article>; })}</div>}
        {activeAnswer && <div className={`rag-answer-note ${activeAnswer.insufficient_evidence ? "warning" : ""}`}><ShieldCheck size={15} /> {activeAnswer.insufficient_evidence ? "Insufficient evidence in selected sources" : activeAnswer.citation_ids_validated ? "Citation IDs validated against included evidence" : "Citations could not be validated"}{activeAnswer.citations.length > 0 && <button onClick={(event) => { panelTrigger.current = event.currentTarget; setPanelTab("evidence"); setDrawer(true); }}>View {activeAnswer.citations.length} citations</button>}</div>}
      </div></div>
      <div className="rag-composer-wrap">{showScrollJump && activePath.length ? <button className="jump-latest rag-jump-latest" onClick={jumpToLatest} aria-label="Jump to latest" title="Jump to latest">Jump to latest <ArrowDown size={15} aria-hidden="true" /></button> : null}
      <form className="rag-composer" onSubmit={submit}><div className="rag-composer-topline"><span className="rag-selected-count">{selected.length} source{selected.length === 1 ? "" : "s"} selected</span><label className="rag-attach-button"><Paperclip size={15} /> Attach documents<input ref={uploadInput} type="file" accept=".pdf,.docx,.txt" multiple aria-label="Upload documents" onChange={uploadDocuments} /></label></div><textarea value={draft} onChange={(event) => { setDraft(event.target.value); if (editing) setEditing({ ...editing, value: event.target.value }); }} onKeyDown={submitOnEnter} placeholder={editing ? "Edit this question to create a branch…" : "Ask a question about the selected documents…"} rows={2} aria-label="Ask your documents" /><div><span data-testid="conversation-storage-status" role="status" data-state={persistence.ready ? "ready" : "checking"}>{persistence.ready ? "Conversation history stored in this device’s local backend" : persistence.migrationAvailable ? "Import browser history before continuing" : "Checking local conversation history…"}</span><span>{editing ? "Editing creates a sibling branch" : askGuidance}</span>{busy && <span className="composer-resource-status rag-resource-live" role="status" aria-live="polite">{waitingForCapacity ? "Waiting for local model capacity…" : "Using local model resources…"}</span>}<div className="rag-submit-actions">{busy && <button type="button" className="rag-stop" onClick={stop}>Stop</button>}<button type="submit" disabled={busy || !persistence.ready || !(editing ? editing.value.trim() : draft.trim()) || (!editing && !selectedReady)} aria-label="Send question">{busy ? <LoaderCircle className="spin" size={17} /> : <Send size={17} />} Ask</button></div></div></form></div>
      </section>
      {drawer && <aside id="document-context-panel" className="rag-context-panel" role="tabpanel" aria-labelledby={`context-tab-${panelTab}`} aria-label="Document context panel"><header className="context-panel-header"><div><span className="rag-kicker">DOCUMENT ASSISTANT</span><h2>{panelTab === "sources" ? "Sources" : panelTab === "activity" ? "Agent Activity" : panelTab === "evidence" ? "Evidence" : "Technical details"}</h2></div><button className="context-panel-close" aria-label="Close context panel" onClick={() => { setDrawer(false); requestAnimationFrame(() => panelTrigger.current?.focus()); }}><X size={18} /></button></header>
        {panelTab === "sources" && <>
          <div className={`rag-model-state ${available ? "online" : "offline"}`}><span className="status-dot" />{available ? "Document chat ready" : "Document chat unavailable"}</div>
          <p className="context-panel-description">Only selected documents can inform future retrieval. Removing a source does not erase information already in this conversation. Choose New chat for a fresh context.</p>
          <input className="rag-source-filter" value={sourceFilter} onChange={(event) => setSourceFilter(event.target.value)} placeholder="Search documents" aria-label="Search documents" />
          <div className="rag-source-bulk-actions"><button type="button" onClick={selectAllReady} disabled={!readySourceIds.length}>Select all ready</button><button type="button" onClick={unselectAll} disabled={!selected.length}>Unselect all</button></div>
          <div className="rag-doc-list">{sourceDocs.map((doc) => {
            const state = states[doc.id] ?? { document_id: doc.id, status: doc.index_status, progress: doc.index_progress, indexed_at: null, chunk_count: doc.chunk_count, error_code: doc.index_error_code, job_id: null } as RagIndexState;
            const status = state.status;
            const checked = selected.includes(doc.id);
            const extracting = doc.processing_status === "queued" || doc.processing_status === "processing";
            const preparing = doc.processing_status === "preparing" || status === "queued" || status === "indexing";
            const canRetry = (doc.processing_status === "failed" || doc.processing_status === "cancelled" || status === "failed" || status === "cancelled") && !extracting;
            const needsPreparation = doc.processing_status === "ready" && status === "not_indexed";
            const stale = status === "stale";
            return <div className={`rag-doc ${checked ? "active" : ""}`} key={doc.id}>
              <label><input type="checkbox" checked={checked} onChange={() => toggle(doc.id)} /><span><strong>{doc.original_filename}</strong><small>{prepareLabel(doc)}{status === "ready" ? ` · ${state.chunk_count || doc.chunk_count} passages` : ""}</small></span></label>
              <div className="rag-doc-actions"><Link href={`/documents?document=${encodeURIComponent(doc.id)}`} aria-label={`Open details for ${doc.original_filename}`}>Details</Link>
                {(canRetry || needsPreparation || stale) && <button type="button" disabled={!available} onClick={() => void retryDocument(doc)}>{stale ? <><RefreshCw size={12} /> Reindex</> : canRetry ? <><RefreshCw size={12} /> Retry</> : "Prepare for chat"}</button>}
              </div>
              {preparing && status === "indexing" && <div className="rag-index-progress"><span>Preparing for chat · {state.progress}%</span><progress max={100} value={state.progress} aria-label={`Chat preparation progress for ${doc.original_filename}`} /></div>}
            </div>;
          })}
          {sourceDocs.length === 0 && <div className="rag-empty"><p>{docs.length ? `No documents match “${sourceFilter}”.` : "No documents uploaded yet."}</p>{!docs.length && <Link href="/documents">Open the library to add documents.</Link>}</div>}
          </div>
          <div className="rag-source-footer"><span>{selected.length} selected</span><div className="rag-source-chips">{selected.map((id) => <button key={id} onClick={() => toggle(id)} title="Unselect source">{docs.find((doc) => doc.id === id)?.original_filename ?? "Document"} ×</button>)}</div><span>{selectedReady ? "Selected sources are ready" : "Questions stay in the composer while selected sources prepare"}</span></div>
        </>}
        {panelTab === "activity" && <div className="context-panel-body">{activities.length ? <><p className="context-panel-description">Operational events for the current Agentic RAG response. Private reasoning is not shown.</p><ol className="agent-activity-list">{activities.map((item, index) => <li key={`${item.node}-${index}`}><strong>{(item.node ?? "Workflow").replaceAll("_", " ")}</strong><span>{item.detail ?? item.status}</span></li>)}</ol></> : <p className="rag-empty">Agent activity appears here for an Agentic RAG response.</p>}</div>}
        {panelTab === "evidence" && <div className="context-panel-body">{!search && <p className="rag-empty">Run a question or preview sources to inspect evidence.</p>}{search && <><p className="rag-score-note">Rankings help compare passages; they are not certainty scores.</p>{evidence.length === 0 ? <p className="rag-empty">No matching passages. Try another wording or source.</p> : evidence.map((item) => <button className={`rag-evidence-card ${item.included_in_context ? "included" : "excluded"}`} key={item.chunk_id} onClick={(event) => { evidenceTrigger.current = event.currentTarget; setFocusEvidence(item); }}><span className="rag-card-label">{item.citation_id || `Result ${item.hybrid_rank ?? "—"}`} · {item.included_in_context ? "Used in answer" : item.exclusion_reason ?? "Not included"}</span><strong>{item.filename}</strong><small>{item.source_label}{item.page_number ? ` · Page ${item.page_number}` : ""}</small><p>{item.content.slice(0, 360)}{item.content.length > 360 ? "…" : ""}</p><span className="rag-scores">{item.semantic_similarity !== null && `Meaning match ${item.semantic_similarity.toFixed(3)} · `}{item.keyword_score !== null && `Term match ${item.keyword_score.toFixed(3)}`}</span></button>)}</>}</div>}
        {panelTab === "technical" && <div className="context-panel-body">{answeredTurns.length > 0 && <p className="conversation-usage-summary" aria-label="Conversation usage summary">Conversation usage · {answeredTurns.length} answered turns · {documentInputTokens} provider-reported input tokens · {documentOutputTokens} provider-reported output tokens</p>}<div className="rag-controls"><label>Question matching<select aria-label="Question matching" value={strategy} onChange={(event) => setStrategy(event.target.value as typeof strategy)}><option value="hybrid">Balanced</option><option value="semantic">Meaning-based</option><option value="keyword">Exact terms</option></select></label><label>Source passages<select aria-label="Source passages" value={topK} onChange={(event) => setTopK(Number(event.target.value))}>{Array.from({ length: 10 }, (_, i) => i + 1).map((value) => <option key={value} value={value}>{value}</option>)}</select></label><button disabled={!selectedReady || !draft.trim() || busy} onClick={() => void inspect()}><FileSearch size={15} /> Preview sources</button></div>{telemetry ? <section className="rag-telemetry" aria-label="Answer performance details"><strong>Answer details</strong><div><span>{telemetry.requested_mode === "auto" ? "Auto" : telemetry.requested_mode === "agentic" ? "Deep analysis override" : "Quick answer override"} · executed {telemetry.execution_mode === "agentic" ? "Deep analysis" : "Quick answer"}</span>{telemetry.routing_reason && <span>Routing reason: {telemetry.routing_reason.replaceAll("_", " ")}</span>}<span>{telemetry.candidate_chunk_count} passages checked</span><span>{telemetry.selected_chunk_count} passages included</span><span>{telemetry.database_retrieval_duration_ms} ms source search</span>{telemetry.routing_duration_ms != null && <span>{telemetry.routing_duration_ms} ms routing decision</span>}{telemetry.context_assembly_duration_ms != null && <span>{telemetry.context_assembly_duration_ms} ms context construction</span>}{telemetry.tool_execution_duration_ms != null && <span>{telemetry.tool_execution_duration_ms} ms tool execution</span>}{telemetry.validation_duration_ms != null && <span>{telemetry.validation_duration_ms} ms citation validation</span>}{telemetry.queue_wait_duration_ms != null && <span>{telemetry.queue_wait_duration_ms} ms model queue wait</span>}{telemetry.model_load_duration_ms != null && <span>{telemetry.model_load_duration_ms} ms model load</span>}{telemetry.prompt_evaluation_duration_ms != null && <span>{telemetry.prompt_evaluation_duration_ms} ms prompt evaluation</span>}{telemetry.answer_generation_duration_ms != null && <span>{telemetry.answer_generation_duration_ms} ms answer generation</span>}{telemetry.query_embedding_duration_ms !== null && <span>{telemetry.query_embedding_duration_ms} ms question preparation</span>}{telemetry.prompt_tokens !== null && <span>{telemetry.prompt_tokens} provider-reported prompt tokens · final model call</span>}{telemetry.generated_tokens !== null && <span>{telemetry.generated_tokens} provider-reported output tokens · final model call</span>}{telemetry.workflow_reported_prompt_tokens != null && <span>{telemetry.workflow_reported_prompt_tokens} provider-reported input tokens across model calls{telemetry.workflow_token_counts_complete ? "" : " · incomplete usage reports"}</span>}{telemetry.workflow_reported_generated_tokens != null && <span>{telemetry.workflow_reported_generated_tokens} provider-reported output subtotal across workflow calls</span>}{telemetry.estimated_input_tokens != null && <span>{telemetry.estimated_input_tokens} estimated input tokens for final context</span>}{telemetry.reserved_output_tokens != null && <span>{telemetry.reserved_output_tokens} output tokens reserved</span>}{telemetry.cumulative_model_call_tokens != null && <span>{telemetry.cumulative_model_call_tokens} cumulative provider-reported tokens across calls</span>}{telemetry.evidence_coverage != null && <span>{Math.round(telemetry.evidence_coverage * 100)}% selected-source coverage in initial retrieval</span>}{telemetry.tokens_per_second !== null && <span>{telemetry.tokens_per_second} tokens/s</span>}{telemetry.tool_call_count != null && <span>{telemetry.tool_call_count} approved tool calls</span>}{telemetry.reformulation_count != null && <span>{telemetry.reformulation_count} query reformulations</span>}{telemetry.graph_step_count != null && <span>{telemetry.graph_step_count} workflow steps</span>}{telemetry.model_call_count != null && <span>{telemetry.model_call_count} model calls</span>}{telemetry.claim_support_status && <span>Claim check: {telemetry.claim_support_status.replaceAll("_", " ")}</span>}</div>{telemetry.estimated_context_tokens !== null && <><details className="rag-context-breakdown"><summary>Estimated context components</summary><div><span>System instructions {telemetry.estimated_system_tokens ?? "—"}</span><span>Conversation history {telemetry.estimated_history_tokens ?? "—"}</span><span>Retrieved evidence {telemetry.estimated_evidence_tokens ?? "—"}</span><span>Current question {telemetry.estimated_user_input_tokens ?? "—"}</span><span>Tool context {telemetry.estimated_tool_context_tokens ?? 0}</span></div></details><label className="rag-context-meter">Estimated prompt context · {telemetry.estimated_context_tokens} / {(health?.context_length ?? 4096) - (health?.max_output_tokens ?? 1024)} tokens<progress max={(health?.context_length ?? 4096) - (health?.max_output_tokens ?? 1024)} value={Math.min(telemetry.estimated_context_tokens, (health?.context_length ?? 4096) - (health?.max_output_tokens ?? 1024))} /></label></>}</section> : <p className="rag-empty">Retrieval, context and inference measurements appear after a response.</p>}</div>}
      </aside>}
    </div>
    {focusEvidence && <div className="rag-modal-backdrop" onClick={() => setFocusEvidence(null)}><section role="dialog" aria-modal="true" aria-label="Source passage" className="rag-passage-modal" onClick={(event) => event.stopPropagation()}><button className="rag-modal-close" onClick={() => setFocusEvidence(null)} aria-label="Close passage"><X size={18} /></button><span className="rag-kicker">{focusEvidence.citation_id} · {focusEvidence.source_label}</span><h2>{focusEvidence.filename}</h2>{focusEvidence.page_number && <small>Page {focusEvidence.page_number}</small>}<p>{focusEvidence.content}</p></section></div>}
    </div>
  </WorkspaceShell>;
}
